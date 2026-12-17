"""改前语义的独立参考实现（b594731 的逐字复刻，只把 ``self.xxx`` 换成参数）。

`tests/test_domain_m1_2.py` 用它对 domain 做差分。这里**不许**引用
`mihomo_pool.domain.*` 的任何函数——引用了就变成「同一个函数调两次」，正是
check-m1-2 指出的伪差分。唯一的例外是数据表（`COUNTRY_*` / `_IPQ_KW`），它们
另有一组金标断言钉着取值，表一改差分就红。

`mihomo_mgr` 只用来取异常类（抛出的类型/文案要与旧实现一样）；取的是身份，
不影响判据。
"""
import hashlib
import math
import re

import mihomo_mgr as m

# 改前的 `_IPQ_KW`（b594731 L689-693）。抄一份金标，不读 domain。
IPQ_KW = (
    "hosting", "datacenter", "data center", "vps", "vpn", "cloud",
    "dedicated", "server", "colo", "机房", "数据中心", "托管", "云",
    "digitalocean", "ovh", "hetzner", "linode", "vultr", "leaseweb", "contabo",
)
IPQ_SOURCES = ("ip-api", "ipapi.is", "proxycheck", "stopforumspam")
PORT_RANGE_MIN, PORT_RANGE_MAX = 10000, 65535
DEFAULT_PORT_RANGE = (20000, 20999)


# ── config ────────────────────────────────────────────────────────────
def state_file_consequence(path):
    """base 收完整 path，先取 basename 再查表。"""
    import os
    from mihomo_pool.domain.config import STATE_FILE_CONSEQUENCE
    return STATE_FILE_CONSEQUENCE.get(
        os.path.basename(path), "这份状态按空的处理")


def clean_country_bindings(raw, port_range, strict=False, centroid=None):
    out = {}
    if raw is None:
        return out
    if not isinstance(raw, dict):
        if strict:
            raise m.PoolError("country_bindings 要写成 {国家码: 端口}")
        return out
    first, last = port_range
    for code, port in raw.items():
        code = str(code or "").strip().upper()
        if code not in centroid:
            if strict:
                raise m.PoolError("country_bindings 里的国家码 %r 不认识（用两位码，如 JP）" % code)
            continue
        try:
            port = int(port)
        except (TypeError, ValueError):
            if strict:
                raise m.PoolError("country_bindings 里 %s 的端口不是整数：%r" % (code, port)) from None
            continue
        if not (first <= port <= last):
            if strict:
                raise m.PoolError("country_bindings 里 %s 的端口 %d 不在允许范围 %d-%d 内"
                                  % (code, port, first, last))
            continue
        if port in out.values() and strict:
            other = next(k for k, v in out.items() if v == port)
            raise m.PoolError("country_bindings 里 %s 和 %s 都绑到了端口 %d" % (other, code, port))
        out[code] = port
    return out


def backoff_delay(attempt, base_s, cap_s):
    attempt = max(1, int(attempt))
    return min(int(cap_s), int(base_s) * (2 ** (attempt - 1)))


def size_text(n):
    n = int(n)
    if n < 1024:
        return "%d B" % n
    value = n / 1024.0
    for unit in ("KB", "MB", "GB"):
        rounded = round(value, 1)
        if rounded < 1024 or unit == "GB":
            return "%.1f %s" % (rounded, unit)
        value /= 1024.0
    return "%.1f GB" % value


def parse_port_range(text, default=DEFAULT_PORT_RANGE):
    first, last = default
    found = False
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip() != "range":
            continue
        val = val.strip()
        match = re.fullmatch(r"(\d{4,5})\s*[-~]\s*(\d{4,5})", val)
        if not match:
            raise m.ConfigError(
                "ports.conf 的 range 要写成 <first>-<last>（如 20000-20999），实际是 %r" % val)
        first, last = int(match.group(1)), int(match.group(2))
        found = True
    if not (PORT_RANGE_MIN <= first <= last <= PORT_RANGE_MAX):
        raise m.ConfigError(
            "端口范围 %d-%d 非法：两端都要是 5 位数且在 %d-%d 之间，first 不能大于 last"
            % (first, last, PORT_RANGE_MIN, PORT_RANGE_MAX))
    return (first, last), found


def keywords_split(raw):
    return [k.strip().lower() for k in re.split(r"[,，]", str(raw or "")) if k.strip()]


