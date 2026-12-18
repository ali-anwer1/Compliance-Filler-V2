"""Pure-Python GUI model for AI profile/model choices and per-task overrides.

# ported from legacy gui/model/ai.py
ZERO tkinter imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from compliance_agent.gui.model.common import _rel_list, duration_text
from compliance_agent.gui.model.products import AverageCost
from compliance_agent.services.models import (
    FIT_BYTES,
    ModelProfileEntry,
    RunsCostSummary,
    size_text,
)
from compliance_agent.services.replies import SavedReplyInfo, UseReplyResult

NOT_VALIDATED = "not validated"

TASKS: tuple[tuple[str, str, str], ...] = (
    ("product", "Product data", "reading datasheets on Products → Import"),
    ("client", "Client requirements", "mapping a client's PDF or typed requirements (New project)"),
    ("library", "Library draft", "drafting a new category's Library (New category)"),
    ("redaction", "Redaction helper", "a LOCAL model that also looks for names when a PDF is redacted"),
)
SAME_AS_TOP = "Same as the top bar"
NO_REDACTION_AI = "None – patterns and the names list only"


@dataclass(frozen=True)
class AiChoice:
    """One selectable entry in the top-bar AI model dropdown and per-task pickers."""

    label: str
    profile: str
    model: str
    configured: str
    local: bool
    is_test: bool = False


def profile_label(name: str, provider: str, model: str = "") -> str:
    """Format e.g. ``'openai – gpt-6-luna (cloud)'`` for the AI model dropdown."""
    prov = provider.casefold()
    where = "local" if prov in ("ollama", "local") else ("test" if prov == "mock" else "cloud")
    return f"{name} – {model} ({where})" if model else f"{name} ({where})"


def _local_label(profile: str, name: str, parts: list[str]) -> str:
    detail = ", ".join(p for p in parts if p) or "local"
    return f"{profile} – {name} ({detail}) – {NOT_VALIDATED}"


def ai_model_choices(entries: Sequence[ModelProfileEntry]) -> list[AiChoice]:
    """Convert ``list_ai_models()`` output into dropdown ``AiChoice`` entries."""
    out: list[AiChoice] = []
    for e in entries:
        prof, conf = e.profile, e.configured
        if e.where == "test":
            out.append(
                AiChoice(
                    label=f"{prof} – test replies from tests\\mock (no AI)",
                    profile=prof,
                    model=conf,
                    configured=conf,
                    local=False,
                    is_test=True,
                )
            )
            continue
        if e.where != "local":
            out.append(
                AiChoice(
                    label=profile_label(prof, e.provider, conf),
                    profile=prof,
                    model=conf,
                    configured=conf,
                    local=False,
                )
            )
            continue
        if e.models:
            for m in e.models:
                if m.embedding and m.name != conf:
                    continue
                parts = [
                    m.params,
                    size_text(m.size),
                    "may not fit" if m.size > FIT_BYTES else "",
                ]
                out.append(
                    AiChoice(
                        label=_local_label(prof, m.name, parts),
                        profile=prof,
                        model=m.name,
                        configured=conf,
                        local=True,
                    )
                )
            if conf and conf not in [m.name for m in e.models]:
                out.append(
                    AiChoice(
                        label=_local_label(prof, conf, ["not installed"]),
                        profile=prof,
                        model=conf,
                        configured=conf,
                        local=True,
                    )
                )
        elif conf:
            if e.error:
                note = "Ollama not running" if e.error.startswith("Ollama not running") else e.error
            else:
                note = "no models installed" if e.checked else ""
            out.append(
                AiChoice(
                    label=_local_label(prof, conf, [note]),
                    profile=prof,
                    model=conf,
                    configured=conf,
                    local=True,
                )
            )
    return out


def pick_ai_choice(
    choices: Sequence[AiChoice],
    profile: str | None,
    model_id: str | None,
    default_profile: str | None = None,
) -> AiChoice | None:
    """Return the remembered choice, else that profile's configured model, else default profile."""
    for test in (
        lambda c: c.profile == profile and c.model == (model_id or ""),
        lambda c: c.profile == profile and c.model == c.configured,
        lambda c: c.profile == default_profile and c.model == c.configured,
        lambda c: True,
    ):
        hit = next((c for c in choices if test(c)), None)
        if hit is not None:
            return hit
    return None


