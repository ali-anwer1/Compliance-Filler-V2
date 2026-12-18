"""Command-line entry point: ``python -m compliance_agent <command>``."""

from __future__ import annotations

import argparse
import json
import sys
import unittest
from pathlib import Path
from typing import Sequence

from compliance_agent import ui
from compliance_agent.db import LATEST_SCHEMA_VERSION, peek_schema_version
from compliance_agent.domain import PRIORITIES, RANK_ORDERS, TypedRequirementInput
from compliance_agent.legacy.import_workbook import import_legacy_workbooks
from compliance_agent.paths import DataPaths, resolve_data_dir_with_source
from compliance_agent.services.categories import new_category
from compliance_agent.services.compare import compare_model
from compliance_agent.services.evaluate import evaluate_category, init_golden
from compliance_agent.services.export import (
    export_catalogue_sheet,
    export_client_report,
    export_compliance_sheet,
    export_library_sheet,
    export_requirements_sheet,
)
from compliance_agent.services.import_specs import import_specs
from compliance_agent.services.init_cmd import backup_database, init_data_folder, restore_database
from compliance_agent.services.library import check_library, set_library_review_state
from compliance_agent.services.map_client import map_client_documents
from compliance_agent.services.models import show_models
from compliance_agent.services.projects import (
    create_product_target_project,
    create_typed_project,
    update_typed_project,
)
from compliance_agent.services.rank import rank_project
from compliance_agent.services.redact import redact_client_pdfs
from compliance_agent.services.review import (
    list_pending_reviews,
    recheck_spec_operating_modes,
    set_product_status,
)
from compliance_agent.ui import UserError


def _repo_tests_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "tests"