def keywords_match(name, keywords):
    kws = keywords_split(keywords)
    if not kws:
        return True
    low = str(name).lower()
    return any(k in low for k in kws)


# ── geo ───────────────────────────────────────────────────────────────
def haversine_km(a, b):
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = (math.sin(dlat / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(min(1.0, h)))


def name_region_hint(name, centroid):
    token = str(name or "").strip()
    if not token:
        return ""
    head = token.split("-")[0].split("_")[0].strip().upper()
    return head if head in centroid else ""


def country_code(name, info, centroid, name_codes, label_codes):
    """base：英文名（ip-api）→ 中文展示名 → 两位码，最后用名字里的地区码。"""
    raw = str((info or {}).get("country") or "").strip() if isinstance(info, dict) else ""
    if raw:
        key = raw.lower()
        if key in name_codes:
            return name_codes[key]
        if raw in label_codes:
            return label_codes[raw]
        head = raw.upper()
        if head in centroid:
            return head
    return name_region_hint(name, centroid)


def country_label(code, labels):
    code = str(code or "").upper()
    return labels.get(code) or code


# ── quality ───────────────────────────────────────────────────────────
def quality_tags(q):
    if not isinstance(q, dict):
        return []
    pc = str(q.get("pc_type") or "").strip().lower()
    tags = ["hosting" if q.get("hosting") else "residential"]
    if q.get("mobile") or pc == "mobile":
        tags.append("mobile")
    if q.get("proxy") or pc in ("vpn", "socks", "proxy"):
        tags.append("proxy")
    if q.get("tor") or pc == "tor":
        tags.append("tor")
    return tags


def node_availability(delay_ms, max_ms, disabled=False, tested=False):
    if disabled:
        return False, "disabled"
    if not isinstance(delay_ms, int):
        return False, "timeout" if tested else "untested"
    if delay_ms <= int(max_ms):
        return True, "ok"
    return False, "timeout"


def auto_test_counts(delays, max_ms, names=None, disabled=()):
    names = list(delays) if names is None else list(names)
    off = set(disabled or ())
    measured = usable = 0
    limit = int(max_ms)
    for name in names:
        val = delays.get(name)
        if not isinstance(val, int):
            continue
        measured += 1
        if name not in off and val <= limit:
            usable += 1
    return measured, usable


def stable_index(key, n):
    if n <= 0:
        raise m.PoolError("没有可用节点")
    digest = hashlib.md5(str(key).encode("utf-8")).hexdigest()
    return int(digest, 16) % n


def _num_or_none(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def ipq_asn_kw(info):
    texts = []
    for k in ("as", "isp", "org", "asn_org", "company"):
        v = info.get(k)
        if isinstance(v, str):
            texts.append(v)
        elif k == "company" and isinstance(v, dict):
            texts.append(str(v.get("name") or ""))
    blob = " ".join(texts).lower()
    return sorted({kw for kw in IPQ_KW if kw in blob})


def ipq_scored_parts(info):
    out = []
    s1 = 100
    if ipq_asn_kw(info):
        s1 -= 15
    if info.get("hosting"):
        s1 -= 35
    if info.get("proxy"):
        s1 -= 25
    if info.get("mobile"):
        s1 = min(100, s1 + 5)
    out.append(("ip-api", max(0, min(100, s1))))
    if isinstance(info.get("risk_score"), int):
        s2 = 100 - int(info["risk_score"])
        if (info.get("is_datacenter") or info.get("is_vpn") or info.get("is_proxy")
                or info.get("is_tor") or info.get("is_abuser")):
            s2 -= 15
        out.append(("ipapi.is", max(0, min(100, s2))))
    if isinstance(info.get("pc_risk"), int):
        s3 = 100 - int(info["pc_risk"])
        if str(info.get("pc_type") or "").lower() in ("vpn", "socks", "proxy", "hosting"):
            s3 -= 15
        out.append(("proxycheck", max(0, min(100, s3))))
    if isinstance(info.get("sfs_appears"), int):
        s4 = 100 - int(info["sfs_appears"]) * 25
        out.append(("stopforumspam", max(0, min(100, s4))))
    return out


def ipq_score(info):
    parts = [part for _src, part in ipq_scored_parts(info)]
    score = int(round(sum(parts) / len(parts)))
    if info.get("proxy") or str(info.get("pc_type") or "").lower() in ("vpn", "socks", "proxy"):
        kind = "代理"
    elif info.get("hosting") or str(info.get("pc_type") or "").lower() == "hosting":
        kind = "机房"
    else:
        kind = "住宅"
    return score, kind


def ipq_score_sources(info):
    return [src for src, _part in ipq_scored_parts(info)]


def ipq_record_sources(rec):
    if not isinstance(rec, dict):
        return list(IPQ_SOURCES[:1])
    srcs = ["ip-api"]
    if isinstance(rec.get("risk"), int):
        srcs.append("ipapi.is")
    if isinstance(rec.get("pc_risk"), int):
        srcs.append("proxycheck")
    if isinstance(rec.get("sfs_appears"), int):
        srcs.append("stopforumspam")
    return srcs


def ipq_info_geo_ts(info):
    if not isinstance(info, dict):
        return None
    for key in ("geo_ts", "ts"):
        val = info.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    return None


def ipq_geo_complete(info):
    if not isinstance(info, dict):
        return False
    lat = _num_or_none(info.get("lat"))
    lon = _num_or_none(info.get("lon"))
    where = (str(info.get("country") or "").strip()
             or str(info.get("city") or "").strip())
    if where:
        return lat is not None and lon is not None
    return True


def ipq_risk_label(risk_score):
    if not isinstance(risk_score, int):
        return None
    if risk_score >= 75:
        return "高风险"
    if risk_score >= 40:
        return "中风险"
    return "低风险"


# ── entries ───────────────────────────────────────────────────────────
def entry_password(secret, port, username):
    salt = str(secret or "mihomo-pool")
    raw = "%s:%d:%s" % (salt, int(port), username)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def specify_users(port, members):
    out = []
    used = set()
    for node in members:
        slug = (re.sub(r"[^A-Za-z0-9]+", "-", str(node)).strip("-").lower()[:12]
                .strip("-") or "node")
        digest = hashlib.sha1(str(node).encode("utf-8")).hexdigest()[:4]
        user = "u%d-%s-%s" % (int(port), slug, digest)
        base = user
        n = 2
        while user in used:
            user = "%s-%d" % (base, n)
            n += 1
        used.add(user)
        out.append({"username": user, "node": node})
    return out


def phase2_doc(doc, plan, skips, names, chain_states, listeners, resolve_path, eff,
               entry_password_fn, specify_users_fn, probe_group, apply_node_chains=None):
    """base `_phase2_doc` 的变换部分（逐句复刻，含 apply 之后才取 chain_states/listeners）。"""
    groups = doc.get("proxy-groups")
    if not isinstance(groups, list):
        groups = []
        doc["proxy-groups"] = groups
    groups[:] = [g for g in groups
                 if not (isinstance(g, dict)
                         and str(g.get("name") or "").startswith("POOL-"))]
    proxies = doc.get("proxies")
    if not isinstance(proxies, list):
        proxies = []
        doc["proxies"] = proxies
    proxies[:] = [p for p in proxies
                  if not (isinstance(p, dict)
                          and str(p.get("name") or "").startswith("POOL-"))]
    if apply_node_chains is not None:
        fresh = apply_node_chains(doc, names)
        if isinstance(fresh, dict):
            chain_states = fresh
    chain_bad = {n for n, st in (chain_states or {}).items() if not st.get("effective")}
    for g in groups:
        if isinstance(g, dict) and g.get("name") == probe_group:
            g["proxies"] = [n for n in names if n not in chain_bad] + ["DIRECT"]
    listeners = list(listeners() if callable(listeners) else (listeners or ()))
    top_rules = []
    made = []
    for item in plan:
        port = item["port"]
        mode = item["mode"]
        group = item["group"]
        members = item["members"]
        if mode == "chain":
            src = next((p for p in proxies
                        if isinstance(p, dict) and p.get("name") == members[0]), None)
            if src is None:
                skips[port] = "落点节点不在配置的 proxies 里（proxy-providers 不支持 chain）"
                continue
            chain_name = group + "-CHAIN"
            chained = dict(src)
            chained["name"] = chain_name
            if members[0] in chain_states:
                path = [members[0]]
            else:
                path = resolve_path(members[0])
            via_eff = eff(item["via"])
            if via_eff not in path:
                path = path + [via_eff]
            chained["dialer-proxy"] = path[1] if len(path) > 1 else item["via"]
            proxies.append(chained)
            groups.append({"name": group, "type": "select", "proxies": [chain_name, "DIRECT"]})
            listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port,
                              "proxy": group})
        elif mode == "random":
            groups.append({"name": group, "type": "load-balance",
                           "strategy": "round-robin", "proxies": [eff(x) for x in members]})
            listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port,
                              "proxy": group})
        elif mode == "sticky":
            groups.append({"name": group, "type": "load-balance",
                           "strategy": "consistent-hashing", "hash-key": "in-user",
                           "proxies": [eff(x) for x in members]})
            users = [{"username": acct, "password": entry_password_fn(port, acct)}
                     for acct in item["users"]]
            listener = {"name": "PORT-%d" % port, "type": "mixed", "port": port}
            if users:
                listener["users"] = users
            listeners.append(listener)
            for acct, node in item["users"].items():
                if node in members and "," not in node:
                    top_rules.append("IN-USER,%s,%s" % (acct, eff(node)))
            top_rules.append("IN-PORT,%d,%s" % (port, group))
        elif mode == "specify":
            groups.append({"name": group, "type": "load-balance",
                           "strategy": "round-robin", "proxies": [eff(x) for x in members]})
            users = []
            for pair in specify_users_fn(port, members):
                users.append({"username": pair["username"],
                              "password": entry_password_fn(port, pair["username"])})
                top_rules.append("IN-USER,%s,%s" % (pair["username"], eff(pair["node"])))
            listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port,
                              "users": users})
            top_rules.append("IN-PORT,%d,%s" % (port, group))
        made.append(item)
    rules = doc.get("rules")
    if not isinstance(rules, list):
        rules = []
    doc["rules"] = top_rules + rules
    doc["listeners"] = listeners
    return made


