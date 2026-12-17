"""旧状态文件 -> SQLite：容错迁移、严格回滚重导、备份/校验/fail-closed。"""
import hashlib
import json
import os
import time
from types import MappingProxyType

from . import atomic
from .backup import archive_broken_db_evidence, backup_legacy_state
from .errors import (LegacyImportError, MigrationVerificationError, StoreError,
                     StrictImportError)
from .legacy_export import export_legacy_state
from .lock import startup_lock
from .normalize import (DEFAULT_LOCAL_PORTS, generate_local_identity,
                        normalize_disabled, normalize_ipq,
                        normalize_last_delays, normalize_local,
                        normalize_node_chains, normalize_port_entries,
                        normalize_secret_text, normalize_settings,
                        normalize_source_meta, normalize_sources)
from .paths import LEGACY_STATE_RELATIVE_PATHS, resolve_port_range
from .repositories import StoreRepositories
from .store import StateStore, guard_db_files

STATE_FILE_CONSEQUENCE = MappingProxyType({
    "port_entries.json": "所有端口条目都按没有处理，下一次重载会把 listener 全拆掉",
    "settings.json": "设置按出厂值启动（分区开关、门限、测速间隔都回到默认）",
    "sources.json": "订阅来源列表按空处理；sources/ 下的文件还在，但要人工找回",
    "local.json": "本地节点身份重新生成，之前复制到客户端里的地址会连不上",
    "disabled_nodes.json": "禁用的节点按「都没禁用」处理，会重新参与选路",
    "ipq.json": "出口 IP / 纯度缓存丢失，下一轮会全部重探",
    "last_delays.json": "上一批测速结果丢失，重启后要等首轮测速才有数",
    "secret": "控制口密钥重新生成（内核要跟着重建，面板 Token 不受影响）",
    "source_meta.json": "合并来源的名称与导入时间丢失：重启后按文件 mtime 说时间、名字退回文件名",
})
def _file_mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def has_legacy_files(paths):
    for rel in LEGACY_STATE_RELATIVE_PATHS:
        if rel == "runtime/legacy-export-manifest.json":
            continue
        if os.path.isfile(paths.relative(rel)):
            return True
    return False


def _bad_file(path, label, reason, ts, result, strict):
    if strict:
        raise StrictImportError(
            "%s %s：严格回滚恢复 fail-closed（保留原文件）" % (label, reason))
    kept = atomic.quarantine_file(path, ts)
    err = {
        "file": label,
        "reason": reason,
        "kept": kept or "",
        "kept_moved": bool(kept),
        "consequence": STATE_FILE_CONSEQUENCE.get(
            label, "这份状态按空的处理"),
    }
    result["state_errors"].append(err)
    return err


def _read_json_checked(path, label, ts, result, strict):
    if not os.path.isfile(path):
        return None, "missing"
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        _bad_file(path, label, "读不出来/不是合法 JSON：%s" % exc,
                  ts, result, strict)
        return None, "bad"
    return data, "ok"


def _read_settings(paths, ts, result, strict, port_range):
    data, status = _read_json_checked(
        paths.settings_path, "settings.json", ts, result, strict)
    if status != "ok":
        return {}
    dropped = []
    normalized = normalize_settings(data, port_range, dropped=dropped)
    if normalized is None:
        _bad_file(paths.settings_path, "settings.json", "不是 JSON 对象",
                  ts, result, strict)
        return {}
    result["dropped_bindings"].extend(dropped)
    return normalized


def _read_source_meta(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.source_meta_path, "source_meta.json", ts, result, strict)
    if status != "ok":
        return None
    if not isinstance(data, dict):
        _bad_file(paths.source_meta_path, "source_meta.json",
                  "不是 JSON 对象", ts, result, strict)
        return None
    normalized = normalize_source_meta(data)
    if normalized is None:
        _bad_file(paths.source_meta_path, "source_meta.json",
                  "缺少可用的 imported_ts/imported_at", ts, result, strict)
    return normalized


