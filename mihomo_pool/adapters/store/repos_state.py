"""状态表 repository：settings/secret/local/meta/entries/chains/delays/ipq/sources。"""
import base64
import copy
from collections.abc import Mapping
import json

from .errors import StoreError
from .normalize import (DEFAULT_PORT_RANGE, DEFAULT_SETTINGS,
                        KNOWN_SETTING_KEYS, clean_country_bindings,
                        normalize_ipq, normalize_last_delays,
                        normalize_node_chains, normalize_port_entries,
                        normalize_source_meta, normalize_sources)
from .paths import resolve_port_range


def _ts(store, ts):
    return store.now() if ts is None else float(ts)


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _plain_defaults():
    """``DEFAULT_SETTINGS`` 的可变副本（常量是不可变映射，嵌套值转回真 dict）。"""
    plain = {}
    for key, value in DEFAULT_SETTINGS.items():
        plain[key] = dict(value) if isinstance(value, Mapping) else value
    return plain


class SettingsRepository:
    def __init__(self, store, port_range=None):
        self.store = store
        self.port_range = port_range

    def _resolve_range(self, port_range):
        if port_range is not None:
            return port_range
        if self.port_range is not None:
            return self.port_range
        parsed, _source = resolve_port_range(self.store.paths)
        return parsed

    def get_all(self):
        rows = self.store.query(
            "SELECT key, value_json FROM settings ORDER BY key")
        out = {}
        for row in rows:
            if row["key"] in KNOWN_SETTING_KEYS:
                out[row["key"]] = json.loads(row["value_json"])
        return out

    def get_effective(self, defaults=None, port_range=None):
        base = copy.deepcopy(dict(defaults) if isinstance(defaults, dict)
                             else _plain_defaults())
        base.update(self.get_all())
        base["country_bindings"] = clean_country_bindings(
            base.get("country_bindings"), self._resolve_range(port_range))
        return base

    def replace_all(self, mapping, ts=None, port_range=None):
        if not isinstance(mapping, dict):
            raise ValueError("settings 必须是 dict")
        unknown = sorted(set(mapping) - set(KNOWN_SETTING_KEYS))
        if unknown:
            raise ValueError("settings 含未知键：%s" % ", ".join(unknown))
        ts = _ts(self.store, ts)
        values = {}
        effective_range = None
        for key, value in mapping.items():
            if key == "country_bindings":
                if effective_range is None:
                    effective_range = self._resolve_range(port_range)
                value = clean_country_bindings(value, effective_range,
                                               strict=True)
            values[key] = value
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM settings")
            for key, value in values.items():
                conn.execute(
                    "INSERT INTO settings(key, value_json, updated_at) "
                    "VALUES (?, ?, ?)", (key, _json(value), ts))
        return values

    def set_many(self, patch, ts=None, port_range=None):
        if not isinstance(patch, dict):
            raise ValueError("settings patch 必须是 dict")
        ts = _ts(self.store, ts)
        effective_range = None
        with self.store.transaction() as conn:
            for key, value in patch.items():
                if key not in KNOWN_SETTING_KEYS:
                    raise ValueError("settings 含未知键：%s" % key)
                if key == "country_bindings":
                    if effective_range is None:
                        effective_range = self._resolve_range(port_range)
                    value = clean_country_bindings(
                        value, effective_range, strict=True)
                conn.execute(
                    "INSERT INTO settings(key, value_json, updated_at) "
                    "VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                    "value_json=excluded.value_json, "
                    "updated_at=excluded.updated_at",
                    (key, _json(value), ts))


