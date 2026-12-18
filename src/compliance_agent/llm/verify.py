"""Verifier pass (``--verify``): checks each Auto row against its quote and Library definition.

# ported from legacy verify.py (D17)

The verifier sees only attribute definition + extracted value + quote/wording (no PDF,
no other rows) and only returns ``match`` / ``mismatch`` / ``unsure``. It never edits a
value; mismatches and unsure verdicts send the row to human review.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from compliance_agent.config import ProfileConfig, Settings, resolve_profile
from compliance_agent.domain import Attribute
from compliance_agent.llm.cache import Caller
from compliance_agent.llm.prompts import build_verify_client_prompt, build_verify_specs_prompt
from compliance_agent.llm.providers import Doc
from compliance_agent.llm.schemas import verify_schema
from compliance_agent.paths import DataPaths
from compliance_agent.validate.keywords import parse_ai_json

if TYPE_CHECKING:
    from compliance_agent.validate.client import ClientValidationResult
    from compliance_agent.validate.specs import SpecValidationResult

VERDICTS = ("match", "mismatch", "unsure")


class Verifier:
    """Cached ``--verify`` caller for spec extraction and client mapping."""

    def __init__(
        self,
        settings: Settings,
        paths: DataPaths,
        run_profile: ProfileConfig,
        *,
        refresh: bool = False,
        cache_only: bool = False,
        mock_dir: Path | None = None,
    ) -> None:
        verify_prof = settings.verify.profile.strip()
        if verify_prof:
            self.profile = resolve_profile(settings, verify_prof, None)
        else:
            self.profile = run_profile
        self.paths = paths
        self.refresh = refresh
        self.cache_only = cache_only
        self.mock_dir = mock_dir
        self._callers: dict[str, Caller] = {}

    def _call(
        self,
        task: str,
        pdf: Path,
        prompt: str,
        ids: list[str],
    ) -> dict[str, tuple[str, str]]:
        caller = self._callers.get(task)
        if caller is None:
            caller = Caller(
                self.paths,
                self.profile,
                task,
                refresh=self.refresh,
                cache_only=self.cache_only,
                mock_dir=self.mock_dir,
            )
            self._callers[task] = caller

        # text="" sends prompt alone without the PDF document.
        doc = Doc(pdf=pdf, text="", tag=task)
        reply, _, _ = caller.get(pdf, prompt, verify_schema(ids), doc, text_mode=True)
        data = parse_ai_json(reply.raw)
        verdicts: dict[str, tuple[str, str]] = {}
        for item in data.get("rows") or []:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("id", "")).strip()
            if rid in ids and rid not in verdicts:
                verdict = str(item.get("verdict", "")).lower()
                reason = str(item.get("reason", "")).strip()
                verdicts[rid] = (verdict, reason)
        return verdicts

    def check_specs(
        self,
        result: SpecValidationResult,
        library: Sequence[Attribute],
        pdf: Path,
    ) -> tuple[int, str]:
        """Flag non-pending stated rows when the verifier says ``mismatch`` / ``unsure``."""
        attr_by_id = {a.attr_id: a for a in library}
        rows = [
            r
            for r in result.rows
            if r.review != "pending" and r.stated and r.quote
        ]
        if not rows:
            return 0, ""

        items = [
            {
                "id": r.attr_id,
                "attribute": attr_by_id[r.attr_id].name,
                "unit": attr_by_id[r.attr_id].unit or "-",
                "check": attr_by_id[r.attr_id].check_type,
                "guidance": attr_by_id[r.attr_id].look_for,
                "value": r.value_text,
                "quote": r.quote,
            }
            for r in rows
            if r.attr_id in attr_by_id
        ]
        if not items:
            return 0, ""

        try:
            verdicts = self._call(
                "verify_specs",
                pdf,
                build_verify_specs_prompt(items),
                [str(item["id"]) for item in items],
            )
        except Exception as exc:
            # A failed verifier pass must never block the datasheet import itself.
            return 0, f"verifier failed – rows not verified: {exc}"

        flagged = 0
        for row in rows:
            verdict, why = verdicts.get(row.attr_id, ("", ""))
            if verdict == "match":
                continue
            msg = f"verifier: {verdict or 'no verdict'}" + (f" – {why}" if why else "")
            row.reasons.append(msg)
            row.review = "pending"
            flagged += 1
        return flagged, ""

    def check_client(
        self,
        result: ClientValidationResult,
        library: Sequence[Attribute],
        pdf: Path,
    ) -> tuple[int, str]:
        """Flag unflagged mapped client rows when the verifier says ``mismatch`` / ``unsure``."""
        attr_by_id = {a.attr_id: a for a in library}
        rows = [
            r
            for r in result.rows
            if not r.flags and r.attr_id in attr_by_id and r.wording
        ]
        if not rows:
            return 0, ""

        items = [
            {
                "id": r.attr_id,
                "attribute": attr_by_id[r.attr_id].name,
                "unit": attr_by_id[r.attr_id].unit or "-",
                "check": attr_by_id[r.attr_id].check_type,
                "guidance": attr_by_id[r.attr_id].look_for,
                "value": "" if r.value is None else str(r.value),
                **({"value2": str(r.value2)} if r.value2 not in (None, "") else {}),
                "client_wording": r.wording,
            }
            for r in rows
        ]
        try:
            verdicts = self._call(
                "verify_client",
                pdf,
                build_verify_client_prompt(items),
                [str(item["id"]) for item in items],
            )
        except Exception as exc:
            return 0, f"verifier failed – rows not verified: {exc}"

        flagged = 0
        for row in rows:
            verdict, why = verdicts.get(row.attr_id, ("", ""))
            if verdict == "match":
                continue
            msg = f"verifier: {verdict or 'no verdict'}" + (f" – {why}" if why else "")
            row.flags.append(msg)
            flagged += 1
        return flagged, ""


def verifier_for(
    settings: Settings,
    paths: DataPaths,
    run_profile: ProfileConfig,
    *,
    verify: bool = False,
    refresh: bool = False,
    cache_only: bool = False,
    mock_dir: Path | None = None,
) -> Verifier | None:
    """Return a configured ``Verifier`` when ``--verify`` or ``[verify].always`` is active."""
    if verify or settings.verify.always:
        return Verifier(
            settings,
            paths,
            run_profile,
            refresh=refresh,
            cache_only=cache_only,
            mock_dir=mock_dir,
        )
    return None