def _read_entries(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.port_entries_path, "port_entries.json", ts, result, strict)
    if status != "ok":
        return []
    normalized = normalize_port_entries(data)
    if normalized is None:
        _bad_file(paths.port_entries_path, "port_entries.json",
                  "不是 {entries:[]}/裸数组", ts, result, strict)
        return []
    return normalized


def _read_disabled(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.disabled_nodes_path, "disabled_nodes.json", ts, result, strict)
    if status != "ok":
        return []
    normalized = normalize_disabled(data)
    if normalized is None:
        _bad_file(paths.disabled_nodes_path, "disabled_nodes.json",
                  "不是节点名数组", ts, result, strict)
        return []
    return normalized


def _read_chains(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.node_chains_path, "node_chains.json", ts, result, strict)
    if status != "ok":
        return {}
    normalized = normalize_node_chains(data)
    if normalized is None:
        _bad_file(paths.node_chains_path, "node_chains.json",
                  "不是 chains 映射", ts, result, strict)
        return {}
    return normalized


def _read_delays(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.last_delays_path, "last_delays.json", ts, result, strict)
    if status != "ok":
        return {}, None
    normalized, _dropped = normalize_last_delays(data)
    if normalized is None:
        _bad_file(paths.last_delays_path, "last_delays.json",
                  "不是 {节点: 延迟}", ts, result, strict)
        return {}, None
    if not normalized:
        return {}, None
    return normalized, _file_mtime(paths.last_delays_path)


def _read_ipq(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.ipq_path, "ipq.json", ts, result, strict)
    if status != "ok":
        return {"nodes": {}, "ips": {}, "node_ip": {}}
    normalized = normalize_ipq(data, dropped=result["ipq_warnings"])
    if normalized is None:
        _bad_file(paths.ipq_path, "ipq.json", "不是 JSON 对象",
                  ts, result, strict)
        return {"nodes": {}, "ips": {}, "node_ip": {}}
    return normalized


def _read_sources(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.sources_index_path, "sources.json", ts, result, strict)
    if status != "ok":
        return []
    normalized = normalize_sources(
        data, dropped=result["source_warnings"])
    if normalized is None:
        _bad_file(paths.sources_index_path, "sources.json",
                  "不是来源数组", ts, result, strict)
        return []
    for rec in normalized:
        src_id = rec["id"]
        safe = os.path.basename(src_id) == src_id and "/" not in src_id
        rec["doc_path"] = "configs/sources/%s.yaml" % src_id
        doc_full = os.path.join(paths.sources_dir, src_id + ".yaml")
        if not (safe and os.path.isfile(doc_full)):
            result["source_files_missing"].append(src_id)
    return normalized


def _read_local(paths, ts, result, strict):
    data, status = _read_json_checked(
        paths.local_path, "local.json", ts, result, strict)
    if status == "missing":
        if strict:
            raise StrictImportError(
                "local.json 缺失：严格回滚恢复拒绝重建身份")
        ident = generate_local_identity()
        result["generated"].append("local.json")
        return ident
    if status == "ok":
        normalized = normalize_local(data)
        if normalized is not None:
            if isinstance(data, dict):
                for key in ("mixed_port", "vless_port", "cfws_port"):
                    value = data.get(key)
                    if isinstance(value, int) and not isinstance(value, bool):
                        result["legacy_ports"][key] = value
            return normalized
        _bad_file(paths.local_path, "local.json", "缺少 uuid/path",
                  ts, result, strict)
    ident = generate_local_identity()
    result["generated"].append("local.json")
    return ident


def _read_secret(paths, ts, result, strict):
    if not os.path.isfile(paths.secret_path):
        if strict:
            raise StrictImportError(
                "secret 缺失：严格回滚恢复拒绝生成新密钥")
        value = hashlib.md5(os.urandom(32)).hexdigest()
        result["generated"].append("secret")
        return value, None
    try:
        with open(paths.secret_path, "rb") as fh:
            raw_bytes = fh.read()
            text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        _bad_file(paths.secret_path, "secret", "读不出来：%s" % exc,
                  ts, result, strict)
        result["generated"].append("secret")
        return hashlib.md5(os.urandom(32)).hexdigest(), None
    value = normalize_secret_text(text)
    if not value:
        _bad_file(paths.secret_path, "secret", "空文件", ts, result, strict)
        result["generated"].append("secret")
        return hashlib.md5(os.urandom(32)).hexdigest(), None
    if raw_bytes == value.encode("utf-8"):
        raw_bytes = None
    return value, raw_bytes


