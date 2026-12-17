"""M2-1 Store/迁移/导出基础（item 230，不切运行时）测试。

所有用例只用 tempfile.TemporaryDirectory 独立根与临时 DB，不读主检出真实 runtime/。
"""
import hashlib
import json
import multiprocessing
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import unittest
from unittest import mock

from mihomo_pool.adapters.store import (
    DEFAULT_SETTINGS,
    DEFAULT_LOCAL_PORTS,
    IPQ_TTL,
    LEGACY_STATE_RELATIVE_PATHS,
    MANIFEST_VERSION,
    NODE_IP_TTL,
    SCHEMA_VERSION,
    ExportError,
    LegacyExporter,
    MigrationVerificationError,
    RollbackRecoveryError,
    SchemaChecksumError,
    StatePaths,
    StateStore,
    StoreCorruptionError,
    StoreError,
    StoreRepositories,
    UnknownSchemaError,
    backup_database,
    backup_legacy_state,
    clean_country_bindings,
    detect_rollback,
    export_legacy_state,
    migrate_legacy_state,
    normalize_ipq,
    normalize_last_delays,
    normalize_local,
    normalize_node_chains,
    normalize_port_entries,
    normalize_settings,
    normalize_source_meta,
    normalize_sources,
    recover_after_rollback,
    restore_database,
    startup_step,
)
import mihomo_pool.adapters.store.atomic as atomic_mod

SECRET = "a" * 32
UUID = "11111111-2222-3333-4444-555555555555"
LOCAL_PATH = "/ws-aaaaaaaa"
CF_BASE = "monkeycode-ai.live"
IMPORTED_TS = 1700000000.0
IMPORTED_AT = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(IMPORTED_TS))
DELAYS_TS = 1700000200.0
PRUNE_TS = 1700000300.0


