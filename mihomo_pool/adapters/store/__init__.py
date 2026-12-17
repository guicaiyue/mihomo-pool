"""SQLite 状态 Store 适配器公开入口（M2-1 基础，不切运行时）。"""
from .backup import (backup_database, backup_legacy_state, restore_database)
from .errors import (ExportError, LegacyImportError, MigrationVerificationError,
                     PortRangeConfigError, RollbackRecoveryError,
                     SchemaChecksumError, StoreBusyError, StoreCorruptionError,
                     StoreError, StrictImportError, UnknownSchemaError)
from .legacy_export import LegacyExporter, export_legacy_state
from .legacy_import import (import_legacy_into_store, initialize_empty_state,
                            migrate_legacy_state)
from .manifest import MANIFEST_VERSION, detect_rollback
from .normalize import (DEFAULT_LOCAL_PORTS, DEFAULT_SETTINGS, IPQ_TTL,
                        NODE_IP_TTL, clean_country_bindings,
                        normalize_ipq, normalize_last_delays,
                        normalize_local, normalize_node_chains,
                        normalize_port_entries, normalize_settings,
                        normalize_source_meta, normalize_sources)
from .paths import (LEGACY_STATE_RELATIVE_PATHS, StatePaths,
                    resolve_port_range)
from .repositories import StoreRepositories
from .schema import SCHEMA_VERSION
from .sidecars import (assert_sidecars_healthy, inspect_database_header,
                       sidecar_report)
from .startup import recover_after_rollback, startup_step
from .store import (StateStore, assert_no_broken_db_evidence,
                    assert_no_symlinked_state, guard_db_files)

__all__ = (
    "DEFAULT_LOCAL_PORTS", "DEFAULT_SETTINGS", "ExportError", "IPQ_TTL",
    "LEGACY_STATE_RELATIVE_PATHS", "LegacyExporter", "LegacyImportError",
    "MANIFEST_VERSION", "MigrationVerificationError", "NODE_IP_TTL",
    "PortRangeConfigError", "RollbackRecoveryError", "SCHEMA_VERSION",
    "SchemaChecksumError", "StatePaths", "StateStore", "StoreBusyError",
    "StoreCorruptionError", "StoreError", "StoreRepositories",
    "StrictImportError", "UnknownSchemaError", "assert_no_broken_db_evidence",
    "assert_no_symlinked_state", "assert_sidecars_healthy", "backup_database", "backup_legacy_state",
    "clean_country_bindings", "detect_rollback", "export_legacy_state",
    "guard_db_files", "import_legacy_into_store", "initialize_empty_state",
    "inspect_database_header",
    "migrate_legacy_state", "normalize_ipq", "normalize_last_delays",
    "normalize_local", "normalize_node_chains", "normalize_port_entries",
    "normalize_settings", "normalize_source_meta", "normalize_sources",
    "recover_after_rollback", "resolve_port_range", "restore_database",
    "sidecar_report", "startup_step",
)