class SecretsRepository:
    def __init__(self, store):
        self.store = store

    def get_secret(self):
        row = self.store.query_one(
            "SELECT value FROM secrets WHERE name='secret'")
        return row["value"] if row is not None else None

    def get_secret_raw(self):
        raw = self.store.get_meta("secret_raw_b64")
        if not raw:
            return None
        try:
            return base64.b64decode(raw.encode("ascii"), validate=True)
        except (ValueError, UnicodeError):
            return None

    def set_secret(self, value, ts=None, raw_bytes=None):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("secret 必须是非空字符串")
        stripped = value.strip()
        raw = None
        if raw_bytes is not None:
            if not isinstance(raw_bytes, (bytes, bytearray)):
                raise ValueError("raw_bytes 必须是 bytes")
            raw = bytes(raw_bytes)
            try:
                if raw.decode("utf-8").strip() != stripped:
                    raise ValueError("raw_bytes 与 secret 归一值不一致")
            except UnicodeDecodeError:
                raise ValueError("raw_bytes 不是合法 UTF-8") from None
            if raw == stripped.encode("utf-8"):
                raw = None
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO secrets(name, value, updated_at) "
                "VALUES ('secret', ?, ?) ON CONFLICT(name) DO UPDATE SET "
                "value=excluded.value, updated_at=excluded.updated_at",
                (stripped, ts))
            if raw is None:
                conn.execute(
                    "DELETE FROM meta WHERE key='secret_raw_b64'")
            else:
                encoded = base64.b64encode(raw).decode("ascii")
                conn.execute(
                    "INSERT INTO meta(key, value, updated_at) "
                    "VALUES ('secret_raw_b64', ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at", (encoded, ts))


class LocalIdentityRepository:
    def __init__(self, store):
        self.store = store

    def get_identity(self):
        row = self.store.query_one(
            "SELECT uuid, path FROM local_identity WHERE id=1")
        if row is None:
            return None
        cf_base = self.store.get_meta("cf_base")
        return {"uuid": row["uuid"], "path": row["path"],
                "cf_base": cf_base or ""}

    def set_identity(self, uuid, path, cf_base="", ts=None):
        if not isinstance(uuid, str) or not uuid.strip():
            raise ValueError("uuid 必须是非空字符串")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("path 必须是非空字符串")
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO local_identity(id, uuid, path, updated_at) "
                "VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "uuid=excluded.uuid, path=excluded.path, "
                "updated_at=excluded.updated_at", (uuid, path, ts))
            conn.execute(
                "INSERT INTO meta(key, value, updated_at) "
                "VALUES ('cf_base', ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value, updated_at=excluded.updated_at",
                (str(cf_base or ""), ts))

    def update_cf_base(self, cf_base, ts=None):
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM local_identity WHERE id=1").fetchone()
            if row is None:
                raise StoreError("local identity 不存在：拒绝只写 cf_base")
            conn.execute(
                "INSERT INTO meta(key, value, updated_at) "
                "VALUES ('cf_base', ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "value=excluded.value, updated_at=excluded.updated_at",
                (str(cf_base or ""), ts))


class SourceMetaRepository:
    def __init__(self, store):
        self.store = store

    def get_record(self):
        row = self.store.query_one(
            "SELECT name, imported_ts, imported_at, ts_source "
            "FROM merged_source WHERE id=1")
        if row is None:
            return None
        return {
            "name": row["name"],
            "imported_ts": row["imported_ts"],
            "imported_at": row["imported_at"],
            "ts_source": row["ts_source"],
        }

    def set_record(self, meta, ts=None):
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            if meta is None:
                conn.execute("DELETE FROM merged_source WHERE id=1")
                return
            normalized = normalize_source_meta(meta)
            if normalized is None:
                raise ValueError("source_meta 记录无可用时间/字段")
            conn.execute(
                "INSERT INTO merged_source(id, name, imported_ts, "
                "imported_at, ts_source, source_sha256, source_size, "
                "updated_at) VALUES (1, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
                "imported_ts=excluded.imported_ts, "
                "imported_at=excluded.imported_at, "
                "ts_source=excluded.ts_source, "
                "source_sha256=excluded.source_sha256, "
                "source_size=excluded.source_size, "
                "updated_at=excluded.updated_at",
                (normalized.get("name"), normalized.get("imported_ts"),
                 normalized.get("imported_at"), normalized.get("ts_source"),
                 meta.get("source_sha256"), meta.get("source_size"), ts))