def _read_all_legacy(paths, ts, result, strict, port_range):
    secret_value, secret_raw = _read_secret(paths, ts, result, strict)
    return {
        "settings": _read_settings(paths, ts, result, strict, port_range),
        "local": _read_local(paths, ts, result, strict),
        "secret": secret_value,
        "secret_raw": secret_raw,
        "source_meta": _read_source_meta(paths, ts, result, strict),
        "entries": _read_entries(paths, ts, result, strict),
        "disabled": _read_disabled(paths, ts, result, strict),
        "chains": _read_chains(paths, ts, result, strict),
        "delays": _read_delays(paths, ts, result, strict),
        "ipq": _read_ipq(paths, ts, result, strict),
        "sources": _read_sources(paths, ts, result, strict),
    }


def _write_data(repos, data, store, now, port_range):
    repos.settings.replace_all(
        data["settings"], ts=now, port_range=port_range)
    ident = data["local"]
    repos.local.set_identity(ident["uuid"], ident["path"],
                             ident.get("cf_base", ""), ts=now)
    repos.secrets.set_secret(
        data["secret"], ts=now, raw_bytes=data.get("secret_raw"))
    repos.source_meta.set_record(data["source_meta"], ts=now)
    repos.port_entries.replace_entries(data["entries"], ts=now)
    repos.disabled.set_disabled(data["disabled"], ts=now)
    repos.chains.replace_chains(data["chains"], ts=now)
    delays, delays_ts = data["delays"]
    repos.delays.set_last_delays(delays, measured_at=delays_ts, ts=now)
    repos.ipq.save(data["ipq"], ts=now)
    repos.sources.replace_sources(data["sources"], ts=now)
    store.set_meta(
        "local_ports", json.dumps(
            data["legacy_ports"], sort_keys=True, ensure_ascii=False),
        ts=now)


def _verify_core(repos, data):
    if repos.settings.get_all() != data["settings"]:
        raise MigrationVerificationError("settings 计数/键值校验失败")
    ident = data["local"]
    got_ident = repos.local.get_identity()
    if got_ident != {"uuid": ident["uuid"], "path": ident["path"],
                     "cf_base": ident.get("cf_base", "")}:
        raise MigrationVerificationError("local 身份校验失败")
    if repos.secrets.get_secret() != data["secret"]:
        raise MigrationVerificationError("secret 校验失败")
    if repos.secrets.get_secret_raw() != data.get("secret_raw"):
        raise MigrationVerificationError("secret 原始字节校验失败")
    if repos.source_meta.get_record() != data["source_meta"]:
        raise MigrationVerificationError("source_meta 时间/名称校验失败")


def _verify_collections(repos, data):
    if repos.port_entries.list_entries() != data["entries"]:
        raise MigrationVerificationError("port_entries 校验失败")
    if repos.disabled.list_disabled() != data["disabled"]:
        raise MigrationVerificationError("disabled_nodes 校验失败")
    if repos.chains.get_chains() != data["chains"]:
        raise MigrationVerificationError("node_chains 校验失败")
    delays, delays_ts = data["delays"]
    got_delays, got_ts = repos.delays.get_last_delays()
    if got_delays != delays or (delays and got_ts != delays_ts):
        raise MigrationVerificationError("last_delays/mtime 校验失败")
    if repos.ipq.load() != data["ipq"]:
        raise MigrationVerificationError("ipq 三键校验失败")
    if repos.sources.list_sources() != data["sources"]:
        raise MigrationVerificationError("sources 索引校验失败")


