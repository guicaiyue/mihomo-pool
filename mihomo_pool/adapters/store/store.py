"""SQLite 状态库连接/事务/权限/checkpoint/export generation 基础。"""
import os
import sqlite3
import threading
import time
import urllib.parse

from . import atomic, schema, sidecars
from .errors import (SchemaChecksumError, StoreCorruptionError, StoreError,
                     UnknownSchemaError)
from .paths import broken_db_evidence

BUSY_TIMEOUT_MS = 5000
WAL_AUTOCHECKPOINT = 1000


class _StoreTransaction:
    """``with store.transaction() as conn`` 的上下文对象（M1-1 静态守卫：不用装饰器）。"""

    def __init__(self, store):
        self.store = store
        self.depth = 0
        self.savepoint = ""

    def __enter__(self):
        store = self.store
        store._check_open()
        store._write_lock.acquire()
        try:
            self.depth = getattr(store._local, "depth", 0)
            if self.depth == 0:
                store._conn.execute("BEGIN IMMEDIATE")
                store._local.depth = 1
            else:
                self.savepoint = "sp_%d" % self.depth
                store._conn.execute("SAVEPOINT " + self.savepoint)
                store._local.depth = self.depth + 1
        except BaseException:
            store._write_lock.release()
            raise
        return store._conn

    def __exit__(self, exc_type, exc, tb):
        store = self.store
        try:
            if self.depth == 0:
                if exc_type is None:
                    store._conn.execute("COMMIT")
                else:
                    store._conn.execute("ROLLBACK")
            elif exc_type is None:
                store._conn.execute("RELEASE " + self.savepoint)
            else:
                store._conn.execute("ROLLBACK TO " + self.savepoint)
                store._conn.execute("RELEASE " + self.savepoint)
        finally:
            store._local.depth = self.depth
            if self.depth == 0:
                store._tighten_files()
            store._write_lock.release()
        return False


