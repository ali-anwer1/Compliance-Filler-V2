"""List configured cloud profiles and installed local Ollama models (``models``).

# ported from legacy models_cmd.py
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

from compliance_agent import db, ui
from compliance_agent.config import ProfileConfig, Settings, load_settings
from compliance_agent.llm.providers import OllamaModelInfo, ollama_models
from compliance_agent.paths import resolve_paths

LOCAL_PROVIDERS = frozenset({"ollama"})
FIT_BYTES = 10 * 1024**3  # 10 GiB cutoff (~8B quantised model for 16 GB RAM, D10)


@dataclass(frozen=True)
class ModelProfileEntry:
    """Configured AI profile plus discovered local Ollama models."""

    profile: str
    provider: str
    where: str  # "local" | "cloud" | "test"
    configured: str
    models: tuple[OllamaModelInfo, ...] = ()
    error: str = ""
    checked: bool = False


def where_provider(profile: ProfileConfig) -> str:
    """Return ``'local'``, ``'test'``, or ``'cloud'`` for ``profile.provider``."""
    prov = profile.provider.casefold()
    if prov in LOCAL_PROVIDERS:
        return "local"
    if prov == "mock":
        return "test"
    return "cloud"


def size_text(byte_count: int) -> str:
    """Format byte size in GiB (empty string when 0)."""
    return f"{byte_count / 1024**3:.1f} GB" if byte_count else ""


def list_ai_models(
    settings: Settings,
    *,
    include_mock: bool = False,
    check_local: bool = True,
) -> list[ModelProfileEntry]:
    """Build profile/model inventory from ``settings`` and optional Ollama ``/api/tags``."""
    entries: list[ModelProfileEntry] = []
    for name, profile in settings.profiles.items():
        location = where_provider(profile)
        if location == "test" and not include_mock:
            continue
        models: list[OllamaModelInfo] = []
        error = ""
        checked = False
        if location == "local" and check_local:
            models, error = ollama_models(profile)
            checked = True
        entries.append(
            ModelProfileEntry(
                profile=name,
                provider=profile.provider,
                where=location,
                configured=profile.model,
                models=tuple(models),
                error=error,
                checked=checked,
            )
        )
    return entries


def show_models(
    *,
    include_all: bool = False,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> list[ModelProfileEntry]:
    """Print available cloud/local models via ``ui.say`` and return entries."""
    paths = resolve_paths(data_dir, location_file=location_file)
    settings = load_settings(paths.settings)
    entries = list_ai_models(settings, include_mock=include_all, check_local=True)

    for entry in entries:
        if entry.where == "local":
            ui.say(f"{entry.profile} (local, Ollama) – configured: {entry.configured or '–'}")
            if entry.error:
                ui.say(f"    {entry.error} – start Ollama to list its models")
            for m in entry.models:
                notes = [x for x in (m.params, size_text(m.size), m.quant) if x]
                fit = "  – may not fit in 16 GB RAM" if m.size > FIT_BYTES else ""
                star = "  (configured)" if m.name == entry.configured else ""
                if m.embedding:
                    star += "  – embedding model, can't read datasheets"
                ui.say(f"    {m.name:32} {', '.join(notes)}{star}{fit}")
            if entry.models and entry.configured and entry.configured not in [m.name for m in entry.models]:
                ui.say(f"    {entry.configured} is configured but not installed (ollama pull {entry.configured})")
        else:
            ui.say(f"{entry.profile} ({entry.where}) – {entry.configured or '–'}")

    ui.say(
        "\nUse one for a run with  --profile <profile> --model <name>  (specs, new-category, library --suggest-keywords). "
        "Local models are not validated until eval / compare show they work."
    )
    return entries


@dataclass(frozen=True)
class RunCostRow:
    """Aggregated AI usage and spend for one ``(month, profile, model, provider)`` group."""

    month: str
    profile: str
    model: str
    provider: str
    calls: int
    cache_hits: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    seconds: float


@dataclass(frozen=True)
class RunsCostSummary:
    """Total AI usage summary aggregated from the SQLite ``runs`` table."""

    rows: tuple[RunCostRow, ...]
    total_cost_usd: float
    total_calls: int
    total_cache_hits: int


def _elapsed_seconds(started_at: str | None, finished_at: str | None) -> float:
    if not started_at or not finished_at:
        return 0.0
    try:
        t0 = dt.datetime.fromisoformat(str(started_at))
        t1 = dt.datetime.fromisoformat(str(finished_at))
    except ValueError:
        return 0.0
    delta = (t1 - t0).total_seconds()
    return delta if delta > 0 else 0.0


def runs_cost_summary(
    *,
    data_dir: Path | str | None = None,
    location_file: Path | None = None,
) -> RunsCostSummary:
    """Summarize AI calls, cache hits, tokens, duration, and spend from SQLite ``runs``."""
    paths = resolve_paths(data_dir, location_file=location_file)
    conn = db.open_db(paths, daily_backup=False)
    try:
        db_rows = conn.execute(
            """
            SELECT started_at, finished_at, profile, provider, model,
                   cache_hit, input_tokens, output_tokens, cost_usd
            FROM runs
            ORDER BY id ASC
            """
        ).fetchall()
    finally:
        conn.close()

    groups: dict[tuple[str, str, str, str], dict[str, float | int]] = {}
    total_cost = 0.0
    total_calls = 0
    total_hits = 0

    for row in db_rows:
        started = str(row["started_at"] or "")
        month = started[:7] if len(started) >= 7 else "unknown"
        prof = str(row["profile"] or "")
        mod = str(row["model"] or "")
        prov = str(row["provider"] or "")
        hit = bool(row["cache_hit"])
        cost = float(row["cost_usd"] or 0.0)
        secs = _elapsed_seconds(row["started_at"], row["finished_at"])

        key = (month, prof, mod, prov)
        bucket = groups.setdefault(
            key,
            {"calls": 0, "cache_hits": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "seconds": 0.0},
        )
        bucket["calls"] += 1
        if hit:
            bucket["cache_hits"] += 1
            total_hits += 1
        bucket["input_tokens"] += int(row["input_tokens"] or 0)
        bucket["output_tokens"] += int(row["output_tokens"] or 0)
        bucket["cost_usd"] += cost
        bucket["seconds"] += secs
        total_cost += cost
        total_calls += 1

    out_rows = [
        RunCostRow(
            month=month,
            profile=prof,
            model=mod,
            provider=prov,
            calls=int(vals["calls"]),
            cache_hits=int(vals["cache_hits"]),
            input_tokens=int(vals["input_tokens"]),
            output_tokens=int(vals["output_tokens"]),
            cost_usd=float(vals["cost_usd"]),
            seconds=float(vals["seconds"]),
        )
        for (month, prof, mod, prov), vals in groups.items()
    ]
    out_rows.sort(key=lambda r: (r.month, r.cost_usd, r.calls), reverse=True)
    return RunsCostSummary(
        rows=tuple(out_rows),
        total_cost_usd=total_cost,
        total_calls=total_calls,
        total_cache_hits=total_hits,
    )