def _record_import_events(store, result, data, now):
    repos = StoreRepositories(store)
    for err in result["state_errors"]:
        repos.events.append(
            "legacy_import_error",
            {"file": err["file"], "reason": err["reason"],
             "kept": err["kept"]}, severity="error", ts=now)
    for source_id in result["source_files_missing"]:
        repos.events.append(
            "legacy_source_missing", {"source_id": source_id},
            severity="warning", ts=now)
    for drop in result["dropped_bindings"]:
        repos.events.append(
            "legacy_setting_binding_dropped",
            {"field": "country_bindings", **drop},
            severity="warning", ts=now)
    for entry in result["source_warnings"]:
        repos.events.append(
            "legacy_source_normalized_dropped", entry,
            severity="warning", ts=now)
    for entry in result["ipq_warnings"]:
        repos.events.append(
            "legacy_ipq_record_dropped", entry,
            severity="warning", ts=now)
    summary = {
        "settings": len(data["settings"]),
        "port_entries": len(data["entries"]),
        "disabled": len(data["disabled"]),
        "chains": len(data["chains"]),
        "delays": len(data["delays"][0]),
        "sources": len(data["sources"]),
        "state_errors": len(result["state_errors"]),
        "generated": list(result["generated"]),
        "dropped_bindings": len(result["dropped_bindings"]),
        "source_warnings": len(result["source_warnings"]),
        "ipq_warnings": len(result["ipq_warnings"]),
    }
    repos.events.append("legacy_imported", summary, ts=now)
    repos.decisions.append(
        "legacy_import", "state.sqlite3", summary,
        reason="initial_legacy_state_migration", ts=now)


def new_import_result():
    return {
        "migrated": False,
        "action": "migrated",
        "state_errors": [],
        "generated": [],
        "source_files_missing": [],
        "dropped_bindings": [],
        "source_warnings": [],
        "ipq_warnings": [],
        "legacy_ports": dict(DEFAULT_LOCAL_PORTS),
        "backup": None,
    }


def import_legacy_into_store(paths, store, *, now, strict=False, backup=False,
                             record_events=True, port_range=None, env=None):
    """读旧文件 -> 单事务写 store -> 校验 -> events/decision/pending。"""
    if port_range is None:
        port_range, _source = resolve_port_range(paths, env=env)
    result = new_import_result()
    result["port_range"] = list(port_range)
    if backup:
        result["backup"] = backup_legacy_state(paths, now=now)
    data = _read_all_legacy(paths, now, result, strict, port_range)
    data["legacy_ports"] = dict(result["legacy_ports"])
    repos = StoreRepositories(store)
    with store.transaction():
        _write_data(repos, data, store, now, port_range)
        _verify_core(repos, data)
        _verify_collections(repos, data)
        if record_events:
            _record_import_events(store, result, data, now)
        store.mark_export_dirty("legacy_import", ts=now)
        store.set_meta("legacy_import_state", "done", ts=now)
        store.set_meta("legacy_imported_at", str(float(now)), ts=now)
    result["migrated"] = True
    result["source_meta"] = data["source_meta"]
    return result


def _remove_db_files(db_path):
    for suffix in ("", "-wal", "-shm"):
        path = db_path + suffix
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def initialize_empty_state(paths, *, now=None, allow_broken_evidence=False,
                           lock_timeout=30.0, port_range=None, env=None):
    """空库初始化；损坏证据/坏端口配置/已有库都不静默放过。"""
    return _initialize_empty_state_locked(
        paths, now, allow_broken_evidence=allow_broken_evidence,
        lock_timeout=lock_timeout, port_range=port_range, env=env)