class _ReadConnection:
    """``with store.read_connection() as conn``：独立只读 connection。"""

    def __init__(self, store):
        self.store = store
        self.conn = None

    def __enter__(self):
        store = self.store
        store._check_open()
        quoted = urllib.parse.quote(os.path.abspath(store.db_path), safe="/")
        conn = sqlite3.connect("file:%s?mode=ro" % quoted, uri=True,
                               timeout=BUSY_TIMEOUT_MS / 1000.0,
                               isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=%d" % BUSY_TIMEOUT_MS)
            conn.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            conn.close()
            raise
        self.conn = conn
        return conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.close()
        return False


def _connect(db_path):
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_MS / 1000.0,
                           isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _quarantine_db_files(db_path, ts, snapshot=None):
    """隔离主库 + 两个侧车为 ``.broken-<ts>`` 证据。

    侧车若已预先读进内存（``sidecars.snapshot_sidecars``，在打开 SQLite 之前），用快照
    原字节写证据再删原文件——SQLite 在失败前可能已改写 ``-shm`` 头，不能用当时磁盘内容。
    """
    moved = []
    name = atomic.quarantine_file(db_path, ts)
    if name:
        moved.append(name)
    for suffix in sidecars.SIDECAR_SUFFIXES:
        path = db_path + suffix
        data = (snapshot or {}).get(suffix)
        if data is not None:
            # 快照优先：SQLite 在失败前可能已改写甚至删掉侧车文件。
            name = atomic.write_evidence_bytes(path, data, ts)
            if name:
                moved.append(name)
                try:
                    os.unlink(path)
                except OSError:
                    pass
            continue
        name = atomic.quarantine_file(path, ts)
        if name:
            moved.append(name)
    return moved


def assert_no_broken_db_evidence(paths, allow=False):
    """默认入口发现 .broken-* 证据即 fail-closed；显式 allow 才放行。"""
    if allow:
        return []
    evidence = broken_db_evidence(paths.state_db_path)
    if evidence:
        names = ", ".join(os.path.basename(p) for p in evidence)
        raise StoreCorruptionError(
            "发现 state.sqlite3 的 .broken 证据（%s）：默认启动 fail-closed；"
            "请人工恢复（restore_database 或显式 allow_broken_evidence）"
            % names)
    return evidence


def assert_no_symlinked_state(paths):
    """不跟随符号链接：runtime 目录/主库/侧车是符号链接就拒绝（不 chmod/不归档外部目标）。"""
    db_path = paths.state_db_path
    candidates = (("runtime 目录", paths.runtime_dir),
                  ("state.sqlite3", db_path),
                  ("state.sqlite3-wal", db_path + "-wal"),
                  ("state.sqlite3-shm", db_path + "-shm"))
    for label, path in candidates:
        if os.path.islink(path):
            raise StoreError(
                "%s 是符号链接：拒绝打开/改权限/归档（不跟随到外部目标，%s）"
                % (label, path))


def _guard_state_files(db_path, ts):
    """只读预检主库文件头 + 侧车（不打开 SQLite），异常即隔离成证据并 fail-closed。

    合法未 checkpoint 的 WAL（崩溃后正常恢复）不在此列，见 ``sidecars`` 的校验。
    """
    report = sidecars.sidecar_report(db_path)
    if not report["problems"]:
        return report
    if report["db_exists"]:
        # 主库与侧车是同一份状态：一起归档，避免侧车在 SQLite 打开时被静默丢掉。
        _quarantine_db_files(db_path, ts)
    else:
        sidecars.quarantine_sidecars(db_path, ts)
    raise StoreCorruptionError(
        "state.sqlite3 预检失败（%s）：已移为 .broken 证据，拒绝启动"
        % "；".join(report["problems"]))


def guard_db_files(paths, *, allow=False, ts=None):
    """文件级预检：符号链接 → ``.broken`` 证据 → 主库文件头/侧车一致性。

    返回侧车报告（无问题时）；``allow=True`` 表示人工显式放行（跳过证据与侧车检查，
    符号链接仍拒绝）。注意显式放行下若残留的是「合法 orphan WAL」，会按无旧状态重建空库，
    orphan 里的数据不会自动并入——这是放行语义，需要人工先备份。
    """
    assert_no_symlinked_state(paths)
    assert_no_broken_db_evidence(paths, allow=allow)
    if allow:
        return None
    stamp = time.time() if ts is None else float(ts)
    return _guard_state_files(paths.state_db_path, stamp)


class StateStore:
    """单写 connection + 进程级写锁；读用独立只读 connection（URI mode=ro）。"""

    def __init__(self, paths, *, now_fn=None, allow_broken_evidence=False):
        self.paths = paths
        self.db_path = paths.state_db_path
        self._now_fn = now_fn
        self.allow_broken_evidence = bool(allow_broken_evidence)
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._conn = None
        self._closed = False
        guard_db_files(paths, allow=self.allow_broken_evidence, ts=self._now())
        exists = os.path.exists(self.db_path)
        if exists:
            self._open_existing()
        else:
            self._create_fresh()

    def _now(self):
        fn = self._now_fn
        return float(fn()) if callable(fn) else time.time()

    def now(self):
        return self._now()

    def _connect_writer(self):
        atomic.ensure_private_dir(self.paths.runtime_dir, 0o700)
        conn = _connect(self.db_path)
        if os.path.exists(self.db_path):
            os.chmod(self.db_path, 0o600)
        return conn

    def _set_runtime_pragmas(self, conn):
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=%d" % BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=%d" % WAL_AUTOCHECKPOINT)

    def _tighten_files(self):
        for suffix in ("", "-wal", "-shm"):
            path = self.db_path + suffix
            if os.path.exists(path) and not os.path.islink(path):
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass

    def _create_fresh(self):
        conn = None
        try:
            conn = self._connect_writer()
            self._set_runtime_pragmas(conn)
            schema.bootstrap_schema(conn, now=self._now())
            self._conn = conn
            self._tighten_files()
        except BaseException:
            if conn is not None:
                conn.close()
            raise

    def _open_existing(self):
        # SQLite 打开库时会改写 -shm 头/重放 WAL：先留快照，失败归档用原字节。
        snapshot = sidecars.snapshot_sidecars(self.db_path)
        if os.path.getsize(self.db_path) == 0:
            _quarantine_db_files(self.db_path, self._now(), snapshot)
            raise StoreCorruptionError(
                "state.sqlite3 为空文件：已移为 .broken 证据，拒绝自动重建")
        conn = None
        try:
            conn = _connect(self.db_path)
            conn.execute("PRAGMA query_only=ON")
            check = conn.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise sqlite3.DatabaseError("quick_check: %s" % check)
            info = schema.inspect_schema(conn)
            conn.execute("PRAGMA query_only=OFF")
        except (UnknownSchemaError, SchemaChecksumError) as exc:
            if conn is not None:
                conn.close()
            raise exc
        except sqlite3.DatabaseError as exc:
            if conn is not None:
                conn.close()
            _quarantine_db_files(self.db_path, self._now(), snapshot)
            raise StoreCorruptionError(
                "state.sqlite3 损坏（%s）：已移为 .broken 证据，拒绝启动"
                % exc) from exc
        try:
            os.chmod(self.db_path, 0o600)
            self._set_runtime_pragmas(conn)
            if info["pending"]:
                schema.apply_pending(conn, now=self._now())
            self._conn = conn
            self._tighten_files()
        except BaseException:
            conn.close()
            raise

    def _check_open(self):
        if self._closed or self._conn is None:
            raise StoreError("StateStore 已关闭")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        with self._write_lock:
            if self._closed:
                return
            try:
                if self._conn is not None and not getattr(
                        self._local, "depth", 0):
                    try:
                        self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    except sqlite3.Error:
                        pass
            finally:
                if self._conn is not None:
                    self._conn.close()
                self._conn = None
                self._closed = True

    def transaction(self):
        """可重入事务：外层 BEGIN IMMEDIATE，内层 SAVEPOINT；持写锁串行。"""
        return _StoreTransaction(self)

    def read_connection(self):
        return _ReadConnection(self)

    def query(self, sql, params=()):
        self._check_open()
        if getattr(self._local, "depth", 0) > 0:
            return self._conn.execute(sql, params).fetchall()
        with self.read_connection() as conn:
            return conn.execute(sql, params).fetchall()

    def query_one(self, sql, params=()):
        self._check_open()
        if getattr(self._local, "depth", 0) > 0:
            return self._conn.execute(sql, params).fetchone()
        with self.read_connection() as conn:
            return conn.execute(sql, params).fetchone()

    def schema_version(self):
        row = self.query_one("PRAGMA user_version")
        return int(row[0])

    def checkpoint(self, mode="TRUNCATE"):
        self._check_open()
        mode = str(mode).upper()
        if mode not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
            raise ValueError("未知 checkpoint mode: %r" % mode)
        with self._write_lock:
            row = self._conn.execute(
                "PRAGMA wal_checkpoint(%s)" % mode).fetchone()
            self._tighten_files()
            return {
                "busy": int(row[0]),
                "log": int(row[1]),
                "checkpointed": int(row[2]),
            }

    def get_meta(self, key):
        row = self.query_one(
            "SELECT value FROM meta WHERE key=?", (str(key),))
        return row["value"] if row is not None else None

    def set_meta(self, key, value, ts=None):
        ts = self._now() if ts is None else float(ts)
        with self.transaction() as conn:
            if value is None:
                conn.execute("DELETE FROM meta WHERE key=?", (str(key),))
            else:
                conn.execute(
                    "INSERT INTO meta(key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (str(key), str(value), ts))

    def mark_export_dirty(self, reason="", ts=None, min_generation=None):
        ts = self._now() if ts is None else float(ts)
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT generation, pending_generation FROM export_state "
                "WHERE id=1").fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO export_state(id, generation, last_error) "
                    "VALUES (1, 0, '')")
                generation, pending = 0, None
            else:
                generation, pending = int(row[0]), row[1]
            outbox_row = conn.execute(
                "SELECT MAX(generation) FROM export_outbox").fetchone()
            outbox_max = int(outbox_row[0]) if outbox_row[0] is not None else 0
            floor = int(min_generation) if min_generation is not None else 0
            base = max(
                generation, int(pending) if pending is not None else 0,
                outbox_max, floor)
            new_gen = base + 1
            conn.execute(
                "UPDATE export_state SET pending_generation=?, pending_since=?, "
                "last_error='' WHERE id=1", (new_gen, ts))
            conn.execute(
                "INSERT INTO export_outbox(generation, created_at, reason) "
                "VALUES (?, ?, ?)", (new_gen, ts, str(reason or "")))
            return new_gen

    def confirm_export(self, generation, ts=None):
        ts = self._now() if ts is None else float(ts)
        generation = int(generation)
        with self.transaction() as conn:
            conn.execute(
                "UPDATE export_state SET generation=?, pending_generation=NULL, "
                "pending_since=NULL, last_export_at=?, last_error='' WHERE id=1",
                (generation, ts))
            conn.execute(
                "DELETE FROM export_outbox WHERE generation <= ?",
                (generation,))

    def record_export_failure(self, generation, error, ts=None):
        ts = self._now() if ts is None else float(ts)
        generation = int(generation)
        message = str(error)[:1000]
        with self.transaction() as conn:
            conn.execute(
                "UPDATE export_state SET last_error=? WHERE id=1", (message,))
            conn.execute(
                "UPDATE export_outbox SET attempts=attempts+1, last_error=? "
                "WHERE generation=?", (message, generation))
            conn.execute(
                "INSERT INTO events(ts, kind, severity, actor, payload_json) "
                "VALUES (?, 'legacy_export_error', 'error', '', ?)",
                (ts, '{"generation": %d}' % generation))
