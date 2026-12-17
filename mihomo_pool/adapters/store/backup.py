"""旧状态备份、DB 备份/恢复（sqlite backup API + 原子替换）。"""
import os
import sqlite3
import time

from . import atomic
from .errors import StoreError
from .paths import LEGACY_STATE_RELATIVE_PATHS


def _unique_backup_dir(paths, now, label=""):
    atomic.ensure_private_dir(paths.backup_root, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    if label:
        stamp += "-" + label
    for i in range(1000):
        name = stamp if i == 0 else "%s-%d" % (stamp, i)
        candidate = os.path.join(paths.backup_root, name)
        if os.path.exists(candidate):
            continue
        atomic.ensure_private_dir(candidate, 0o700)
        return candidate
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
    tmp = dest_path + ".tmp"
    if os.path.exists(tmp):
        os.unlink(tmp)
    src = sqlite3.connect(db_path, timeout=5.0)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest_path)
    atomic.fsync_dir(os.path.dirname(os.path.abspath(dest_path)))
    return dest_path


def restore_database(backup_path, target_db_path, now=None):
    """校验备份后原子恢复到 target；清理旧 -wal/-shm，调用方需先关库。"""
    if not os.path.isfile(backup_path):
        raise StoreError("备份 DB 不存在：%s" % backup_path)
    probe = sqlite3.connect(backup_path)
    try:
        check = probe.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        probe.close()
    if check != "ok":
        raise StoreError("备份 DB 校验失败：%s" % check)
    for suffix in ("-wal", "-shm"):
        stale = target_db_path + suffix
        if os.path.exists(stale):
            os.unlink(stale)
    with open(backup_path, "rb") as fh:
        data = fh.read()
    atomic.atomic_write_bytes(target_db_path, data, mode=0o600)
    return target_db_path
