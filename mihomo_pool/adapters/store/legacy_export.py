"""旧格式状态文件导出 + manifest 最后原子落盘 + pending 重试。"""
import json
import os
from collections.abc import Mapping

from . import atomic, manifest as manifest_mod
from .errors import ExportError
from .normalize import DEFAULT_LOCAL_PORTS
from .repositories import StoreRepositories

LOCAL_PORTS_META_KEY = "local_ports"


def normalize_ports(ports, base_ports=None):
    base = dict(DEFAULT_LOCAL_PORTS if base_ports is None else base_ports)
    if ports is None:
        return {key: int(base[key]) for key in DEFAULT_LOCAL_PORTS}
    if not isinstance(ports, Mapping):
        raise ValueError("ports 必须是 dict")
    out = {}
    for key in ("mixed_port", "vless_port", "cfws_port"):
        value = ports.get(key, base.get(key, DEFAULT_LOCAL_PORTS[key]))
        if isinstance(value, bool):
            raise ValueError("ports 值不能是 bool：%r" % (value,))
        try:
            out[key] = int(value)
        except (TypeError, ValueError):
            raise ValueError("ports.%s 不是整数：%r" % (key, value)) from None
    return out


def _ports_from_meta(store):
    raw = store.get_meta(LOCAL_PORTS_META_KEY)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return normalize_ports(data)
    except ValueError:
        return None