# ── sources ───────────────────────────────────────────────────────────
def content_meta(data, name):
    return {"name": name, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()[:16]}


def source_meta_record(data, meta_stamp, at_to_epoch):
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else None
    ts = data.get("imported_ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        ts = None
    at = data.get("imported_at")
    at = at.strip() if isinstance(at, str) and at.strip() else None
    if ts is None and at:
        ts = at_to_epoch(at)
    if at is None and ts is not None:
        at = meta_stamp(ts)
    if ts is None and at is None:
        return None
    return {"name": name,
            "imported_ts": float(ts) if ts is not None else None,
            "imported_at": at}


def source_meta(data, name, record, file_mtime, meta_stamp, age_since):
    meta = content_meta(data, name)
    if isinstance(record, dict) and (record.get("imported_ts") is not None
                                     or record.get("imported_at")):
        meta["name"] = record.get("name") or meta["name"]
        meta["ts_source"] = "record"
        meta["imported_ts"] = record.get("imported_ts")
        meta["imported_at"] = (record.get("imported_at")
                               or meta_stamp(record.get("imported_ts")))
    else:
        meta["ts_source"] = "file" if file_mtime is not None else None
        meta["imported_ts"] = float(file_mtime) if file_mtime is not None else None
        meta["imported_at"] = meta_stamp(file_mtime)
    meta["imported_age_s"] = age_since(meta["imported_ts"])
    return meta


def source_schedule_view(src, num_or_none, epoch_text, cron_valid):
    statuses = ("never", "running", "ok", "failed")   # base:_Pool.SOURCE_SCHEDULE_STATUSES
    cron = src.get("cron")
    cron = cron.strip() if isinstance(cron, str) else ""
    valid_cron = False
    if cron:
        try:
            valid_cron = bool(cron_valid(cron))
        except ValueError:
            valid_cron = False
    next_run = num_or_none(src.get("next_run")) if valid_cron and cron else None
    last_attempt = num_or_none(src.get("last_attempt"))
    last_run = num_or_none(src.get("last_run"))
    status = src.get("last_status")
    if status not in statuses:
        status = "never"
    last_diff = src.get("last_diff") if isinstance(src.get("last_diff"), dict) else None
    return {
        "cron": cron,
        "next_run": next_run,
        "next_run_at": epoch_text(next_run),
        "last_attempt": last_attempt,
        "last_attempt_at": epoch_text(last_attempt),
        "last_run": last_run,
        "last_run_at": epoch_text(last_run),
        "last_status": status,
        "last_error": str(src.get("last_error") or ""),
        "last_diff": dict(last_diff) if last_diff is not None else None,
    }


def source_row(src, schedule, audit, loaded, delays_now, max_ms, disabled):
    item = dict(src)
    item.update(schedule)
    a = audit or {}
    state = a.get("file_state") or "unreadable"
    item["file_state"] = state
    item["file_error"] = a.get("file_error") or ""
    if state != "ok":
        for key in ("node_count", "loaded_count", "measured_count", "alive_count",
                    "usable_count", "tested", "merged_count", "skipped_count",
                    "duplicate_count", "other_source_duplicate_count",
                    "name_conflict_count", "invalid_count"):
            item[key] = None
        item["skip_reason"] = item["file_error"]
        return item
    names = a.get("names") or []
    item["node_count"] = len(names)
    item["loaded_count"] = len([n for n in names if n in loaded])
    delays = {}
    for n in names:
        val = delays_now.get(n)
        if isinstance(val, int):
            delays[n] = val
    item["measured_count"] = len(delays)
    item["alive_count"] = len(delays)
    item["usable_count"] = sum(
        1 for n, val in delays.items() if n not in disabled and val <= max_ms)
    item["tested"] = any(n in delays_now for n in names)
    item["merged_count"] = int(a.get("merged_count") or 0)
    item["skipped_count"] = int(a.get("skipped_count") or 0)
    item["duplicate_count"] = int(a.get("duplicate_count") or 0)
    item["other_source_duplicate_count"] = int(a.get("other_source_duplicate_count") or 0)
    item["name_conflict_count"] = int(a.get("name_conflict_count") or 0)
    item["invalid_count"] = int(a.get("invalid_count") or 0)
    item["skip_reason"] = a.get("skip_reason") or ""
    return item


def sources_totals(rows, runtime_node_count):
    merged_total = 0
    merged_known = True
    active = 0
    for item in rows:
        if item.get("enabled") is False:
            continue
        active += 1
        if item.get("file_state") != "ok" or not isinstance(item.get("merged_count"), int):
            merged_known = False
        else:
            merged_total += item["merged_count"]
    if active == 0:
        merged_total = 0
    elif not merged_known:
        merged_total = None
    count_diff = None
    if runtime_node_count is not None and merged_total is not None:
        count_diff = runtime_node_count - merged_total
    return merged_total, count_diff


# ── views ─────────────────────────────────────────────────────────────
def node_row(name, node_type, quality, fresh_value, disabled, tested, source, geo,
             geo_source, lat, lon, ip_ts, info_ts, ip_age_s, quality_age_s, match,
             path, chain_row, tags, max_ms):
    """base `nodes_view` 的一行（逐句复刻）。"""
    q = quality if isinstance(quality, dict) else None
    delay = fresh_value
    if delay == "x" or not isinstance(delay, (int, type(None))):
        delay = None
    row = {
        "name": name,
        "names": [name],
        "aliases": 1,
        "geo": geo,
        "geo_source": geo_source,
        "lat": lat,
        "lon": lon,
        "ip_ts": ip_ts,
        "info_ts": info_ts,
        "type": node_type,
        "delay_ms": delay,
        "tested": tested,
        "quality": q,
        "ip_age_s": ip_age_s,
        "quality_age_s": quality_age_s,
        "disabled": disabled,
        "source": source,
        "sources": [source] if source else [],
        "match": match,
        "ip": str((q or {}).get("ip") or ""),
        "score_parts": (q or {}).get("score_parts"),
        "quality_sources": list((q or {}).get("sources") or []),
        "country": str((q or {}).get("country") or ""),
        "city": str((q or {}).get("city") or ""),
        "isp": str((q or {}).get("isp") or ""),
        "as": str((q or {}).get("as") or ""),
        "tags": tags,
        "path": (lambda p: p if len(p) > 1 else [])(path),
        "chain": chain_row,
        "chain_delay_ms": (chain_row.get("delay_ms") if chain_row else None),
        "chain_path": (list(chain_row.get("path") or [])
                       if chain_row and str(chain_row.get("path_source") or "")
                       .startswith("kernel") else []),
        "path_source": (chain_row.get("path_source") if chain_row else ""),
        "chain_error": (chain_row.get("error") if chain_row else ""),
    }
    row["available"], row["availability"] = node_availability(
        delay, max_ms, disabled, tested)
    return row


def entry_credentials(entry, item, entry_password_fn, specify_users_fn):
    creds = []
    if entry["mode"] == "sticky":
        for acct in entry["users"]:
            creds.append({"user": acct, "node": entry["users"].get(acct, ""),
                          "password": entry_password_fn(entry["port"], acct)})
    elif entry["mode"] == "specify":
        members = item["members"] if item else entry["members"]
        for pair in specify_users_fn(entry["port"], members):
            creds.append({"user": pair["username"], "node": pair["node"],
                          "password": entry_password_fn(entry["port"], pair["username"])})
    return creds


def port_entry_row(entry, item, skips, pool_names, runtime_ok, fresh, probe, proxies,
                   core_up, now_ts, age_text, entry_password_fn, specify_users_fn,
                   state_labels):
    """base `port_entries_view` 的一行（listener 探测两格留给调用方回填）。"""
    view = dict(entry)
    view["group"] = item["group"] if item else ""
    view["members_active"] = list(item["members"]) if item else []
    view["dropped_members"] = list(item["dropped"]) if item else []
    view["skip_reason"] = skips.get(entry["port"], "")
    pool = set(pool_names or [])
    members_known = bool(runtime_ok and pool)
    members_missing = ([str(x) for x in (entry.get("members") or [])
                        if str(x) not in pool] if members_known else [])
    present = [x for x in (entry.get("members") or []) if x not in members_missing]
    if not members_known:
        members_state = "unknown"
    elif not entry.get("members"):
        members_state = "empty"
    elif not present:
        members_state = "dead"
    elif members_missing:
        members_state = "partial"
    else:
        members_state = "ok"
    view["members_missing"] = members_missing
    view["members_state"] = members_state
    if not members_known:
        if view["skip_reason"] == "成员都被禁用或不可用":
            view["skip_reason"] = "内核没就绪，判不了成员是否失效"
        elif view["skip_reason"].startswith("落点节点不可用:"):
            view["skip_reason"] = "内核没就绪，判不了落点节点是否失效"
    stale = []
    if members_known and entry.get("mode") == "sticky":
        members = {str(x) for x in (entry.get("members") or [])}
        users = entry.get("users") or {}
        stale = [str(acct) for acct in sorted(users)
                 if str(users.get(acct) or "") and str(users.get(acct)) not in members]
    view["users_stale"] = stale
    view["repair_available"] = bool(
        members_known and not entry.get("auto_country")
        and (members_missing or view["users_stale"]))
    if probe:
        age = int(max(0, now_ts - float(probe.get("ts") or 0)))
        view["probe"] = dict(probe, age_s=age)
    else:
        view["probe"] = {}
    if item and item["mode"] == "chain":
        if probe:
            age = int(max(0, now_ts - float(probe.get("ts") or 0)))
            if age <= m.PROBE_STATE_TTL_S:
                if probe.get("ok"):
                    state, warn_reason, alive = "ok", "", 1
                else:
                    state, warn_reason, alive = "dead", "实测不通：%s（%s测的）" % (
                        probe.get("error") or "未知原因", age_text(age)), 0
            elif item.get("reason"):
                state, warn_reason, alive = "degraded", item["reason"], 1
            else:
                state, warn_reason, alive = "ok", "", 1
        elif item.get("reason"):
            state, warn_reason, alive = "degraded", item["reason"], 1
        else:
            state, warn_reason, alive = "ok", "", 1
        view["state"] = state
        view["state_label"] = state_labels[state]
        view["warn_reason"] = warn_reason
        view["alive"] = alive
    else:
        view["state"] = ""
        view["state_label"] = ""
        view["warn_reason"] = ""
        view["alive"] = sum(
            1 for x in (view["members_active"] or []) if isinstance(fresh.get(x), int))
    view["listener_ok"] = bool(item and item["group"] in proxies)
    view["listener_state"] = None
    view["bind_note"] = ""
    now = ""
    if item:
        info = proxies.get(item["group"]) or {}
        now = str(info.get("now") or "")
        if item["mode"] == "chain" and not now:
            now = item["group"] + "-CHAIN"
    view["now"] = now
    view["credentials"] = entry_credentials(
        entry, item, entry_password_fn, specify_users_fn)
    return view
