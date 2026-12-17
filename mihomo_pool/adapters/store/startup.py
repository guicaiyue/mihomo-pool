"""启动决策（空初始化/迁移/正常/pending 重试）与回滚后推荐恢复。"""
import os
import time

from . import atomic
from .backup import _unique_backup_dir, backup_database
from .errors import RollbackRecoveryError, StrictImportError
from .legacy_export import export_legacy_state
from .legacy_import import (has_legacy_files, import_legacy_into_store,
                            initialize_empty_state, migrate_legacy_state)
from .manifest import detect_rollback
from .repositories import StoreRepositories
from .store import StateStore


def _startup_db(paths, now, retry_pending):
    store = StateStore(paths)
    try:
        row = store.query_one(
            "SELECT pending_generation FROM export_state WHERE id=1")
        pending = row["pending_generation"] if row is not None else None
        if pending is not None:
            if not retry_pending:
                return {"action": "pending_export",
                        "pending_generation": int(pending)}
            export_res = export_legacy_state(paths, store, now=now)
            detection = detect_rollback(paths, store, now=now)
            return {"action": "export_retried", "export": export_res,
                    "detection": detection}
        marker = store.get_meta("legacy_import_state")
        if marker == "empty" and not has_legacy_files(paths):
            return {"action": "normal", "fresh_empty": True}
        return detect_rollback(paths, store, now=now)
    finally:
        store.close()


def startup_step(paths, *, now=None, retry_pending=True):
    """启动唯一决策入口：无 DB -> 初始化/迁移；有 DB -> pending 优先再检测。"""
    now = time.time() if now is None else float(now)
    if not os.path.exists(paths.state_db_path):
        if has_legacy_files(paths):
            res = migrate_legacy_state(paths, now=now)
            return {"action": "migrated", "migration": res}
        res = initialize_empty_state(paths, now=now)
        return {"action": "initialized", "result": res}
    return _startup_db(paths, now, retry_pending)


def _append_recovery_events(store, decision, db_backup, now):
    repos = StoreRepositories(store)
    summary = {
        "modified": list(decision.get("modified") or []),
        "db_backup": os.path.basename(os.path.dirname(db_backup)),
    }
    repos.events.append("rollback_recovered", summary, ts=now)
    repos.decisions.append(
        "rollback_recovery", "state.sqlite3", summary,
        reason="legacy_json_modified_after_manifest", ts=now)


def _remove_tmp_db(db_path):
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(db_path + suffix)
        except FileNotFoundError:
            pass


def recover_after_rollback(paths, *, now=None):
    """ADR 0004 推荐策略：备份当前 DB -> 严格按旧 JSON 重导 -> 新 manifest。"""
    now = time.time() if now is None else float(now)
    store = StateStore(paths)
    temp_db = paths.state_db_path + "-recovery.tmp"
    try:
        decision = detect_rollback(paths, store, now=now)
        if decision["action"] != "rollback_detected":
            raise RollbackRecoveryError(
                "当前不是 rollback_detected（%s），拒绝恢复"
                % decision["action"])
        if decision.get("missing"):
            raise RollbackRecoveryError(
                "旧文件缺失（%s）：拒绝自动重导" % decision["missing"])
        backup_dir = _unique_backup_dir(paths, now, label="rollback")
        db_backup = os.path.join(backup_dir, "state.sqlite3")
        backup_database(paths.state_db_path, db_backup, now=now)
        store.close()
        store = None
        _remove_tmp_db(temp_db)
        temp_store = StateStore(paths.with_db_path(temp_db))
        try:
            imported = import_legacy_into_store(
                paths, temp_store, now=now, strict=True, backup=False,
                record_events=True)
            _append_recovery_events(temp_store, decision, db_backup, now)
        except StrictImportError as exc:
            temp_store.close()
            _remove_tmp_db(temp_db)
            raise RollbackRecoveryError(
                "回滚后严格重导失败（fail-closed）：%s" % exc) from exc
        except BaseException:
            temp_store.close()
            _remove_tmp_db(temp_db)
            raise
        temp_store.close()
        for suffix in ("-wal", "-shm"):
            try:
                os.unlink(paths.state_db_path + suffix)
            except FileNotFoundError:
                pass
        os.replace(temp_db, paths.state_db_path)
        os.chmod(paths.state_db_path, 0o600)
        atomic.fsync_dir(paths.runtime_dir)
        final_store = StateStore(paths)
        try:
            export_res = export_legacy_state(
                paths, final_store, now=now,
                ports=imported.get("legacy_ports"))
        finally:
            final_store.close()
        return {
            "action": "rollback_recovered",
            "db_backup": db_backup,
            "generation": export_res["generation"],
            "modified": list(decision.get("modified") or []),
            "export": export_res,
        }
    finally:
        if store is not None:
            store.close()