def _initialize_empty_state_locked(paths, now, allow_broken_evidence=False,
                                   lock_timeout=30.0, port_range=None,
                                   env=None):
    now = time.time() if now is None else float(now)
    if port_range is None:
        # 空库也要校验端口段配置：坏 ports.conf / 坏 env 不能静默退回默认段
        # （M2-6 组合根同样显式解析，口径一致）。
        port_range, _source = resolve_port_range(paths, env=env)
    with startup_lock(paths, timeout=lock_timeout):
        guard_db_files(paths, allow=allow_broken_evidence, ts=now)
        if os.path.exists(paths.state_db_path):
            with StateStore(
                    paths,
                    allow_broken_evidence=allow_broken_evidence) as store:
                marker = store.get_meta("legacy_import_state")
            if marker in ("empty", "done"):
                # 已有库（迁移过/已初始化过）：保留既有 marker，不改写成 empty。
                result = new_import_result()
                result["action"] = "already_initialized"
                return result
            raise StoreError(
                "state.sqlite3 已存在但 legacy_import_state=%r 不是已知状态"
                "（empty/done）：拒绝把它当作空库重新标记（需人工确认）" % (marker,))
        with StateStore(
                paths, allow_broken_evidence=allow_broken_evidence) as store:
            repos = StoreRepositories(store)
            with store.transaction():
                repos.events.append(
                    "state_initialized", {"schema_version": 1}, ts=now)
                store.set_meta("legacy_import_state", "empty", ts=now)
                store.set_meta(
                    "state_initialized_at", str(float(now)), ts=now)
        if allow_broken_evidence:
            archive_broken_db_evidence(
                paths.state_db_path, paths.backup_root, now=now)
    result = new_import_result()
    result["action"] = "initialized_empty"
    return result


def _already_result(paths):
    result = new_import_result()
    result["action"] = "already_migrated"
    return result


def _unique_temp_db_path(base, tag):
    return "%s.%s.%d.%d" % (base, tag, os.getpid(), time.time_ns())


def _migrate_locked(paths, now, backup, strict, port_range, env,
                    allow_broken_evidence):
    if os.path.exists(paths.state_db_path):
        with StateStore(
                paths,
                allow_broken_evidence=allow_broken_evidence) as store:
            marker = store.get_meta("legacy_import_state")
        if marker == "done":
            return _already_result(paths)
        if marker == "empty":
            result = new_import_result()
            result["action"] = "already_initialized"
            return result
        raise StoreError(
            "state.sqlite3 已存在但 legacy_import_state 未知：拒绝覆盖")
    if not has_legacy_files(paths):
        return initialize_empty_state(
            paths, now=now, allow_broken_evidence=allow_broken_evidence,
            port_range=port_range, env=env)
    if port_range is None:
        port_range, _source = resolve_port_range(paths, env=env)
    backup_res = backup_legacy_state(paths, now=now) if backup else None
    temp_db = _unique_temp_db_path(paths.state_db_path, "migrate")
    temp_store = StateStore(paths.with_db_path(temp_db))
    try:
        result = import_legacy_into_store(
            paths, temp_store, now=now, strict=strict, backup=False,
            record_events=True, port_range=port_range)
    except BaseException:
        temp_store.close()
        _remove_db_files(temp_db)
        raise
    temp_store.close()
    for suffix in ("-wal", "-shm"):
        try:
            os.unlink(temp_db + suffix)
        except FileNotFoundError:
            pass
    atomic.ensure_private_dir(paths.runtime_dir, 0o700)
    os.replace(temp_db, paths.state_db_path)
    os.chmod(paths.state_db_path, 0o600)
    atomic.fsync_dir(paths.runtime_dir)
    final_store = StateStore(
        paths, allow_broken_evidence=allow_broken_evidence)
    try:
        export_res = export_legacy_state(
            paths, final_store, now=now, ports=result["legacy_ports"],
            port_range=port_range)
    finally:
        final_store.close()
    if allow_broken_evidence:
        archive_broken_db_evidence(
            paths.state_db_path, paths.backup_root, now=now)
    result["backup"] = backup_res
    result["export"] = export_res
    result["action"] = "migrated"
    return result


def migrate_legacy_state(paths, *, now=None, backup=True, strict=False,
                         port_range=None, env=None,
                         allow_broken_evidence=False, lock_timeout=30.0):
    now = time.time() if now is None else float(now)
    with startup_lock(paths, timeout=lock_timeout):
        guard_db_files(paths, allow=allow_broken_evidence, ts=now)
        return _migrate_locked(
            paths, now, backup, strict, port_range, env,
            allow_broken_evidence)
