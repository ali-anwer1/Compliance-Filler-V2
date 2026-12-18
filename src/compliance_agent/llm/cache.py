"""Disk cache for AI replies keyed by input SHA-256 + prompt/schema/variant hash.

# ported from legacy common.py (cache_file, cache_load, cache_save, quarantine, Caller)
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Mapping

from compliance_agent.config import ProfileConfig
from compliance_agent.llm.prompts import prompt_hash
from compliance_agent.llm.providers import Doc, Provider, ProviderError, Reply, make_provider
from compliance_agent.paths import DataPaths, atomic_write_text


def sha_hex(data: bytes | str, n: int = 12) -> str:
    """Return the first ``n`` hex chars of SHA-256 for ``data``."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()[:n]


def cache_file(
    cache_root: Path,
    profile_name: str,
    task: str,
    input_path: Path,
    input_hash: str,
    p_hash: str,
) -> Path:
    """Build ``cache/<profile>/<task>/<stem>__<input_hash>__<prompt_hash>.json``."""
    return cache_root / profile_name / task / f"{input_path.stem}__{input_hash}__{p_hash}.json"


def quarantine(path: Path) -> Path:
    """Rename a corrupt or unusable cache file to ``*.bad.json`` so the next run retries."""
    bad = path.with_name(path.stem + ".bad.json")
    if path.exists():
        os.replace(path, bad)
    return bad


def cache_load(path: Path) -> Reply | None:
    """Load a cached ``Reply``, or quarantine corrupt JSON and return ``None``."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = data["raw"]
    except (OSError, ValueError, KeyError, TypeError):
        quarantine(path)
        return None
    warnings = tuple(f"(cached reply) {w}" for w in (data.get("warnings") or ()))
    raw_timing = data.get("timing") or {}
    timing = {str(k): float(v) for k, v in raw_timing.items()} if isinstance(raw_timing, dict) else {}
    return Reply(
        raw=str(raw),
        input_tokens=int(data.get("input_tokens") or 0),
        cached_tokens=int(data.get("cached_tokens") or 0),
        output_tokens=int(data.get("output_tokens") or 0),
        web_calls=int(data.get("web_calls") or 0),
        seconds=float(data.get("seconds") or 0.0),
        cost_usd=float(data.get("cost_usd") or 0.0),
        warnings=warnings,
        incomplete=False,
        timing=timing,
    )


def cache_save(path: Path, reply: Reply, meta: Mapping[str, object]) -> None:
    """Atomically save a complete ``Reply`` to the disk cache."""
    payload: dict[str, object] = {
        **meta,
        "raw": reply.raw,
        "input_tokens": reply.input_tokens,
        "cached_tokens": reply.cached_tokens,
        "output_tokens": reply.output_tokens,
        "web_calls": reply.web_calls,
        "seconds": reply.seconds,
        "cost_usd": reply.cost_usd,
        "warnings": list(reply.warnings),
    }
    if reply.timing:
        payload["timing"] = reply.timing
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=1))


class Caller:
    """Single cached AI-call wrapper shared across commands."""

    def __init__(
        self,
        paths: DataPaths,
        profile: ProfileConfig,
        task: str,
        *,
        refresh: bool = False,
        web: bool = False,
        cache_only: bool = False,
        mock_dir: Path | None = None,
    ) -> None:
        self.paths = paths
        self.profile = profile
        self.task = task
        self.refresh = refresh
        self.web = web
        self.cache_only = cache_only
        self.mock_dir = mock_dir
        self._provider: Provider | None = None

    def get(
        self,
        input_path: Path,
        prompt: str,
        schema: dict,
        doc: Doc,
        *,
        text_mode: bool = True,
    ) -> tuple[Reply, bool, Path]:
        """Return ``(reply, from_cache, cache_path)``. Raises ``ProviderError`` on failure."""
        variant = f"{self.profile.model}|{'text' if text_mode else 'file'}|web={self.web}"
        in_hash = sha_hex(input_path.read_bytes())
        p_hash = prompt_hash(prompt, schema, variant)
        cf = cache_file(self.paths.cache, self.profile.name, self.task, input_path, in_hash, p_hash)

        cached = None if self.refresh else cache_load(cf)
        if cached is not None:
            return cached, True, cf
        if self.cache_only:
            raise ProviderError(f"no cached {self.task} reply for {input_path.name} (cache-only run)")

        if self._provider is None:
            self._provider = make_provider(self.profile, mock_dir=self.mock_dir)

        reply = self._provider.call(prompt, schema, doc, web=self.web)
        if reply.incomplete:
            # Never cache cut-off replies; warn and return so caller can inspect or retry.
            return (
                replace(
                    reply,
                    warnings=(
                        *reply.warnings,
                        "reply was cut off and was not cached – raise num_ctx or use a larger model.",
                    ),
                ),
                False,
                cf,
            )

        meta = {
            "task": self.task,
            "profile": self.profile.name,
            "provider": self.profile.provider,
            "model": self.profile.model,
            "input": input_path.name,
            "input_sha256": in_hash,
            "prompt_hash": p_hash,
            "web": self.web,
            "created": datetime.now().isoformat(timespec="seconds"),
        }
        cache_save(cf, reply, meta)
        return reply, False, cf
