"""Golden-set accuracy evaluation (``eval``) using cached AI replies only (D20).

# ported from legacy evaluate.py
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Sequence

from compliance_agent import db, ui
from compliance_agent.config import load_settings
from compliance_agent.db import repo_categories, repo_library
from compliance_agent.llm.verify import Verifier
from compliance_agent.paths import DataPaths, resolve_paths
from compliance_agent.services.cleanup import glob_escape
from compliance_agent.services.import_specs import find_datasheet
from compliance_agent.ui import UserError
from compliance_agent.validate.keywords import BadOutput, parse_ai_json, tokens
from compliance_agent.validate.numbers import NUMBER_RE, parse_span
from compliance_agent.validate.specs import datasheet_text, legacy_review_label, validate_specs

GOLD_HEADER = ["ID", "Attribute", "Check", "Expected", "Checked", "Note", "Reply value", "Reply quote"]
OUTCOME_KEYS = ("correct", "wrong", "missed", "invented", "text diff")


@dataclass(frozen=True)
class EvalRunTotals:
    """Aggregated golden-set accuracy metrics for one ``profile model`` run."""

    run_label: str
    scored: int
    correct: int
    wrong: int
    missed: int
    invented: int
    text_diff: int
    slipped: int
    slipped_with_verifier: int


@dataclass(frozen=True)
class EvalResult:
    """Result returned by ``evaluate_category``."""

    totals: tuple[EvalRunTotals, ...]
    report_csv: Path


def _latest_cache(paths: DataPaths, profile: str, model: str) -> Path | None:
    files = [
        f
        for f in (paths.cache / profile / "specs").glob(f"{glob_escape(model)}__*.json")
        if not f.name.endswith(".bad.json")
    ]
    return max(files, key=lambda f: f.stat().st_mtime) if files else None


def _latest_caches(paths: DataPaths, profile: str, model: str) -> dict[str, Path]:
    out: dict[str, Path] = {}
    spec_dir = paths.cache / profile / "specs"
    if not spec_dir.is_dir():
        return out
    for f in spec_dir.glob(f"{glob_escape(model)}__*.json"):
        if f.name.endswith(".bad.json"):
            continue
        try:
            ai_model = str(json.loads(f.read_text(encoding="utf-8")).get("model") or "?")
        except (OSError, ValueError):
            continue
        if ai_model not in out or f.stat().st_mtime > out[ai_model].stat().st_mtime:
            out[ai_model] = f
    return out


def _same_value(expected: str, got: str, check_type: str) -> str:
    e, g = expected.strip(), got.strip()
    ens = e.lower() in ("", "not stated")
    gns = g.lower() in ("", "not stated")
    if ens and gns:
        return "correct"
    if ens:
        return "invented"
    if gns:
        return "missed"
    if NUMBER_RE.match(e) and NUMBER_RE.match(g):
        a, b = float(e), float(g)
        return "correct" if abs(a - b) <= 1e-3 * max(1.0, abs(a)) else "wrong"
    if check_type == "COVERS":
        se, sg = parse_span(e), parse_span(g)
        if se and sg:
            if all(abs(x - y) <= 1e-3 * max(1.0, abs(x)) for x, y in zip(se, sg)):
                return "correct"
            return "wrong"
    if tokens(e) == tokens(g):
        return "correct"
    if check_type in ("CONTAINS", "MANUAL"):
        return "text diff"
    return "wrong"


def _write_csv(path: Path, header: Sequence[str], rows: Sequence[Sequence[object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def init_golden(
    category: str,
    model: str,
    *,
    profile: str | None = None,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> Path:
    """Create a starter golden CSV ``golden/<slug>/<model>.csv`` with empty Expected column."""
    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)
    chosen_prof = settings.get_profile(profile).name

    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
    finally:
        conn.close()

    gold_path = paths.golden / cat.slug / f"{model}.csv"
    if gold_path.exists():
        raise UserError(f"{gold_path} already exists – edit it, or delete it to start again.")

    cf = _latest_cache(paths, chosen_prof, model)
    reply_map: dict[str, dict] = {}
    if cf is not None:
        try:
            data = parse_ai_json(json.loads(cf.read_text(encoding="utf-8"))["raw"])
            reply_map = {
                str(r.get("id", "")).upper(): r
                for r in (data.get("rows") or [])
                if isinstance(r, dict)
            }
        except (BadOutput, KeyError, OSError, ValueError) as exc:
            ui.say(f"Cached reply unusable ({exc}) – Reply columns left empty.")
    else:
        ui.say(
            f"No cached {chosen_prof} reply for {model!r} – Reply columns left empty. "
            "(Run `specs --dry-run` first to prefill them.)"
        )

    rows: list[list[object]] = []
    for attr in library:
        r = reply_map.get(attr.attr_id, {})
        val = str(r.get("value", "") or "Not stated")
        rows.append([attr.attr_id, attr.name, attr.check_type, "", "", "", val, str(r.get("quote", ""))])

    _write_csv(gold_path, GOLD_HEADER, rows)
    ui.say(
        f"Written {ui.output_file('golden', gold_path)}\n"
        "Open it, type the datasheet's true value in Expected and Y in Checked, then run eval."
    )
    return gold_path


def _read_gold(path: Path) -> dict[str, dict[str, str]]:
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except UnicodeDecodeError as exc:
        raise UserError(
            f"{path.name} isn't UTF-8 – save as 'CSV UTF-8 (Comma delimited)'."
        ) from exc
    return {
        r["ID"].strip().upper(): r
        for r in rows
        if r.get("ID") and str(r.get("Checked", "")).strip().lower() in ("y", "yes", "x", "1", "ok")
    }


def evaluate_category(
    category: str,
    *,
    profile: str | None = None,
    verify: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
    mock_dir: Path | None = None,
) -> EvalResult:
    """Score every cached profile/model reply against hand-checked golden CSVs."""
    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)

    conn = db.open_db(paths, daily_backup=False)
    try:
        cat = repo_categories.require_category(conn, category)
        library = repo_library.list_attributes(conn, cat.id, include_retired=False)
    finally:
        conn.close()

    check_map = {a.attr_id: a.check_type for a in library}
    gold_dir = paths.golden / cat.slug
    golds = sorted(gold_dir.glob("*.csv")) if gold_dir.is_dir() else []
    if not golds:
        raise UserError(f"No golden files in {gold_dir}. Create one with: eval --init \"<model>\"")

    if profile is not None:
        profiles = [settings.get_profile(profile).name]
    else:
        profiles = list(settings.profiles)

    out_rows: list[list[object]] = []
    totals_map: dict[str, dict[str, int]] = {}
    ui.say(
        f"Category {cat.slug}: {len(golds)} golden file(s)"
        + (" – with the verifier (cached verdicts only)" if verify else "")
        + "\n"
    )

    for gold_path in golds:
        model = gold_path.stem
        gold = _read_gold(gold_path)
        if not gold:
            ui.say(f"{model:32} – no rows marked Checked = Y yet")
            continue
        pdf = find_datasheet(paths, cat.slug, model)
        doc = datasheet_text(pdf)

        candidates = [
            (pr, ai, cf)
            for pr in profiles
            for ai, cf in sorted(_latest_caches(paths, pr, model).items())
        ]
        for prof_name, ai_model, cf in candidates:
            run_label = f"{prof_name} {ai_model}"
            data = json.loads(cf.read_text(encoding="utf-8"))
            try:
                res = validate_specs(
                    model,
                    parse_ai_json(data["raw"]),
                    library,
                    doc=doc,
                    web=bool(data.get("web", False)),
                    allow_no_quotes=True,
                )
            except BadOutput as exc:
                ui.say(f"{model:32} {run_label:24} reply unusable – {exc}")
                continue

            before = {r.attr_id: r.review for r in res.rows}
            v_note = ""
            if verify:
                if pdf is None:
                    v_note = "verifier: datasheet PDF not found"
                else:
                    run_prof = settings.get_profile(prof_name)
                    if ai_model and ai_model != "?" and run_prof.provider != "mock":
                        from dataclasses import replace

                        run_prof = replace(run_prof, model=ai_model)
                    verifier = Verifier(
                        settings,
                        paths,
                        run_prof,
                        cache_only=True,
                        mock_dir=mock_dir,
                    )
                    _, v_note = verifier.check_specs(res, library, pdf)

            got = {r.attr_id: r for r in res.rows}
            counts = {k: 0 for k in OUTCOME_KEYS}
            slipped = 0
            slipped_v = 0
            for attr_id, gold_row in gold.items():
                got_row = got.get(attr_id)
                if got_row is None:
                    continue
                outcome = _same_value(gold_row.get("Expected", ""), got_row.value_text, check_map.get(attr_id, ""))
                counts[outcome] += 1
                bad = outcome in ("wrong", "invented")
                slip = bad and before.get(attr_id) != "pending"
                slip_v = bad and got_row.review != "pending"
                slipped += int(slip)
                slipped_v += int(slip_v)
                out_rows.append([
                    model,
                    run_label,
                    attr_id,
                    gold_row.get("Attribute", ""),
                    gold_row.get("Expected", ""),
                    got_row.value_text,
                    outcome,
                    legacy_review_label(before.get(attr_id, got_row.review)),
                    "YES" if slip else "",
                    legacy_review_label(got_row.review) if verify else "",
                    ("YES" if slip_v else "") if verify else "",
                    got_row.quote,
                    "; ".join(got_row.reasons),
                    cf.name,
                ])

            scored = sum(counts.values())
            tot = totals_map.setdefault(
                run_label,
                {**{k: 0 for k in OUTCOME_KEYS}, "slipped": 0, "slipped_v": 0, "scored": 0},
            )
            for k in OUTCOME_KEYS:
                tot[k] += counts[k]
            tot["slipped"] += slipped
            tot["slipped_v"] += slipped_v
            tot["scored"] += scored
            ui.say(
                f"{model[:32]:32} {run_label[:24]:24} {scored:>6} "
                + " ".join(f"{counts[k]:>9}" for k in OUTCOME_KEYS)
                + f" {slipped:>8}"
                + (f" {slipped_v:>8}" if verify else "")
                + (f"   ({v_note})" if v_note else "")
            )

    summary_totals: list[EvalRunTotals] = []
    ui.say()
    for run_label, t in totals_map.items():
        acc = (t["correct"] / t["scored"] * 100) if t["scored"] else 0.0
        ui.say(
            f"TOTAL {run_label:24} {t['scored']} scored, {acc:.0f}% correct, {t['wrong']} wrong, "
            f"{t['missed']} missed, {t['invented']} invented, {t['slipped']} slipped through as Auto"
            + (f" ({t['slipped_v']} with the verifier)" if verify else "")
        )
        summary_totals.append(
            EvalRunTotals(
                run_label=run_label,
                scored=t["scored"],
                correct=t["correct"],
                wrong=t["wrong"],
                missed=t["missed"],
                invented=t["invented"],
                text_diff=t["text diff"],
                slipped=t["slipped"],
                slipped_with_verifier=t["slipped_v"],
            )
        )

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report_csv = paths.logs / "eval" / f"{stamp[:4]}-{stamp[4:6]}" / f"eval_{cat.slug}_{stamp}.csv"
    _write_csv(
        report_csv,
        [
            "Model", "Profile and AI model", "ID", "Attribute", "Expected", "Reply value", "Outcome",
            "Review", "Slipped through", "Review with verifier", "Slipped with verifier",
            "Quote", "Reasons", "Cache file",
        ],
        out_rows,
    )
    ui.say(f"\nDetails: {ui.output_file('eval', report_csv)}")
    return EvalResult(totals=tuple(summary_totals), report_csv=report_csv)
