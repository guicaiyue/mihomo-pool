"""旧状态文件的宽容归一（迁移读取 / 导出格式 / 纯校验）。"""
import copy
import re
import secrets
import time
import uuid
from types import MappingProxyType

from .paths import DEFAULT_PORT_RANGE

DEFAULT_SETTINGS = MappingProxyType({
    "max_ms": 500,
    "keywords": "",
    "test_url": "http://www.gstatic.com/generate_204",
    "ttl_s": 30,
    "node_name": "",
    "auto_test_s": 300,
    "test_parallel": 8,
    "ipq_enabled": 1,
    "ipq_ipapi_key": "",
    "country_zones": 0,
    "country_threshold_ms": 1000,
    "country_bindings": MappingProxyType({}),
})
KNOWN_SETTING_KEYS = tuple(DEFAULT_SETTINGS)
ENTRY_MODES = ("random", "sticky", "specify", "chain")
IPQ_TTL = 172800
NODE_IP_TTL = 21600
HISTORY_MAX_FILES = 50
SOURCE_SCHEDULE_DEFAULTS = MappingProxyType({
    "cron": "",
    "next_run": None,
    "last_attempt": None,
    "last_run": None,
    "last_status": "never",
    "last_error": "",
    "last_diff": None,
})
SOURCE_SCHEDULE_STATUSES = ("never", "running", "ok", "failed")
DEFAULT_LOCAL_PORTS = MappingProxyType({
    "mixed_port": 7893,
    "vless_port": 17990,
    "cfws_port": 8443,
})
KNOWN_COUNTRY_CODES = frozenset((
    "AE", "AR", "AT", "AU", "BE", "BG", "BO", "BR", "CA", "CH", "CL", "CN",
    "CO", "CZ", "DE", "DK", "EE", "EG", "ES", "FI", "FR", "GB", "GE", "GR",
    "HK", "HR", "HU", "ID", "IE", "IL", "IN", "IR", "IT", "JP", "KE", "KH",
    "KR", "KZ", "LA", "LK", "LT", "LU", "LV", "MA", "MD", "MM", "MN", "MX",
    "MY", "NG", "NL", "NO", "NP", "NZ", "PA", "PE", "PH", "PK", "PL", "PT",
    "PY", "QA", "RO", "RS", "RU", "SA", "SE", "SG", "SI", "SK", "TH", "TR",
    "TW", "UA", "US", "UY", "UZ", "VE", "VN", "ZA",
))


def _num_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return float(value)


def _meta_stamp(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))


def clean_country_bindings(raw, port_range=DEFAULT_PORT_RANGE, strict=False,
                           dropped=None):
    """国家→端口绑定：只收两位已知国家码 + 端口范围内的整数端口。"""
    out = {}
    if raw is None:
        return out
    if not isinstance(raw, dict):
        if strict:
            raise ValueError("country_bindings 要写成 {国家码: 端口}")
        if dropped is not None:
            dropped.append({"country": None, "port": raw,
                            "reason": "not_mapping"})
        return out
    first, last = port_range
    for code, port in raw.items():
        code = str(code or "").strip().upper()
        if code not in KNOWN_COUNTRY_CODES:
            if strict:
                raise ValueError(
                    "country_bindings 里的国家码 %r 不认识（用两位码，如 JP）"
                    % code)
            if dropped is not None:
                dropped.append({"country": code, "port": port,
                                "reason": "unknown_country"})
            continue
        try:
            port = int(port)
        except (TypeError, ValueError):
            if strict:
                raise ValueError(
                    "country_bindings 里 %s 的端口不是整数：%r"
                    % (code, port)) from None
            if dropped is not None:
                dropped.append({"country": code, "port": port,
                                "reason": "invalid_port"})
            continue
        if not (first <= port <= last):
            if strict:
                raise ValueError(
                    "country_bindings 里 %s 的端口 %d 不在允许范围 %d-%d 内"
                    % (code, port, first, last))
            if dropped is not None:
                dropped.append({"country": code, "port": port,
                                "reason": "out_of_range",
                                "allowed": [first, last]})
            continue
        if strict and port in out.values():
            other = next(k for k, v in out.items() if v == port)
            raise ValueError(
                "country_bindings 里 %s 和 %s 都绑到了端口 %d"
                % (other, code, port))
        out[code] = port
    return out


