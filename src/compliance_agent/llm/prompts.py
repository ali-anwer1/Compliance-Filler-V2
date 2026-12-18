"""Versioned prompt template loaders and prompt cache-key hashing.

# ported from legacy prompts.py, library_cmd.py, and verify.py
"""

from __future__ import annotations

import hashlib
import json
from importlib import resources
from typing import Mapping, Sequence

from compliance_agent.domain import Attribute

QUOTE_RULES: list[str] = [
    "",
    "QUOTE AND OPTION RULES (each row also has a quote field and an options field)",
    "12. Quote: for every value taken from the document, copy into quote the exact words from the document that show it, "
    "usually the label and the value together (e.g. Number of microphones 4). Copy them exactly as written: "
    "do not translate, convert, shorten, reorder or reword them. Keep the quote under 25 words.",
    "13. If the value is Not stated, leave quote empty. For a WEB: value, copy the words from the web page.",
    "14. Never make up a quote. If no words in the document support a value, the value is Not stated.",
    "15. options: when the document offers several options (rule 9) or operating modes (rule 9d) for this attribute, list the ones you did not use, "
    "e.g. 6 GB / 8 GB or Eco: 30,000 h. Leave it empty when the document gives only one value.",
    "16. configuration (top level): the configuration the values were taken from, e.g. 8GB RAM + 256GB, 5G model, "
    "extended battery. Leave it empty if the product has only one configuration.",
    "",
]

COMPACT_SHAPE = (
    '{"model": "<the model name above>", "brand": "<manufacturer>", "configuration": "<the configuration '
    'compared, or empty>", "rows": [{"id": "<ID>", "value": "<value>", "page": <page number>, '
    '"quote": "<the exact words from the document>"}, {"id": "<ID>", "value": "Not stated"}]}'
)

COMPACT_RULES: list[str] = [
    "",
    "SHORT ROWS – this run (overrides the shape above and the rules on Source)",
    "C1. Still one row for EVERY attribute in the list, in the same order (rule 1).",
    "C2. A value from the document: id, value, page and quote. page = the number of the page the quote is on (the "
    "document text marks each page with --- Page N ---). No section headings, no notes.",
    'C3. Not stated: write only the id and "value": "Not stated" – no page, no quote.',
    'C4. Add "options": "<the other options or modes>" to a row only when rule 9 or 9d applies.',
    'C5. Every value is plain text (a number, "low to high", "Yes", "No", or short text) – never return JSON objects or arrays.',
]


def _load_prompt_template(filename: str) -> str:
    return (
        resources.files("compliance_agent.llm")
        .joinpath("prompts", filename)
        .read_text(encoding="utf-8")
        .rstrip("\n")
    )


def build_library_prompt(label: str) -> str:
    """Build the ``new-category`` Library draft prompt for ``label``."""
    return _load_prompt_template("library.txt").replace("{label}", label.strip())


def build_keyword_prompt(rows_text: str) -> str:
    """Build the ``library --suggest-keywords`` prompt from formatted target rows."""
    return _load_prompt_template("keywords.txt").replace("{rows}", rows_text)


def build_specs_prompt(
    category_label: str,
    attributes: Sequence[Attribute],
    model_name: str,
    *,
    text_mode: bool,
    compact: bool = False,
) -> str:
    """Build Prompt 4 (datasheet extraction) from versioned text and Library attributes."""
    where = "the document text at the end of this message" if text_mode else "the attached document"
    first = f"You are extracting specifications for a {category_label.lower()} from {where}, to fill a product database."
    raw_lines = _load_prompt_template("specs.txt").splitlines()
    body = [line.replace("{{MODEL}}", model_name) for line in raw_lines]
    if compact:
        body = [
            COMPACT_SHAPE
            if line.startswith('{"model"')
            else line.replace("All values are strings.", "All values are strings except page.")
            for line in body
        ]
    body = body[:-1] + QUOTE_RULES + (COMPACT_RULES + [""] if compact else []) + body[-1:]
    attr_lines = [
        f"{a.attr_id} | {a.name} | {a.unit or '-'} | {a.check_type} | {a.look_for}"
        for a in attributes
    ]
    return "\n".join([first, *body, *attr_lines])


def build_client_prompt(
    category_label: str,
    attributes: Sequence[Attribute],
    *,
    text_mode: bool,
) -> str:
    """Build Prompt 1 (client requirement mapping) from versioned text and Library attributes."""
    where = "at the end of this message" if text_mode else "attached"
    first = (
        f"You are helping fill in a product compliance sheet for a {category_label.lower()}. "
        f"The client's requirement document is {where}."
    )
    body = _load_prompt_template("client.txt").splitlines()
    attr_lines = [
        f"{a.attr_id} | {a.name} | {a.unit or '-'} | {a.check_type} | {a.look_for}"
        for a in attributes
    ]
    attr_lines.append("NEW-01 … | Additional requirement that matches no attribute above | - | MANUAL | see rule 7")
    return "\n".join([first, *body, *attr_lines])


def _build_verify_prompt(filename: str, items: Sequence[Mapping[str, object]]) -> str:
    task = _load_prompt_template(filename)
    lines = [task, "", "ROWS (one JSON object per line):"]
    lines.extend(json.dumps(dict(item), ensure_ascii=False) for item in items)
    return "\n".join(lines)


def build_verify_specs_prompt(items: Sequence[Mapping[str, object]]) -> str:
    """Build the ``--verify`` prompt for extracted datasheet spec rows."""
    return _build_verify_prompt("verify_specs.txt", items)


def build_verify_client_prompt(items: Sequence[Mapping[str, object]]) -> str:
    """Build the ``--verify`` prompt for mapped client requirement rows."""
    return _build_verify_prompt("verify_client.txt", items)


def prompt_hash(prompt: str, schema: dict, variant: str = "") -> str:
    """Return a short deterministic SHA-256 hash of prompt + schema + call variant."""
    payload = json.dumps(schema, sort_keys=True) + prompt + variant
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
