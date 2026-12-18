"""Typed domain dataclasses and shared constants passed between modules."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

CHECK_TYPES: tuple[str, ...] = ("MIN", "MAX", "RANGE", "COVERS", "YESNO", "CONTAINS", "MANUAL")
NUMERIC_CHECKS: tuple[str, ...] = ("MIN", "MAX", "RANGE", "COVERS")
PRIORITIES: tuple[str, ...] = ("Mandatory", "Important", "Optional")
LIBRARY_PRIORITIES: tuple[str, ...] = ("Important", "Optional")
EVIDENCE_ORIGINS: tuple[str, ...] = ("client", "datasheet", "typical")
FIX_STATES: tuple[str, ...] = ("", "apply", "keep")
REVIEW_STATES: tuple[str, ...] = ("auto", "auto_config", "pending", "ok")
PROJECT_STAGES: tuple[str, ...] = ("mapped", "checked", "ranked", "reported")
PROJECT_SOURCES: tuple[str, ...] = ("pdf", "typed", "text", "product")
PRODUCT_STATUSES: tuple[str, ...] = ("stocked", "reference_only")
RANK_ORDERS: tuple[str, ...] = ("Mandatory first", "Score first")
ALLOWED_OVERRIDES: tuple[str, ...] = (
    "EXCEEDS",
    "MEETS",
    "EQUIVALENT",
    "CLARIFY",
    "NOT STATED",
    "FAILS",
    "N/A",
)

UNSET: object = object()

# Fields sent to the AI in datasheet/client prompts. Changing any of these bumps
# categories.library_version and trips the D22 review gate; changing keywords,
# exclude, or mapping does not (D16).
AI_VISIBLE_ATTR_FIELDS: frozenset[str] = frozenset({"name", "unit", "check_type", "look_for"})


@dataclass(frozen=True)
class Category:
    """A device category stored in the ``categories`` table."""

    id: int
    slug: str
    label: str
    id_prefix: str
    library_version: int
    library_reviewed_version: int | None
    created_at: str

    @property
    def is_reviewed(self) -> bool:
        """True only when a person has marked the current library_version reviewed (D22)."""
        return (
            self.library_reviewed_version is not None
            and self.library_reviewed_version == self.library_version
        )


@dataclass(frozen=True)
class CategorySummary:
    """Overview counts for one category shown in category listings and Projects screen."""

    category: Category
    active_attributes: int
    flagged_attributes: int
    kept_attributes: int
    product_count: int


@dataclass(frozen=True)
class Attribute:
    """One row of a category's checklist stored in the ``attributes`` table."""

    id: int
    category_id: int
    attr_id: str
    section: str
    name: str
    unit: str
    check_type: str
    default_priority: str
    look_for: str
    keywords: str
    exclude: str
    mapping: str
    sort_order: int
    added_in: int
    retired_in: int | None
    flag: str
    suggested_fix: str
    fix_state: str
    evidence: str


@dataclass(frozen=True)
class AttributeDraft:
    """Unsaved Library row drafted by ``new-category`` before DB insertion."""

    attr_id: str
    section: str
    name: str
    unit: str
    check_type: str
    default_priority: str
    look_for: str
    keywords: str
    exclude: str
    mapping: str
    sort_order: int
    flag: str = ""
    suggested_fix: str = ""
    fix_state: str = ""
    evidence: str = ""


@dataclass(frozen=True)
class LibraryMark:
    """Pending review choice for one Library attribute (Apply, Keep, or clear)."""

    attr_id: str
    apply: bool = False
    keep: bool = False
    suggested_fix: str | None = None


@dataclass(frozen=True)
class ChangeRecord:
    """One field-level audit entry in the ``changes`` table."""

    id: int
    at: str
    who: str
    entity: str
    entity_id: int
    field: str
    old: str | None
    new: str | None
    why: str


@dataclass
class LibraryCheckRow:
    """Mutable working row used by ``validate.library_checks`` during checking and fix suggestion."""

    section: str
    name: str
    unit: str
    check_type: str
    default_priority: str
    look_for: str
    keywords: str
    exclude: str
    mapping: str
    evidence: str
    origin: str = ""
    attr_id: str = ""
    letter: str = ""
    db_id: int = 0
    sort_order: int = 0
    flags: list[str] = field(default_factory=list)
    issues: list[tuple[str, object]] = field(default_factory=list)
    context: list[str] = field(default_factory=list)
    fix: list[tuple[str, str]] = field(default_factory=list)

    def flag(self, kind: str, text: str, data: object = None) -> None:
        self.flags.append(text)
        self.issues.append((kind, data))