def normalize_settings(raw, port_range=DEFAULT_PORT_RANGE, dropped=None):
    """只保留已知键；country_bindings 宽容清洗；非 dict 返回 None（坏状态）。"""
    if not isinstance(raw, dict):
        return None
    out = {}
    for key in KNOWN_SETTING_KEYS:
        if key not in raw:
            continue
        if key == "country_bindings":
            out[key] = clean_country_bindings(
                raw[key], port_range, dropped=dropped)
        else:
            out[key] = raw[key]
    return out


def normalize_local(raw):
    """旧 local.json 只信任 uuid/path/cf_base；端口由构造参数/env 覆盖。"""
    if not isinstance(raw, dict):
        return None
    uid = raw.get("uuid")
    path = raw.get("path")
    if not (isinstance(uid, str) and uid.strip()
            and isinstance(path, str) and path.strip()):
        return None
    cf_base = raw.get("cf_base")
    cf_base = cf_base.strip() if isinstance(cf_base, str) else ""
    return {"uuid": uid, "path": path, "cf_base": cf_base}


def generate_local_identity():
    return {
        "uuid": str(uuid.uuid4()),
        "path": "/ws-" + secrets.token_hex(4),
        "cf_base": "",
    }


def normalize_secret_text(text):
    value = text.strip() if isinstance(text, str) else ""
    return value or None