class PortEntriesRepository:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _row_to_entry(row):
        return {
            "port": int(row["port"]),
            "name": row["name"],
            "mode": row["mode"],
            "members": json.loads(row["members_json"]),
            "users": json.loads(row["users_json"]),
            "via": row["via"],
            "note": row["note"],
            "enabled": bool(row["enabled"]),
            "auto_country": row["auto_country"],
        }

    def list_entries(self):
        rows = self.store.query(
            "SELECT port, name, mode, members_json, users_json, via, note, "
            "enabled, auto_country FROM port_entries ORDER BY port")
        return [self._row_to_entry(row) for row in rows]

    def replace_entries(self, entries, ts=None):
        ts = _ts(self.store, ts)
        normalized = normalize_port_entries(entries)
        if normalized is None:
            raise ValueError("port_entries 形状非法")
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM port_entries")
            for entry in normalized:
                conn.execute(
                    "INSERT INTO port_entries(port, name, mode, "
                    "members_json, users_json, via, note, enabled, "
                    "auto_country, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (entry["port"], entry["name"], entry["mode"],
                     _json(entry["members"]), _json(entry["users"]),
                     entry["via"], entry["note"],
                     1 if entry["enabled"] else 0, entry["auto_country"],
                     ts, ts))
        return normalized

    def count(self):
        return int(self.store.query_one(
            "SELECT COUNT(*) AS n FROM port_entries")["n"])


class NodeOverridesRepository:
    def __init__(self, store):
        self.store = store

    def list_disabled(self):
        rows = self.store.query(
            "SELECT node_name FROM node_overrides WHERE disabled=1 "
            "ORDER BY node_name")
        return [row["node_name"] for row in rows]

    def set_disabled(self, names, ts=None):
        if isinstance(names, str):
            raise ValueError("disabled_nodes 必须是名称列表")
        ts = _ts(self.store, ts)
        cleaned = sorted({str(name) for name in names})
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM node_overrides")
            for name in cleaned:
                conn.execute(
                    "INSERT INTO node_overrides(node_name, disabled, reason, "
                    "updated_at) VALUES (?, 1, '', ?)", (name, ts))
        return cleaned

    def count_disabled(self):
        return int(self.store.query_one(
            "SELECT COUNT(*) AS n FROM node_overrides WHERE disabled=1")["n"])


class NodeChainsRepository:
    def __init__(self, store):
        self.store = store

    def get_chains(self):
        rows = self.store.query(
            "SELECT target, via, updated_ts FROM node_chains ORDER BY target")
        out = {}
        for row in rows:
            rec = {"via": row["via"]}
            if row["updated_ts"] is not None:
                rec["updated_ts"] = row["updated_ts"]
            out[row["target"]] = rec
        return out

    def replace_chains(self, chains, ts=None):
        normalized = normalize_node_chains(chains)
        if normalized is None:
            raise ValueError("node_chains 形状非法")
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM node_chains")
            for target, rec in normalized.items():
                conn.execute(
                    "INSERT INTO node_chains(target, via, updated_ts, "
                    "updated_at) VALUES (?, ?, ?, ?)",
                    (target, rec["via"], rec.get("updated_ts"), ts))
        return normalized

    def count(self):
        return int(self.store.query_one(
            "SELECT COUNT(*) AS n FROM node_chains")["n"])


