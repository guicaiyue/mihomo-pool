"""旧状态备份、DB 备份/恢复（sqlite backup API + 原子替换）。"""
import os
import sqlite3
import time

from . import atomic, manifest as manifest_mod, schema
from .errors import SchemaChecksumError, StoreError, UnknownSchemaError
from .lock import startup_lock
from .paths import (LEGACY_MANIFEST_FILE, LEGACY_STATE_RELATIVE_PATHS,
                    broken_db_evidence, lock_paths_for_db)


def _unique_backup_dir(paths, now, label=""):
    atomic.ensure_private_dir(paths.backup_root, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    if label:
        stamp += "-" + label
    for i in range(1000):
        name = stamp if i == 0 else "%s-%d" % (stamp, i)
        candidate = os.path.join(paths.backup_root, name)
        try:
            os.mkdir(candidate, 0o700)
            return candidate
        except FileExistsError:
            continue
    raise StoreError("无法创建唯一备份目录")


def backup_legacy_state(paths, now=None):
    """把当前存在的旧状态文件/旧 manifest 复制到 backup/<timestamp>/（0600）。"""
    now = time.time() if now is None else float(now)
    present = []
    for rel in LEGACY_STATE_RELATIVE_PATHS:
        full = paths.relative(rel)
        if os.path.isfile(full):
            present.append(rel)
    if not present:
        return {"created": False, "dir": None, "files": [],
                "timestamp": now}
    backup_dir = _unique_backup_dir(paths, now)
    for rel in present:
        src = paths.relative(rel)
        dst = os.path.join(backup_dir, *rel.split("/"))
        atomic.ensure_private_dir(os.path.dirname(dst), 0o700)
        with open(src, "rb") as fh:
            data = fh.read()
        atomic.atomic_write_bytes(dst, data, mode=0o600)
    return {"created": True, "dir": backup_dir, "files": present,
            "timestamp": now}


def backup_database(db_path, dest_path, now=None):
    """在线一致备份 DB（含 WAL 内容）到 dest_path；0600。"""
    if not os.path.isfile(db_path):
        raise StoreError("待备份 DB 不存在：%s" % db_path)
    atomic.ensure_parent(dest_path)
    tmp = "%s.tmp-%d-%d" % (dest_path, os.getpid(), time.time_ns())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    src = None
    dst = None
    try:
        src = sqlite3.connect(db_path, timeout=5.0)
        dst = sqlite3.connect(tmp)
        src.backup(dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    finally:
        if dst is not None:
            dst.close()
        if src is not None:
            src.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest_path)
    atomic.fsync_dir(os.path.dirname(os.path.abspath(dest_path)))
    return dest_path


def archive_broken_db_evidence(db_path, backup_root, now=None):
    """显式恢复成功后把 .broken-* 证据移入备份区（保留证据、解除启动阻塞）。"""
    evidence = broken_db_evidence(db_path)
    if not evidence:
        return []
    now = time.time() if now is None else float(now)
    atomic.ensure_private_dir(backup_root, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    dest_dir = os.path.join(backup_root, "broken-db-%s" % stamp)
    for i in range(1000):
        candidate = dest_dir if i == 0 else "%s-%d" % (dest_dir, i)
        try:
            os.mkdir(candidate, 0o700)
            dest_dir = candidate
            break
        except FileExistsError:
            continue
    archived = []
    for src in evidence:
        dst = os.path.join(dest_dir, os.path.basename(src))
        os.replace(src, dst)
        if not os.path.islink(dst):
            os.chmod(dst, 0o600)
        archived.append(dst)
    atomic.fsync_dir(backup_root)
    return archived


def _verify_backup_conn(conn):
    try:
        check = conn.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise StoreError("备份 DB 不是可用的 SQLite 库：%s" % exc) from exc
    if check != "ok":
        raise StoreError("备份 DB 校验失败：%s" % check)
    try:
        schema.inspect_schema(conn)
    except (UnknownSchemaError, SchemaChecksumError):
        raise
    except sqlite3.DatabaseError as exc:
        raise StoreError("备份 DB 结构不可用：%s" % exc) from exc


def _prepare_restored_db(backup_path, tmp, manifest_generation, now):
    with open(backup_path, "rb") as fh:
        data = fh.read()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        os.fchmod(fh.fileno(), 0o600)
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    conn = sqlite3.connect(tmp)
    try:
        _verify_backup_conn(conn)
        row = conn.execute(
            "SELECT generation, pending_generation FROM export_state "
            "WHERE id=1").fetchone()
        db_gen = int(row[0]) if row is not None else 0
        db_pending = int(row[1]) if (
            row is not None and row[1] is not None) else 0
        outbox_max = int(conn.execute(
            "SELECT COALESCE(MAX(generation), 0) FROM export_outbox"
        ).fetchone()[0])
        new_gen = max(db_gen, db_pending, outbox_max,
                      int(manifest_generation)) + 1
        conn.execute("BEGIN IMMEDIATE")
        if row is None:
            conn.execute(
                "INSERT INTO export_state(id, generation, pending_generation, "
                "pending_since, last_error) VALUES (1, ?, ?, ?, '')",
                (db_gen, new_gen, now))
        else:
            conn.execute(
                "UPDATE export_state SET pending_generation=?, pending_since=?, "
                "last_error='' WHERE id=1", (new_gen, now))
        conn.execute(
            "INSERT INTO export_outbox(generation, created_at, reason) "
            "VALUES (?, ?, 'restore_database')", (new_gen, now))
        conn.execute(
            "INSERT INTO events(ts, kind, severity, actor, payload_json) "
            "VALUES (?, 'db_restored', 'warning', '', ?)",
            (now, '{"pending_generation": %d}' % new_gen))
        conn.commit()
    finally:
        conn.close()
    return new_gen


def _replace_with_stale_sidecars(tmp, target_db_path):
    saved = []
    for suffix in ("-wal", "-shm"):
        stale = target_db_path + suffix
        if os.path.exists(stale):
            saved_path = "%s.restore-old-%d-%d" % (
                stale, os.getpid(), time.time_ns())
            os.replace(stale, saved_path)
            saved.append((saved_path, stale))
    try:
        os.replace(tmp, target_db_path)
        os.chmod(target_db_path, 0o600)
        atomic.fsync_dir(os.path.dirname(os.path.abspath(target_db_path)))
    except BaseException:
        for saved_path, stale in saved:
            try:
                os.replace(saved_path, stale)
            except OSError:
                pass
        raise
    for saved_path, _stale in saved:
        try:
            os.unlink(saved_path)
        except OSError:
            pass


def restore_database(backup_path, target_db_path, now=None,
                     lock_timeout=30.0):
    """校验备份后原子恢复，标记 pending 并在新 generation 强制重导对齐。

    与 startup/迁移共用 ``runtime/state.lock``：恢复期间不允许别的进程同时
    启动或迁移，否则会出现「刚恢复完就被另一个进程当成正常库导出」的竞态。
    """
    with startup_lock(lock_paths_for_db(target_db_path),
                      timeout=lock_timeout):
        return _restore_database_locked(backup_path, target_db_path, now)


def _restore_database_locked(backup_path, target_db_path, now=None):
    if not os.path.isfile(backup_path):
        raise StoreError("备份 DB 不存在：%s" % backup_path)
    now = time.time() if now is None else float(now)
    runtime_dir = os.path.dirname(os.path.abspath(target_db_path))
    manifest_path = os.path.join(runtime_dir, LEGACY_MANIFEST_FILE)
    manifest_generation = 0
    manifest_data, err = manifest_mod.read_manifest(manifest_path)
    if err is None:
        manifest_generation = int(manifest_data["export_generation"])
    tmp = "%s.restore.tmp-%d-%d" % (
        target_db_path, os.getpid(), time.time_ns())
    try:
        _prepare_restored_db(
            backup_path, tmp, manifest_generation, now)
        _replace_with_stale_sidecars(tmp, target_db_path)
    except BaseException:
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                os.unlink(tmp + suffix)
            except OSError:
                pass
        raise
    archive_broken_db_evidence(
        target_db_path, os.path.join(runtime_dir, "legacy-state-backup"),
        now=now)
    return target_db_path
