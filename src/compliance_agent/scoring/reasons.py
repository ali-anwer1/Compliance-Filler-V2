"""Plain-English reason text for each compliance cell outcome."""

from __future__ import annotations

from compliance_agent.scoring.rules import is_num, parse_covers_span
from compliance_agent.validate.numbers import fmt_num


def _fmt_val(v: object, unit: str) -> str:
    if is_num(v):
        s = fmt_num(float(v))  # type: ignore[arg-type]
    else:
        s = str(v or "").strip()
    return f"{s} {unit}".strip() if unit and s else s


def build_reason(
    *,
    check_type: str,
    attr_name: str,
    unit: str,
    spec_val: object,
    spec_text: str,
    req_val: object,
    req_val2: object,
    req_text: str,
    req2_text: str,
    req_source: str,
    outcome: str,
    overridden: bool = False,
    override_note: str = "",
) -> str:
    """Return a plain-English explanation for one evaluated requirement cell."""
    if overridden:
        note = override_note.strip()
        return f"Override by reviewer: {outcome}" + (f" – {note}" if note else "")

    if outcome == "—":
        return "No requirement specified"
    if outcome == "NOT STATED":
        return "Not stated in the datasheet"

    check = (check_type or "").upper()
    name = attr_name or "Attribute"
    spec_disp = _fmt_val(spec_val if spec_text == "" else spec_text, unit)
    req_disp = _fmt_val(req_val if req_text == "" else req_text, unit)

    if check == "MIN":
        if is_num(spec_val) and is_num(req_val):
            op = ">" if outcome == "EXCEEDS" else ("=" if outcome == "MEETS" else "<")
            return f"{name} {spec_disp} {op} required {req_disp} → {outcome}"
        return f"{name} value {spec_text!r} is not numeric → REVIEW"

    if check == "MAX":
        if is_num(spec_val) and is_num(req_val):
            op = "<" if outcome == "EXCEEDS" else ("=" if outcome == "MEETS" else ">")
            return f"{name} {spec_disp} {op} max allowed {req_disp} → {outcome}"
        return f"{name} value {spec_text!r} is not numeric → REVIEW"

    if check == "RANGE":
        if is_num(spec_val) and is_num(req_val) and is_num(req_val2):
            r2_disp = _fmt_val(req_val2 if req2_text == "" else req2_text, unit)
            rel = "within" if outcome == "MEETS" else "outside"
            return f"{name} {spec_disp} is {rel} {req_disp} to {r2_disp} → {outcome}"
        return f"{name} range comparison needs numeric limits → REVIEW"

    if check == "COVERS":
        lo, hi = parse_covers_span(spec_val)
        if lo is not None and hi is not None and is_num(req_val):
            req_span = req_disp if not is_num(req_val2) else f"{_fmt_val(req_val, '')} to {_fmt_val(req_val2, unit)}"
            if outcome in ("MEETS", "EXCEEDS"):
                return f"{name} {spec_disp} covers required {req_span} → {outcome}"
            return f"{name} {spec_disp} does not cover required {req_span} → FAILS"
        return f"{name} coverage value {spec_text!r} is not numeric → REVIEW"

    if check == "YESNO":
        ref_tag = " (Reference)" if req_source == "Reference" else ""
        return f"{name}: {spec_text or spec_val} vs required {req_text or req_val}{ref_tag} → {outcome}"

    if check == "CONTAINS":
        if outcome == "MEETS":
            return f"{name} ({spec_text}) includes {req_text!r} → MEETS"
        return f"{name} ({spec_text}) does not mention {req_text!r} → REVIEW"

    return "Requires human review (manual/additional requirement)"