def _run_tests(pattern: str = "test_*.py") -> int:
    tests_dir = _repo_tests_dir()
    if not tests_dir.is_dir():
        ui.say(f"Tests directory not found: {tests_dir}")
        return 1
    loader = unittest.TestLoader()
    suite = loader.discover(
        start_dir=str(tests_dir),
        pattern=pattern,
        top_level_dir=str(tests_dir.parent),
    )
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI parser."""
    shared_data_dir = argparse.ArgumentParser(add_help=False)
    shared_data_dir.add_argument(
        "--data-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Override the data folder for this command.",
    )

    parser = argparse.ArgumentParser(
        prog="compliance-agent",
        description="Compliance Agent v2 – SQLite-backed product compliance tool",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Override the data folder for this command.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser(
        "init",
        parents=[shared_data_dir],
        help="Create or verify the external data folder and database.",
    )
    p_init.add_argument(
        "--dir",
        type=Path,
        default=None,
        help="Target data folder path (defaults to saved location or C:\\Compliance Agent Data).",
    )
    p_init.add_argument(
        "--no-save-location",
        action="store_true",
        help="Do not update the saved location.toml pointer in AppData.",
    )

    p_backup = sub.add_parser(
        "backup",
        parents=[shared_data_dir],
        help="Write a WAL-safe backup of compliance.db.",
    )
    p_backup.add_argument(
        "--reason",
        default="manual",
        help="Label included in the backup filename (default: manual).",
    )

    p_restore = sub.add_parser(
        "restore",
        parents=[shared_data_dir],
        help="Restore compliance.db from a backup file after safety checks.",
    )
    p_restore.add_argument("backup_file", type=Path, help="Path to a .db backup file.")
    p_restore.add_argument(
        "--yes",
        action="store_true",
        help="Confirm replacing compliance.db without prompting.",
    )

    p_cat = sub.add_parser(
        "new-category",
        parents=[shared_data_dir],
        help="Create a device category and draft its initial Library.",
    )
    p_cat.add_argument("slug", help="Short category slug (e.g. smartboard).")
    p_cat.add_argument("--label", default="", help="Display label (defaults to title-cased slug).")
    p_cat.add_argument("--prefix", default=None, help="2-3 letter attribute ID prefix (e.g. SB).")
    p_cat.add_argument("--spec-text", type=Path, default=None, help="UTF-8 text file of typed requirements.")
    p_cat.add_argument("--profile", default=None, help="AI profile name from settings.toml.")
    p_cat.add_argument("--model", default=None, help="Override the profile's model ID for this run.")
    p_cat.add_argument("--llm", action="store_true", help="Also run a local AI pass when redacting client PDFs.")
    p_cat.add_argument("--llm-profile", default=None, help="Local AI profile for redaction (--llm).")
    p_cat.add_argument("--llm-model", default=None, help="Local AI model override for redaction (--llm).")
    p_cat.add_argument("--max-datasheets", type=int, default=5, help="Max datasheets included in draft.")
    p_cat.add_argument("--dry-run", action="store_true", help="Write review CSV only; leave DB untouched.")
    p_cat.add_argument("--refresh", action="store_true", help="Ignore cached reply and re-run provider.")

    p_lib = sub.add_parser(
        "library",
        parents=[shared_data_dir],
        help="Re-check a category's Library, apply approved fixes, or mark it reviewed.",
    )
    p_lib.add_argument("--category", required=True, help="Category slug or ID.")
    p_lib.add_argument("--apply", action="store_true", help="Apply fixes marked 'apply' in the Library.")
    p_lib.add_argument(
        "--suggest-keywords",
        action="store_true",
        help="Ask AI for datasheet keywords on rows missing them.",
    )
    p_lib.add_argument("--mark-reviewed", action="store_true", help="Mark the Library reviewed (D22 gate).")
    p_lib.add_argument("--unmark-reviewed", action="store_true", help="Clear the Library reviewed mark.")
    p_lib.add_argument("--profile", default=None, help="AI profile name from settings.toml.")
    p_lib.add_argument("--model", default=None, help="Override the profile's model ID for this run.")
    p_lib.add_argument("--refresh", action="store_true", help="Ignore cached reply and re-run provider.")

    p_specs = sub.add_parser(
        "specs",
        parents=[shared_data_dir],
        help="Import product datasheet PDFs into the SQLite catalogue.",
    )
    p_specs.add_argument("--category", required=True, help="Category slug or ID.")
    p_specs.add_argument("--input", type=Path, default=None, help="Override datasheets input directory.")
    p_specs.add_argument("--profile", default=None, help="AI profile name from settings.toml.")
    p_specs.add_argument("--model", default=None, help="Override the profile's model ID for this run.")
    p_specs.add_argument("--only", default=None, help="Semicolon-separated model stems to process.")
    p_specs.add_argument("--dry-run", action="store_true", help="Validate and report only; do not write DB.")
    p_specs.add_argument("--refresh", action="store_true", help="Ignore cached replies and re-run provider.")
    p_specs.add_argument("--reread", action="store_true", help="With --dry-run, re-read already imported products.")
    p_specs.add_argument("--web", action="store_true", help="Allow official web search (cloud profiles only).")
    p_specs.add_argument("--verify", action="store_true", help="Run the --verify pass on Auto rows.")
    p_specs.add_argument("--move-processed", action="store_true", help="Move imported PDFs into processed/.")
    p_specs.add_argument(
        "--reference-only",
        action="store_true",
        help="Import datasheet as reference-only (reusable as a project target, never ranked).",
    )

    p_rev = sub.add_parser(
        "review",
        parents=[shared_data_dir],
        help="List pending spec values awaiting human review.",
    )
    p_rev.add_argument("--category", required=True, help="Category slug or ID.")
    p_rev.add_argument("--model", default=None, help="Filter to a single product model.")
    p_rev.add_argument(
        "--check-modes",
        action="store_true",
        help="Offline check: move Auto / Auto (config) operating-mode rows to Pending without AI calls.",
    )

    p_eval = sub.add_parser(
        "eval",
        parents=[shared_data_dir],
        help="Score cached replies against hand-checked golden CSVs.",
    )
    p_eval.add_argument("--category", required=True, help="Category slug or ID.")
    p_eval.add_argument("--init", default=None, help="Create a starter golden CSV for this model.")
    p_eval.add_argument("--profile", default=None, help="Evaluate only this AI profile.")
    p_eval.add_argument("--verify", action="store_true", help="Include cached verifier verdicts.")

    p_cmp = sub.add_parser(
        "compare",
        parents=[shared_data_dir],
        help="Compare cached AI replies side by side for one product.",
    )
    p_cmp.add_argument("model", help="Product model (datasheet filename stem).")
    p_cmp.add_argument("--category", required=True, help="Category slug or ID.")
    p_cmp.add_argument("--with", dest="with_models", default=None, help="Semicolon-separated 'profile/model' list.")

    p_mod = sub.add_parser(
        "models",
        parents=[shared_data_dir],
        help="List configured cloud profiles and installed Ollama models.",
    )
    p_mod.add_argument("--all", action="store_true", help="Include test/mock profiles.")

    p_red = sub.add_parser(
        "redact",
        parents=[shared_data_dir],
        help="Redact identifying details from incoming client PDFs locally.",
    )
    p_red.add_argument("--category", required=True, help="Category slug or ID.")
    p_red.add_argument("names", nargs="*", help="Optional PDF name(s) in incoming/ to redact.")
    p_red.add_argument("--input", type=Path, default=None, help="Override incoming PDFs directory.")
    p_red.add_argument("--all", action="store_true", help="Re-redact PDFs that already have a redacted copy.")
    p_red.add_argument("--llm", action="store_true", help="Also use a local AI model to flag identifying text.")
    p_red.add_argument("--profile", default=None, help="Local AI profile name for --llm.")
    p_red.add_argument("--model", default=None, help="Local AI model override for --llm.")
    p_red.add_argument("--refresh", action="store_true", help="Ignore cached local-AI redaction replies.")

    p_cli = sub.add_parser(
        "client",
        parents=[shared_data_dir],
        help="Map redacted client requirement PDFs/text into SQLite projects.",
    )
    p_cli.add_argument("--category", required=True, help="Category slug or ID.")
    p_cli.add_argument("names", nargs="*", help="Optional document stem(s) to map or re-map.")
    p_cli.add_argument("--input", type=Path, default=None, help="Override redacted client_docs directory.")
    p_cli.add_argument("--profile", default=None, help="AI profile name from settings.toml.")
    p_cli.add_argument("--model", default=None, help="Override the profile's model ID for this run.")
    p_cli.add_argument("--all", action="store_true", help="Re-map every document even if already mapped.")
    p_cli.add_argument(
        "--recheck",
        action="store_true",
        help="Re-run mapping only for open CHECK: rows (human confirmation still required).",
    )
    p_cli.add_argument("--dry-run", action="store_true", help="Validate and write CSV reports only; leave DB untouched.")
    p_cli.add_argument("--refresh", action="store_true", help="Ignore cached replies and re-run provider.")
    p_cli.add_argument("--verify", action="store_true", help="Run the --verify pass on unflagged rows.")
    p_cli.add_argument("--prepared-by", default="", help="Preparer name stored on created/updated projects.")
    p_cli.add_argument("--project", default=None, help="Project name when mapping a single document.")

    p_typ = sub.add_parser(
        "typed",
        parents=[shared_data_dir],
        help="Create or update a typed-requirements project without an AI call.",
    )
    p_typ.add_argument("--category", required=True, help="Category slug or ID.")
    p_typ.add_argument("name", help="Project name.")
    p_typ.add_argument("--from-json", type=Path, default=None, help="JSON file containing requirement rows.")
    p_typ.add_argument(
        "--req",
        action="append",
        default=[],
        help="Repeatable requirement entry: ID=VALUE[:VALUE2][:PRIORITY].",
    )
    p_typ.add_argument("--prepared-by", default="", help="Preparer name for a new typed project.")
    p_typ.add_argument("--update", action="store_true", help="Update an existing typed project in place.")

    p_pfp = sub.add_parser(
        "project-from-product",
        parents=[shared_data_dir],
        help="Create a project using a catalogue product's stated specs as the target.",
    )
    p_pfp.add_argument("--category", required=True, help="Category slug or ID.")
    p_pfp.add_argument("name", help="Project name.")
    p_pfp.add_argument("--model", required=True, help="Target product model in the catalogue.")
    p_pfp.add_argument("--prepared-by", default="", help="Preparer name stored on the new project.")

    p_pst = sub.add_parser(
        "product-status",
        parents=[shared_data_dir],
        help="Mark a catalogue product as stocked or reference-only.",
    )
    p_pst.add_argument("--category", required=True, help="Category slug or ID.")
    p_pst.add_argument("model", help="Product model name.")
    p_pst.add_argument(
        "status",
        choices=["stocked", "reference-only", "reference_only"],
        help="Target product status.",
    )

    p_rnk = sub.add_parser(
        "rank",
        parents=[shared_data_dir],
        help="Score and rank candidate products for a project using deterministic Python rules.",
    )
    p_rnk.add_argument("--category", required=True, help="Category slug or ID.")
    p_rnk.add_argument("project", nargs="?", default=None, help="Project name or ID (default: latest project).")
    p_rnk.add_argument("--top", type=int, default=None, help="Number of top products highlighted (2–10).")
    p_rnk.add_argument("--order", choices=list(RANK_ORDERS), default=None, help="Ranking sort order.")
    p_rnk.add_argument("--models", default=None, help="Semicolon-separated product models to compare.")
    p_rnk.add_argument("--dry-run", action="store_true", help="Compute and write CSV only; do not save snapshot.")

    p_exp = sub.add_parser(
        "export",
        parents=[shared_data_dir],
        help="Export values-only Excel workbooks (client-report, compliance, requirements, library, catalogue).",
    )
    p_exp.add_argument(
        "kind",
        choices=["client-report", "compliance", "requirements", "library", "catalogue"],
        help="Which workbook to export.",
    )
    p_exp.add_argument("--category", required=True, help="Category slug or ID.")
    p_exp.add_argument(
        "project",
        nargs="?",
        default=None,
        help="Project name or ID (for project exports; defaults to latest project).",
    )
    p_exp.add_argument("--top", type=int, default=None, help="Limit top N products in client-report.")
    p_exp.add_argument("--out", type=Path, default=None, help="Optional output .xlsx file path.")
    p_exp.add_argument(
        "--allow-stale",
        action="store_true",
        help="Allow exporting client-report even when data changed since last rank.",
    )
    p_exp.add_argument(
        "--allow-unchecked",
        action="store_true",
        help="Allow exporting client-report even while requirements still have open CHECK: notes.",
    )

    p_leg = sub.add_parser(
        "import-legacy",
        parents=[shared_data_dir],
        help="Import a v1 category master .xlsx (and optional client copy .xlsx files) into SQLite.",
    )
    p_leg.add_argument("master", type=Path, help="Path to a v1 category master .xlsx workbook.")
    p_leg.add_argument(
        "client_copies",
        nargs="*",
        type=Path,
        help="Optional v1 client copy .xlsx workbook(s).",
    )
    p_leg.add_argument(
        "--slug",
        default=None,
        help="Override category slug (or target existing slug with --into-existing).",
    )
    p_leg.add_argument(
        "--prefix",
        default=None,
        help="Override 2–3 letter attribute ID prefix.",
    )
    p_leg.add_argument(
        "--into-existing",
        action="store_true",
        help="Import client copy workbook(s) into an existing category.",
    )
    p_leg.add_argument(
        "--yes",
        action="store_true",
        help="Skip the confirmation prompt.",
    )

    p_test = sub.add_parser("test", help="Run the unit test suite with unittest.")
    p_test.add_argument(
        "pattern",
        nargs="?",
        default="test_*.py",
        help="Optional unittest discovery filename pattern (default: test_*.py).",
    )

    sub.add_parser(
        "gui",
        parents=[shared_data_dir],
        help="Open the Compliance Agent desktop window.",
    )

    return parser


def _parse_req_arg(raw: str) -> TypedRequirementInput:
    if "=" not in raw:
        raise UserError(f"Invalid --req {raw!r}: expected ID=VALUE[:VALUE2][:PRIORITY].")
    left, right = raw.split("=", 1)
    attr_id = left.strip().upper()
    if not attr_id:
        raise UserError(f"Invalid --req {raw!r}: attribute ID before '=' cannot be empty.")
    parts = right.split(":")
    if len(parts) == 1:
        return TypedRequirementInput(attr_id=attr_id, value=parts[0].strip())
    if len(parts) == 2:
        p2 = parts[1].strip()
        if p2.capitalize() in PRIORITIES:
            return TypedRequirementInput(attr_id=attr_id, value=parts[0].strip(), priority=p2.capitalize())
        return TypedRequirementInput(attr_id=attr_id, value=parts[0].strip(), value2=p2)
    if len(parts) == 3:
        return TypedRequirementInput(
            attr_id=attr_id,
            value=parts[0].strip(),
            value2=parts[1].strip() or None,
            priority=parts[2].strip(),
        )
    raise UserError(f"Invalid --req {raw!r}: too many ':' parts (expected ID=VALUE[:VALUE2][:PRIORITY]).")


def _load_typed_inputs(from_json: Path | None, req_args: Sequence[str]) -> list[TypedRequirementInput]:
    if from_json is None and not req_args:
        raise UserError("Provide --from-json <file> or at least one --req ID=VALUE[:VALUE2][:PRIORITY].")
    out: list[TypedRequirementInput] = []
    if from_json is not None:
        if not from_json.is_file():
            raise UserError(f"JSON file not found: {from_json}")
        try:
            payload = json.loads(from_json.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise UserError(f"Could not read {from_json}: {exc}") from exc
        raw_rows = payload.get("rows") if isinstance(payload, dict) else payload
        if not isinstance(raw_rows, list):
            raise UserError(f"{from_json} must contain a JSON list of requirement objects.")
        for item in raw_rows:
            if not isinstance(item, dict):
                raise UserError(f"{from_json}: every requirement entry must be a JSON object.")
            out.append(
                TypedRequirementInput(
                    attr_id=str(item.get("attr_id") or item.get("id") or "").strip(),
                    value=item.get("value"),
                    value2=item.get("value2"),
                    priority=str(item.get("priority") or "").strip(),
                )
            )
    for raw in req_args:
        out.append(_parse_req_arg(raw))
    return out


def _configure_console_utf8() -> None:
    """Reconfigure stdout/stderr to UTF-8 (replacing unencodable bytes) so redirected CLI output never crashes."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _announce_cli_data_dir(args: argparse.Namespace) -> None:
    """When ``--data-dir`` is omitted, print the active data folder and any default/upgrade notice (EE-09)."""
    if getattr(args, "data_dir", None) is not None or args.command in ("test", "gui"):
        return
    explicit_dir = getattr(args, "dir", None) if args.command == "init" else None
    data_dir, source = resolve_data_dir_with_source(explicit_dir)
    ui.say(f"Using data folder: {data_dir}")
    if source == "default":
        ui.say(
            "Note: using the default location (no saved location.toml found). "
            "Run `init --dir <path>` or pass `--data-dir` to choose another folder."
        )
    db_ver = peek_schema_version(DataPaths(root=data_dir).db)
    if db_ver is not None and 0 < db_ver < LATEST_SCHEMA_VERSION:
        ui.say(
            f"Note: database is on schema v{db_ver} and will be upgraded to "
            f"v{LATEST_SCHEMA_VERSION} before opening (a backup will be saved first)."
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, dispatch to services, and return a process exit code."""
    _configure_console_utf8()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        _announce_cli_data_dir(args)
        if args.command == "init":
            target_dir = args.dir if args.dir is not None else args.data_dir
            init_data_folder(
                data_dir=target_dir,
                save_location_file=not args.no_save_location,
            )
            return 0
        if args.command == "backup":
            backup_database(data_dir=args.data_dir, reason=args.reason)
            return 0
        if args.command == "restore":
            restore_database(args.backup_file, data_dir=args.data_dir, yes=args.yes)
            return 0
        if args.command == "new-category":
            res = new_category(
                args.slug,
                label=args.label,
                prefix=args.prefix,
                spec_text=args.spec_text,
                profile=args.profile,
                model=args.model,
                use_llm=args.llm,
                llm_profile=args.llm_profile,
                llm_model=args.llm_model,
                max_datasheets=args.max_datasheets,
                dry_run=args.dry_run,
                refresh=args.refresh,
                data_dir=args.data_dir,
            )
            return 1 if res.needs_files else 0
        if args.command == "library":
            if args.mark_reviewed and args.unmark_reviewed:
                raise UserError("Choose either --mark-reviewed or --unmark-reviewed, not both.")
            if args.mark_reviewed or args.unmark_reviewed:
                set_library_review_state(
                    args.category,
                    reviewed=bool(args.mark_reviewed),
                    data_dir=args.data_dir,
                )
                return 0
            check_library(
                args.category,
                apply=args.apply,
                suggest_keywords=args.suggest_keywords,
                profile=args.profile,
                model=args.model,
                refresh=args.refresh,
                data_dir=args.data_dir,
            )
            return 0
        if args.command == "specs":
            res = import_specs(
                args.category,
                input_dir=args.input,
                profile=args.profile,
                model=args.model,
                only=args.only,
                dry_run=args.dry_run,
                refresh=args.refresh,
                reread=args.reread,
                web=args.web,
                verify=args.verify,
                move_processed=args.move_processed,
                reference_only=args.reference_only,
                data_dir=args.data_dir,
            )
            return 1 if res.halted else 0
        if args.command == "review":
            if args.check_modes:
                recheck_spec_operating_modes(args.category, model=args.model, data_dir=args.data_dir)
            else:
                list_pending_reviews(args.category, model=args.model, data_dir=args.data_dir)
            return 0
        if args.command == "eval":
            if args.init:
                init_golden(args.category, args.init, profile=args.profile, data_dir=args.data_dir)
            else:
                evaluate_category(
                    args.category,
                    profile=args.profile,
                    verify=args.verify,
                    data_dir=args.data_dir,
                )
            return 0
        if args.command == "compare":
            compare_model(
                args.category,
                args.model,
                with_models=args.with_models,
                data_dir=args.data_dir,
            )
            return 0
        if args.command == "models":
            show_models(include_all=args.all, data_dir=args.data_dir)
            return 0
        if args.command == "redact":
            redact_client_pdfs(
                args.category,
                args.names,
                input_dir=args.input,
                use_llm=args.llm,
                profile=args.profile,
                model=args.model,
                include_redacted=args.all,
                refresh=args.refresh,
                data_dir=args.data_dir,
            )
            return 0
        if args.command == "client":
            res = map_client_documents(
                args.category,
                args.names,
                input_dir=args.input,
                profile=args.profile,
                model=args.model,
                all_docs=args.all,
                dry_run=args.dry_run,
                recheck=args.recheck,
                refresh=args.refresh,
                verify=args.verify,
                prepared_by=args.prepared_by,
                project_name=args.project,
                data_dir=args.data_dir,
            )
            return 1 if res.halted else 0
        if args.command == "typed":
            typed_rows = _load_typed_inputs(args.from_json, args.req)
            if args.update:
                update_typed_project(
                    args.category,
                    args.name,
                    typed_rows,
                    data_dir=args.data_dir,
                )
            else:
                create_typed_project(
                    args.category,
                    args.name,
                    typed_rows,
                    prepared_by=args.prepared_by,
                    data_dir=args.data_dir,
                )
            return 0
        if args.command == "project-from-product":
            create_product_target_project(
                args.category,
                args.name,
                args.model,
                prepared_by=args.prepared_by,
                data_dir=args.data_dir,
            )
            return 0
        if args.command == "product-status":
            set_product_status(
                args.category,
                args.model,
                args.status,
                data_dir=args.data_dir,
            )
            return 0
        if args.command == "rank":
            rank_project(
                args.category,
                args.project,
                top_n=args.top,
                order=args.order,
                models=args.models,
                dry_run=args.dry_run,
                data_dir=args.data_dir,
            )
            return 0
        if args.command == "export":
            if args.kind == "client-report":
                export_client_report(
                    args.category,
                    args.project,
                    top_n=args.top,
                    out=args.out,
                    allow_stale=args.allow_stale,
                    allow_unchecked=args.allow_unchecked,
                    data_dir=args.data_dir,
                )
            elif args.kind == "compliance":
                export_compliance_sheet(
                    args.category,
                    args.project,
                    out=args.out,
                    data_dir=args.data_dir,
                )
            elif args.kind == "requirements":
                export_requirements_sheet(
                    args.category,
                    args.project,
                    out=args.out,
                    data_dir=args.data_dir,
                )
            elif args.kind == "library":
                export_library_sheet(
                    args.category,
                    out=args.out,
                    data_dir=args.data_dir,
                )
            elif args.kind == "catalogue":
                export_catalogue_sheet(
                    args.category,
                    out=args.out,
                    data_dir=args.data_dir,
                )
            return 0
        if args.command == "import-legacy":
            res = import_legacy_workbooks(
                args.master,
                args.client_copies,
                slug=args.slug,
                prefix=args.prefix,
                into_existing=args.into_existing,
                assume_yes=args.yes,
                data_dir=args.data_dir,
            )
            return 0 if res.committed else 1
        if args.command == "test":
            return _run_tests(args.pattern)
        if args.command == "gui":
            from compliance_agent.gui.main import main as gui_main

            return gui_main(data_dir=args.data_dir)
    except UserError as err:
        ui.say(f"Error: {err}")
        return 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