def _ports_from_existing_local(target_paths):
    path = target_paths.local_path
    if not os.path.isfile(path) or os.path.islink(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    out = {}
    for key in ("mixed_port", "vless_port", "cfws_port"):
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        out[key] = value
    return out


def _resolve_ports(store, target_paths, ports):
    meta = _ports_from_meta(store)
    file_ports = _ports_from_existing_local(target_paths)
    base = meta or file_ports or DEFAULT_LOCAL_PORTS
    return normalize_ports(ports, base_ports=base), meta


def _persist_ports_meta(store, ports, meta_ports, ts):
    if meta_ports == ports:
        return False
    encoded = json.dumps(ports, sort_keys=True, ensure_ascii=False)
    store.set_meta(LOCAL_PORTS_META_KEY, encoded, ts=ts)
    return True


def _manifest_generation(path):
    manifest, err = manifest_mod.read_manifest(path)
    if err is None:
        return int(manifest["export_generation"])
    return 0


def _dump(value, *, indent=None, ensure_ascii=False):
    return json.dumps(value, ensure_ascii=ensure_ascii,
                      indent=indent).encode("utf-8")


def _file_specs(paths, store, target_paths, ports):
    repos = StoreRepositories(store)
    specs = []

    def add(rel, path, data, mtime=None, untouched=False):
        specs.append({"rel": rel, "path": path, "data": data,
                      "mtime": mtime, "untouched": untouched})

    settings = repos.settings.get_all()
    if settings or os.path.isfile(target_paths.settings_path):
        add("runtime/settings.json", target_paths.settings_path,
            _dump(settings, indent=2))
    ident = repos.local.get_identity()
    if ident is not None:
        payload = {
            "uuid": ident["uuid"],
            "path": ident["path"],
            "mixed_port": ports["mixed_port"],
            "vless_port": ports["vless_port"],
            "cfws_port": ports["cfws_port"],
            "cf_base": ident["cf_base"],
        }
        add("runtime/local.json", target_paths.local_path,
            _dump(payload, indent=2))
    secret = repos.secrets.get_secret()
    if secret is not None:
        raw_secret = repos.secrets.get_secret_raw()
        secret_data = secret.encode("utf-8")
        if raw_secret is not None:
            try:
                if raw_secret.decode("utf-8").strip() == secret:
                    secret_data = raw_secret
            except UnicodeDecodeError:
                pass
        add("runtime/secret", target_paths.secret_path, secret_data)
    meta = repos.source_meta.get_record()
    if meta is not None:
        add("runtime/source_meta.json", target_paths.source_meta_path,
            _dump(meta, indent=2))
    entries = repos.port_entries.list_entries()
    if entries or os.path.isfile(target_paths.port_entries_path):
        add("runtime/port_entries.json", target_paths.port_entries_path,
            _dump({"entries": entries}, indent=2))
    disabled = repos.disabled.list_disabled()
    if disabled or os.path.isfile(target_paths.disabled_nodes_path):
        add("runtime/disabled_nodes.json", target_paths.disabled_nodes_path,
            _dump(disabled, indent=1))
    chains = repos.chains.get_chains()
    if chains or os.path.isfile(target_paths.node_chains_path):
        add("runtime/node_chains.json", target_paths.node_chains_path,
            _dump({"chains": chains}, indent=2))
    delays, delays_ts = repos.delays.get_last_delays()
    if delays or os.path.isfile(target_paths.last_delays_path):
        add("runtime/last_delays.json", target_paths.last_delays_path,
            _dump(delays, ensure_ascii=True), mtime=delays_ts)
    ipq = repos.ipq.load()
    if any(ipq[key] for key in ("nodes", "ips", "node_ip")) or os.path.isfile(
            target_paths.ipq_path):
        add("runtime/ipq.json", target_paths.ipq_path, _dump(ipq))
    sources = repos.sources.list_sources()
    if sources or os.path.isfile(target_paths.sources_index_path):
        add("configs/sources.json", target_paths.sources_index_path,
            _dump(sources, indent=2))
    prune_src = paths.history_prune_state_path
    if os.path.isfile(prune_src):
        with open(prune_src, "rb") as fh:
            prune_data = fh.read()
        same_path = os.path.abspath(prune_src) == os.path.abspath(
            target_paths.history_prune_state_path)
        add("configs/history/.prune-state.json",
            target_paths.history_prune_state_path, prune_data,
            untouched=same_path)
    return specs


def _write_specs(specs, now):
    files = {}
    for spec in specs:
        if os.path.islink(spec["path"]):
            raise ExportError(
                "拒绝导出到符号链接状态文件：%s" % spec["path"])
        if not spec["untouched"]:
            atomic.write_if_changed_bytes(spec["path"], spec["data"],
                                          mode=0o600)
            mtime = spec["mtime"]
            if mtime is not None:
                current = os.path.getmtime(spec["path"])
                if abs(current - float(mtime)) > 1e-6:
                    os.utime(spec["path"], (float(mtime), float(mtime)))
        files[spec["rel"]] = {
            "sha256": atomic.sha256_bytes(spec["data"]),
            "size": len(spec["data"]),
            "exported_at": float(now),
        }
    return files


class LegacyExporter:
    def __init__(self, paths, store, *, target_root=None, port_range=None):
        self.paths = paths
        self.store = store
        self.port_range = port_range
        self.target_paths = (manifest_target_paths(target_root, paths)
                             if target_root else paths)

    def _append_event(self, generation, count, now):
        StoreRepositories(self.store).events.append(
            "legacy_export", {"generation": int(generation),
                              "files": int(count)}, ts=now)

    def export(self, *, now=None, ports=None, force=False, port_range=None):
        now = self.store.now() if now is None else float(now)
        with self.store._write_lock:
            resolved, meta_ports = _resolve_ports(
                self.store, self.target_paths, ports)
            return self._export_locked(
                now, resolved, force, meta_ports)

    def _export_locked(self, now, ports, force, meta_ports):
        row = self.store.query_one(
            "SELECT generation, pending_generation FROM export_state "
            "WHERE id=1")
        if row is None:
            raise ExportError("export_state 行缺失")
        pending = row["pending_generation"]
        if pending is None and not force:
            return {
                "action": "up_to_date",
                "generation": int(row["generation"]),
                "pending": False,
            }
        if force:
            floor = max(_manifest_generation(
                self.target_paths.manifest_path),
                int(pending) if pending is not None else 0)
            generation = self.store.mark_export_dirty(
                "force_export", ts=now, min_generation=floor)
        else:
            generation = int(pending)
        ports_changed = _persist_ports_meta(
            self.store, ports, meta_ports, now)
        existing, err = manifest_mod.read_manifest(
            self.target_paths.manifest_path)
        if (not force and not ports_changed and err is None
                and existing["export_generation"] == generation):
            missing, modified, _extra = manifest_mod._compare_files(
                self.target_paths, existing)
            if not missing and not modified:
                self.store.confirm_export(generation, ts=now)
                self._append_event(generation, len(existing["files"]), now)
                return {
                    "action": "confirmed_existing",
                    "generation": generation,
                    "files": len(existing["files"]),
                }
        try:
            atomic.ensure_private_dir(self.target_paths.runtime_dir, 0o700)
            specs = _file_specs(self.paths, self.store, self.target_paths,
                                ports)
            files = _write_specs(specs, now)
            manifest_obj = manifest_mod.build_manifest(generation, files, now)
            manifest_mod.write_manifest(self.target_paths.manifest_path,
                                        manifest_obj)
        except Exception as exc:
            try:
                self.store.record_export_failure(generation, str(exc), ts=now)
            except Exception:
                pass
            raise ExportError(
                "legacy export generation %d 失败：%s"
                % (generation, exc)) from exc
        try:
            self.store.confirm_export(generation, ts=now)
        except Exception as exc:
            try:
                self.store.record_export_failure(generation, str(exc), ts=now)
            except Exception:
                pass
            raise ExportError(
                "legacy export 确认 generation %d 失败：%s"
                % (generation, exc)) from exc
        self._append_event(generation, len(files), now)
        return {
            "action": "exported",
            "generation": generation,
            "files": len(files),
        }


def manifest_target_paths(target_root, paths):
    from .paths import StatePaths
    return StatePaths(target_root)


def export_legacy_state(paths, store, *, now=None, ports=None,
                        target_root=None, force=False, port_range=None):
    return LegacyExporter(
        paths, store, target_root=target_root,
        port_range=port_range).export(
        now=now, ports=ports, force=force, port_range=port_range)
