"""JSON schemas for structured LLM outputs.

# ported from legacy prompts.py, library_cmd.py, and verify.py
"""

from __future__ import annotations

from typing import Sequence

from compliance_agent.domain import CHECK_TYPES, EVIDENCE_ORIGINS, LIBRARY_PRIORITIES, PRIORITIES

MAX_NEW_IDS = 200
NEW_IDS: tuple[str, ...] = tuple(f"NEW-{i:02d}" for i in range(1, MAX_NEW_IDS + 1))
CONFIDENCES: tuple[str, ...] = ("High", "Medium", "Low")


def library_schema() -> dict:
    """JSON schema for ``new-category`` Library draft generation."""
    s = {"type": "string"}
    row = {
        "section": s,
        "attribute": s,
        "unit": s,
        "check": {"type": "string", "enum": list(CHECK_TYPES)},
        "priority": {"type": "string", "enum": list(LIBRARY_PRIORITIES)},
        "look_for": s,
        "keywords": s,
        "exclude": s,
        "mapping": s,
        "evidence": s,
        "evidence_from": {"type": "string", "enum": list(EVIDENCE_ORIGINS)},
    }
    return {
        "type": "object",
        "properties": {
            "notes": s,
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": row,
                    "required": list(row),
                    "additionalProperties": False,
                },
            },
        },
        "required": ["notes", "rows"],
        "additionalProperties": False,
    }


def keyword_schema() -> dict:
    """JSON schema for ``library --suggest-keywords``."""
    s = {"type": "string"}
    row = {
        "id": s,
        "keywords": {"type": "array", "items": s},
        "note": s,
    }
    return {
        "type": "object",
        "properties": {
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": row,
                    "required": list(row),
                    "additionalProperties": False,
                },
            }
        },
        "required": ["rows"],
        "additionalProperties": False,
    }


def specs_schema(attr_ids: Sequence[str], compact: bool = False) -> dict:
    """JSON schema for datasheet spec extraction (full or compact local-model form)."""
    ids = list(attr_ids)
    if compact:
        return {
            "type": "object",
            "properties": {
                "model": {"type": "string"},
                "brand": {"type": "string"},
                "configuration": {"type": "string"},
                "rows": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "enum": ids},
                            "value": {"type": "string"},
                            "page": {"type": "integer"},
                            "quote": {"type": "string"},
                            "options": {"type": "string"},
                        },
                        "required": ["id", "value"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["model", "brand", "configuration", "rows"],
            "additionalProperties": False,
        }
    return {
        "type": "object",
        "properties": {
            "model": {"type": "string"},
            "brand": {"type": "string"},
            "configuration": {"type": "string"},
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": ids},
                        "value": {"type": "string"},
                        "source": {"type": "string"},
                        "quote": {"type": "string"},
                        "options": {"type": "string"},
                    },
                    "required": ["id", "value", "source", "quote", "options"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["model", "brand", "configuration", "rows"],
        "additionalProperties": False,
    }


def verify_schema(attr_ids: Sequence[str]) -> dict:
    """JSON schema for the ``--verify`` pass (D17)."""
    return {
        "type": "object",
        "properties": {
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": list(attr_ids)},
                        "verdict": {"type": "string", "enum": ["match", "mismatch", "unsure"]},
                        "reason": {"type": "string"},
                    },
                    "required": ["id", "verdict", "reason"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["rows"],
        "additionalProperties": False,
    }


def client_schema(attr_ids: Sequence[str]) -> dict:
    """JSON schema for client requirement mapping (Library IDs + NEW-01..NEW-200)."""
    return {
        "type": "object",
        "properties": {
            "reference_model": {"type": "string"},
            "no_requirements": {"type": "boolean"},
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": [*attr_ids, *NEW_IDS]},
                        "value": {"type": "string"},
                        "value2": {"type": "string"},
                        "priority": {"type": "string", "enum": list(PRIORITIES)},
                        "client_wording": {"type": "string"},
                        "confidence": {"type": "string", "enum": list(CONFIDENCES)},
                        "note": {"type": "string"},
                    },
                    "required": [
                        "id",
                        "value",
                        "value2",
                        "priority",
                        "client_wording",
                        "confidence",
                        "note",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["reference_model", "no_requirements", "rows"],
        "additionalProperties": False,
    }
