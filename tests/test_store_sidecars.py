"""M2-1 侧车（-wal/-shm）一致性、锁与边界用例（独立复检 W1 及其余缺口）。

所有用例只碰 tempfile 独立根；不读主检出真实 runtime/。
"""
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest

from mihomo_pool.adapters.store import (
    DEFAULT_LOCAL_PORTS,
    PortRangeConfigError,
    StatePaths,
    StateStore,
    StoreBusyError,
    StoreCorruptionError,
    StoreError,
    detect_rollback,
    initialize_empty_state,
    migrate_legacy_state,
    restore_database,
    sidecar_report,
    startup_step,
)
from mihomo_pool.adapters.store.lock import startup_lock

UUID = "11111111-2222-3333-4444-555555555555"
LOCAL_PATH = "/ws-sidecar0001"
CUSTOM_PORTS = (21001, 21002, 21003)


class SidecarTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.join(self._tmp.name, "root")
        os.makedirs(os.path.join(self.root, "runtime"), exist_ok=True)
        self.paths = StatePaths(self.root)

    # ---- fixture -----------------------------------------------------
    def write_legacy(self, ports=None, ports_conf=None):
        paths = self.paths
        local = {"uuid": UUID, "path": LOCAL_PATH, "cf_base": ""}
        if ports:
            local["mixed_port"], local["vless_port"], local["cfws_port"] = ports
        self._write(paths.relative("runtime/local.json"), json.dumps(local))
        self._write(paths.relative("runtime/secret"),
                    "b" * 32 + "\n")
        if ports_conf:
            self._write(paths.relative("configs/ports.conf"),
                        "range = %d-%d\n" % ports_conf)
        return paths

    @staticmethod
    def _write(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def migrate(self, ports=None, ports_conf=None, now=1700000000.0):
        self.write_legacy(ports=ports, ports_conf=ports_conf)
        return migrate_legacy_state(self.paths, now=now)

    # ---- crash simulation -------------------------------------------
    def crash_copy(self, src_paths, dst_root):
        """把「连接还开着、WAL 里已有已提交事务」的库整棵复制成另一份。"""
        if os.path.isdir(dst_root):
            shutil.rmtree(dst_root)
        shutil.copytree(src_paths.root, dst_root)
        return StatePaths(dst_root)

    def broken_evidence(self, paths=None):
        paths = paths or self.paths
        directory = os.path.dirname(paths.state_db_path)
        base = os.path.basename(paths.state_db_path)
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            return []
        return [n for n in names
                if n.startswith((base + ".broken-",
                                 base + "-wal.broken-",
                                 base + "-shm.broken-"))]


class TestSidecarValidation(SidecarTestBase):
    def test_uncheckpointed_wal_is_valid_and_recovers_committed_rows(self):
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        store = StateStore(self.paths)
        self.addCleanup(store.close)
        store.set_meta("crash_marker", "committed-in-wal",
                       ts=1700000100.0)
        wal = self.paths.state_db_path + "-wal"
        self.assertGreater(os.path.getsize(wal), 32)
        report = sidecar_report(self.paths.state_db_path)
        self.assertEqual("valid", report["wal"]["status"], report)
        self.assertGreaterEqual(report["wal"]["committed"], 1, report)
        self.assertEqual("valid", report["shm"]["status"], report)
        self.assertEqual([], report["problems"])

        dst = self.crash_copy(self.paths, os.path.join(self._tmp.name, "dst"))
        store.close()

        res = startup_step(dst, now=1700000200.0)
        self.assertEqual("normal", res["action"], res)
        with StateStore(dst) as reopened:
            self.assertEqual("committed-in-wal", reopened.get_meta("crash_marker"))
        self.assertEqual([], self.broken_evidence(dst))

    def test_valid_wal_without_shm_still_recovers(self):
        self.migrate(ports=CUSTOM_PORTS)
        store = StateStore(self.paths)
        store.set_meta("crash_marker", "no-shm", ts=1700000100.0)
        dst = self.crash_copy(self.paths, os.path.join(self._tmp.name, "dst"))
        store.close()
        os.unlink(dst.state_db_path + "-shm")
        res = startup_step(dst, now=1700000200.0)
        self.assertEqual("normal", res["action"], res)
        with StateStore(dst) as reopened:
            self.assertEqual("no-shm", reopened.get_meta("crash_marker"))

    def test_garbage_wal_fails_closed_and_quarantines_sidecars(self):
        self.migrate()
        with open(self.paths.state_db_path, "rb") as fh:
            db_bytes = fh.read()
        garbage = b"this is not a write-ahead log"
        for suffix, data in (("-wal", garbage), ("-shm", b"junk" * 40)):
            with open(self.paths.state_db_path + suffix, "wb") as fh:
                fh.write(data)

        for attempt in range(2):
            with self.assertRaises(StoreCorruptionError, msg="startup #%d" % attempt):
                startup_step(self.paths, now=1700000200.0)
            with self.assertRaises(StoreCorruptionError):
                StateStore(self.paths)
        evidence = self.broken_evidence()
        self.assertTrue(any("-wal.broken-" in name for name in evidence), evidence)
        self.assertTrue(any("-shm.broken-" in name for name in evidence), evidence)
        # 侧车不能消失：证据里保留原始字节。
        wal_evidence = [n for n in evidence if "-wal.broken-" in n]
        with open(os.path.join(os.path.dirname(self.paths.state_db_path),
                               wal_evidence[0]), "rb") as fh:
            self.assertEqual(garbage, fh.read())
        self.assertFalse(os.path.exists(self.paths.state_db_path))
        self.assertFalse(os.path.exists(self.paths.state_db_path + "-wal"))
        self.assertFalse(os.path.exists(self.paths.state_db_path + "-shm"))
        # 主库原字节也在证据里（旧库不动 / 不覆盖）。
        db_evidence = [n for n in evidence
                       if n.startswith(os.path.basename(self.paths.state_db_path)
                                       + ".broken-")]
        self.assertEqual(1, len(db_evidence), evidence)
        with open(os.path.join(os.path.dirname(self.paths.state_db_path),
                               db_evidence[0]), "rb") as fh:
            self.assertEqual(db_bytes, fh.read())

    def test_truncated_wal_fails_closed(self):
        self.migrate()
        store = StateStore(self.paths)
        store.set_meta("crash_marker", "x", ts=1700000100.0)
        wal = self.paths.state_db_path + "-wal"
        with open(wal, "rb") as fh:
            data = fh.read()
        store.close()  # 复制前先取字节，避免 close 时 checkpoint 掉
        with open(wal, "wb") as fh:
            fh.write(data[:32 + 512])
        self.assertEqual("corrupt", sidecar_report(self.paths.state_db_path)["wal"]["status"])
        with self.assertRaises(StoreCorruptionError):
            startup_step(self.paths, now=1700000200.0)

    def test_corrupted_frame_checksum_fails_closed(self):
        self.migrate()
        store = StateStore(self.paths)
        store.set_meta("crash_marker", "y", ts=1700000100.0)
        dst = self.crash_copy(self.paths, os.path.join(self._tmp.name, "dst"))
        store.close()
        wal = dst.state_db_path + "-wal"
        with open(wal, "rb") as fh:
            data = bytearray(fh.read())
        page = int.from_bytes(data[8:12], "big")
        data[32 + 24 + 100] ^= 0xFF  # 改写第 1 帧页数据
        self.assertEqual(page, 4096)
        with open(wal, "wb") as fh:
            fh.write(bytes(data))
        self.assertEqual("corrupt", sidecar_report(dst.state_db_path)["wal"]["status"])
        with self.assertRaises(StoreCorruptionError):
            startup_step(dst, now=1700000200.0)
        self.assertTrue(any("-wal.broken-" in name
                            for name in self.broken_evidence(dst)))

    def test_garbage_shm_fails_closed(self):
        self.migrate()
        store = StateStore(self.paths)
        store.set_meta("crash_marker", "z", ts=1700000100.0)
        dst = self.crash_copy(self.paths, os.path.join(self._tmp.name, "dst"))
        store.close()
        with open(dst.state_db_path + "-shm", "wb") as fh:
            fh.write(b"\x5a" * 32768)
        report = sidecar_report(dst.state_db_path)
        self.assertEqual("valid", report["wal"]["status"], report)
        self.assertEqual("corrupt", report["shm"]["status"], report)
        with self.assertRaises(StoreCorruptionError):
            startup_step(dst, now=1700000200.0)

    def test_sidecars_without_database_fail_closed(self):
        self.migrate(ports=CUSTOM_PORTS)
        store = StateStore(self.paths)
        store.set_meta("crash_marker", "orphan", ts=1700000100.0)
        dst = self.crash_copy(self.paths, os.path.join(self._tmp.name, "dst"))
        store.close()
        os.unlink(dst.state_db_path)  # 主库没了，侧车还在
        for attempt in range(2):
            with self.assertRaises(StoreCorruptionError, msg="startup #%d" % attempt):
                startup_step(dst, now=1700000200.0)
        self.assertFalse(os.path.exists(dst.state_db_path))
        self.assertTrue(any("-wal.broken-" in name
                            for name in self.broken_evidence(dst)))


class TestLockedAndBoundaryPaths(SidecarTestBase):
    def test_generation_mismatch_is_fail_closed(self):
        self.migrate(ports=CUSTOM_PORTS)
        with StateStore(self.paths) as store:
            decision = detect_rollback(self.paths, store, now=1700000500.0)
            self.assertEqual("normal", decision["action"], decision)
            # 只把 DB 侧 generation 往前推、不写 manifest（模拟在别处恢复/回滚过库）。
            with store.transaction() as conn:
                conn.execute("UPDATE export_state SET generation=generation+2 "
                             "WHERE id=1")
            decision = detect_rollback(self.paths, store, now=1700000600.0)
        self.assertEqual("generation_mismatch", decision["action"], decision)
        self.assertTrue(decision["requires_recovery"], decision)
        self.assertNotEqual(decision["db_generation"],
                            decision["manifest_generation"])

    def test_pending_retry_without_meta_falls_back_to_local_ports(self):
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        local_path = self.paths.relative("runtime/local.json")
        with open(local_path, encoding="utf-8") as fh:
            exported = json.loads(fh.read())
        self.assertEqual(list(CUSTOM_PORTS),
                         [exported["mixed_port"], exported["vless_port"],
                          exported["cfws_port"]])
        with StateStore(self.paths) as store:
            # 模拟「老库/恢复库」没有 meta.local_ports。
            store.set_meta("local_ports", None)
            store.mark_export_dirty("test", ts=1700000300.0)
        res = startup_step(self.paths, now=1700000400.0)
        self.assertEqual("export_retried", res["action"], res)
        with open(local_path, encoding="utf-8") as fh:
            again = json.loads(fh.read())
        self.assertEqual(list(CUSTOM_PORTS),
                         [again["mixed_port"], again["vless_port"],
                          again["cfws_port"]])
        self.assertNotEqual(list(DEFAULT_LOCAL_PORTS),
                            [again["mixed_port"], again["vless_port"],
                             again["cfws_port"]])

    def test_startup_lock_timeout_raises_store_busy_error(self):
        ready = threading.Event()
        release = threading.Event()

        def hold():
            with startup_lock(self.paths, timeout=10.0):
                ready.set()
                release.wait(10.0)

        worker = threading.Thread(target=hold)
        worker.start()
        self.addCleanup(worker.join, 10.0)
        self.assertTrue(ready.wait(5.0))
        try:
            with self.assertRaises(StoreBusyError):
                startup_step(self.paths, now=1700000200.0, lock_timeout=0.2)
        finally:
            release.set()
            worker.join(10.0)
        self.assertEqual("initialized", startup_step(
            self.paths, now=1700000300.0)["action"])

    def test_restore_database_takes_startup_lock(self):
        self.migrate(ports=CUSTOM_PORTS)
        backup = os.path.join(self._tmp.name, "backup.sqlite3")
        from mihomo_pool.adapters.store import backup_database
        backup_database(self.paths.state_db_path, backup, now=1700000300.0)
        ready = threading.Event()
        release = threading.Event()

        def hold():
            with startup_lock(self.paths, timeout=10.0):
                ready.set()
                release.wait(10.0)

        worker = threading.Thread(target=hold)
        worker.start()
        self.addCleanup(worker.join, 10.0)
        self.assertTrue(ready.wait(5.0))
        try:
            with self.assertRaises(StoreBusyError):
                restore_database(backup, self.paths.state_db_path,
                                 now=1700000400.0, lock_timeout=0.2)
        finally:
            release.set()
            worker.join(10.0)
        restore_database(backup, self.paths.state_db_path, now=1700000500.0)

    def test_empty_init_rejects_bad_port_config(self):
        with self.assertRaises(PortRangeConfigError):
            initialize_empty_state(
                self.paths, now=1700000000.0,
                env={"MPOOL_PORT_RANGE": "not-a-range"})
        self.assertFalse(os.path.exists(self.paths.state_db_path))
        with self.assertRaises(PortRangeConfigError):
            startup_step(self.paths, now=1700000000.0,
                         env={"MPOOL_PORT_RANGE": "21001-99"})
        self.assertFalse(os.path.exists(self.paths.state_db_path))

    def test_empty_init_does_not_relabel_existing_database(self):
        self.migrate(ports=CUSTOM_PORTS)
        with StateStore(self.paths) as store:
            self.assertEqual("done", store.get_meta("legacy_import_state"))
            imported_at = store.get_meta("legacy_imported_at")
        res = initialize_empty_state(self.paths, now=1700000300.0)
        self.assertEqual("already_initialized", res["action"], res)
        with StateStore(self.paths) as store:
            self.assertEqual("done", store.get_meta("legacy_import_state"))
            self.assertEqual(imported_at, store.get_meta("legacy_imported_at"))

    def test_symlinked_runtime_dir_and_db_are_rejected_without_chmod(self):
        self.migrate(ports=CUSTOM_PORTS)
        target_db = self.paths.state_db_path
        self.assertEqual(0o600, os.stat(target_db).st_mode & 0o777)

        link_root = os.path.join(self._tmp.name, "linkdir")
        os.makedirs(link_root, exist_ok=True)
        os.symlink(self.paths.runtime_dir, os.path.join(link_root, "runtime"))
        with self.assertRaises(StoreError):
            StateStore(StatePaths(link_root))

        other = os.path.join(self._tmp.name, "dbswitch")
        os.makedirs(os.path.join(other, "runtime"), exist_ok=True)
        os.symlink(target_db, os.path.join(other, "runtime", "state.sqlite3"))
        os.chmod(target_db, 0o644)
        with self.assertRaises(StoreError):
            StateStore(StatePaths(other))
        self.assertEqual(0o644, os.stat(target_db).st_mode & 0o777)

    def test_audit_redacts_key_and_api_key(self):
        self.migrate(ports=CUSTOM_PORTS)
        with StateStore(self.paths) as store:
            from mihomo_pool.adapters.store import StoreRepositories
            repos = StoreRepositories(store)
            repos.events.append(
                "probe_failed", {"key": "k" * 12, "api_key": "j" * 12,
                                 "note": "ok"}, ts=1700000300.0)
            row = store.query_one(
                "SELECT payload_json FROM events WHERE kind='probe_failed'")
        payload = json.loads(row["payload_json"])
        self.assertEqual("[redacted]", payload["key"])
        self.assertEqual("[redacted]", payload["api_key"])
        self.assertEqual("ok", payload["note"])
        self.assertNotIn("k" * 12, row["payload_json"])
        self.assertNotIn("j" * 12, row["payload_json"])

    def test_public_exports_include_busy_and_port_range_errors(self):
        import mihomo_pool.adapters.store as store_api
        for name in ("StoreBusyError", "PortRangeConfigError",
                     "resolve_port_range", "assert_sidecars_healthy",
                     "sidecar_report", "guard_db_files",
                     "assert_no_broken_db_evidence"):
            self.assertIn(name, store_api.__all__, name)
            self.assertTrue(hasattr(store_api, name), name)

    def test_restore_rejects_non_sqlite_backup_with_store_error(self):
        self.migrate(ports=CUSTOM_PORTS)
        bogus = os.path.join(self._tmp.name, "bogus.sqlite3")
        with open(bogus, "wb") as fh:
            fh.write(b"definitely not sqlite")
        with self.assertRaises(StoreError) as ctx:
            restore_database(bogus, self.paths.state_db_path,
                             now=1700000300.0)
        self.assertNotIsInstance(ctx.exception, sqlite3.DatabaseError)


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------
# W1 严格口径：整帧边界截断 / 仅头 / 空 WAL / 尾随未提交帧
# --------------------------------------------------------------------------
WAL_MAGIC = 0x377F0682


def _cksum(data, seed=(0, 0), little=True):
    s0, s1 = seed
    words = len(data) // 4
    vals = [int.from_bytes(data[i * 4:(i + 1) * 4],
                           "little" if little else "big")
            for i in range(words)]
    for i in range(0, words - 1, 2):
        s0 = (s0 + vals[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + vals[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def build_wal(salt, frames, page_size=4096, version=3007000, magic=WAL_MAGIC):
    """按 SQLite 格式合成 WAL；frames = [(page_no, db_size, page_bytes), ...]。"""
    little = (magic & 1) == 0
    header = bytearray(32)
    header[0:4] = magic.to_bytes(4, "big")
    header[4:8] = version.to_bytes(4, "big")
    header[8:12] = page_size.to_bytes(4, "big")
    header[12:16] = (0).to_bytes(4, "big")
    header[16:24] = salt
    seed = _cksum(bytes(header[:24]), (0, 0), little)
    header[24:28] = seed[0].to_bytes(4, "big")
    header[28:32] = seed[1].to_bytes(4, "big")
    out = bytearray(header)
    running = seed
    for page_no, db_size, page in frames:
        fh = bytearray(24)
        fh[0:4] = page_no.to_bytes(4, "big")
        fh[4:8] = db_size.to_bytes(4, "big")
        fh[8:16] = salt
        running = _cksum(bytes(fh[:8]), running, little)
        running = _cksum(page, running, little)
        fh[16:20] = running[0].to_bytes(4, "big")
        fh[20:24] = running[1].to_bytes(4, "big")
        out += fh + page
    return bytes(out), running


def build_shm(salt, mx_frame, pages, frame_cksum, page_size=4096,
              version=3007000, copies=2):
    blk = bytearray(48)
    blk[0:4] = version.to_bytes(4, "little")
    blk[8:12] = (2).to_bytes(4, "little")
    blk[12] = 1
    blk[13] = 0
    blk[14:16] = page_size.to_bytes(2, "little")
    blk[16:20] = mx_frame.to_bytes(4, "little")
    blk[20:24] = pages.to_bytes(4, "little")
    blk[24:28] = frame_cksum[0].to_bytes(4, "little")
    blk[28:32] = frame_cksum[1].to_bytes(4, "little")
    blk[32:40] = salt
    ck = _cksum(bytes(blk[:40]), (0, 0), True)
    blk[40:44] = ck[0].to_bytes(4, "little")
    blk[44:48] = ck[1].to_bytes(4, "little")
    data = bytearray(32768)
    for i in range(copies):
        data[i * 48:(i + 1) * 48] = blk
    return bytes(data)


class TestStrictWalBoundaries(SidecarTestBase):
    """整帧边界/仅头/空 WAL/尾随未提交帧：都必须 fail-closed 并保留证据字节。"""

    PAGE = 4096
    FRAME = 24 + 4096

    def _live_two_frame(self):
        """迁移后写一行：WAL 恰好 2 帧（frame0 未提交、frame1 提交）。"""
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        store = StateStore(self.paths)
        store.set_meta("snap", "committed-row", ts=1700000100.0)
        dst = self.crash_copy(self.paths, os.path.join(self._tmp.name, "dst"))
        store.close()
        with open(dst.state_db_path + "-wal", "rb") as fh:
            wal = fh.read()
        self.assertEqual(self.PAGE, int.from_bytes(wal[8:12], "big"))
        self.assertEqual(2 * self.FRAME + 32, len(wal))
        self.assertEqual("valid", sidecar_report(dst.state_db_path)["wal"]["status"])
        return dst, wal

    def _assert_fail_closed(self, dst, label):
        for attempt in range(2):
            with self.assertRaises(StoreCorruptionError,
                                   msg="%s startup #%d" % (label, attempt)):
                startup_step(dst, now=1700000200.0)
        self.assertTrue(self.broken_evidence(dst),
                        "%s: 没有 .broken 证据" % label)

    def test_frame_boundary_truncation_fails_closed(self):
        dst, wal = self._live_two_frame()
        with open(dst.state_db_path + "-wal", "wb") as fh:
            fh.write(wal[:32 + self.FRAME])  # 恰去掉最后一个提交帧
        self._assert_fail_closed(dst, "整帧边界截断（保留 SHM）")

    def test_frame_boundary_truncation_without_shm_fails_closed(self):
        dst, wal = self._live_two_frame()
        os.unlink(dst.state_db_path + "-shm")
        with open(dst.state_db_path + "-wal", "wb") as fh:
            fh.write(wal[:32 + self.FRAME])
        self._assert_fail_closed(dst, "整帧边界截断（无 SHM）")

    def test_header_only_wal_fails_closed(self):
        dst, wal = self._live_two_frame()
        with open(dst.state_db_path + "-wal", "wb") as fh:
            fh.write(wal[:32])
        report = sidecar_report(dst.state_db_path)
        self.assertEqual("corrupt", report["wal"]["status"], report)
        self.assertIn("没有任何帧", report["wal"]["detail"])
        self._assert_fail_closed(dst, "仅 WAL 头（保留 SHM）")

    def test_header_only_wal_without_shm_fails_closed(self):
        dst, wal = self._live_two_frame()
        os.unlink(dst.state_db_path + "-shm")
        with open(dst.state_db_path + "-wal", "wb") as fh:
            fh.write(wal[:32])
        report = sidecar_report(dst.state_db_path)
        self.assertIn("没有任何帧", report["wal"]["detail"])
        self._assert_fail_closed(dst, "仅 WAL 头（无 SHM）")

    def test_empty_wal_file_fails_closed(self):
        dst, _wal = self._live_two_frame()
        with open(dst.state_db_path + "-wal", "wb"):
            pass
        report = sidecar_report(dst.state_db_path)
        self.assertEqual("corrupt", report["wal"]["status"], report)
        self._assert_fail_closed(dst, "空 WAL（保留 SHM）")

    def test_empty_wal_file_without_shm_fails_closed(self):
        dst, _wal = self._live_two_frame()
        os.unlink(dst.state_db_path + "-shm")
        with open(dst.state_db_path + "-wal", "wb"):
            pass
        self._assert_fail_closed(dst, "空 WAL（无 SHM）")

    def test_trailing_uncommitted_frame_fails_closed(self):
        dst, wal = self._live_two_frame()
        os.unlink(dst.state_db_path + "-shm")
        page = bytes(self.PAGE)
        synthetic, _running = build_wal(
            wal[16:24], [(3, 39, page), (4, 0, page)])  # 尾帧 db_size=0
        with open(dst.state_db_path + "-wal", "wb") as fh:
            fh.write(synthetic)
        report = sidecar_report(dst.state_db_path)
        self.assertEqual("corrupt", report["wal"]["status"], report)
        self.assertIn("尾随未提交帧", report["wal"]["detail"])
        self._assert_fail_closed(dst, "尾随未提交帧")

    def test_partial_trailing_frame_fails_closed(self):
        dst, wal = self._live_two_frame()
        with open(dst.state_db_path + "-wal", "wb") as fh:
            fh.write(wal + b"\x00" * 100)  # 帧区尾部半帧
        report = sidecar_report(dst.state_db_path)
        self.assertEqual("corrupt", report["wal"]["status"], report)
        self.assertIn("整数倍", report["wal"]["detail"])
        self._assert_fail_closed(dst, "帧区尾部半帧")

    def test_wal_page_size_mismatch_with_db_fails_closed(self):
        dst, _wal = self._live_two_frame()
        salt = b"\x11" * 8
        page = bytes(1024)
        data, running = build_wal(salt, [(3, 39, page)], page_size=1024)
        shm = build_shm(salt, 1, 39, running, page_size=1024)
        with open(dst.state_db_path + "-wal", "wb") as fh:
            fh.write(data)
        with open(dst.state_db_path + "-shm", "wb") as fh:
            fh.write(shm)
        report = sidecar_report(dst.state_db_path)
        self.assertEqual([], [p for p in report["problems"]
                              if "索引" in p or "mxFrame" in p], report)
        self.assertTrue(any("页大小" in p for p in report["problems"]), report)
        self._assert_fail_closed(dst, "WAL 与主库页大小不一致")

    def test_two_frame_wal_with_consistent_shm_recovers(self):
        dst, _wal = self._live_two_frame()
        report = sidecar_report(dst.state_db_path)
        self.assertEqual([], report["problems"], report)
        self.assertEqual(2, report["wal"]["frames"])
        self.assertEqual(1, report["wal"]["committed"])
        res = startup_step(dst, now=1700000200.0)
        self.assertEqual("normal", res["action"], res)
        with StateStore(dst) as reopened:
            self.assertEqual("committed-row", reopened.get_meta("snap"))
        self.assertEqual([], self.broken_evidence(dst))

    def test_shm_mxframe_mismatch_fails_closed(self):
        dst, wal = self._live_two_frame()
        shm = build_shm(wal[16:24], 1, 39, (0, 0))  # mxFrame 少一帧
        with open(dst.state_db_path + "-shm", "wb") as fh:
            fh.write(shm)
        report = sidecar_report(dst.state_db_path)
        self.assertEqual("valid", report["wal"]["status"], report)
        self.assertTrue(any("mxFrame" in p for p in report["problems"]), report)
        self._assert_fail_closed(dst, "SHM mxFrame 不一致")

    def test_shm_salt_mismatch_fails_closed(self):
        dst, wal = self._live_two_frame()
        shm = build_shm(b"\x01" * 8, 2, 39, (0, 0))
        with open(dst.state_db_path + "-shm", "wb") as fh:
            fh.write(shm)
        report = sidecar_report(dst.state_db_path)
        self.assertTrue(any("salt" in p for p in report["problems"]), report)
        self._assert_fail_closed(dst, "SHM salt 不一致")

    def test_shm_frame_checksum_mismatch_fails_closed(self):
        dst, wal = self._live_two_frame()
        shm = build_shm(wal[16:24], 2, 39, (123, 456))
        with open(dst.state_db_path + "-shm", "wb") as fh:
            fh.write(shm)
        report = sidecar_report(dst.state_db_path)
        self.assertTrue(any("aFrameCksum" in p for p in report["problems"]), report)
        self._assert_fail_closed(dst, "SHM aFrameCksum 不一致")

    def test_shm_page_count_mismatch_fails_closed(self):
        dst, wal = self._live_two_frame()
        shm = build_shm(wal[16:24], 2, 7, (0, 0))
        with open(dst.state_db_path + "-shm", "wb") as fh:
            fh.write(shm)
        report = sidecar_report(dst.state_db_path)
        self.assertTrue(any("nPage" in p for p in report["problems"]), report)
        self._assert_fail_closed(dst, "SHM nPage 不一致")

    def test_shm_without_wal_fails_closed(self):
        dst, _wal = self._live_two_frame()
        os.unlink(dst.state_db_path + "-wal")  # 只留索引
        report = sidecar_report(dst.state_db_path)
        self.assertTrue(any("WAL" in p for p in report["problems"]), report)
        self._assert_fail_closed(dst, "只有 SHM 没有 WAL")

    def test_all_zero_shm_is_rebuilt_and_wal_still_recovers(self):
        dst, _wal = self._live_two_frame()
        with open(dst.state_db_path + "-shm", "wb") as fh:
            fh.write(bytes(32768))
        report = sidecar_report(dst.state_db_path)
        self.assertEqual("empty", report["shm"]["status"], report)
        self.assertEqual([], report["problems"], report)
        res = startup_step(dst, now=1700000200.0)
        self.assertEqual("normal", res["action"], res)
        with StateStore(dst) as reopened:
            self.assertEqual("committed-row", reopened.get_meta("snap"))


class TestSidecarFieldMutations(unittest.TestCase):
    """逐字段变异：每个校验分支都要能被单独打红（不靠人工探针）。"""

    PAGE = 4096
    SALT = b"\x9b\xf7\x966\x65\x5a\xc6\xb0"

    def setUp(self):
        from mihomo_pool.adapters.store import sidecars
        self.sc = sidecars

    def _wal(self, **kw):
        frames = kw.pop("frames", [(3, 0, bytes(self.PAGE)),
                                   (4, 39, bytes(self.PAGE))])
        salt = kw.pop("salt", self.SALT)
        return build_wal(salt, frames, **kw)

    def test_header_checksum_mutation_is_corrupt(self):
        data, _ = self._wal()
        broken = bytearray(data)
        broken[12] ^= 0xFF  # checkpoint 序号：只影响头校验和
        report = self.sc._analyze_wal(bytes(broken))
        self.assertEqual("corrupt", report["status"], report)
        self.assertIn("头校验和", report["detail"])
        salt_broken = bytearray(data)
        salt_broken[16] ^= 0xFF  # 改 salt 但保留原 stored checksum
        self.assertEqual("corrupt", self.sc._analyze_wal(bytes(salt_broken))["status"])

    def test_header_version_mutation_is_corrupt(self):
        data, _ = self._wal(version=3007001)
        self.assertEqual("corrupt", self.sc._analyze_wal(data)["status"])

    def test_header_page_size_mutation_is_corrupt(self):
        data, _ = self._wal(page_size=1000)
        self.assertEqual("corrupt", self.sc._analyze_wal(data)["status"])

    def test_frame_salt_mutation_is_corrupt(self):
        salt = self.SALT
        page = bytes(self.PAGE)
        frames = [(3, 0, page)]
        data, running = build_wal(salt, frames)
        # 追加一帧：salt 错但 checksum 按错误值重算，隔离 salt 检查
        bad_salt = b"\x00" * 8
        import mihomo_pool.adapters.store.sidecars as sc
        fh = bytearray(24)
        fh[0:4] = (4).to_bytes(4, "big")
        fh[4:8] = (39).to_bytes(4, "big")
        fh[8:16] = bad_salt
        run = _cksum(bytes(fh[:8]), running, True)
        run = _cksum(page, run, True)
        fh[16:20] = run[0].to_bytes(4, "big")
        fh[20:24] = run[1].to_bytes(4, "big")
        broken = data + bytes(fh) + page
        report = sc._analyze_wal(broken)
        self.assertEqual("corrupt", report["status"], report)
        self.assertIn("salt", report["detail"])

    def test_frame_page_zero_mutation_is_corrupt(self):
        page = bytes(self.PAGE)
        data, running = build_wal(self.SALT, [(3, 0, page)])
        fh = bytearray(24)
        fh[0:4] = (0).to_bytes(4, "big")  # 页号 0
        fh[4:8] = (39).to_bytes(4, "big")
        fh[8:16] = self.SALT
        run = _cksum(bytes(fh[:8]), running, True)
        run = _cksum(page, run, True)
        fh[16:20] = run[0].to_bytes(4, "big")
        fh[20:24] = run[1].to_bytes(4, "big")
        report = self.sc._analyze_wal(data + bytes(fh) + page)
        self.assertEqual("corrupt", report["status"], report)
        self.assertIn("页号", report["detail"])

    def test_shm_truncated_below_header_is_corrupt(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shm")
            with open(path, "wb") as fh:
                fh.write(bytes(135))
            self.assertEqual("corrupt", self.sc.inspect_shm(path)["status"])
            with open(path, "wb") as fh:
                fh.write(b"\x5a" * 135)
            self.assertEqual("corrupt", self.sc.inspect_shm(path)["status"])

    def test_shm_header_checksum_mutation_is_corrupt(self):
        import tempfile
        shm = bytearray(build_shm(self.SALT, 2, 39, (1, 2)))
        shm[40] ^= 0xFF
        shm[48 + 40] ^= 0xFF
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shm")
            with open(path, "wb") as fh:
                fh.write(bytes(shm))
            self.assertEqual("corrupt", self.sc.inspect_shm(path)["status"])

    def test_shm_version_mutation_is_corrupt(self):
        import tempfile
        shm = bytearray(build_shm(self.SALT, 2, 39, (1, 2)))
        for base in (0, 48):
            shm[base:base + 4] = (3007001).to_bytes(4, "little")
            ck = _cksum(bytes(shm[base:base + 40]), (0, 0), True)
            shm[base + 40:base + 48] = (ck[0].to_bytes(4, "little")
                                        + ck[1].to_bytes(4, "little"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shm")
            with open(path, "wb") as fh:
                fh.write(bytes(shm))
            self.assertEqual("corrupt", self.sc.inspect_shm(path)["status"])

    def test_shm_page_size_mutation_is_corrupt(self):
        import tempfile
        shm = bytearray(build_shm(self.SALT, 2, 39, (1, 2)))
        for base in (0, 48):
            shm[base + 14:base + 16] = (1000).to_bytes(2, "little")
            ck = _cksum(bytes(shm[base:base + 40]), (0, 0), True)
            shm[base + 40:base + 48] = (ck[0].to_bytes(4, "little")
                                        + ck[1].to_bytes(4, "little"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shm")
            with open(path, "wb") as fh:
                fh.write(bytes(shm))
            self.assertEqual("corrupt", self.sc.inspect_shm(path)["status"])

    def test_db_header_magic_mutation_is_corrupt(self):
        import tempfile
        from mihomo_pool.adapters.store import inspect_database_header
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.sqlite3")
            data = bytearray(4096)
            data[0:16] = b"NotASQLiteFile!!"
            data[16:18] = (4096).to_bytes(2, "big")
            with open(path, "wb") as fh:
                fh.write(bytes(data))
            report = inspect_database_header(path)
            self.assertEqual("corrupt", report["status"], report)
            self.assertIn("不是 SQLite", report["detail"])
            data[0:16] = b"SQLite format 3\x00"
            with open(path, "wb") as fh:
                fh.write(bytes(data))
            self.assertEqual("valid", inspect_database_header(path)["status"])

    def test_shm_all_zero_is_empty_not_corrupt(self):
        import tempfile
        for size in (136, 32768):
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "shm")
                with open(path, "wb") as fh:
                    fh.write(bytes(size))
                self.assertEqual("empty", self.sc.inspect_shm(path)["status"])


class TestEvidenceByteFidelity(SidecarTestBase):
    """W2：归档的主库/侧车必须是原字节（SQLite 不能在归档前改写 SHM）。"""

    def _live_copy(self):
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        store = StateStore(self.paths)
        store.set_meta("snap", "committed-row", ts=1700000100.0)
        dst = self.crash_copy(self.paths, os.path.join(self._tmp.name, "dst"))
        store.close()
        return dst

    def _read(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def _evidence_bytes(self, dst, name):
        directory = os.path.dirname(dst.state_db_path)
        matches = [n for n in os.listdir(directory) if n.startswith(name)]
        self.assertEqual(1, len(matches), matches)
        return self._read(os.path.join(directory, matches[0]))

    def test_garbage_db_with_valid_sidecars_archives_exact_bytes(self):
        dst = self._live_copy()
        before = {suffix: self._read(dst.state_db_path + suffix)
                  for suffix in ("", "-wal", "-shm")}
        self.assertGreater(len(before["-shm"]), 136)
        with open(dst.state_db_path, "wb") as fh:
            fh.write(b"this is not a sqlite database, just garbage" * 20)
        garbage = self._read(dst.state_db_path)
        with self.assertRaises(StoreCorruptionError):
            startup_step(dst, now=1700000200.0)
        base = os.path.basename(dst.state_db_path)
        self.assertEqual(garbage, self._evidence_bytes(dst, base + ".broken-"))
        self.assertEqual(before["-wal"],
                         self._evidence_bytes(dst, base + "-wal.broken-"))
        self.assertEqual(before["-shm"],
                         self._evidence_bytes(dst, base + "-shm.broken-"))
        self.assertFalse(os.path.exists(dst.state_db_path + "-wal"))
        self.assertFalse(os.path.exists(dst.state_db_path + "-shm"))
        # 证据不覆盖：第二次启动仍拒绝且证据字节不变
        with self.assertRaises(StoreCorruptionError):
            startup_step(dst, now=1700000300.0)
        self.assertEqual(before["-shm"],
                         self._evidence_bytes(dst, base + "-shm.broken-"))

    def test_garbage_db_with_garbage_sidecars_archives_exact_bytes(self):
        dst = self._live_copy()
        with open(dst.state_db_path, "wb") as fh:
            fh.write(b"SQLite format 3\x00" + b"\x00" * 200)
        for suffix, data in (("-wal", b"junk wal"), ("-shm", b"junk shm")):
            with open(dst.state_db_path + suffix, "wb") as fh:
                fh.write(data)
        before = {suffix: self._read(dst.state_db_path + suffix)
                  for suffix in ("", "-wal", "-shm")}
        with self.assertRaises(StoreCorruptionError):
            startup_step(dst, now=1700000200.0)
        base = os.path.basename(dst.state_db_path)
        self.assertEqual(before[""], self._evidence_bytes(dst, base + ".broken-"))
        self.assertEqual(before["-wal"],
                         self._evidence_bytes(dst, base + "-wal.broken-"))
        self.assertEqual(before["-shm"],
                         self._evidence_bytes(dst, base + "-shm.broken-"))

    def test_db_page1_corruption_archives_preopen_sidecar_bytes(self):
        """主库头合法、SQLite 打开后才报 malformed：证据要用打开前快照。"""
        dst = self._live_copy()
        with open(dst.state_db_path, "rb") as fh:
            data = bytearray(fh.read())
        data[100] = 0x07  # 非法 b-tree 页类型：SQLite 打开时才报 disk image malformed
        with open(dst.state_db_path, "wb") as fh:
            fh.write(bytes(data))
        before = {suffix: self._read(dst.state_db_path + suffix)
                  for suffix in ("-wal", "-shm")}
        with self.assertRaises(StoreCorruptionError):
            startup_step(dst, now=1700000200.0)
        base = os.path.basename(dst.state_db_path)
        self.assertEqual(before["-wal"],
                         self._evidence_bytes(dst, base + "-wal.broken-"))
        self.assertEqual(before["-shm"],
                         self._evidence_bytes(dst, base + "-shm.broken-"))

    def test_half_written_db_with_valid_sidecars_archives_exact_bytes(self):
        dst = self._live_copy()
        with open(dst.state_db_path, "rb") as fh:
            data = fh.read()
        half = data[:len(data) - 100]  # 非页大小整数倍（半写）
        with open(dst.state_db_path, "wb") as fh:
            fh.write(half)
        shm_before = self._read(dst.state_db_path + "-shm")
        with self.assertRaises(StoreCorruptionError):
            startup_step(dst, now=1700000200.0)
        base = os.path.basename(dst.state_db_path)
        self.assertEqual(half, self._evidence_bytes(dst, base + ".broken-"))
        self.assertEqual(shm_before,
                         self._evidence_bytes(dst, base + "-shm.broken-"))


class TestSymlinkGuardOrder(SidecarTestBase):
    """W4：runtime 是符号链接时要先拒绝，绝不归档/改写外部真实文件。"""

    def test_symlinked_runtime_with_bad_external_sidecars_is_untouched(self):
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        external_db = self.paths.state_db_path
        garbage = b"this is not a write-ahead log"
        with open(external_db + "-wal", "wb") as fh:
            fh.write(garbage)
        before = {}
        for suffix in ("", "-wal"):
            with open(external_db + suffix, "rb") as fh:
                before[suffix] = fh.read()
        link_root = os.path.join(self._tmp.name, "link")
        os.makedirs(link_root, exist_ok=True)
        os.symlink(self.paths.runtime_dir, os.path.join(link_root, "runtime"))
        with self.assertRaises(StoreError):
            StateStore(StatePaths(link_root))
        for suffix in ("", "-wal"):
            self.assertTrue(os.path.exists(external_db + suffix), suffix)
            with open(external_db + suffix, "rb") as fh:
                self.assertEqual(before[suffix], fh.read(), suffix)
        evidence = [n for n in os.listdir(self.paths.runtime_dir)
                    if ".broken-" in n]
        self.assertEqual([], evidence)

    def test_symlinked_sidecar_is_rejected_without_touching_target(self):
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        real = os.path.join(self._tmp.name, "real-wal")
        with open(real, "wb") as fh:
            fh.write(b"target bytes")
        link_db = os.path.join(self.paths.runtime_dir, "state.sqlite3")
        os.symlink(real, link_db + "-wal")
        with self.assertRaises(StoreError):
            StateStore(self.paths)
        with open(real, "rb") as fh:
            self.assertEqual(b"target bytes", fh.read())


class TestMarkerSemantics(SidecarTestBase):
    """MINOR M2：未知 marker 不再被当作 already_initialized 悄悄放过。"""

    def test_unknown_marker_is_rejected(self):
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        with StateStore(self.paths) as store:
            store.set_meta("legacy_import_state", "weird", ts=1700000300.0)
        with self.assertRaises(StoreError):
            initialize_empty_state(self.paths, now=1700000400.0)
        with StateStore(self.paths) as store:
            self.assertEqual("weird", store.get_meta("legacy_import_state"))

    def test_known_markers_stay_already_initialized(self):
        self.migrate(ports=CUSTOM_PORTS, ports_conf=(21001, 21099))
        for marker in ("done", "empty"):
            with StateStore(self.paths) as store:
                store.set_meta("legacy_import_state", marker, ts=1700000300.0)
            res = initialize_empty_state(self.paths, now=1700000400.0)
            self.assertEqual("already_initialized", res["action"], res)
            with StateStore(self.paths) as store:
                self.assertEqual(marker, store.get_meta("legacy_import_state"))