class DelaysRepository:
    def __init__(self, store):
        self.store = store

    def get_last_delays(self):
        rows = self.store.query(
            "SELECT node_name, value_json FROM last_delays "
            "ORDER BY node_name")
        mapping = {}
        for row in rows:
            mapping[row["node_name"]] = json.loads(row["value_json"])
        raw_ts = self.store.get_meta("last_delays_ts")
        ts = None
        if raw_ts is not None:
            try:
                ts = float(raw_ts)
            except (TypeError, ValueError):
                ts = None
        if not mapping:
            ts = None
        return mapping, ts

    def set_last_delays(self, mapping, measured_at, ts=None):
        if not isinstance(mapping, dict):
            raise ValueError("last_delays 必须是 dict")
        cleaned = {}
        for node, value in mapping.items():
            if not isinstance(node, str):
                raise ValueError("last_delays 节点名必须是字符串")
            if isinstance(value, bool):
                raise ValueError("last_delays 不接受 bool")
            if isinstance(value, int) or value == "x":
                cleaned[node] = value
            else:
                raise ValueError("last_delays 值必须是 int 或 'x'：%r" % value)
        if isinstance(measured_at, bool):
            raise ValueError("measured_at 不接受 bool")
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM last_delays")
            for node, value in cleaned.items():
                conn.execute(
                    "INSERT INTO last_delays(node_name, value_json, "
                    "measured_at, updated_at) VALUES (?, ?, ?, ?)",
                    (node, _json(value), measured_at, ts))
            if measured_at is None:
                conn.execute(
                    "DELETE FROM meta WHERE key='last_delays_ts'")
            else:
                conn.execute(
                    "INSERT INTO meta(key, value, updated_at) "
                    "VALUES ('last_delays_ts', ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (str(float(measured_at)), ts))
        return cleaned

    def count(self):
        return int(self.store.query_one(
            "SELECT COUNT(*) AS n FROM last_delays")["n"])


class IpqRepository:
    def __init__(self, store):
        self.store = store

    def load(self):
        nodes = {
            row["node_name"]: json.loads(row["ipq_json"])
            for row in self.store.query(
                "SELECT node_name, ipq_json FROM node_health")
        }
        ips = {
            row["ip"]: json.loads(row["data_json"])
            for row in self.store.query("SELECT ip, data_json FROM ip_cache")
        }
        node_ip = {}
        for row in self.store.query(
                "SELECT node_name, ip, ts FROM node_ip"):
            rec = {"ip": row["ip"]}
            if row["ts"] is not None:
                rec["ts"] = row["ts"]
            node_ip[row["node_name"]] = rec
        return {"nodes": nodes, "ips": ips, "node_ip": node_ip}

    def save(self, payload, ts=None):
        normalized = normalize_ipq(payload)
        if normalized is None:
            raise ValueError("ipq 必须是 dict")
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM node_health")
            conn.execute("DELETE FROM ip_cache")
            conn.execute("DELETE FROM node_ip")
            for node, rec in normalized["nodes"].items():
                conn.execute(
                    "INSERT INTO node_health(node_name, ipq_json, updated_at) "
                    "VALUES (?, ?, ?)", (node, _json(rec), ts))
            for ip, rec in normalized["ips"].items():
                conn.execute(
                    "INSERT INTO ip_cache(ip, data_json, updated_at) "
                    "VALUES (?, ?, ?)", (ip, _json(rec), ts))
            for node, rec in normalized["node_ip"].items():
                if not isinstance(rec, dict) or not rec.get("ip"):
                    continue
                value_ts = rec.get("ts")
                if isinstance(value_ts, bool) or not isinstance(
                        value_ts, (int, float)):
                    value_ts = None
                conn.execute(
                    "INSERT INTO node_ip(node_name, ip, ts, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (node, str(rec["ip"]), value_ts, ts))


_SOURCE_KNOWN_KEYS = frozenset((
    "id", "name", "kind", "location", "url", "enabled", "order", "sha256",
    "sha256_short", "size", "imported_at", "nodes", "cron", "next_run",
    "last_attempt", "last_run", "last_status", "last_error", "last_diff",
    "doc_path",
))


def _source_insert_values(rec, position, ts):
    extra = {k: v for k, v in rec.items() if k not in _SOURCE_KNOWN_KEYS}
    optional_text = {
        key: (None if rec.get(key) is None else str(rec.get(key)))
        if key in rec else None
        for key in ("name", "kind", "location", "url", "sha256",
                    "sha256_short", "imported_at")
    }

    def opt_int(key):
        value = rec.get(key) if key in rec else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return int(value)

    enabled = None
    if "enabled" in rec and rec["enabled"] is not None:
        enabled = 1 if bool(rec["enabled"]) else 0
    last_diff = rec.get("last_diff")
    last_diff_json = (_json(last_diff) if isinstance(last_diff, dict)
                      else None)
    doc_path = rec.get("doc_path") if isinstance(rec.get("doc_path"), str) \
        else None
    return (
        str(rec["id"]), optional_text["name"], optional_text["kind"],
        optional_text["location"], optional_text["url"], enabled,
        opt_int("order"), optional_text["sha256"],
        optional_text["sha256_short"], opt_int("size"),
        optional_text["imported_at"], opt_int("nodes"),
        str(rec.get("cron") or ""),
        rec.get("next_run") if isinstance(rec.get("next_run"), (int, float))
        and not isinstance(rec.get("next_run"), bool) else None,
        rec.get("last_attempt") if isinstance(
            rec.get("last_attempt"), (int, float))
        and not isinstance(rec.get("last_attempt"), bool) else None,
        rec.get("last_run") if isinstance(rec.get("last_run"), (int, float))
        and not isinstance(rec.get("last_run"), bool) else None,
        str(rec.get("last_status") or "never"),
        str(rec.get("last_error") or ""), last_diff_json, doc_path,
        _json(extra), int(position), ts,
    )


class SourcesRepository:
    def __init__(self, store):
        self.store = store

    def replace_sources(self, sources, ts=None):
        normalized = normalize_sources(sources)
        if normalized is None:
            raise ValueError("sources 索引必须是列表")
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM sources")
            for pos, rec in enumerate(normalized):
                conn.execute(
                    "INSERT INTO sources(id, name, kind, location, url, "
                    "enabled, sort_order, sha256, sha256_short, size, "
                    "imported_at, nodes_count, cron, next_run, last_attempt, "
                    "last_run, last_status, last_error, last_diff_json, "
                    "doc_path, extra_json, position, updated_at) VALUES "
                    "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "?, ?, ?, ?, ?)", _source_insert_values(rec, pos, ts))
        return normalized

    def list_sources(self):
        rows = self.store.query(
            "SELECT * FROM sources ORDER BY position, id")
        out = []
        for row in rows:
            rec = {"id": row["id"]}
            rec.update(json.loads(row["extra_json"] or "{}"))
            for key, col in (("name", "name"), ("kind", "kind"),
                             ("location", "location"), ("url", "url"),
                             ("order", "sort_order"),
                             ("sha256", "sha256"),
                             ("sha256_short", "sha256_short"),
                             ("size", "size"), ("imported_at", "imported_at"),
                             ("nodes", "nodes_count")):
                if row[col] is not None:
                    rec[key] = row[col]
            if row["enabled"] is not None:
                rec["enabled"] = bool(row["enabled"])
            rec["cron"] = row["cron"]
            rec["next_run"] = row["next_run"]
            rec["last_attempt"] = row["last_attempt"]
            rec["last_run"] = row["last_run"]
            rec["last_status"] = row["last_status"]
            rec["last_error"] = row["last_error"]
            rec["last_diff"] = (json.loads(row["last_diff_json"])
                                if row["last_diff_json"] else None)
            if row["doc_path"] is not None:
                rec["doc_path"] = row["doc_path"]
            out.append(rec)
        return out

    def count(self):
        return int(self.store.query_one(
            "SELECT COUNT(*) AS n FROM sources")["n"])


class PolicyStateRepository:
    def __init__(self, store):
        self.store = store

    def get_effective(self, port):
        row = self.store.query_one(
            "SELECT effective_members_json, updated_at, note "
            "FROM entry_policy_state WHERE port=?", (int(port),))
        if row is None:
            return None
        return {
            "port": int(port),
            "effective_members": json.loads(row["effective_members_json"]),
            "updated_at": row["updated_at"],
            "note": row["note"],
        }

    def set_effective(self, port, members, note="", ts=None):
        ts = _ts(self.store, ts)
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO entry_policy_state(port, "
                "effective_members_json, updated_at, note) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(port) DO UPDATE SET "
                "effective_members_json=excluded.effective_members_json, "
                "updated_at=excluded.updated_at, note=excluded.note",
                (int(port), _json(list(members)), ts, str(note or "")))