def task_labels(task: str, choices: Sequence[AiChoice]) -> list[str]:
    """Dropdown labels for ``task`` (redaction permits local models only – D19)."""
    if task == "redaction":
        return [NO_REDACTION_AI] + [c.label for c in choices if c.local]
    return [SAME_AS_TOP] + [c.label for c in choices]


def task_choice(
    task: str,
    overrides: Mapping[str, Mapping[str, str]] | None,
    choices: Sequence[AiChoice],
    top: AiChoice | None,
) -> AiChoice | None:
    """Resolve the ``AiChoice`` a task runs with (override when present, else top bar or None)."""
    o = (overrides or {}).get(task) or {}
    hit = next(
        (
            c
            for c in choices
            if o and c.profile == o.get("profile") and c.model == o.get("model")
        ),
        None,
    )
    if task == "redaction":
        return hit if hit is not None and hit.local else None
    return hit or top


def task_label_for(
    task: str,
    overrides: Mapping[str, Mapping[str, str]] | None,
    choices: Sequence[AiChoice],
) -> str:
    """Return the dropdown label currently selected for ``task``."""
    c = task_choice(task, overrides, choices, None)
    if c is not None:
        return c.label
    return NO_REDACTION_AI if task == "redaction" else SAME_AS_TOP


def task_overrides_text(
    overrides: Mapping[str, Mapping[str, str]] | None,
    choices: Sequence[AiChoice],
) -> str:
    """Return multi-line tooltip text describing active per-task overrides."""
    names = {k: n for k, n, _ in TASKS}
    lines: list[str] = []
    for task_key, _, _ in TASKS:
        chosen = task_choice(task_key, overrides, choices, None)
        if chosen is not None:
            lines.append(f"{names[task_key]} → {chosen.label}")
    return ("Per task (Settings → AI model per task…):\n" + "\n".join(lines)) if lines else ""


def choice_key(c: AiChoice) -> str:
    """Return ``'profile/model'`` matching cached reply keys."""
    return f"{c.profile}/{c.model or '?'}"


def compare_options(
    choices: Sequence[AiChoice],
    saved: set[str],
) -> tuple[list[str], list[AiChoice]]:
    """Return ``(labels_with_saved_reply, choices_without_saved_reply)``."""
    by_key = {choice_key(c): c for c in choices}
    labels = [
        by_key[k].label if k in by_key else k.replace("/", " – ", 1)
        for k in sorted(saved, key=lambda k: (k not in by_key, k))
    ]
    others = [c for c in choices if choice_key(c) not in saved and not c.is_test]
    return labels, others


def compare_question(
    product: str,
    to_read: Sequence[AiChoice],
    costs: Sequence[AverageCost | Mapping[str, float] | None],
) -> str:
    """Format Yes/No prompt before calling uncached models for Compare."""
    lines: list[str] = []
    for c, avg in zip(to_read, costs):
        extra = ""
        if isinstance(avg, AverageCost) and avg.calls:
            extra = f" – about {avg.avg_seconds:.0f} s" + (
                "" if c.local else f", US${avg.avg_cost_usd:.3f}"
            )
        elif isinstance(avg, Mapping) and avg.get("calls"):
            extra = f" – about {avg['seconds']:.0f} s" + (
                "" if c.local else f", US${avg['cost']:.3f}"
            )
        lines.append(f"• {c.label}{extra}")
    return (
        f"{product} has no saved reply from:\n"
        + "\n".join(lines)
        + f"\n\nRead its datasheet with {'this model' if len(to_read) == 1 else 'these models'} now? "
        "One AI call each. Nothing is written to the database – the replies are only saved for comparing."
    )