@dataclass(frozen=True)
class Datasheet:
    """One imported datasheet PDF stored in ``datasheets``."""

    id: int
    category_id: int
    rel_path: str
    file_name: str
    sha256: str
    pages: int
    blank_pages: str
    added_at: str


@dataclass(frozen=True)
class Product:
    """One candidate or reference-only product stored in ``products``."""

    id: int
    category_id: int
    model: str
    brand: str
    configuration: str
    notes: str
    current_datasheet_id: int | None
    created_at: str
    deleted_at: str | None
    status: str = "stocked"


@dataclass(frozen=True)
class ProductSummary:
    """Overview counts for one active product in a category."""

    product: Product
    total_specs: int
    stated_specs: int
    pending_specs: int
    unreviewed_specs: int


@dataclass(frozen=True)
class SpecValue:
    """One row in ``spec_values`` (active when ``superseded_by is None``)."""

    id: int
    product_id: int
    attribute_id: int
    attr_id: str
    datasheet_id: int | None
    run_id: int | None
    value_text: str
    num: float | None
    num2: float | None
    yes_no: int | None
    stated: int
    source: str
    page: int | None
    quote: str
    options: str
    review: str
    why: str
    superseded_by: int | None
    created_at: str


@dataclass(frozen=True)
class PendingSpecItem:
    """Pending spec row joined with product and attribute metadata for human review."""

    spec_value_id: int
    product_id: int
    model: str
    attribute_id: int
    attr_id: str
    attr_name: str
    check_type: str
    unit: str
    value_text: str
    source: str
    page: int | None
    quote: str
    why: str


@dataclass(frozen=True)
class SpecDecision:
    """One human review decision for a product attribute (``OK``, ``Fix``, or ``Not stated``)."""

    model: str
    attr_id: str
    decision: str
    value: str | None = None


@dataclass(frozen=True)
class ModeRecheckHit:
    """One stored spec row matched by the offline operating-mode re-check (U-03)."""

    spec_value_id: int
    model: str
    attr_id: str
    attr_name: str
    value_text: str
    prev_review: str
    reason: str


@dataclass(frozen=True)
class ModeRecheckResult:
    """Summary of offline operating-mode re-checking (``auto``/``auto_config`` flagged vs ``ok`` listed)."""

    flagged: tuple[ModeRecheckHit, ...]
    ok_matches: tuple[ModeRecheckHit, ...]


@dataclass(frozen=True)
class Project:
    """One client compliance project stored in ``projects``."""

    id: int
    category_id: int
    name: str
    prepared_by: str
    source: str
    document_name: str
    redacted_rel_path: str
    received: str
    reference_product_id: int | None
    reference_note: str
    library_version: int
    rank_order: str
    top_n: int
    stage: str
    created_at: str
    updated_at: str
    deleted_at: str | None


@dataclass(frozen=True)
class ProjectSummary:
    """Project row joined with category info and requirement/CHECK counts."""

    project: Project
    category_slug: str
    category_label: str
    reference_model: str
    requirement_count: int
    check_count: int


@dataclass(frozen=True)
class Requirement:
    """One client requirement row stored in ``requirements``."""

    id: int
    project_id: int
    attribute_id: int | None
    attr_id: str
    attr_name: str
    check_type: str
    unit: str
    new_label: str
    value_text: str
    num: float | None
    num2: float | None
    yes_no: int | None
    priority: str
    client_wording: str
    confidence: str
    check_note: str
    checked_at: str | None
    updated_at: str
    sort_order: int

    @property
    def is_new(self) -> bool:
        return self.attribute_id is None

    @property
    def display_id(self) -> str:
        return self.new_label if self.is_new else self.attr_id

    @property
    def needs_check(self) -> bool:
        return self.check_note.strip().upper().startswith("CHECK:")


@dataclass(frozen=True)
class TypedRequirementInput:
    """Input row for creating or updating a typed-requirements project."""

    attr_id: str
    value: object
    value2: object = None
    priority: str = ""