def normalize_source_meta(raw):
    """读 source_meta 记录；无可用时间返回 None；不改写导入时间语义。"""
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else None
    ts = raw.get("imported_ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        ts = None
    at = raw.get("imported_at")
    at = at.strip() if isinstance(at, str) and at.strip() else None
    if ts is None and at:
        try:
            ts = time.mktime(time.strptime(at, "%Y-%m-%d %H:%M:%S"))
        except (ValueError, OverflowError):
            ts = None
    if at is None and ts is not None:
        at = _meta_stamp(ts)
    if ts is None and at is None:
        return None
    ts_source = raw.get("ts_source")
    if ts_source not in ("record", "file", None):
        ts_source = "record"
    if ts_source is None:
        ts_source = "record"
    return {
        "name": name,
        "imported_ts": float(ts) if ts is not None else None,
        "imported_at": at,
        "ts_source": ts_source,
    }


def _normalize_entry(raw):
    if not isinstance(raw, dict):
        return None
    try:
        port = int(raw.get("port"))
    except (TypeError, ValueError):
        return None
    mode = str(raw.get("mode") or "random").strip().lower()
    members = []
    for name in raw.get("members") or []:
        name = str(name or "").strip()
        if name and name not in members:
            members.append(name)
    users = {}
    raw_users = raw.get("users")
    if isinstance(raw_users, dict):
        for acct, node in raw_users.items():
            acct = str(acct or "").strip()
            if acct:
                users[acct] = str(node or "").strip()
    auto_country = str(raw.get("auto_country") or "").strip().upper()
    if auto_country not in KNOWN_COUNTRY_CODES:
        auto_country = ""
    return {
        "port": port,
        "name": str(raw.get("name") or "").strip()[:60],
        "mode": mode if mode in ENTRY_MODES else "random",
        "members": members,
        "users": users,
        "via": str(raw.get("via") or "").strip(),
        "note": str(raw.get("note") or "").strip()[:200],
        "enabled": bool(raw.get("enabled", True)),
        "auto_country": auto_country,
    }


def normalize_port_entries(raw):
    """接受 {entries:[...]} 与旧裸数组；非法返回 None（坏状态）。"""
    if isinstance(raw, dict):
        if "entries" not in raw or not isinstance(raw.get("entries"), list):
            return None
        items = raw["entries"]
    elif isinstance(raw, list):
        items = raw
    else:
        return None
    out = []
    seen = set()
    for item in items:
        entry = _normalize_entry(item)
        if entry is None or entry["port"] in seen:
            continue
        seen.add(entry["port"])
        out.append(entry)
    return sorted(out, key=lambda e: e["port"])


def normalize_disabled(raw):
    """disabled_nodes 只接受数组；非数组返回 None（坏状态）。"""
    if not isinstance(raw, list):
        return None
    return sorted({str(item) for item in raw})


def normalize_node_chains(raw):
    """接受 {"chains": {...}} 与旧裸映射；兼容字符串记录。"""
    if not isinstance(raw, dict):
        return None
    mapping = raw.get("chains") if isinstance(raw.get("chains"), dict) else raw
    out = {}
    for target, item in mapping.items():
        target = str(target or "").strip()
        if not target:
            continue
        if isinstance(item, str):
            via = item.strip()
            updated_ts = None
        elif isinstance(item, dict):
            via = str(item.get("via") or "").strip()
            updated_ts = item.get("updated_ts")
            if isinstance(updated_ts, bool) or not isinstance(
                    updated_ts, (int, float)):
                updated_ts = None
        else:
            continue
        if not via:
            continue
        rec = {"via": via}
        if updated_ts is not None:
            rec["updated_ts"] = updated_ts
        out[target] = rec
    return {key: out[key] for key in sorted(out)}


def normalize_last_delays(raw):
    """返回 (clean_mapping, dropped_count)；只接受 int(非 bool) 或 "x"。"""
    if not isinstance(raw, dict):
        return None, 0
    out = {}
    dropped = 0
    for node, value in raw.items():
        if not isinstance(node, str):
            dropped += 1
            continue
        if isinstance(value, bool):
            dropped += 1
            continue
        if isinstance(value, int):
            out[node] = value
        elif value == "x":
            out[node] = "x"
        else:
            dropped += 1
    return out, dropped


def ipq_record_sources(rec):
    if not isinstance(rec, dict):
        return []
    srcs = ["ip-api"]
    if isinstance(rec.get("risk"), int):
        srcs.append("ipapi.is")
    if isinstance(rec.get("pc_risk"), int):
        srcs.append("proxycheck")
    if isinstance(rec.get("sfs_appears"), int):
        srcs.append("stopforumspam")
    return srcs


def _clean_node_ip(node_ip, dropped=None):
    cleaned = {}
    for name, rec in node_ip.items():
        if not isinstance(rec, dict):
            if dropped is not None:
                dropped.append({"node": str(name), "reason": "not_dict"})
            continue
        ip = rec.get("ip")
        if ip is None or isinstance(ip, (dict, list)):
            if dropped is not None:
                dropped.append({"node": str(name), "reason": "missing_ip"})
            continue
        ip_text = str(ip).strip()
        if not ip_text:
            if dropped is not None:
                dropped.append({"node": str(name), "reason": "missing_ip"})
            continue
        item = {"ip": ip_text}
        ts = rec.get("ts")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            if ts == ts and ts not in (float("inf"), float("-inf")):
                item["ts"] = ts
        elif "ts" in rec and rec.get("ts") is not None:
            if dropped is not None:
                dropped.append({"node": str(name), "reason": "bad_ts"})
        cleaned[name] = item
    return cleaned


def normalize_ipq(raw, dropped=None):
    """三顶层宽容归一；旧节点画像缺 score_parts/sources 按 ipq_record_sources 补齐。"""
    if not isinstance(raw, dict):
        return None
    nodes_raw = raw.get("nodes") if isinstance(raw.get("nodes"), dict) else {}
    nodes = {}
    for name, rec in nodes_raw.items():
        if not isinstance(rec, dict):
            if dropped is not None:
                dropped.append({"node": str(name), "reason": "bad_node"})
            continue
        item = dict(rec)
        if not (isinstance(item.get("score_parts"), int)
                and isinstance(item.get("sources"), list)):
            srcs = ipq_record_sources(item)
            item["score_parts"] = len(srcs)
            item["sources"] = srcs
        nodes[name] = item
    ips = raw.get("ips") if isinstance(raw.get("ips"), dict) else {}
    node_ip = raw.get("node_ip") if isinstance(raw.get("node_ip"), dict) else {}
    return {
        "nodes": nodes,
        "ips": copy.deepcopy(ips),
        "node_ip": _clean_node_ip(node_ip, dropped),
    }


def _cron_field_values(text, lo, hi):
    if not text:
        return None
    values = set()
    for part in text.split(","):
        if not part:
            return None
        if "/" in part:
            base, _sep, step_text = part.partition("/")
            if "/" in step_text or not base or not step_text:
                return None
            if not re.fullmatch(r"\d+", step_text):
                return None
            step = int(step_text)
            if step <= 0:
                return None
            has_step = True
        else:
            base, step, has_step = part, 1, False
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            left, _sep, right = base.partition("-")
            if (not left or not right or "-" in right
                    or not re.fullmatch(r"\d+", left)
                    or not re.fullmatch(r"\d+", right)):
                return None
            start, end = int(left), int(right)
            if start > end:
                return None
        else:
            if not re.fullmatch(r"\d+", base):
                return None
            start = int(base)
            end = hi if has_step else start
        if not (lo <= start <= hi and lo <= end <= hi):
            return None
        values.update(range(start, end + 1, step))
    return values or None


def _cron_expr_valid(expr):
    if not isinstance(expr, str) or not expr.strip():
        return False
    if expr.strip().startswith("@"):
        return False
    parts = expr.strip().split()
    if len(parts) != 5:
        return False
    ranges = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
    parsed = []
    for text, (lo, hi) in zip(parts, ranges):
        vals = _cron_field_values(text, lo, hi)
        if vals is None:
            return False
        parsed.append(vals)
    if parts[2] != "*" and parts[4] == "*":
        possible = False
        for month in parsed[3]:
            max_day = 29 if month == 2 else (
                30 if month in (4, 6, 9, 11) else 31)
            if any(day <= max_day for day in parsed[2]):
                possible = True
                break
        if not possible:
            return False
    return True


def _normalize_source_optionals(out):
    for key in ("name", "kind", "location", "url", "sha256",
                "sha256_short", "imported_at"):
        if key in out:
            if out[key] is None:
                out.pop(key, None)
            else:
                out[key] = str(out[key])
    for key in ("order", "size", "nodes"):
        if key not in out:
            continue
        value = out[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            out.pop(key, None)
        elif value != value or value in (float("inf"), float("-inf")):
            out.pop(key, None)
        else:
            out[key] = int(value)
    if "enabled" in out:
        if out["enabled"] is None:
            out.pop("enabled", None)
        else:
            out["enabled"] = bool(out["enabled"])
    if "doc_path" in out and (
            not isinstance(out["doc_path"], str)
            or not out["doc_path"].strip()):
        out.pop("doc_path", None)
    return out


def normalize_source_record(raw):
    """来源索引单行宽容归一；缺调度字段=未设置/未运行，不编时间/0。"""
    out = copy.deepcopy(dict(raw))
    src_id = str(out.get("id") or "").strip()
    if not src_id:
        return None
    out["id"] = src_id
    for key, default in SOURCE_SCHEDULE_DEFAULTS.items():
        out.setdefault(key, default)
    cron_raw = out.get("cron")
    out["cron"] = cron_raw.strip() if isinstance(cron_raw, str) else ""
    for key in ("next_run", "last_attempt", "last_run"):
        out[key] = _num_or_none(out.get(key))
    status = out.get("last_status")
    if status not in SOURCE_SCHEDULE_STATUSES:
        status = "never"
    if status == "running":
        status = "failed"
        if not out.get("last_error"):
            out["last_error"] = "上次刷新在重启前未完成"
    out["last_status"] = status
    out["last_error"] = str(out.get("last_error") or "")
    if not isinstance(out.get("last_diff"), dict):
        out["last_diff"] = None
    if not out["cron"] or not _cron_expr_valid(out["cron"]):
        out["next_run"] = None
    out = _normalize_source_optionals(out)
    sha = out.get("sha256")
    if isinstance(sha, str) and sha and not out.get("sha256_short"):
        out["sha256_short"] = sha[:16]
    return out


def normalize_sources(raw, now=None, dropped=None):
    """sources.json 只接受数组；跳过无 id 的行；非法根返回 None（坏状态）。"""
    if not isinstance(raw, list):
        return None
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        rec = normalize_source_record(item)
        if rec is not None:
            if rec["id"] in seen:
                if dropped is not None:
                    dropped.append({"id": rec["id"],
                                    "reason": "duplicate_id"})
                continue
            seen.add(rec["id"])
            out.append(rec)
    return out