def reply_rows(
    choices: Sequence[AiChoice],
    replies: Sequence[SavedReplyInfo | Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Format saved-reply entries for the Advanced -> Saved replies table."""
    by_key = {choice_key(c): c.label for c in choices}
    out: list[dict[str, str]] = []
    for r in replies:
        if isinstance(r, SavedReplyInfo):
            key, created, active = r.key, r.created, r.in_catalogue
        else:
            key = str(r["key"])
            created = str(r.get("created") or "")
            active = bool(r.get("in_db") or r.get("in_master"))
        out.append(
            {
                "id": key,
                "model": by_key.get(key, key.replace("/", " – ", 1)),
                "saved": created[:16].replace("T", " "),
                "active": "✓" if active else "",
            }
        )
    return out


def use_reply_question(
    product: str,
    label: str,
    preview: UseReplyResult | Mapping[str, Any],
) -> str:
    """Format Yes/No confirmation before replacing a product's spec values from a saved reply."""
    if isinstance(preview, UseReplyResult):
        rows, changed, kept_ok, lost_ok, pending = (
            preview.rows,
            preview.changed,
            preview.kept_ok,
            preview.lost_ok,
            preview.pending,
        )
    else:
        rows = int(preview["rows"])
        changed = int(preview["changed"])
        kept_ok = int(preview["kept_ok"])
        lost_ok = int(preview.get("lost_ok") or 0)
        pending = int(preview["pending"])
    return (
        f"Use the reply from {label} for {product}?\n\n"
        f"• Its {rows} value(s) replace the product's active values in SQLite "
        f"({changed} differ from now).\n"
        f"• {kept_ok} row(s) set to OK keep OK (same value)"
        + (
            f"; {lost_ok} OK row(s) get a new value and need checking again."
            if lost_ok
            else "."
        )
        + f"\n• {pending} value(s) will be Pending – check in Review → Product specs.\n\n"
        "No AI call. Old values stay in spec_values history."
    )


def delete_reply_question(
    product: str,
    label: str,
    n_files: int,
    in_db: bool,
    bin_dir: Path | str,
) -> str:
    """Format Yes/No confirmation before moving cached reply JSON(s) to ``bin/``."""
    return (
        f"Delete the saved reply from {label} for {product}?\n\n"
        f"{n_files} file(s) move to the bin ({bin_dir}).\n"
        + (
            "The database's current values came from this reply – they stay as they are. "
            if in_db
            else "The database is not touched. "
        )
        + "Reading this datasheet with this model again would call the AI."
    )


def cost_table_rows(summary: RunsCostSummary) -> list[dict[str, Any]]:
    """Format SQLite ``runs`` cost summary rows for the Advanced -> AI cost table."""
    return [
        {
            "id": f"{r.month}|{r.profile}|{r.model}|{r.provider}",
            "month": r.month,
            "model": f"{r.profile} / {r.model}" if r.model else r.profile,
            "calls": r.calls,
            "hits": r.cache_hits,
            "cost": f"{r.cost_usd:.4f}",
            "time": duration_text(r.seconds),
        }
        for r in summary.rows
    ]


def cost_summary_text(summary: RunsCostSummary) -> str:
    """Format the total spend header line above the Advanced -> AI cost table."""
    if not summary.rows and summary.total_calls == 0 and summary.total_cache_hits == 0:
        return "No AI calls logged yet."
    return (
        f"Total so far: US${summary.total_cost_usd:.4f} over "
        f"{summary.total_calls} AI call(s) ({summary.total_cache_hits} cache hit(s))."
    )


def clean_logs_question(
    items: Sequence[Path | str],
    days: int,
    root: Path | str,
    bin_dir: Path | str,
) -> str:
    """Format Yes/No confirmation before moving old run logs to ``bin/``."""
    # ported from legacy gui/model/projects.py clean_question
    return (
        f"Move {len(items)} run folder(s) / file(s) not changed for {days} days to the bin?\n\n"
        f"{_rel_list(items, root)}\n\n"
        f"usage.csv (if present), SQLite, and GUI error logs stay untouched. Bin: {bin_dir}."
    )
