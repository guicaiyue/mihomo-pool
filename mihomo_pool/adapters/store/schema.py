"""SQLite schema v1 与 migration framework（校验和/未知版本 fail-closed）。"""
import hashlib
import time
from types import MappingProxyType

from .errors import SchemaChecksumError, UnknownSchemaError

SCHEMA_VERSION = 1
MIGRATION_TABLE_DDL = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    "version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
    "checksum TEXT NOT NULL, applied_at REAL NOT NULL)"
)
SCHEMA_TABLES = (
    "schema_migrations", "meta", "settings", "local_identity", "secrets",
    "merged_source", "port_entries", "node_overrides", "node_chains",
    "last_delays", "probe_samples", "node_health", "ip_cache", "node_ip",
    "sources", "events", "decisions", "export_state", "export_outbox",
    "entry_policy_state",
)
MIGRATIONS = (
    MappingProxyType({
        "version": 1,
        "name": "initial_state",
        "statements": (
            "CREATE TABLE meta ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE settings ("
            "key TEXT PRIMARY KEY, value_json TEXT NOT NULL, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE local_identity ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "uuid TEXT NOT NULL, path TEXT NOT NULL, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE secrets ("
            "name TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE merged_source ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "name TEXT, imported_ts REAL, imported_at TEXT, "
            "ts_source TEXT, source_sha256 TEXT, source_size INTEGER, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE port_entries ("
            "port INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', "
            "mode TEXT NOT NULL DEFAULT 'random', "
            "members_json TEXT NOT NULL DEFAULT '[]', "
            "users_json TEXT NOT NULL DEFAULT '{}', "
            "via TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', "
            "enabled INTEGER NOT NULL DEFAULT 1, "
            "auto_country TEXT NOT NULL DEFAULT '', policy_json TEXT, "
            "created_at REAL, updated_at REAL NOT NULL)",
            "CREATE TABLE node_overrides ("
            "node_name TEXT PRIMARY KEY, "
            "disabled INTEGER NOT NULL DEFAULT 0, "
            "reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL)",
            "CREATE TABLE node_chains ("
            "target TEXT PRIMARY KEY, via TEXT NOT NULL, "
            "updated_ts REAL, updated_at REAL NOT NULL)",
            "CREATE TABLE last_delays ("
            "node_name TEXT PRIMARY KEY, value_json TEXT NOT NULL, "
            "measured_at REAL, updated_at REAL NOT NULL)",
            "CREATE TABLE probe_samples ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, node_name TEXT NOT NULL, "
            "ts REAL NOT NULL, delay_ms INTEGER, "
            "status TEXT NOT NULL DEFAULT 'ok')",
            "CREATE INDEX idx_probe_samples_node_ts "
            "ON probe_samples(node_name, ts DESC)",
            "CREATE INDEX idx_probe_samples_ts ON probe_samples(ts)",
            "CREATE TABLE node_health ("
            "node_name TEXT PRIMARY KEY, ipq_json TEXT NOT NULL, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE ip_cache ("
            "ip TEXT PRIMARY KEY, data_json TEXT NOT NULL, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE node_ip ("
            "node_name TEXT PRIMARY KEY, ip TEXT NOT NULL, ts REAL, "
            "updated_at REAL NOT NULL)",
            "CREATE TABLE sources ("
            "id TEXT PRIMARY KEY, name TEXT, kind TEXT, location TEXT, "
            "url TEXT, enabled INTEGER, sort_order INTEGER, "
            "sha256 TEXT, sha256_short TEXT, size INTEGER, imported_at TEXT, "
            "nodes_count INTEGER, cron TEXT NOT NULL DEFAULT '', "
            "next_run REAL, last_attempt REAL, last_run REAL, "
            "last_status TEXT NOT NULL DEFAULT 'never', "
            "last_error TEXT NOT NULL DEFAULT '', last_diff_json TEXT, "
            "doc_path TEXT, extra_json TEXT NOT NULL DEFAULT '{}', "
            "position INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)",
            "CREATE TABLE events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
            "kind TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'info', "
            "actor TEXT NOT NULL DEFAULT '', "
            "payload_json TEXT NOT NULL DEFAULT '{}')",
            "CREATE INDEX idx_events_ts ON events(ts)",
            "CREATE TABLE decisions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
            "kind TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '', "
            "reason TEXT NOT NULL DEFAULT '', "
            "payload_json TEXT NOT NULL DEFAULT '{}')",
            "CREATE INDEX idx_decisions_ts ON decisions(ts)",
            "CREATE TABLE export_state ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "generation INTEGER NOT NULL DEFAULT 0, "
            "pending_generation INTEGER, pending_since REAL, "
            "last_export_at REAL, last_error TEXT NOT NULL DEFAULT '')",
            "CREATE TABLE export_outbox ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "generation INTEGER NOT NULL, created_at REAL NOT NULL, "
            "reason TEXT NOT NULL DEFAULT '', "
            "attempts INTEGER NOT NULL DEFAULT 0, "
            "last_error TEXT NOT NULL DEFAULT '')",
            "CREATE UNIQUE INDEX idx_export_outbox_generation "
            "ON export_outbox(generation)",
            "CREATE TABLE entry_policy_state ("
            "port INTEGER PRIMARY KEY, "
            "effective_members_json TEXT NOT NULL, "
            "updated_at REAL NOT NULL, note TEXT NOT NULL DEFAULT '')",
            "INSERT INTO export_state"
            "(id, generation, pending_generation, pending_since, "
            "last_export_at, last_error) "
            "VALUES (1, 0, NULL, NULL, NULL, '')",
        ),
    }),
)


def migration_checksum(migration):
    h = hashlib.sha256()
    for statement in migration["statements"]:
        h.update(statement.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def _known_migrations():
    return {m["version"]: m for m in MIGRATIONS}


def _table_names(conn):
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


def _applied_rows(conn):
    rows = conn.execute(
        "SELECT version, name, checksum FROM schema_migrations "
        "ORDER BY version").fetchall()
    return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]


def inspect_schema(conn):
    """只读校验现有 DB：未知/更新版本或 checksum 不符立即拒绝。"""
    user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    tables = _table_names(conn)
    if "schema_migrations" not in tables:
        raise UnknownSchemaError(
            "未识别的 DB（缺少 schema_migrations）：不覆盖、不降级")
    applied_rows = _applied_rows(conn)
    if not applied_rows:
        raise UnknownSchemaError("schema_migrations 为空：拒绝当作新库初始化")
    known = _known_migrations()
    applied = {}
    for version, name, checksum in applied_rows:
        migration = known.get(version)
        if migration is None:
            raise UnknownSchemaError(
                "DB schema 版本 %d 高于当前支持的 %d：拒绝启动/降级"
                % (version, SCHEMA_VERSION))
        expected = migration_checksum(migration)
        if checksum != expected:
            raise SchemaChecksumError(
                "schema 版本 %d 校验和不一致：拒绝启动（原库未改）" % version)
        applied[version] = {"name": name, "checksum": checksum}
    max_applied = max(applied)
    if sorted(applied) != list(range(1, max_applied + 1)):
        raise UnknownSchemaError("schema_migrations 版本不连续：拒绝启动")
    if user_version > SCHEMA_VERSION:
        raise UnknownSchemaError(
            "PRAGMA user_version=%d 高于当前支持的 %d：拒绝启动"
            % (user_version, SCHEMA_VERSION))
    if user_version != max_applied:
        raise UnknownSchemaError(
            "user_version=%d 与 schema_migrations 最高版本 %d 不一致"
            % (user_version, max_applied))
    pending = [m for m in MIGRATIONS if m["version"] not in applied]
    return {
        "version": max_applied,
        "applied": applied,
        "pending": pending,
        "user_version": user_version,
    }


def _set_meta_schema_version(conn, version, now):
    conn.execute(
        "INSERT INTO meta(key, value, updated_at) VALUES ('schema_version', ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (str(version), now))


def _apply_one(conn, migration, now):
    for statement in migration["statements"]:
        conn.execute(statement)
    conn.execute(
        "INSERT INTO schema_migrations(version, name, checksum, applied_at) "
        "VALUES (?, ?, ?, ?)",
        (migration["version"], migration["name"],
         migration_checksum(migration), now))
    conn.execute("PRAGMA user_version = %d" % migration["version"])
    if "meta" in _table_names(conn):
        _set_meta_schema_version(conn, migration["version"], now)


def bootstrap_schema(conn, now=None):
    """新库：创建 migration 表并应用全部 migration（单事务）。"""
    now = time.time() if now is None else float(now)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(MIGRATION_TABLE_DDL)
        for migration in MIGRATIONS:
            _apply_one(conn, migration, now)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return SCHEMA_VERSION


def apply_pending(conn, now=None):
    """已有 DB：校验后仅应用缺失的 migration（单事务）。"""
    now = time.time() if now is None else float(now)
    info = inspect_schema(conn)
    if not info["pending"]:
        return info["version"]
    conn.execute("BEGIN IMMEDIATE")
    try:
        info = inspect_schema(conn)
        for migration in info["pending"]:
            _apply_one(conn, migration, now)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return max(m["version"] for m in MIGRATIONS)
