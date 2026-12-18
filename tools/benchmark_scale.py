"""Synthetic C13 scale benchmark: 300 products x 95 attributes across SQLite + Excel exports.

Runs completely offline in an isolated temporary directory (zero real data or AI calls).
Usage:
    python tools/benchmark_scale.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from compliance_agent import db, ui  # noqa: E402
from compliance_agent.db import (  # noqa: E402
    repo_categories,
    repo_library,
    repo_products,
    repo_projects,
    repo_ranking,
    repo_requirements,
    repo_specs,
)
from compliance_agent.db.repo_requirements import RequirementInsert  # noqa: E402
from compliance_agent.domain import AttributeDraft  # noqa: E402
from compliance_agent.paths import DataPaths  # noqa: E402
from compliance_agent.services.export import (  # noqa: E402
    export_catalogue_sheet,
    export_client_report,
    export_compliance_sheet,
    export_library_sheet,
)
from compliance_agent.services.init_cmd import init_data_folder  # noqa: E402
from compliance_agent.services.rank import rank_project  # noqa: E402
from compliance_agent.services.review import list_products_with_specs  # noqa: E402
from compliance_agent.validate.specs import ValidatedSpecRow  # noqa: E402

NUM_PRODUCTS = 300
NUM_ATTRS = 95
NUM_REQS = 60
SLOW_THRESHOLD_S = 5.0


class _SilentUI:
    def message(self, text: str, end: str = "\n") -> None:
        return None

    def confirm(self, question: str) -> bool:
        return False

    def progress(self, done: int, total: int, label: str = "") -> None:
        return None

    def file(self, kind: str, path: Path) -> None:
        return None

    def cancelled(self) -> bool:
        return False


def _attr_draft(idx: int) -> AttributeDraft:
    sec_letter = chr(ord("A") + (idx // 10) % 10)
    num_in_sec = (idx % 10) + 1
    aid = f"BM-{sec_letter}{num_in_sec:02d}"
    check_cycle = ("MIN", "MAX", "RANGE", "COVERS", "YESNO", "CONTAINS", "MANUAL")
    check = check_cycle[idx % len(check_cycle)]
    prio = "Optional" if idx % 3 == 0 else "Important"
    unit = {"MIN": "nits", "MAX": "kg", "RANGE": "C", "COVERS": "V"}.get(check, "")
    return AttributeDraft(
        attr_id=aid,
        section=f"{sec_letter} Section {sec_letter}",
        name=f"Benchmark Attribute {idx + 1}",
        unit=unit,
        check_type=check,
        default_priority=prio,
        look_for=f"Specification value for attribute {idx + 1}",
        keywords=f"attr{idx + 1}; spec{idx + 1}",
        exclude="",
        mapping="",
        sort_order=(idx + 1) * 10,
    )


def _spec_row(model: str, attr: AttributeDraft, p_idx: int, a_idx: int) -> ValidatedSpecRow:
    check = attr.check_type
    review = "pending" if (p_idx + a_idx) % 19 == 0 else "ok"
    reasons = ["quote check"] if review == "pending" else []
    if (p_idx + a_idx) % 23 == 0:
        return ValidatedSpecRow(
            model, attr.attr_id, "Not stated", "Not stated", None, None, None, 0,
            "p.1", 1, "", "", review, reasons,
        )
    if check == "MIN":
        val = float(100 + (p_idx % 5) * 15 + a_idx)
        return ValidatedSpecRow(model, attr.attr_id, val, f"{val:g}", val, None, None, 1, "p.1", 1, f"{val:g}", "", review, reasons)
    if check == "MAX":
        val = float(20 + (p_idx % 4) * 5 + (a_idx % 7))
        return ValidatedSpecRow(model, attr.attr_id, val, f"{val:g}", val, None, None, 1, "p.1", 1, f"{val:g}", "", review, reasons)
    if check == "RANGE":
        val = float(15 + (p_idx % 4) * 2)
        return ValidatedSpecRow(model, attr.attr_id, val, f"{val:g}", val, None, None, 1, "p.1", 1, f"{val:g}", "", review, reasons)
    if check == "COVERS":
        return ValidatedSpecRow(model, attr.attr_id, "100 to 240", "100 to 240", 100.0, 240.0, None, 1, "p.1", 1, "100-240V", "", review, reasons)
    if check == "YESNO":
        yes = (p_idx + a_idx) % 4 != 0
        txt = "Yes" if yes else "No"
        return ValidatedSpecRow(model, attr.attr_id, txt, txt, None, None, 1 if yes else 0, 1, "p.1", 1, txt, "", review, reasons)
    if check == "CONTAINS":
        txt = "HDMI 2.1 USB-C" if p_idx % 3 != 0 else "DisplayPort"
        return ValidatedSpecRow(model, attr.attr_id, txt, txt, None, None, None, 1, "p.1", 1, txt, "", review, reasons)
    txt = f"Supported mode {(p_idx % 3) + 1}"
    return ValidatedSpecRow(model, attr.attr_id, txt, txt, None, None, None, 1, "p.1", 1, txt, "", review, reasons)


def _req_insert(attr_id: int, draft: AttributeDraft, idx: int) -> RequirementInsert:
    check = draft.check_type
    prio = "Mandatory" if idx < 15 else ("Important" if idx < 45 else "Optional")
    if check == "MIN":
        v1, v2 = float(110 + idx), None
    elif check == "MAX":
        v1, v2 = float(30 + (idx % 7)), None
    elif check == "RANGE":
        v1, v2 = 10.0, 35.0
    elif check == "COVERS":
        v1, v2 = 110.0, 230.0
    elif check == "YESNO":
        v1, v2 = "Yes", None
    elif check == "CONTAINS":
        v1, v2 = "HDMI", None
    else:
        v1, v2 = "Supported mode 1", None
    return RequirementInsert(
        attribute_id=attr_id,
        new_label="",
        value=v1,
        value2=v2,
        check_type=check,
        priority=prio,
        client_wording=f"Requirement {idx + 1} for {draft.name}",
        confidence="High",
        check_note="",
    )


def run_benchmark(
    num_products: int = NUM_PRODUCTS,
    num_attrs: int = NUM_ATTRS,
    num_reqs: int = NUM_REQS,
) -> list[tuple[str, float]]:
    """Create a synthetic ``num_products x num_attrs`` database and return ``[(step_name, seconds), ...]``."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data_paths = DataPaths(root=root / "data")
        loc_file = root / "appdata" / "location.toml"
        old_env = os.environ.pop("COMPLIANCE_AGENT_DATA_DIR", None)
        try:
            with ui.use(_SilentUI()):
                init_data_folder(data_paths.root, save_location_file=False, location_file=loc_file)

            drafts = [_attr_draft(i) for i in range(num_attrs)]
            t_seed0 = time.perf_counter()
            conn = db.open_db(data_paths, daily_backup=False)
            try:
                with db.transaction(conn):
                    cat = repo_categories.create_category(
                        conn, slug="benchmark-cat", label="Benchmark Category", id_prefix="BM"
                    )
                    attrs = repo_library.insert_initial_attributes(conn, cat.id, drafts)
                    repo_categories.set_library_reviewed(conn, cat.id, reviewed=True)
                    attr_map = {a.attr_id: a.id for a in attrs}

                    prod_ids: list[int] = []
                    for p_idx in range(num_products):
                        model = f"BenchModel-{p_idx + 1:03d}"
                        brand = f"Brand{(p_idx % 8) + 1}"
                        prod = repo_products.create_product(
                            conn, category_id=cat.id, model=model, brand=brand
                        )
                        prod_ids.append(prod.id)
                        spec_rows = [_spec_row(model, drafts[a_idx], p_idx, a_idx) for a_idx in range(num_attrs)]
                        repo_specs.insert_spec_values(
                            conn,
                            product_id=prod.id,
                            rows=spec_rows,
                            attr_id_to_db=attr_map,
                            datasheet_id=None,
                            run_id=None,
                        )

                    proj = repo_projects.create_project(
                        conn,
                        category_id=cat.id,
                        name=f"Scale Tender {num_products}x{num_attrs}",
                        source="typed",
                        document_name=f"Scale Tender {num_products}x{num_attrs}",
                        library_version=1,
                    )
                    req_count = min(num_reqs, num_attrs)
                    reqs = repo_requirements.replace_project_requirements(
                        conn,
                        proj.id,
                        [_req_insert(attrs[i].id, drafts[i], i) for i in range(req_count)],
                    )[0]
                    for i in range(min(5, len(prod_ids), len(reqs))):
                        repo_ranking.set_override(
                            conn,
                            project_id=proj.id,
                            product_id=prod_ids[i],
                            result="EQUIVALENT",
                            note="Benchmark override",
                            requirement_id=reqs[i].id,
                        )
            finally:
                conn.close()
            seed_s = time.perf_counter() - t_seed0
            print(f"Seeded {num_products} products x {num_attrs} attributes ({num_products * num_attrs:,} specs) in {seed_s:.2f} s")

            proj_name = f"Scale Tender {num_products}x{num_attrs}"
            timings: list[tuple[str, float]] = []
            with ui.use(_SilentUI()):
                for label, fn in (
                    (
                        f"list_products_with_specs ({num_products}x{num_attrs})",
                        lambda: list_products_with_specs(
                            "benchmark-cat", data_dir=data_paths.root, location_file=loc_file
                        ),
                    ),
                    (
                        f"rank_project ({num_products} products x {req_count} reqs)",
                        lambda: rank_project(
                            "benchmark-cat", proj_name, top_n=5,
                            data_dir=data_paths.root, location_file=loc_file,
                        ),
                    ),
                    (
                        "export_client_report (Top 5)",
                        lambda: export_client_report(
                            "benchmark-cat", proj_name,
                            allow_unchecked=True,
                            data_dir=data_paths.root, location_file=loc_file,
                        ),
                    ),
                    (
                        f"export_compliance_sheet ({num_products}x{req_count})",
                        lambda: export_compliance_sheet(
                            "benchmark-cat", proj_name,
                            data_dir=data_paths.root, location_file=loc_file,
                        ),
                    ),
                    (
                        f"export_catalogue_sheet ({num_products}x{num_attrs})",
                        lambda: export_catalogue_sheet(
                            "benchmark-cat", data_dir=data_paths.root, location_file=loc_file
                        ),
                    ),
                    (
                        f"export_library_sheet ({num_attrs} attrs)",
                        lambda: export_library_sheet(
                            "benchmark-cat", data_dir=data_paths.root, location_file=loc_file
                        ),
                    ),
                ):
                    t0 = time.perf_counter()
                    fn()
                    dt_s = time.perf_counter() - t0
                    timings.append((label, dt_s))
                    flag = f"  [SLOW > {SLOW_THRESHOLD_S:.1f} s]" if dt_s > SLOW_THRESHOLD_S else ""
                    print(f"  {label:38s}: {dt_s:6.3f} s{flag}")

            slow = [x for x in timings if x[1] > SLOW_THRESHOLD_S]
            if slow:
                print(f"\nWARNING: {len(slow)} operation(s) exceeded {SLOW_THRESHOLD_S:.1f} s.")
            else:
                print(f"\nAll {len(timings)} operations finished under {SLOW_THRESHOLD_S:.1f} s.")
            return timings
        finally:
            if old_env is not None:
                os.environ["COMPLIANCE_AGENT_DATA_DIR"] = old_env
            else:
                os.environ.pop("COMPLIANCE_AGENT_DATA_DIR", None)


if __name__ == "__main__":
    run_benchmark()