@dataclass(frozen=True)
class CheckFix:
    """One human fix/confirmation for a flagged ``CHECK:`` requirement row."""

    requirement_id: int
    value: object = UNSET
    value2: object = UNSET
    priority: str | None = None
    new_attr_id: str | None = None


@dataclass(frozen=True)
class ScoringSettings:
    """Effective score values and priority weights for a project/category."""

    scores: dict[str, float]
    weights: dict[str, float]


@dataclass(frozen=True)
class Override:
    """One reviewer override stored in ``overrides``."""

    project_id: int
    product_id: int
    target_key: str
    requirement_id: int | None
    attribute_id: int | None
    result: str
    note: str
    set_at: str


_LEGACY_B7_FULL_RE = re.compile(
    r"B7 left empty;\s*if it is the same product,\s*pick it in B7",
    re.IGNORECASE,
)
_LEGACY_B7_PICK_RE = re.compile(r"pick it in B7", re.IGNORECASE)
_LEGACY_B7_EMPTY_RE = re.compile(r"B7 left empty", re.IGNORECASE)


def format_reference_note(note: str) -> str:
    """Rewrite legacy v1 ``B7`` cell wording in stored reference notes for v2 display (G-05)."""
    text = (note or "").strip()
    if not text:
        return ""
    text = _LEGACY_B7_FULL_RE.sub(
        "reference product left empty – if it is the same product, pick it in Review → Client requirements",
        text,
    )
    text = _LEGACY_B7_PICK_RE.sub("pick it in Review → Client requirements", text)
    text = _LEGACY_B7_EMPTY_RE.sub("reference product left empty", text)
    return text


@dataclass(frozen=True)
class RankBaseline:
    """Requested-product snapshot shown as a non-ranked baseline row for ``source='product'`` projects."""

    product_id: int
    model: str
    brand: str
    values: tuple[tuple[str, str], ...] = ()


def baseline_label(model: str) -> str:
    """Return the standardized baseline display label for a requested product."""
    return f"Requested: {model} (baseline – not ranked)"


def serialize_rank_baseline(baseline: RankBaseline) -> dict[str, object]:
    """Encode a ``RankBaseline`` into JSON-friendly form for ``rank_runs.settings_json``."""
    return {
        "product_id": baseline.product_id,
        "model": baseline.model,
        "brand": baseline.brand,
        "values": [[k, v] for k, v in baseline.values],
    }


def parse_rank_baseline(settings_json: str) -> RankBaseline | None:
    """Decode ``RankBaseline`` from ``rank_runs.settings_json`` if stored, else ``None``."""
    try:
        data = json.loads(settings_json or "{}")
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    raw = data.get("baseline")
    if not isinstance(raw, dict) or "product_id" not in raw or "model" not in raw:
        return None
    raw_values = raw.get("values")
    values: list[tuple[str, str]] = []
    if isinstance(raw_values, list):
        for item in raw_values:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                values.append((str(item[0]), str(item[1])))
    return RankBaseline(
        product_id=int(raw["product_id"]),
        model=str(raw["model"]),
        brand=str(raw.get("brand", "")),
        values=tuple(values),
    )


@dataclass(frozen=True)
class RankRun:
    """One persisted ranking snapshot header in ``rank_runs``."""

    id: int
    project_id: int
    ran_at: str
    rank_order: str
    top_n: int
    settings_json: str


@dataclass(frozen=True)
class RankRow:
    """One ranked product summary row stored in ``rank_rows``."""

    rank_run_id: int
    product_id: int
    model: str
    brand: str
    rank: int
    score: float | None
    status: str
    mand_fails: int
    mand_ns: int
    fails: int
    not_stated: int
    review: int
    unreviewed: int


@dataclass(frozen=True)
class RankCellResult:
    """One persisted per-requirement evaluation cell in ``results``."""

    rank_run_id: int
    product_id: int
    target_key: str
    requirement_id: int | None
    attribute_id: int | None
    display_id: str
    attr_name: str
    check_type: str
    unit: str
    req_source: str
    req_value_text: str
    req_num: float | None
    req_num2: float | None
    req_priority: str
    spec_value_id: int | None
    spec_value_text: str
    outcome: str
    overridden: bool
    reason: str
    sort_order: int


@dataclass(frozen=True)
class StalenessInfo:
    """Indicates whether live DB data changed since the project's latest ranking snapshot."""

    is_stale: bool
    reasons: tuple[str, ...] = ()
