"""Legacy v1 Excel workbook importer (master and client copies -> SQLite)."""

from compliance_agent.legacy.import_workbook import (
    LegacyClientCopyData,
    LegacyImportPlan,
    LegacyImportResult,
    LegacyMasterData,
    LegacyOverride,
    LegacyProduct,
    LegacyRequirement,
    LegacySpec,
    import_legacy_workbooks,
    parse_client_copy_workbook,
    parse_master_workbook,
)

__all__ = [
    "LegacyClientCopyData",
    "LegacyImportPlan",
    "LegacyImportResult",
    "LegacyMasterData",
    "LegacyOverride",
    "LegacyProduct",
    "LegacyRequirement",
    "LegacySpec",
    "import_legacy_workbooks",
    "parse_client_copy_workbook",
    "parse_master_workbook",
]