def sha256_file(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class StoreTestBase(unittest.TestCase):
    def new_root(self):
        tmp = tempfile.TemporaryDirectory(prefix="mpool-m21-")
        self.addCleanup(tmp.cleanup)
        return tmp.name

    def write(self, path, data, mode=0o644):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if isinstance(data, str):
            data = data.encode("utf-8")
        with open(path, "wb") as fh:
            fh.write(data)
        os.chmod(path, mode)

    def read_json(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def read_bytes(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def find_broken(self, root, name):
        hits = []
        for d in (os.path.join(root, "runtime"),
                  os.path.join(root, "configs"),
                  os.path.join(root, "configs", "history")):
            if not os.path.isdir(d):
                continue
            for item in os.listdir(d):
                if item.startswith(name + ".broken-"):
                    hits.append(os.path.join(d, item))
        return hits

    def make_full_fixture(self):
        root = self.new_root()
        paths = StatePaths(root)
        self.write(paths.settings_path, json.dumps({
            "max_ms": 1200,
            "country_zones": 1,
            "country_threshold_ms": 900,
            "country_bindings": {"JP": 20501, "bad": 1, "US": 99999},
            "test_parallel": 4,
            "unknown_key": 1,
        }, ensure_ascii=False))
        self.write(paths.local_path, json.dumps({
            "uuid": UUID,
            "path": LOCAL_PATH,
            "mixed_port": 21001,
            "vless_port": 21002,
            "cfws_port": 21003,
            "cf_base": CF_BASE,
        }, ensure_ascii=False))
        self.write(paths.secret_path, SECRET)
        self.write(paths.source_meta_path, json.dumps({
            "name": "合并 2 个来源",
            "imported_ts": IMPORTED_TS,
            "imported_at": IMPORTED_AT,
            "ts_source": "record",
        }, ensure_ascii=False))
        self.write(paths.port_entries_path, json.dumps({"entries": [
            {"port": 22002, "name": "b", "mode": "chain",
             "members": ["n1", "n2", "n1"], "users": {"u": "n1"},
             "via": "n1", "note": "x", "enabled": True, "auto_country": "jp"},
            {"port": 22001, "name": "a", "mode": "bogus",
             "members": ["n1"], "enabled": False},
            {"port": 22001, "name": "dup", "mode": "random", "members": []},
            {"port": "bad", "mode": "random"},
            {"port": 22003, "mode": "random", "members": ["m"],
             "auto_country": "ZZ"},
        ]}, ensure_ascii=False))
        self.write(paths.disabled_nodes_path, json.dumps(
            ["node-b", "node-a", "node-b"], ensure_ascii=False))
        self.write(paths.node_chains_path, json.dumps({"chains": {
            "target-1": {"via": "transit-1", "updated_ts": 1700000100},
            "target-2": "transit-2",
        }}, ensure_ascii=False))
        self.write(paths.last_delays_path, json.dumps(
            {"n1": 120, "n2": "x", "n3": 80}))
        os.utime(paths.last_delays_path, (DELAYS_TS, DELAYS_TS))
        self.write(paths.ipq_path, json.dumps({
            "nodes": {
                "n1": {"score": 80, "ts": 1700000000, "info_ts": 1700000000,
                       "risk": 10},
                "n2": {"score": None, "score_parts": 0, "sources": [],
                       "ip_ts": 1700000000, "info_ts": 1700000000,
                       "country": "JP", "lat": 35.0, "lon": 139.0},
            },
            "ips": {
                "1.1.1.1": {"ts": 1700000000, "geo_ts": 1700000005,
                            "country": "JP", "lat": 35.0, "lon": 139.0},
            },
            "node_ip": {"n1": {"ip": "1.1.1.1", "ts": 1700000100}},
        }, ensure_ascii=False))
        self.write(paths.sources_index_path, json.dumps([
            {"id": "main", "name": "主订阅",
             "url": "https://example.invalid/sub?token=secret-token",
             "enabled": True, "order": 0, "sha256": "a" * 64,
             "sha256_short": "a" * 16, "size": 123,
             "imported_at": IMPORTED_AT, "nodes": 2},
            {"id": "local-file", "name": "本地文件", "url": "",
             "enabled": False, "order": 1, "sha256": "b" * 64,
             "size": 50, "imported_at": "2023-11-15 10:00:00", "nodes": 1,
             "cron": "0 3 * * *", "next_run": 1700009999,
             "last_attempt": None, "last_run": 1700000000,
             "last_status": "ok", "last_error": "",
             "last_diff": {"added": 1, "removed": 0, "unchanged": 1,
                           "analysis": "ok"}},
        ], ensure_ascii=False))
        self.write(os.path.join(paths.sources_dir, "main.yaml"),
                   "proxies:\n  - {name: n1, type: ss, server: a.example,"
                   " port: 443, cipher: aes-128-gcm, password: p}\n"
                   "  - {name: n2, type: ss, server: b.example,"
                   " port: 443, cipher: aes-128-gcm, password: p}\n")
        self.write(os.path.join(paths.sources_dir, "local-file.yaml"),
                   "proxies:\n  - {name: n3, type: ss, server: c.example,"
                   " port: 443, cipher: aes-128-gcm, password: p}\n")
        self.write(paths.history_prune_state_path, json.dumps({
            "ts": PRUNE_TS, "pruned": 2, "pruned_bytes": 100,
            "failed": 0, "reason": "",
        }, ensure_ascii=False))
        os.utime(paths.history_prune_state_path, (PRUNE_TS, PRUNE_TS))
        return paths

    def write_minimal_legacy(self, paths, *, settings=None, local=None,
                             secret=None):
        if settings is not None:
            self.write(paths.settings_path, json.dumps(settings,
                                                       ensure_ascii=False))
        if local is not None:
            self.write(paths.local_path, json.dumps(local, ensure_ascii=False))
        if secret is not None:
            self.write(paths.secret_path, secret)


class TestSchemaAndStore(StoreTestBase):
    def test_schema_v1_tables_wal_permissions_checkpoint_and_readonly(self):
        paths = StatePaths(self.new_root())
        store = StateStore(paths)
        self.addCleanup(store.close)
        self.assertEqual(SCHEMA_VERSION, store.schema_version())
        tables = {r["name"] for r in store.query(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for expected in (
                "schema_migrations", "meta", "settings", "local_identity",
                "secrets", "merged_source", "port_entries", "node_overrides",
                "node_chains", "last_delays", "probe_samples", "node_health",
                "ip_cache", "node_ip", "sources", "events", "decisions",
                "export_state", "export_outbox", "entry_policy_state"):
            self.assertIn(expected, tables)
        self.assertEqual("wal", store.query_one(
            "PRAGMA journal_mode")["journal_mode"].lower())
        self.assertEqual(1, store.query_one("PRAGMA foreign_keys")[
            "foreign_keys"])
        self.assertEqual(5000, store.query_one("PRAGMA busy_timeout")[
            "timeout"])
        self.assertEqual(0o700, stat.S_IMODE(os.stat(paths.runtime_dir).st_mode))
        self.assertEqual(0o600,
                         stat.S_IMODE(os.stat(paths.state_db_path).st_mode))
        repos = StoreRepositories(store)
        repos.settings.replace_all({"max_ms": 777}, ts=100.0)
        repos.events.append("probe", {"ok": True}, ts=101.0)
        wal = paths.state_db_path + "-wal"
        shm = paths.state_db_path + "-shm"
        self.assertTrue(os.path.exists(wal), "写事务后应有 WAL 文件")
        self.assertEqual(0o600, stat.S_IMODE(os.stat(wal).st_mode))
        if os.path.exists(shm):
            self.assertEqual(0o600, stat.S_IMODE(os.stat(shm).st_mode))
        res = store.checkpoint("TRUNCATE")
        self.assertEqual(0, res["busy"])
        self.assertIn("log", res)
        self.assertIn("checkpointed", res)
        self.assertFalse(os.path.exists(wal) and os.path.getsize(wal) > 0)
        with store.read_connection() as ro:
            self.assertEqual(777, json.loads(ro.execute(
                "SELECT value_json FROM settings WHERE key='max_ms'"
            ).fetchone()[0]))
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO meta(key,value,updated_at) "
                           "VALUES ('x','y',1)")
        with store.read_connection() as ro2:
            self.assertIsNotNone(ro2)

    def test_unknown_schema_version_rejected_without_modification(self):
        paths = StatePaths(self.new_root())
        os.makedirs(paths.runtime_dir, exist_ok=True)
        conn = sqlite3.connect(paths.state_db_path)
        conn.execute("CREATE TABLE schema_migrations ("
                     "version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                     "checksum TEXT NOT NULL, applied_at REAL NOT NULL)")
        conn.execute("INSERT INTO schema_migrations VALUES "
                     "(999, 'future', 'x', 1.0)")
        conn.execute("PRAGMA user_version=999")
        conn.commit()
        conn.close()
        before = sha256_file(paths.state_db_path)
        with self.assertRaises(UnknownSchemaError):
            StateStore(paths)
        self.assertEqual(before, sha256_file(paths.state_db_path))
        self.assertEqual([], [n for n in os.listdir(paths.runtime_dir)
                              if ".broken-" in n],
                         "未知 schema 应保留原证据、不挪走/覆盖")
        conn = sqlite3.connect(paths.state_db_path)
        try:
            self.assertEqual(999, conn.execute(
                "PRAGMA user_version").fetchone()[0])
            self.assertEqual(999, conn.execute(
                "SELECT version FROM schema_migrations").fetchone()[0])
        finally:
            conn.close()

    def test_schema_checksum_tamper_is_rejected(self):
        paths = StatePaths(self.new_root())
        with StateStore(paths) as store:
            self.assertEqual(1, store.schema_version())
        conn = sqlite3.connect(paths.state_db_path)
        conn.execute("UPDATE schema_migrations SET checksum='tampered'")
        conn.commit()
        conn.close()
        before = sha256_file(paths.state_db_path)
        with self.assertRaises(SchemaChecksumError):
            StateStore(paths)
        self.assertEqual(before, sha256_file(paths.state_db_path))

    def test_corrupt_and_empty_db_fail_closed_without_identity_regeneration(self):
        for label, payload in (("garbage", b"not a sqlite database"),
                               ("empty", b"")):
            with self.subTest(db=label):
                paths = StatePaths(self.new_root())
                os.makedirs(paths.runtime_dir, exist_ok=True)
                self.write(paths.local_path, json.dumps({
                    "uuid": UUID, "path": LOCAL_PATH, "cf_base": CF_BASE}))
                self.write(paths.secret_path, SECRET)
                self.write(paths.state_db_path, payload)
                with self.assertRaises(StoreCorruptionError):
                    startup_step(paths, now=1700001000.0)
                broken = [n for n in os.listdir(paths.runtime_dir)
                          if n.startswith("state.sqlite3.broken-")]
                self.assertEqual(1, len(broken), os.listdir(paths.runtime_dir))
                with open(os.path.join(paths.runtime_dir, broken[0]), "rb") as fh:
                    self.assertEqual(payload, fh.read())
                with open(paths.local_path, encoding="utf-8") as fh:
                    self.assertEqual(UUID, json.load(fh)["uuid"])
                with open(paths.secret_path, encoding="utf-8") as fh:
                    self.assertEqual(SECRET, fh.read())

    def test_export_state_outbox_pending_confirm_and_export_state_repo(self):
        paths = StatePaths(self.new_root())
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            state = repos.export_state.get_state()
            self.assertEqual(0, state["generation"])
            self.assertIsNone(state["pending_generation"])
            self.assertFalse(state["pending"])
            gen1 = repos.export_state.mark_dirty("first", ts=100.0)
            self.assertEqual(1, gen1)
            gen2 = repos.export_state.mark_dirty("second", ts=101.0)
            self.assertEqual(2, gen2)
            state = repos.export_state.get_state()
            self.assertEqual(2, state["pending_generation"])
            self.assertTrue(state["pending"])
            self.assertEqual(2, len(repos.export_state.outbox()))
            repos.export_state.record_failure(2, "disk full", ts=102.0)
            state = repos.export_state.get_state()
            self.assertIn("disk full", state["last_error"])
            out = repos.export_state.outbox()
            self.assertEqual(1, out[-1]["attempts"])
            self.assertIn("disk full", out[-1]["last_error"])
            repos.export_state.confirm(2, ts=103.0)
            state = repos.export_state.get_state()
            self.assertEqual(2, state["generation"])
            self.assertIsNone(state["pending_generation"])
            self.assertFalse(state["pending"])
            self.assertEqual(103.0, state["last_export_at"])
            self.assertEqual("", state["last_error"])
            self.assertEqual([], repos.export_state.outbox())


class TestLegacyImport(StoreTestBase):
    def test_full_legacy_fixture_migration_roundtrip_and_idempotent(self):
        paths = self.make_full_fixture()
        stale_tmp = paths.settings_path + ".tmp"
        self.write(stale_tmp, "stale-tmp-evidence")
        prune_before = sha256_file(paths.history_prune_state_path)
        source_file = os.path.join(paths.sources_dir, "main.yaml")
        source_before = sha256_file(source_file)
        res = migrate_legacy_state(paths, now=1700001000.0)
        self.assertTrue(res["migrated"])
        self.assertEqual("migrated", res["action"])
        self.assertEqual([], res["state_errors"])
        backups = os.listdir(paths.backup_root)
        self.assertEqual(1, len(backups), backups)
        backup_dir = os.path.join(paths.backup_root, backups[0])
        self.assertEqual(0o700, stat.S_IMODE(os.stat(backup_dir).st_mode))
        for rel in ("runtime/settings.json", "runtime/local.json",
                    "runtime/secret", "runtime/source_meta.json",
                    "runtime/port_entries.json", "runtime/disabled_nodes.json",
                    "runtime/node_chains.json", "runtime/last_delays.json",
                    "runtime/ipq.json", "configs/sources.json",
                    "configs/history/.prune-state.json"):
            full = os.path.join(backup_dir, *rel.split("/"))
            self.assertTrue(os.path.isfile(full), rel)
            self.assertEqual(0o600, stat.S_IMODE(os.stat(full).st_mode), rel)
        self.assertEqual(prune_before, sha256_file(paths.history_prune_state_path))
        self.assertEqual(source_before, sha256_file(source_file))
        self.assertEqual(PRUNE_TS,
                         os.path.getmtime(paths.history_prune_state_path))
        with open(stale_tmp, encoding="utf-8") as fh:
            self.assertEqual("stale-tmp-evidence", fh.read(),
                             "*.tmp 残留应忽略且不删")
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual({
                "max_ms": 1200, "country_zones": 1,
                "country_threshold_ms": 900,
                "country_bindings": {"JP": 20501}, "test_parallel": 4,
            }, repos.settings.get_all())
            eff = repos.settings.get_effective()
            self.assertEqual(1200, eff["max_ms"])
            self.assertEqual(DEFAULT_SETTINGS["auto_test_s"], eff["auto_test_s"])
            self.assertEqual(DEFAULT_SETTINGS["ipq_enabled"], eff["ipq_enabled"])
            ident = repos.local.get_identity()
            self.assertEqual(UUID, ident["uuid"])
            self.assertEqual(LOCAL_PATH, ident["path"])
            self.assertEqual(CF_BASE, ident["cf_base"])
            self.assertEqual(SECRET, repos.secrets.get_secret())
            meta = repos.source_meta.get_record()
            self.assertEqual("合并 2 个来源", meta["name"])
            self.assertEqual(IMPORTED_TS, meta["imported_ts"])
            self.assertEqual(IMPORTED_AT, meta["imported_at"])
            self.assertEqual("record", meta["ts_source"])
            entries = repos.port_entries.list_entries()
            self.assertEqual([22001, 22002, 22003],
                             [e["port"] for e in entries])
            self.assertEqual("random", entries[0]["mode"])
            self.assertFalse(entries[0]["enabled"])
            self.assertEqual(["n1", "n2"], entries[1]["members"])
            self.assertEqual({"u": "n1"}, entries[1]["users"])
            self.assertEqual("JP", entries[1]["auto_country"])
            self.assertEqual("", entries[2]["auto_country"])
            self.assertEqual(["node-a", "node-b"],
                             repos.disabled.list_disabled())
            chains = repos.chains.get_chains()
            self.assertEqual("transit-1", chains["target-1"]["via"])
            self.assertEqual(1700000100, chains["target-1"]["updated_ts"])
            self.assertEqual("transit-2", chains["target-2"]["via"])
            delays, ts = repos.delays.get_last_delays()
            self.assertEqual({"n1": 120, "n2": "x", "n3": 80}, delays)
            self.assertEqual(DELAYS_TS, ts)
            ipq = repos.ipq.load()
            self.assertEqual({"nodes", "ips", "node_ip"}, set(ipq))
            self.assertEqual(["ip-api", "ipapi.is"],
                             ipq["nodes"]["n1"]["sources"])
            self.assertEqual(2, ipq["nodes"]["n1"]["score_parts"])
            self.assertEqual(0, ipq["nodes"]["n2"]["score_parts"])
            self.assertEqual([], ipq["nodes"]["n2"]["sources"])
            self.assertEqual("1.1.1.1", ipq["node_ip"]["n1"]["ip"])
            self.assertIn("1.1.1.1", ipq["ips"])
            sources = repos.sources.list_sources()
            self.assertEqual(["main", "local-file"],
                             [s["id"] for s in sources])
            main, local = sources
            self.assertEqual("", main["cron"])
            self.assertIsNone(main["next_run"])
            self.assertEqual("never", main["last_status"])
            self.assertIsNone(main["last_diff"])
            self.assertEqual("b" * 16, local["sha256_short"])
            self.assertEqual("0 3 * * *", local["cron"])
            self.assertEqual(1700009999, local["next_run"])
            self.assertEqual("ok", local["last_status"])
            self.assertEqual(1, local["last_diff"]["added"])
            events = repos.events.list_recent(100)
            kinds = [e["kind"] for e in events]
            self.assertIn("legacy_imported", kinds)
            self.assertIn("legacy_export", kinds)
            self.assertFalse(repos.export_state.get_state()["pending"])
            self.assertEqual(1, repos.export_state.get_state()["generation"])
        manifest_path = paths.manifest_path
        self.assertTrue(os.path.isfile(manifest_path))
        manifest = self.read_json(manifest_path)
        self.assertEqual(MANIFEST_VERSION, manifest["manifest_version"])
        self.assertEqual(SCHEMA_VERSION, manifest["schema_version"])
        self.assertEqual(1, manifest["export_generation"])
        self.assertNotIn("runtime/legacy-export-manifest.json",
                         manifest["files"])
        expected_files = set(LEGACY_STATE_RELATIVE_PATHS) - {
            "runtime/legacy-export-manifest.json"}
        for rel in expected_files:
            full = os.path.join(paths.root, *rel.split("/"))
            if not os.path.exists(full):
                continue
            self.assertIn(rel, manifest["files"], rel)
            entry = manifest["files"][rel]
            self.assertEqual(sha256_file(full), entry["sha256"], rel)
            self.assertEqual(os.path.getsize(full), entry["size"], rel)
            self.assertIsInstance(entry["exported_at"], (int, float))
        self.assertEqual(0o600, stat.S_IMODE(os.stat(manifest_path).st_mode))
        manifest_before = sha256_file(manifest_path)
        res2 = migrate_legacy_state(paths, now=1700002000.0)
        self.assertEqual("already_migrated", res2["action"])
        self.assertFalse(res2["migrated"])
        self.assertEqual(1, len(os.listdir(paths.backup_root)))
        self.assertEqual(manifest_before, sha256_file(manifest_path))
        step = startup_step(paths, now=1700003000.0)
        self.assertEqual("normal", step["action"])

    def test_missing_legacy_state_initializes_empty_without_fabricating(self):
        paths = StatePaths(self.new_root())
        step = startup_step(paths, now=1700001000.0)
        self.assertEqual("initialized", step["action"])
        self.assertFalse(os.path.exists(paths.manifest_path))
        self.assertFalse(os.path.exists(paths.local_path))
        self.assertFalse(os.path.exists(paths.secret_path))
        self.assertFalse(os.path.exists(paths.backup_root))
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual({}, repos.settings.get_all())
            self.assertIsNone(repos.local.get_identity())
            self.assertIsNone(repos.secrets.get_secret())
            self.assertIsNone(repos.source_meta.get_record())
            self.assertEqual(({}, None), repos.delays.get_last_delays())
            self.assertEqual({"nodes": {}, "ips": {}, "node_ip": {}},
                             repos.ipq.load())
            self.assertEqual([], repos.sources.list_sources())
            kinds = [e["kind"] for e in repos.events.list_recent(20)]
            self.assertIn("state_initialized", kinds)
        self.assertEqual("normal", startup_step(paths, now=1700002000.0)[
            "action"])

    def test_corrupt_and_half_written_legacy_files_preserve_evidence(self):
        paths = StatePaths(self.new_root())
        raw_port = '{"entries": [{"port": 22001, "mode": "random"'
        self.write(paths.port_entries_path, raw_port)
        self.write(paths.settings_path, "")
        raw_local = '{"uuid": "%s", "path": "/ws-aaaa' % UUID
        self.write(paths.local_path, raw_local)
        self.write(paths.secret_path, "")
        self.write(paths.source_meta_path, '{"name": "half"')
        self.write(paths.disabled_nodes_path, json.dumps({"a": True}))
        self.write(paths.node_chains_path, '{"chains": {"a": ')
        self.write(paths.last_delays_path, '{"a": 10')
        self.write(paths.ipq_path, "not json")
        self.write(paths.sources_index_path, '[{"id": "main"')
        self.write(paths.history_prune_state_path, json.dumps({
            "ts": PRUNE_TS, "pruned": 1, "pruned_bytes": 5,
            "failed": 0, "reason": ""}))
        os.utime(paths.history_prune_state_path, (PRUNE_TS, PRUNE_TS))
        prune_before = sha256_file(paths.history_prune_state_path)
        res = migrate_legacy_state(paths, now=1700001000.0)
        self.assertTrue(res["migrated"])
        errored = {e["file"] for e in res["state_errors"]}
        self.assertEqual({
            "port_entries.json", "settings.json", "local.json", "secret",
            "source_meta.json", "disabled_nodes.json", "node_chains.json",
            "last_delays.json", "ipq.json", "sources.json",
        }, errored)
        for err in res["state_errors"]:
            self.assertTrue(err["kept_moved"])
            self.assertTrue(err["consequence"])
            self.assertTrue(err["kept"])
        for name, original in (("port_entries.json", raw_port),
                               ("settings.json", ""),
                               ("local.json", raw_local),
                               ("secret", ""),
                               ("source_meta.json", '{"name": "half"'),
                               ("disabled_nodes.json", json.dumps({"a": True})),
                               ("node_chains.json", '{"chains": {"a": '),
                               ("last_delays.json", '{"a": 10'),
                               ("ipq.json", "not json"),
                               ("sources.json", '[{"id": "main"')):
            hits = self.find_broken(paths.root, name)
            self.assertEqual(1, len(hits), "%s 应留一份证据" % name)
            with open(hits[0], encoding="utf-8") as fh:
                self.assertEqual(original, fh.read())
        self.assertEqual(prune_before, sha256_file(paths.history_prune_state_path))
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual({}, repos.settings.get_all())
            self.assertEqual([], repos.port_entries.list_entries())
            self.assertEqual([], repos.disabled.list_disabled())
            self.assertEqual({}, repos.chains.get_chains())
            self.assertEqual(({}, None), repos.delays.get_last_delays())
            self.assertEqual({"nodes": {}, "ips": {}, "node_ip": {}},
                             repos.ipq.load())
            self.assertEqual([], repos.sources.list_sources())
            self.assertIsNone(repos.source_meta.get_record())
            ident = repos.local.get_identity()
            self.assertNotEqual(UUID, ident["uuid"])
            self.assertTrue(ident["path"].startswith("/ws-"))
            secret = repos.secrets.get_secret()
            self.assertEqual(32, len(secret))
            self.assertNotEqual(SECRET, secret)
            events = repos.events.list_recent(100)
            err_events = [e for e in events
                          if e["kind"] == "legacy_import_error"]
            self.assertEqual(len(res["state_errors"]), len(err_events))
            self.assertIn("legacy_imported", [e["kind"] for e in events])
        manifest = self.read_json(paths.manifest_path)
        self.assertIn("runtime/local.json", manifest["files"])
        self.assertIn("runtime/secret", manifest["files"])
        self.assertNotIn("runtime/ipq.json", manifest["files"])
        self.assertEqual(0o600,
                         stat.S_IMODE(os.stat(paths.secret_path).st_mode))
        self.assertEqual(0o600,
                         stat.S_IMODE(os.stat(paths.local_path).st_mode))

    def test_valid_secret_plain_text_wrappers_missing_keys_and_bad_delays(self):
        paths = StatePaths(self.new_root())
        secret = "f" * 32
        self.write(paths.secret_path, secret)
        self.write(paths.local_path, json.dumps({
            "uuid": UUID, "path": LOCAL_PATH}))
        self.write(paths.port_entries_path, json.dumps([
            {"port": 22005, "mode": "sticky", "members": ["a", "b"],
             "users": {"u": "a"}, "enabled": True},
            {"port": 22004, "mode": "random", "members": ["a"]},
            {"port": 22004, "mode": "random", "members": ["dup"]},
            {"port": "x"},
        ]))
        self.write(paths.node_chains_path, json.dumps(
            {"t": {"via": "v"}, "bad": ""}))
        self.write(paths.settings_path, json.dumps({"ttl_s": 45}))
        self.write(paths.ipq_path, json.dumps({"nodes": {}}))
        self.write(paths.disabled_nodes_path, json.dumps(["b", "a"]))
        self.write(paths.last_delays_path, json.dumps({
            "a": 100, "b": "x", "c": "bad", "d": True,
            "e": 1.5, "f": None}))
        os.utime(paths.last_delays_path, (DELAYS_TS, DELAYS_TS))
        res = migrate_legacy_state(paths, now=1700001000.0)
        self.assertEqual([], res["state_errors"])
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual(secret, repos.secrets.get_secret())
            ident = repos.local.get_identity()
            self.assertEqual("", ident["cf_base"])
            self.assertEqual(UUID, ident["uuid"])
            self.assertEqual([22004, 22005], [
                e["port"] for e in repos.port_entries.list_entries()])
            self.assertEqual({"t": {"via": "v"}},
                             repos.chains.get_chains())
            self.assertEqual({"ttl_s": 45}, repos.settings.get_all())
            self.assertEqual(45, repos.settings.get_effective()["ttl_s"])
            self.assertEqual({"nodes": {}, "ips": {}, "node_ip": {}},
                             repos.ipq.load())
            self.assertEqual(["a", "b"], repos.disabled.list_disabled())
            delays, ts = repos.delays.get_last_delays()
            self.assertEqual({"a": 100, "b": "x"}, delays)
            self.assertEqual(DELAYS_TS, ts)
            self.assertIsNone(repos.source_meta.get_record())
        manifest = self.read_json(paths.manifest_path)
        self.assertNotIn("runtime/source_meta.json", manifest["files"])
        self.assertFalse(os.path.exists(paths.source_meta_path))
        self.assertIn("runtime/secret", manifest["files"])
        with open(paths.secret_path, encoding="utf-8") as fh:
            self.assertEqual(secret, fh.read())

    def test_sources_missing_content_file_kept_with_diagnostic(self):
        paths = StatePaths(self.new_root())
        self.write(paths.settings_path, json.dumps({"max_ms": 600}))
        self.write(paths.sources_index_path, json.dumps([
            {"id": "ghost", "name": "失踪来源", "url": "",
             "enabled": True, "order": 0, "sha256": "c" * 64,
             "size": 10, "imported_at": IMPORTED_AT, "nodes": 1},
        ], ensure_ascii=False))
        res = migrate_legacy_state(paths, now=1700001000.0)
        self.assertEqual(["ghost"], res["source_files_missing"])
        self.assertEqual([], res["state_errors"])
        self.assertEqual({"secret", "local.json"}, set(res["generated"]))
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            sources = repos.sources.list_sources()
            self.assertEqual(1, len(sources))
            self.assertEqual("ghost", sources[0]["id"])
            self.assertEqual(32, len(repos.secrets.get_secret()))
            ident = repos.local.get_identity()
            self.assertTrue(ident["uuid"])
            self.assertTrue(ident["path"])
            kinds = [e["kind"] for e in repos.events.list_recent(20)]
            self.assertIn("legacy_source_missing", kinds)
        manifest = self.read_json(paths.manifest_path)
        self.assertIn("configs/sources.json", manifest["files"])
        exported = self.read_json(paths.sources_index_path)
        self.assertEqual("ghost", exported[0]["id"])


class TestLastDelaysExport(StoreTestBase):
    def test_last_delays_mtime_semantics_and_x_preserved(self):
        paths = StatePaths(self.new_root())
        self.write(paths.last_delays_path, json.dumps(
            {"a": 100, "b": "x"}))
        os.utime(paths.last_delays_path, (DELAYS_TS, DELAYS_TS))
        migrate_legacy_state(paths, now=1700005000.0)
        with open(paths.last_delays_path, encoding="utf-8") as fh:
            self.assertEqual({"a": 100, "b": "x"}, json.load(fh))
        self.assertEqual(DELAYS_TS, os.path.getmtime(paths.last_delays_path))
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            delays, ts = repos.delays.get_last_delays()
            self.assertEqual({"a": 100, "b": "x"}, delays)
            self.assertEqual(DELAYS_TS, ts)
            inode_before = os.stat(paths.last_delays_path).st_ino
            mtime_before = os.stat(paths.last_delays_path).st_mtime
            gen = store.mark_export_dirty("noop", ts=1700006000.0)
            self.assertEqual(2, gen)
            export_legacy_state(paths, store, now=1700006000.0,
                                ports=DEFAULT_LOCAL_PORTS)
            self.assertEqual(mtime_before,
                             os.stat(paths.last_delays_path).st_mtime)
            self.assertEqual(inode_before,
                             os.stat(paths.last_delays_path).st_ino,
                             "延迟未变化不应重写文件")
            repos.delays.set_last_delays(
                {"a": 150, "b": "x", "c": 90}, measured_at=1700007000.0,
                ts=1700007000.0)
            store.mark_export_dirty("delays", ts=1700007000.0)
            export_legacy_state(paths, store, now=1700008000.0,
                                ports=DEFAULT_LOCAL_PORTS)
            with open(paths.last_delays_path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual({"a": 150, "b": "x", "c": 90}, data)
            self.assertIsInstance(data["b"], str)
            self.assertAlmostEqual(
                1700007000.0, os.path.getmtime(paths.last_delays_path),
                delta=1.0, msg="mtime 应为测量时间，不是导出时刻")
            delays, ts = repos.delays.get_last_delays()
            self.assertEqual(1700007000.0, ts)
        manifest = self.read_json(paths.manifest_path)
        entry = manifest["files"]["runtime/last_delays.json"]
        self.assertEqual(sha256_file(paths.last_delays_path), entry["sha256"])

    def test_missing_mtime_is_none_not_zero(self):
        paths = StatePaths(self.new_root())
        self.write(paths.last_delays_path, json.dumps({"a": 100}))
        with mock.patch(
                "mihomo_pool.adapters.store.legacy_import._file_mtime",
                return_value=None):
            res = migrate_legacy_state(paths, now=1700005000.0)
        self.assertTrue(res["migrated"])
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            delays, ts = repos.delays.get_last_delays()
            self.assertEqual({"a": 100}, delays)
            self.assertIsNone(ts, "拿不到 mtime 时必须是 None，不能写 0")
            self.assertNotEqual(0, store.get_meta("last_delays_ts"))


class TestBackupAndExport(StoreTestBase):
    def test_backup_legacy_state_includes_manifest_and_database_restore(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        self.assertTrue(os.path.isfile(paths.manifest_path))
        backup = backup_legacy_state(paths, now=1700001100.0)
        self.assertTrue(backup["created"])
        backup_dir = backup["dir"]
        self.assertEqual(0o700, stat.S_IMODE(os.stat(backup_dir).st_mode))
        files = set(backup["files"])
        self.assertIn("runtime/legacy-export-manifest.json", files)
        for rel in files:
            full = os.path.join(backup_dir, *rel.split("/"))
            self.assertEqual(0o600, stat.S_IMODE(os.stat(full).st_mode), rel)
        db_backup = os.path.join(backup_dir, "state.backup.sqlite3")
        backup_database(paths.state_db_path, db_backup, now=1700001200.0)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(db_backup).st_mode))
        conn = sqlite3.connect(db_backup)
        try:
            self.assertEqual("ok", conn.execute(
                "PRAGMA quick_check").fetchone()[0])
        finally:
            conn.close()
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual(1200, repos.settings.get_effective()["max_ms"])
            repos.settings.replace_all({"max_ms": 4321}, ts=1700001300.0)
            repos.events.append("after_backup", {"x": 1}, ts=1700001300.0)
        restore_database(db_backup, paths.state_db_path, now=1700001400.0)
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual(1200, repos.settings.get_effective()["max_ms"])
            kinds = [e["kind"] for e in repos.events.list_recent(50)]
            self.assertNotIn("after_backup", kinds)

    def test_export_failure_leaves_pending_outbox_and_retry_is_idempotent(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        manifest_gen1 = sha256_file(paths.manifest_path)
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            repos.settings.replace_all({"max_ms": 1500}, ts=1700001100.0)
            gen = store.mark_export_dirty("settings_changed", ts=1700001100.0)
            self.assertEqual(2, gen)
            orig = __import__(
                "mihomo_pool.adapters.store.atomic", fromlist=["x"]
            ).atomic_write_bytes

            def fail_manifest(path, data, **kwargs):
                if str(path).endswith("legacy-export-manifest.json"):
                    raise OSError("disk full")
                return orig(path, data, **kwargs)

            with mock.patch(
                    "mihomo_pool.adapters.store.atomic.atomic_write_bytes",
                    side_effect=fail_manifest):
                with self.assertRaises(ExportError):
                    export_legacy_state(paths, store, now=1700001200.0,
                                        ports=DEFAULT_LOCAL_PORTS)
            self.assertEqual(manifest_gen1, sha256_file(paths.manifest_path),
                             "manifest 未写成时旧 manifest 不能被破坏")
            state = repos.export_state.get_state()
            self.assertEqual(2, state["pending_generation"])
            self.assertTrue(state["pending"])
            self.assertIn("disk full", state["last_error"])
            out = repos.export_state.outbox()
            self.assertEqual(1, out[-1]["attempts"])
            self.assertEqual("retry_export", detect_rollback(
                paths, store, now=1700001300.0)["action"],
                "有 pending 时先重试导出，不误判为回滚")
            with open(paths.settings_path, encoding="utf-8") as fh:
                self.assertEqual(1500, json.load(fh)["max_ms"])
            res = export_legacy_state(paths, store, now=1700001400.0,
                                      ports=DEFAULT_LOCAL_PORTS)
            self.assertEqual("exported", res["action"])
            self.assertEqual(2, res["generation"])
            state = repos.export_state.get_state()
            self.assertFalse(state["pending"])
            self.assertEqual(2, state["generation"])
            self.assertEqual([], repos.export_state.outbox())
            manifest = self.read_json(paths.manifest_path)
            self.assertEqual(2, manifest["export_generation"])
            entry = manifest["files"]["runtime/settings.json"]
            self.assertEqual(sha256_file(paths.settings_path), entry["sha256"])
            mtime_before = os.stat(paths.settings_path).st_mtime
            res2 = export_legacy_state(paths, store, now=1700001500.0,
                                       ports=DEFAULT_LOCAL_PORTS)
            self.assertEqual("up_to_date", res2["action"])
            self.assertEqual(mtime_before,
                             os.stat(paths.settings_path).st_mtime)

    def test_crash_after_manifest_before_confirm_retries_as_confirm_only(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            repos.settings.replace_all({"max_ms": 1600}, ts=1700001100.0)
            store.mark_export_dirty("crash_point", ts=1700001100.0)
            with mock.patch.object(
                    store, "confirm_export",
                    side_effect=RuntimeError("crash after manifest")):
                with self.assertRaises(ExportError):
                    export_legacy_state(paths, store, now=1700001200.0,
                                        ports=DEFAULT_LOCAL_PORTS)
            self.assertTrue(repos.export_state.get_state()["pending"])
            manifest_before = sha256_file(paths.manifest_path)
            settings_stat = os.stat(paths.settings_path)
            res = export_legacy_state(paths, store, now=1700001300.0,
                                      ports=DEFAULT_LOCAL_PORTS)
            self.assertEqual("confirmed_existing", res["action"])
            self.assertEqual(2, res["generation"])
            self.assertFalse(repos.export_state.get_state()["pending"])
            self.assertEqual(manifest_before, sha256_file(paths.manifest_path))
            self.assertEqual(settings_stat.st_mtime,
                             os.stat(paths.settings_path).st_mtime,
                             "已落 manifest 的重试只确认，不重写数据文件")

    def test_export_writes_manifest_last_and_excludes_manifest_itself(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        calls = []
        atomic_mod = __import__(
            "mihomo_pool.adapters.store.atomic", fromlist=["x"])
        orig = atomic_mod.atomic_write_bytes

        def record(path, data, **kwargs):
            calls.append(str(path))
            return orig(path, data, **kwargs)

        with StateStore(paths) as store:
            StoreRepositories(store).settings.replace_all(
                {"max_ms": 777}, ts=1700001100.0)
            store.mark_export_dirty("order", ts=1700001100.0)
            with mock.patch(
                    "mihomo_pool.adapters.store.atomic.atomic_write_bytes",
                    side_effect=record):
                export_legacy_state(paths, store, now=1700001200.0,
                                    ports=DEFAULT_LOCAL_PORTS)
        self.assertTrue(calls)
        self.assertTrue(any(p.endswith("runtime/settings.json")
                            for p in calls[:-1]),
                        "应先写数据文件再写 manifest：%r" % (calls,))
        self.assertTrue(calls[-1].endswith("legacy-export-manifest.json"),
                        "manifest 必须最后落盘：%r" % (calls,))
        manifest = self.read_json(paths.manifest_path)
        self.assertNotIn("runtime/legacy-export-manifest.json",
                         manifest["files"])
        for key in ("manifest_version", "schema_version", "export_generation",
                    "exported_at", "files"):
            self.assertIn(key, manifest)

    def test_export_roundtrip_old_formats_and_mirror_copy(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            repos.settings.replace_all({
                "max_ms": 888, "country_bindings": {"JP": 20502},
            }, ts=1700002000.0)
            repos.local.update_cf_base("new.example.com", ts=1700002000.0)
            repos.port_entries.replace_entries([{
                "port": 23001, "name": "新条目", "mode": "specify",
                "members": ["n1"], "users": {"u": "n1"}, "via": "",
                "note": "n", "enabled": True, "auto_country": "JP",
            }], ts=1700002000.0)
            repos.disabled.set_disabled(["node-x"], ts=1700002000.0)
            repos.chains.replace_chains({
                "t1": {"via": "v1", "updated_ts": 1700002000}}, ts=1700002000.0)
            repos.delays.set_last_delays(
                {"n1": 99, "n2": "x"}, measured_at=1700002100.0,
                ts=1700002100.0)
            repos.ipq.save({
                "nodes": {"n1": {"score": 90, "ts": 1700002000}},
                "ips": {"2.2.2.2": {"ts": 1700002000}},
                "node_ip": {"n1": {"ip": "2.2.2.2", "ts": 1700002000}},
            }, ts=1700002000.0)
            repos.sources.replace_sources([{
                "id": "main", "name": "新名字",
                "url": "https://example.invalid/sub?token=secret-token",
                "enabled": True, "order": 0, "sha256": "d" * 64,
                "sha256_short": "d" * 16, "size": 222,
                "imported_at": IMPORTED_AT, "nodes": 3,
            }], ts=1700002000.0)
            store.mark_export_dirty("roundtrip", ts=1700002200.0)
            ports = {"mixed_port": 24001, "vless_port": 24002,
                     "cfws_port": 24003}
            res = export_legacy_state(paths, store, now=1700009000.0,
                                      ports=ports)
            self.assertEqual("exported", res["action"])
            with open(paths.secret_path, "rb") as fh:
                self.assertEqual(SECRET.encode(), fh.read())
            self.assertEqual(0o600,
                             stat.S_IMODE(os.stat(paths.secret_path).st_mode))
            local = self.read_json(paths.local_path)
            self.assertEqual(
                {"uuid", "path", "mixed_port", "vless_port", "cfws_port",
                 "cf_base"}, set(local))
            self.assertEqual(UUID, local["uuid"])
            self.assertEqual(LOCAL_PATH, local["path"])
            self.assertEqual("new.example.com", local["cf_base"])
            self.assertEqual(24001, local["mixed_port"])
            self.assertEqual(24002, local["vless_port"])
            self.assertEqual(24003, local["cfws_port"])
            self.assertEqual(0o600,
                             stat.S_IMODE(os.stat(paths.local_path).st_mode))
            meta = self.read_json(paths.source_meta_path)
            self.assertEqual(IMPORTED_TS, meta["imported_ts"])
            self.assertEqual(IMPORTED_AT, meta["imported_at"])
            self.assertNotEqual(1700009000.0, meta["imported_ts"])
            self.assertEqual(0o600, stat.S_IMODE(
                os.stat(paths.source_meta_path).st_mode))
            delays = self.read_json(paths.last_delays_path)
            self.assertEqual({"n1": 99, "n2": "x"}, delays)
            self.assertAlmostEqual(
                1700002100.0, os.path.getmtime(paths.last_delays_path),
                delta=1.0)
            ipq = self.read_json(paths.ipq_path)
            self.assertEqual({"nodes", "ips", "node_ip"}, set(ipq))
            self.assertEqual(90, ipq["nodes"]["n1"]["score"])
            self.assertIn("score_parts", ipq["nodes"]["n1"])
            self.assertEqual(1, ipq["nodes"]["n1"]["score_parts"])
            self.assertEqual(["ip-api"], ipq["nodes"]["n1"]["sources"])
            entries = self.read_json(paths.port_entries_path)["entries"]
            self.assertEqual(1, len(entries))
            self.assertEqual({
                "port", "name", "mode", "members", "users", "via", "note",
                "enabled", "auto_country"}, set(entries[0]))
            self.assertEqual(23001, entries[0]["port"])
            self.assertEqual(["node-x"],
                             self.read_json(paths.disabled_nodes_path))
            chains = self.read_json(paths.node_chains_path)
            self.assertEqual("v1", chains["chains"]["t1"]["via"])
            settings = self.read_json(paths.settings_path)
            self.assertEqual({"max_ms": 888,
                              "country_bindings": {"JP": 20502}}, settings)
            sources = self.read_json(paths.sources_index_path)
            self.assertEqual(1, len(sources))
            self.assertEqual("新名字", sources[0]["name"])
            self.assertEqual("", sources[0]["cron"])
            self.assertEqual("never", sources[0]["last_status"])
            for path in (paths.settings_path, paths.port_entries_path,
                         paths.disabled_nodes_path, paths.node_chains_path,
                         paths.last_delays_path, paths.ipq_path,
                         paths.sources_index_path):
                self.assertEqual(0o600, stat.S_IMODE(os.stat(path).st_mode),
                                 path)
            manifest = self.read_json(paths.manifest_path)
            for rel in ("runtime/secret", "runtime/local.json",
                        "runtime/source_meta.json",
                        "runtime/last_delays.json", "runtime/ipq.json",
                        "configs/sources.json",
                        "configs/history/.prune-state.json"):
                self.assertIn(rel, manifest["files"], rel)
            mirror_root = self.new_root()
            mirror = StatePaths(mirror_root)
            store.mark_export_dirty("mirror", ts=1700002300.0)
            res_mirror = export_legacy_state(
                paths, store, now=1700010000.0, target_root=mirror_root,
                ports=ports)
            self.assertEqual("exported", res_mirror["action"])
            for rel in ("runtime/secret", "runtime/local.json",
                        "runtime/source_meta.json", "runtime/ipq.json",
                        "configs/sources.json",
                        "configs/history/.prune-state.json",
                        "runtime/legacy-export-manifest.json"):
                full = os.path.join(mirror_root, *rel.split("/"))
                self.assertTrue(os.path.isfile(full), rel)
            with open(mirror.history_prune_state_path, "rb") as fh:
                mirror_prune = fh.read()
            with open(paths.history_prune_state_path, "rb") as fh:
                self.assertEqual(fh.read(), mirror_prune)
            self.assertEqual(0o600, stat.S_IMODE(
                os.stat(mirror.secret_path).st_mode))
            mirror_manifest = self.read_json(mirror.manifest_path)
            self.assertIn("configs/history/.prune-state.json",
                          mirror_manifest["files"])


class TestRollbackDetection(StoreTestBase):
    def _migrated(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        return paths

    def test_normal_pending_missing_extra_and_manifest_fail_closed(self):
        paths = self._migrated()
        with StateStore(paths) as store:
            self.assertEqual("normal", detect_rollback(
                paths, store, now=1700002000.0)["action"])
        # pending 优先于 rollback 检测
        with StateStore(paths) as store:
            store.mark_export_dirty("pending", ts=1700002000.0)
            with open(paths.settings_path, encoding="utf-8") as fh:
                data = json.load(fh)
            data["max_ms"] = 333
            self.write(paths.settings_path, json.dumps(data))
            self.assertEqual("retry_export", detect_rollback(
                paths, store, now=1700002100.0)["action"])
            step = startup_step(paths, now=1700002200.0)
            self.assertEqual("export_retried", step["action"])
            self.assertEqual("normal", step["detection"]["action"])
            self.assertFalse(StoreRepositories(store).export_state.get_state()[
                "pending"])
            with open(paths.settings_path, encoding="utf-8") as fh:
                self.assertEqual(1200, json.load(fh)["max_ms"],
                                 "pending 重试导出应覆盖旧镜像写入")
        # 缺失 -> 诊断，不删 DB 行/不清空
        missing_paths = self._migrated()
        os.unlink(missing_paths.last_delays_path)
        with StateStore(missing_paths) as store:
            decision = detect_rollback(missing_paths, store, now=1700002000.0)
            self.assertEqual("report_missing", decision["action"])
            self.assertIn("runtime/last_delays.json", decision["missing"])
            delays, _ts = StoreRepositories(store).delays.get_last_delays()
            self.assertEqual({"n1": 120, "n2": "x", "n3": 80}, delays)
        # 多出文件 -> 诊断，不自动删除
        extra_root = self.new_root()
        extra_paths = StatePaths(extra_root)
        self.write(extra_paths.settings_path, json.dumps({"max_ms": 1200}))
        self.write(extra_paths.secret_path, SECRET)
        migrate_legacy_state(extra_paths, now=1700001000.0)
        self.assertFalse(os.path.exists(extra_paths.ipq_path))
        self.write(extra_paths.ipq_path, json.dumps({
            "nodes": {}, "ips": {}, "node_ip": {}}))
        with StateStore(extra_paths) as store:
            decision = detect_rollback(extra_paths, store, now=1700002000.0)
            self.assertEqual("report_extra", decision["action"])
            self.assertIn("runtime/ipq.json", decision["extra"])
        self.assertTrue(os.path.exists(extra_paths.ipq_path))
        # manifest 缺失/损坏/更新版本 -> fail-closed
        for case in ("missing", "invalid", "newer", "newer_manifest"):
            with self.subTest(manifest=case):
                p = self._migrated()
                if case == "missing":
                    os.unlink(p.manifest_path)
                elif case == "invalid":
                    self.write(p.manifest_path, "{broken")
                elif case == "newer":
                    manifest = self.read_json(p.manifest_path)
                    manifest["schema_version"] = SCHEMA_VERSION + 1
                    self.write(p.manifest_path, json.dumps(manifest))
                else:
                    manifest = self.read_json(p.manifest_path)
                    manifest["manifest_version"] = MANIFEST_VERSION + 1
                    self.write(p.manifest_path, json.dumps(manifest))
                with StateStore(p) as store:
                    action = detect_rollback(p, store, now=1700002000.0)[
                        "action"]
                self.assertEqual({
                    "missing": "manifest_missing",
                    "invalid": "manifest_invalid",
                    "newer": "manifest_downgrade",
                    "newer_manifest": "manifest_downgrade",
                }[case], action)

    def test_rollback_recovery_reimports_modified_legacy_and_backs_up_db(self):
        paths = self._migrated()
        data = self.read_json(paths.settings_path)
        data["max_ms"] = 777
        self.write(paths.settings_path, json.dumps(data))
        with StateStore(paths) as store:
            decision = detect_rollback(paths, store, now=1700002000.0)
            self.assertEqual("rollback_detected", decision["action"])
            self.assertIn("runtime/settings.json", decision["modified"])
            self.assertEqual("reimport_from_legacy",
                             decision["recommendation"])
            self.assertTrue(decision["requires_backup"])
        res = recover_after_rollback(paths, now=1700002100.0)
        self.assertEqual("rollback_recovered", res["action"])
        self.assertTrue(os.path.isfile(res["db_backup"]))
        self.assertEqual(0o600,
                         stat.S_IMODE(os.stat(res["db_backup"]).st_mode))
        backup_conn = sqlite3.connect(res["db_backup"])
        try:
            row = backup_conn.execute(
                "SELECT value_json FROM settings WHERE key='max_ms'"
            ).fetchone()
            self.assertEqual(1200, json.loads(row[0]),
                             "恢复前 DB 备份要留下旧权威")
        finally:
            backup_conn.close()
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual(777, repos.settings.get_effective()["max_ms"])
            kinds = [e["kind"] for e in repos.events.list_recent(100)]
            self.assertIn("rollback_recovered", kinds)
            self.assertFalse(repos.export_state.get_state()["pending"])
            self.assertEqual("normal", detect_rollback(
                paths, store, now=1700002200.0)["action"])
        manifest = self.read_json(paths.manifest_path)
        self.assertEqual(sha256_file(paths.settings_path),
                         manifest["files"]["runtime/settings.json"]["sha256"])

    def test_rollback_recovery_fail_closed_on_corrupt_legacy_file(self):
        paths = self._migrated()
        self.write(paths.local_path, '{"uuid": "%s", "path": "/ws-' % UUID)
        with StateStore(paths) as store:
            decision = detect_rollback(paths, store, now=1700002000.0)
            self.assertEqual("rollback_detected", decision["action"])
            self.assertIn("runtime/local.json", decision["modified"])
        manifest_before = sha256_file(paths.manifest_path)
        with self.assertRaises(RollbackRecoveryError):
            recover_after_rollback(paths, now=1700002100.0)
        self.assertEqual(manifest_before, sha256_file(paths.manifest_path))
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            ident = repos.local.get_identity()
            self.assertEqual(UUID, ident["uuid"],
                             "严格恢复失败时旧 DB 身份不能被改掉")
            self.assertEqual(1200, repos.settings.get_effective()["max_ms"])


class TestRepositoriesAuditAndNormalize(StoreTestBase):
    def test_events_decisions_append_redaction_and_retention(self):
        paths = StatePaths(self.new_root())
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            sensitive = {
                "secret": "s3cr3t-value",
                "ipq_ipapi_key": "api-key-value",
                "cf_base": "cf.example.com",
                "host": "panel.example.com",
                "controller": "127.0.0.1:9090",
                "url": "https://user:pass@example.invalid/sub?token=abc",
                "nested": {"secret": "nested-secret", "ok": "keep-me"},
            }
            repos.events.append("test", sensitive, ts=100.0)
            repos.decisions.append("policy", "entry-1", sensitive,
                                   reason="because", ts=100.0)
            events = repos.events.list_recent(10)
            decisions = repos.decisions.list_recent(10)
            blob = json.dumps(events + decisions, ensure_ascii=False)
            for leaked in ("s3cr3t-value", "api-key-value", "cf.example.com",
                           "panel.example.com", "127.0.0.1:9090",
                           "user:pass", "token=abc", "nested-secret"):
                self.assertNotIn(leaked, blob)
            self.assertIn("keep-me", blob)
            self.assertIn("[redacted]", blob)
            for i, ts in enumerate((100.0, 950.0, 960.0, 970.0, 980.0)):
                repos.events.append("bulk", {"i": i}, ts=ts)
            res = repos.events.prune(now=1000.0, max_age_s=100.0,
                                     max_rows=2)
            self.assertGreaterEqual(res["deleted"], 3)
            remaining = repos.events.list_recent(100)
            self.assertEqual(2, len(remaining))
            self.assertEqual([970.0, 980.0],
                             [e["ts"] for e in reversed(remaining)])
            for i, ts in enumerate((950.0, 960.0, 970.0, 980.0, 990.0)):
                repos.decisions.append("bulk", f"s{i}", {"i": i}, ts=ts)
            res_d = repos.decisions.prune(now=1000.0, max_age_s=100.0,
                                          max_rows=2)
            self.assertGreaterEqual(res_d["deleted"], 3)
            self.assertEqual(2, len(repos.decisions.list_recent(100)))

    def test_normalize_helpers_strict_country_bindings_and_ipq_constants(self):
        self.assertEqual(1, SCHEMA_VERSION)
        self.assertEqual(172800, IPQ_TTL)
        self.assertEqual(21600, NODE_IP_TTL)
        self.assertEqual({"JP": 20501}, clean_country_bindings(
            {"JP": 20501, "bad": 1, "US": 99999}, (20000, 20999)))
        with self.assertRaises(ValueError):
            clean_country_bindings({"bad": 22001}, (20000, 20999),
                                   strict=True)
        with self.assertRaises(ValueError):
            clean_country_bindings({"JP": 22001, "US": 22001},
                                   (20000, 20999), strict=True)
        self.assertEqual({"max_ms": 500}, normalize_settings(
            {"max_ms": 500, "nope": 1}))
        self.assertIsNone(normalize_local({"uuid": "", "path": "/x"}))
        self.assertEqual(["a"], normalize_port_entries({"entries": [
            {"port": 22001, "members": ["a"]}]})[0]["members"])
        self.assertEqual({"t": {"via": "v"}},
                         normalize_node_chains({"t": "v"}))
        self.assertEqual({"a": 1, "b": "x"},
                         normalize_last_delays({"a": 1, "b": "x",
                                                "c": True})[0])
        meta = normalize_source_meta({
            "name": "x", "imported_at": IMPORTED_AT})
        self.assertEqual("record", meta["ts_source"])
        self.assertEqual(IMPORTED_AT, meta["imported_at"])
        self.assertIsNotNone(meta["imported_ts"])
        sources = normalize_sources([{"id": "a", "name": "A"}], now=100.0)
        self.assertEqual("", sources[0]["cron"])
        self.assertEqual("never", sources[0]["last_status"])
        ipq = normalize_ipq({
            "nodes": {"n": {"score": 10, "risk": 1}},
            "ips": {"1.1.1.1": {"ts": 1}},
            "node_ip": {"n": {"ip": "1.1.1.1", "ts": 1}},
        })
        self.assertEqual(["ip-api", "ipapi.is"],
                         ipq["nodes"]["n"]["sources"])
        self.assertEqual(2, ipq["nodes"]["n"]["score_parts"])

    def test_probe_samples_and_policy_state_repositories(self):
        paths = StatePaths(self.new_root())
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            for i in range(5):
                repos.probe_samples.append("n1", ts=100.0 + i, delay_ms=10 + i)
            self.assertEqual(5, len(repos.probe_samples.samples("n1")))
            res = repos.probe_samples.prune(now=200.0, keep_per_node=2,
                                            max_age_s=50.0, max_total=100)
            self.assertGreaterEqual(res["deleted"], 2)
            self.assertLessEqual(len(repos.probe_samples.samples("n1")), 2)
            repos.policy.set_effective(22001, ["a", "b"], note="n", ts=100.0)
            self.assertEqual(["a", "b"], repos.policy.get_effective(22001)[
                "effective_members"])


def _startup_worker(root, barrier, queue, idx):
    paths = StatePaths(root)
    try:
        barrier.wait(timeout=10)
        res = startup_step(paths, now=1700001000.0 + idx * 0.001)
        queue.put(("ok", idx, res.get("action")))
    except BaseException as exc:  # noqa: BLE001 - 把子进程异常带回父进程断言
        queue.put(("err", idx, type(exc).__name__, str(exc)))


class CheckRegressionTests(StoreTestBase):
    """独立检查报告 2 个 BLOCKER + 3 个 MAJOR + MINOR 的负例回归。"""

    def _corrupt(self, paths, payload=b"garbage-not-sqlite"):
        self.write(paths.state_db_path, payload, mode=0o600)

    def test_damaged_db_fail_closed_persists_across_restarts_with_legacy(self):
        paths = self.make_full_fixture()
        root = paths.root
        migrate_legacy_state(paths, now=1700001000.0)
        before = {
            paths.settings_path: self.read_bytes(paths.settings_path),
            paths.local_path: self.read_bytes(paths.local_path),
            paths.secret_path: self.read_bytes(paths.secret_path),
        }
        self._corrupt(paths)
        with self.assertRaises(StoreCorruptionError):
            startup_step(paths, now=1700002000.0)
        broken = self.find_broken(root, "state.sqlite3")
        self.assertTrue(broken)
        broken_bytes = {os.path.basename(p): self.read_bytes(p)
                        for p in broken}
        self.assertFalse(os.path.exists(paths.state_db_path))
        with self.assertRaises(StoreCorruptionError):
            startup_step(paths, now=1700002100.0)
        self.assertFalse(os.path.exists(paths.state_db_path),
                         "第二次启动不得静默重导/重建 DB")
        self.assertEqual(broken_bytes, {
            os.path.basename(p): self.read_bytes(p)
            for p in self.find_broken(root, "state.sqlite3")})
        self.assertEqual(before[paths.settings_path],
                         self.read_bytes(paths.settings_path))
        self.assertEqual(before[paths.local_path],
                         self.read_bytes(paths.local_path))
        self.assertEqual(before[paths.secret_path],
                         self.read_bytes(paths.secret_path))
        with self.assertRaises(StoreCorruptionError):
            StateStore(paths)

    def test_damaged_db_fail_closed_persists_without_legacy(self):
        paths = StatePaths(self.new_root())
        self.assertEqual("initialized", startup_step(
            paths, now=1700001000.0)["action"])
        self._corrupt(paths)
        with self.assertRaises(StoreCorruptionError):
            startup_step(paths, now=1700002000.0)
        broken = self.find_broken(paths.root, "state.sqlite3")
        self.assertTrue(broken)
        with self.assertRaises(StoreCorruptionError):
            startup_step(paths, now=1700002100.0)
        self.assertFalse(os.path.exists(paths.state_db_path))
        with self.assertRaises(StoreCorruptionError):
            StateStore(paths)
        self.assertEqual(len(broken), len(
            self.find_broken(paths.root, "state.sqlite3")))

    def test_damaged_db_variants_fail_closed_after_first_quarantine(self):
        variants = (
            ("zero", b""),
            ("garbage", b"not a sqlite file"),
        )
        for name, payload in variants:
            with self.subTest(variant=name):
                paths = StatePaths(self.new_root())
                self._corrupt(paths, payload)
                with self.assertRaises(StoreCorruptionError):
                    startup_step(paths, now=1700001000.0)
                with self.assertRaises(StoreCorruptionError):
                    startup_step(paths, now=1700001001.0)
                self.assertFalse(os.path.exists(paths.state_db_path))
        with self.subTest(variant="half_written"):
            paths = StatePaths(self.new_root())
            with StateStore(paths) as store:
                store.set_meta("x", "y", ts=1700000000.0)
            with open(paths.state_db_path, "rb") as fh:
                raw = fh.read()
            self._corrupt(paths, raw[:max(100, len(raw) // 4)])
            with self.assertRaises(StoreCorruptionError):
                startup_step(paths, now=1700001000.0)
            with self.assertRaises(StoreCorruptionError):
                startup_step(paths, now=1700001001.0)
            self.assertFalse(os.path.exists(paths.state_db_path))
        with self.subTest(variant="bad_schema_migrations"):
            paths = StatePaths(self.new_root())
            self.write(paths.state_db_path, b"", mode=0o600)
            conn = sqlite3.connect(paths.state_db_path)
            try:
                conn.execute(
                    "CREATE TABLE schema_migrations(bad INTEGER)")
                conn.execute("INSERT INTO schema_migrations VALUES (1)")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(StoreCorruptionError):
                startup_step(paths, now=1700001000.0)
            with self.assertRaises(StoreCorruptionError):
                startup_step(paths, now=1700001001.0)
            self.assertFalse(os.path.exists(paths.state_db_path))

    def test_explicit_restore_recovers_from_quarantined_db(self):
        paths = self.make_full_fixture()
        root = paths.root
        migrate_legacy_state(paths, now=1700001000.0)
        backup = os.path.join(self.new_root(), "state.backup.sqlite3")
        backup_database(paths.state_db_path, backup, now=1700001100.0)
        self._corrupt(paths)
        with self.assertRaises(StoreCorruptionError):
            startup_step(paths, now=1700002000.0)
        with self.assertRaises(StoreCorruptionError):
            startup_step(paths, now=1700002001.0)
        restore_database(backup, paths.state_db_path, now=1700003000.0)
        self.assertTrue(os.path.isfile(paths.state_db_path))
        self.assertFalse(self.find_broken(root, "state.sqlite3"))
        step = startup_step(paths, now=1700003100.0)
        self.assertNotEqual("normal", step["action"])
        self.assertEqual("normal", startup_step(
            paths, now=1700003200.0)["action"])

    def test_config_ports_conf_production_range_preserves_bindings(self):
        paths = StatePaths(self.new_root())
        self.write(os.path.join(paths.configs_dir, "ports.conf"),
                   "range = 22000-22999\n")
        self.write(paths.settings_path, json.dumps({
            "country_bindings": {"JP": 22501, "US": 23001, "DE": 20501},
            "country_zones": 1,
        }))
        res = migrate_legacy_state(paths, now=1700001000.0)
        self.assertTrue(res["migrated"])
        self.assertEqual({"JP": 22501}, self.read_json(
            paths.settings_path)["country_bindings"])
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            self.assertEqual({"JP": 22501},
                             repos.settings.get_all()["country_bindings"])
            events = repos.events.list_recent(100)
        self.assertTrue(any(e["kind"] == "legacy_setting_binding_dropped"
                            for e in events),
                        "越界旧绑定不能静默丢弃")

    def test_env_and_config_port_range_priority_and_repository_roundtrip(self):
        env = {"MPOOL_PORT_RANGE": "22000-22999"}
        with mock.patch.dict(os.environ, env, clear=False):
            paths = StatePaths(self.new_root())
            self.write(paths.settings_path, json.dumps({
                "country_bindings": {"JP": 22501, "US": 23001},
            }))
            migrate_legacy_state(paths, now=1700001000.0)
            with StateStore(paths) as store:
                repos = StoreRepositories(store)
                self.assertEqual({"JP": 22501}, repos.settings.get_all()[
                    "country_bindings"])
                repos.settings.set_many(
                    {"country_bindings": {"JP": 22501}}, ts=1700001100.0)
                repos.settings.replace_all(
                    {"country_bindings": {"JP": 22501}}, ts=1700001200.0)
                with self.assertRaises(ValueError):
                    repos.settings.set_many(
                        {"country_bindings": {"US": 23001}},
                        ts=1700001300.0)
                self.assertEqual({"JP": 22501},
                                 repos.settings.get_effective()[
                                     "country_bindings"])
                store.mark_export_dirty("bindings", ts=1700001400.0)
                export_legacy_state(paths, store, now=1700001500.0)
            self.assertEqual({"JP": 22501}, self.read_json(
                paths.settings_path)["country_bindings"])
        paths2 = StatePaths(self.new_root())
        self.write(os.path.join(paths2.configs_dir, "ports.conf"),
                   "range = 22000-22999\n")
        self.write(paths2.settings_path, json.dumps({
            "country_bindings": {"JP": 22501}}))
        with mock.patch.dict(os.environ, {"MPOOL_PORT_RANGE": "20000-20999"}):
            migrate_legacy_state(paths2, now=1700001000.0)
        self.assertEqual({"JP": 22501}, self.read_json(
            paths2.settings_path)["country_bindings"])

    def test_pending_retry_preserves_local_ports_after_export_failure(self):
        paths = StatePaths(self.new_root())
        self.write(paths.local_path, json.dumps({
            "uuid": UUID, "path": LOCAL_PATH,
            "mixed_port": 21001, "vless_port": 21002, "cfws_port": 21003,
            "cf_base": CF_BASE,
        }))
        with mock.patch(
                "mihomo_pool.adapters.store.legacy_import.export_legacy_state",
                side_effect=RuntimeError("initial export failed")):
            with self.assertRaises(RuntimeError):
                migrate_legacy_state(paths, now=1700001000.0)
        step = startup_step(paths, now=1700001100.0)
        self.assertEqual("export_retried", step["action"])
        local = self.read_json(paths.local_path)
        self.assertEqual((21001, 21002, 21003), (
            local["mixed_port"], local["vless_port"], local["cfws_port"]))
        manifest = self.read_json(paths.manifest_path)
        entry = manifest["files"]["runtime/local.json"]
        self.assertEqual(sha256_file(paths.local_path), entry["sha256"])

    def test_pending_retry_preserves_ports_after_manifest_failure(self):
        paths = StatePaths(self.new_root())
        self.write(paths.local_path, json.dumps({
            "uuid": UUID, "path": LOCAL_PATH,
            "mixed_port": 21001, "vless_port": 21002, "cfws_port": 21003,
            "cf_base": CF_BASE,
        }))
        real_write = atomic_mod.atomic_write_bytes

        def fail_manifest(path, data, **kwargs):
            if os.path.basename(path) == "legacy-export-manifest.json":
                raise OSError("manifest write failed")
            return real_write(path, data, **kwargs)

        with mock.patch.object(atomic_mod, "atomic_write_bytes",
                               side_effect=fail_manifest):
            with self.assertRaises(ExportError):
                migrate_legacy_state(paths, now=1700001000.0)
        step = startup_step(paths, now=1700001100.0)
        self.assertEqual("export_retried", step["action"])
        local = self.read_json(paths.local_path)
        self.assertEqual((21001, 21002, 21003), (
            local["mixed_port"], local["vless_port"], local["cfws_port"]))
        manifest = self.read_json(paths.manifest_path)
        self.assertEqual(sha256_file(paths.local_path),
                         manifest["files"]["runtime/local.json"]["sha256"])

    def test_restore_old_backup_aligns_files_and_generation_monotonic(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        old_backup = os.path.join(self.new_root(), "old.sqlite3")
        backup_database(paths.state_db_path, old_backup, now=1700001100.0)
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            repos.settings.set_many({"max_ms": 4321}, ts=1700001200.0)
            store.mark_export_dirty("max_ms_change", ts=1700001200.0)
            res = export_legacy_state(paths, store, now=1700001300.0)
            self.assertEqual(2, res["generation"])
        self.assertEqual(4321, self.read_json(paths.settings_path)["max_ms"])
        restore_database(old_backup, paths.state_db_path, now=1700001400.0)
        with StateStore(paths) as store:
            self.assertEqual(1200, StoreRepositories(store).settings.get_all()[
                "max_ms"])
            decision = detect_rollback(paths, store, now=1700001500.0)
            self.assertNotEqual("normal", decision["action"])
        step = startup_step(paths, now=1700001600.0)
        self.assertNotEqual("normal", step["action"])
        self.assertEqual(1200, self.read_json(paths.settings_path)["max_ms"])
        manifest = self.read_json(paths.manifest_path)
        self.assertGreater(manifest["export_generation"], 2)
        with StateStore(paths) as store:
            gen = store.mark_export_dirty("after_restore", ts=1700001700.0)
            self.assertGreater(gen, manifest["export_generation"])

    def test_export_force_reexports_without_pending_monotonic(self):
        paths = self.make_full_fixture()
        migrate_legacy_state(paths, now=1700001000.0)
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            repos.settings.set_many({"max_ms": 777}, ts=1700001100.0)
            res = export_legacy_state(paths, store, now=1700001200.0,
                                      force=True)
            self.assertEqual("exported", res["action"])
            self.assertGreater(res["generation"], 1)
            self.assertEqual(777, self.read_json(paths.settings_path)["max_ms"])
            manifest = self.read_json(paths.manifest_path)
            self.assertEqual(res["generation"],
                             manifest["export_generation"])
            res2 = export_legacy_state(paths, store, now=1700001300.0,
                                       force=True)
            self.assertGreater(res2["generation"], res["generation"])

    def test_concurrent_process_startup_is_safe(self):
        root = self.new_root()
        paths = StatePaths(root)
        self.write(paths.settings_path, json.dumps({"max_ms": 1200}))
        self.write(paths.local_path, json.dumps({
            "uuid": UUID, "path": LOCAL_PATH,
            "mixed_port": 21001, "vless_port": 21002, "cfws_port": 21003,
            "cf_base": CF_BASE,
        }))
        self.write(paths.secret_path, SECRET)
        entries = [{"port": 20000 + i, "name": "n%d" % i,
                    "mode": "random", "members": ["n%d" % i]}
                   for i in range(300)]
        self.write(paths.port_entries_path,
                   json.dumps({"entries": entries}))
        ctx = multiprocessing.get_context("fork")
        barrier = ctx.Barrier(2)
        queue = ctx.Queue()
        procs = [ctx.Process(target=_startup_worker,
                             args=(root, barrier, queue, i))
                 for i in range(2)]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(20)
            if proc.is_alive():
                proc.terminate()
                proc.join()
                self.fail("启动进程超时")
        results = [queue.get(timeout=5) for _ in procs]
        self.assertFalse([r for r in results if r[0] == "err"], results)
        self.assertEqual(1, [r[2] for r in results].count("migrated"))
        self.assertIn("normal", [r[2] for r in results])
        with StateStore(paths) as store:
            self.assertEqual(1, StoreRepositories(store).export_state
                             .get_state()["generation"])
        self.assertTrue(os.path.isfile(paths.manifest_path))
        leftovers = [name for name in os.listdir(paths.runtime_dir)
                     if name.startswith("state.sqlite3.tmp")]
        self.assertEqual([], leftovers)

    def test_malformed_valid_json_sources_ipq_normalize_and_doc_path(self):
        paths = StatePaths(self.new_root())
        self.write(os.path.join(paths.sources_dir, "main.yaml"),
                   "proxies: []\n")
        self.write(paths.sources_index_path, json.dumps([
            {"id": "main", "name": "Main", "url": None, "order": "0",
             "next_run": "bad", "cron": "bad cron",
             "last_status": "weird", "last_diff": "x"},
            {"id": "main", "name": "Duplicate"},
        ]))
        self.write(paths.ipq_path, json.dumps({
            "nodes": {"n": {"score": 1}},
            "ips": {"1.1.1.1": {"ts": 1}},
            "node_ip": {
                "n1": {"ip": 123},
                "n2": {"ip": "4.4.4.4", "ts": True},
                "n3": {"ip": "5.5.5.5", "ts": "1700"},
                "n4": {"ts": 1},
            },
        }))
        res = migrate_legacy_state(paths, now=1700001000.0)
        self.assertTrue(res["migrated"])
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            sources = repos.sources.list_sources()
            self.assertEqual(1, len(sources))
            self.assertEqual("configs/sources/main.yaml",
                             sources[0]["doc_path"])
            self.assertIsNone(sources[0]["next_run"])
            # 合法 JSON 但坏类型的可选字段按缺失处理（不写 NULL、不编 0）
            self.assertNotIn("url", sources[0])
            self.assertNotIn("order", sources[0])
            self.assertEqual("Main", sources[0]["name"])
            ipq = repos.ipq.load()
            self.assertEqual({"n1": {"ip": "123"},
                              "n2": {"ip": "4.4.4.4"},
                              "n3": {"ip": "5.5.5.5"}},
                             ipq["node_ip"])
        exported = self.read_json(paths.sources_index_path)
        self.assertEqual(1, len(exported))
        self.assertEqual("configs/sources/main.yaml", exported[0]["doc_path"])

    def test_unusable_source_meta_quarantined_and_next_start_normal(self):
        for payload in ('{"name":"x"}', "[]", '"hello"'):
            with self.subTest(payload=payload):
                paths = StatePaths(self.new_root())
                self.write(paths.source_meta_path, payload)
                res = migrate_legacy_state(paths, now=1700001000.0)
                self.assertEqual(1, len(res["state_errors"]))
                self.assertEqual("source_meta.json",
                                 res["state_errors"][0]["file"])
                self.assertTrue(self.find_broken(
                    paths.root, "source_meta.json"))
                self.assertFalse(os.path.exists(paths.source_meta_path))
                self.assertEqual("normal", startup_step(
                    paths, now=1700001100.0)["action"])

    def test_secret_trailing_newline_bytes_preserved_including_retry(self):
        paths = StatePaths(self.new_root())
        self.write(paths.local_path, json.dumps({
            "uuid": UUID, "path": LOCAL_PATH,
            "mixed_port": 21001, "vless_port": 21002, "cfws_port": 21003,
            "cf_base": CF_BASE,
        }))
        self.write(paths.secret_path, SECRET + "\n")
        with mock.patch(
                "mihomo_pool.adapters.store.legacy_import.export_legacy_state",
                side_effect=RuntimeError("initial export failed")):
            with self.assertRaises(RuntimeError):
                migrate_legacy_state(paths, now=1700001000.0)
        startup_step(paths, now=1700001100.0)
        self.assertEqual((SECRET + "\n").encode(),
                         self.read_bytes(paths.secret_path))
        with StateStore(paths) as store:
            self.assertEqual(SECRET, StoreRepositories(store).secrets
                             .get_secret())
        manifest = self.read_json(paths.manifest_path)
        self.assertEqual(sha256_file(paths.secret_path),
                         manifest["files"]["runtime/secret"]["sha256"])

    def test_atomic_temp_private_symlink_rejected_evidence_private(self):
        paths = StatePaths(self.new_root())
        target = os.path.join(paths.configs_dir, "sources.json")
        modes = []
        real_replace = os.replace

        def spy_replace(src, dst):
            if os.path.basename(src).startswith(
                    os.path.basename(target) + ".tmp-"):
                modes.append(stat.S_IMODE(os.stat(src).st_mode))
            return real_replace(src, dst)

        with mock.patch.object(atomic_mod.os, "replace",
                               side_effect=spy_replace):
            atomic_mod.atomic_write_bytes(target, b"[]", mode=0o600)
        self.assertEqual([0o600], modes)
        victim = os.path.join(paths.root, "victim.json")
        self.write(victim, b"old", mode=0o644)
        link = os.path.join(paths.runtime_dir, "settings.json")
        os.makedirs(paths.runtime_dir, exist_ok=True)
        os.symlink(victim, link)
        with self.assertRaises(StoreError):
            atomic_mod.atomic_write_bytes(link, b"new", mode=0o600)
        with self.assertRaises(StoreError):
            atomic_mod.write_if_changed_bytes(link, b"old", mode=0o600)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(b"old", self.read_bytes(victim))
        self.assertEqual(0o644, stat.S_IMODE(os.stat(victim).st_mode))
        evidence_src = os.path.join(paths.root, "evidence.bin")
        self.write(evidence_src, b"xyz", mode=0o644)
        kept = atomic_mod.quarantine_file(evidence_src, 1700000000)
        self.assertTrue(kept)
        kept_path = os.path.join(paths.root, kept)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(kept_path).st_mode))

    def test_audit_redacts_free_text_actor_reason_and_string_payload(self):
        paths = StatePaths(self.new_root())
        ipq_key = "ipq-secret-key-123"
        token_url = "https://example.invalid/sub?token=tok-secret-999"
        with StateStore(paths) as store:
            repos = StoreRepositories(store)
            repos.secrets.set_secret(SECRET, ts=100.0)
            repos.settings.set_many({"ipq_ipapi_key": ipq_key}, ts=100.0)
            repos.local.set_identity(UUID, LOCAL_PATH, CF_BASE, ts=100.0)
            repos.sources.replace_sources(
                [{"id": "s1", "url": token_url}], ts=100.0)
            repos.events.append(
                "probe", "token=tok-secret-999 secret=" + SECRET,
                actor="caller " + SECRET, ts=200.0)
            repos.events.append(
                "probe2", {"detail": "fetch %s with %s" % (token_url, SECRET),
                           "nested": {"why": "secret=" + SECRET}},
                ts=201.0)
            repos.decisions.append(
                "choose", subject="subject " + SECRET,
                payload="string " + token_url,
                reason="failed url %s key=%s" % (token_url, ipq_key),
                ts=202.0)
            blob = json.dumps({
                "events": repos.events.list_recent(20),
                "decisions": repos.decisions.list_recent(20),
            }, ensure_ascii=False)
        for leak in (SECRET, ipq_key, "tok-secret-999"):
            self.assertNotIn(leak, blob)
        self.assertIn("[redacted]", blob)

    def test_invalid_cron_clears_next_run_valid_snapshot_kept(self):
        bad = normalize_sources([{
            "id": "bad", "cron": "not a cron", "next_run": 123,
        }])[0]
        self.assertEqual("not a cron", bad["cron"])
        self.assertIsNone(bad["next_run"])
        good = normalize_sources([{
            "id": "good", "cron": "0 3 * * *", "next_run": 999,
        }])[0]
        self.assertEqual("0 3 * * *", good["cron"])
        self.assertEqual(999, good["next_run"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
