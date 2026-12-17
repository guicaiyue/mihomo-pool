"""M1-2（item 229）纯领域抽取的差分与边界守卫。

这份文件守的是**抽取而不是改写**：`mihomo_pool/domain/*` 里每个函数的语义都必须
与抽取前 `mihomo_mgr.py` 里的那份逐字等价。做法是把改前的实现原样复刻成
``_ref_*``（参数化的纯拷贝，不改一个判据），再和 domain 版逐项比返回值、异常类型与
文案。基线 commit：b594731（`merge: refactor/m1-1-composition-root`）。

三类断言，缺一不可：

1. **差分**：同一组夹具（空 / 缺字段 / 非法 / 重复 / 越界 / 中文名 / ``"x"`` /
   已经解析过的坏 JSON 数据 / 停用 / 超阈值）下，旧实现与新实现的结果必须相等——
   包括异常类（``PoolError`` 的身份）与错误文案。
2. **委托**：`mihomo_mgr` 里的同名符号必须是 domain 的那个对象（薄委托，不是
   复制一份实现），`PoolError` 等异常类的身份也要一致，否则 ``except PoolError``
   在跨模块时会漏。
3. **红线**：domain 里不许出现 IO / 时钟 / 环境 / 可变模块级容器。这一条与
   ``tests/test_architecture.py`` 的 AST 守卫同源，但这里**自证检测器有效**：
   用合成反例先证明守卫能抓住 ``import os`` / ``open()`` / ``time.time()`` /
   ``os.getenv`` / 线程 / 模块级 dict，再看真模块是干净的。
"""
import ast
import copy
import os
import sys
import unittest

import mihomo_mgr as m
from mihomo_pool.domain import config as d_config
from mihomo_pool.domain import entries as d_entries
from mihomo_pool.domain import geo as d_geo
from mihomo_pool.domain import listeners as d_listeners
from mihomo_pool.domain import quality as d_quality
from mihomo_pool.domain import sources as d_sources
from mihomo_pool.domain import views as d_views
from mihomo_pool.domain import zones as d_zones
from mihomo_pool.domain.errors import PoolError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOMAIN_DIR = os.path.join(ROOT, "mihomo_pool", "domain")


# ── 改前实现的原样复刻（只把 self.xxx 换成参数） ──────────────────────────
# 每一份都对应 `git show b594731:mihomo_mgr.py` 的一段；判据、分支顺序、文案一字未改。
def _ref_node_availability(delay_ms, max_ms, disabled=False, tested=False):
    if disabled:
        return False, "disabled"
    if not isinstance(delay_ms, int):
        return False, "timeout" if tested else "untested"
    if delay_ms <= int(max_ms):
        return True, "ok"
    return False, "timeout"


def _ref_auto_test_counts(delays, max_ms, names=None, disabled=()):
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


def _ref_delay_state(name, delays, max_ms, disabled, when):
    delays = delays or {}
    delay = delays.get(name)
    is_off = name in (disabled or ())
    ok, reason = _ref_node_availability(delay, max_ms, is_off, name in delays)
    if ok:
        return True, ""
    if reason == "disabled":
        return False, "已停用：%s" % name
    if reason == "untested":
        return False, "未测速：%s（这批测速里没有它的结果%s）" % (name, when)
    if isinstance(delay, int):
        return False, "偏慢：%s（%dms > 门限 %dms%s）" % (name, delay, max_ms, when)
    return False, "偏慢：%s（测速 timeout，门限 %dms%s）" % (name, max_ms, when)


def _ref_entry_password(secret, port, username):
    import hashlib
    salt = str(secret or "mihomo-pool")
    raw = "%s:%d:%s" % (salt, int(port), username)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _ref_specify_users(port, members):
    import hashlib
    import re
    out = []
    used = set()
    for node in members:
        slug = re.sub(r"[^A-Za-z0-9]+", "-", str(node)).strip("-").lower()[:12].strip("-") or "node"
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


def _ref_zone_threshold(settings):
    try:
        val = int(settings.get("country_threshold_ms"))
    except (TypeError, ValueError):
        return int(m.DEFAULT_SETTINGS["country_threshold_ms"])
    return val if val > 0 else int(m.DEFAULT_SETTINGS["country_threshold_ms"])


def _ref_country_groups(node_list, disabled, last_delays, quality, threshold):
    groups = {}
    for name in node_list:
        if name in disabled:
            continue
        delay = last_delays.get(name)
        if not isinstance(delay, int) or delay > threshold:
            continue
        q = quality.get(name) if isinstance(quality, dict) else None
        code = d_geo.country_code(name, q if isinstance(q, dict) else None)
        if not code:
            continue
        groups.setdefault(code, []).append((delay, name))
    return {code: [n for _, n in sorted(rows)] for code, rows in groups.items()}


def _ref_country_totals(node_list, quality):
    totals = {}
    for name in node_list:
        q = quality.get(name) if isinstance(quality, dict) else None
        code = d_geo.country_code(name, q if isinstance(q, dict) else None)
        if code:
            totals[code] = totals.get(code, 0) + 1
    return totals


def _ref_alloc(used, bindings, code, port_range, entry_ports, busy):
    first, last = port_range
    bound = bindings.get(code)
    if (isinstance(bound, int) and first <= bound <= last
            and bound not in used
            and (bound in entry_ports or not busy(bound))):
        return bound
    for port in range(first, last + 1):
        if port not in used and not busy(port):
            return port
    raise PoolError("端口范围 %d-%d 已经用满，没法定国家分区" % (first, last))


def _ref_zone_plan(wanted, entries, bindings_raw, port_range, busy):
    manual = [e for e in entries if not e.get("auto_country")]
    old_auto = {e.get("auto_country"): e for e in entries if e.get("auto_country")}
    bindings = {code: int(port) for code, port in
                (bindings_raw or {}).items() if code in wanted}
    used = {e["port"] for e in manual}
    ports = {}
    for code in sorted(wanted):
        prev = old_auto.get(code)
        if prev is not None:
            port = int(prev["port"])
            if port in used:
                port = _ref_alloc(used, {}, code, port_range,
                                  {e["port"] for e in entries}, busy)
        else:
            port = _ref_alloc(used, bindings, code, port_range,
                              {e["port"] for e in entries}, busy)
        used.add(port)
        bindings[code] = port
        ports[code] = port
    return ports, bindings


def _ref_chain_state(item, probe, now, age_text):
    if probe:
        age = int(max(0, now - float(probe.get("ts") or 0)))
        if age <= m.PROBE_STATE_TTL_S:
            if probe.get("ok"):
                return "ok", "", 1
            return "dead", "实测不通：%s（%s测的）" % (
                probe.get("error") or "未知原因", age_text(age)), 0
    if item.get("reason"):
        return "degraded", item["reason"], 1
    return "ok", "", 1


def _ref_entry_members_state(entry, node_list, runtime_ok):
    pool = set(node_list or [])
    if not runtime_ok or not pool:
        return [], False
    missing = [str(x) for x in (entry.get("members") or []) if str(x) not in pool]
    return missing, True


def _ref_entry_stale_users(entry):
    if entry.get("mode") != "sticky":
        return []
    members = {str(x) for x in (entry.get("members") or [])}
    users = entry.get("users") or {}
    return [str(acct) for acct in sorted(users)
            if str(users.get(acct) or "") and str(users.get(acct)) not in members]


def _ref_delay_rank(row):
    delay = row.get("delay_ms")
    return (0, delay) if isinstance(delay, int) else (1, 0)


def _ref_node_row_key(row):
    quality = row.get("quality") if isinstance(row.get("quality"), dict) else {}
    score = quality.get("score")
    score = float(score) if isinstance(score, (int, float)) else -1.0
    delay = row.get("delay_ms")
    has_delay = isinstance(delay, int)
    return (
        0 if row.get("available") else 1,
        -score,
        0 if has_delay else 1,
        delay if has_delay else 0,
        str(row.get("name") or ""),
    )


def _ref_merge_rows(ip, group):
    ordered = sorted(
        group,
        key=lambda r: (bool(r["disabled"]), _ref_delay_rank(r), str(r.get("name") or "")),
    )
    best = ordered[0]
    live = [r for r in group if not r["disabled"]] or list(group)
    delays = [r["delay_ms"] for r in live if isinstance(r["delay_ms"], int)]
    sources = []
    for row in ordered:
        for src in row.get("sources") or ([row.get("source")] if row.get("source") else []):
            if src and src not in sources:
                sources.append(src)
    all_disabled = all(r["disabled"] for r in group)
    states = {r["availability"] for r in group}
    if any(r["available"] for r in group):
        available, availability = True, "ok"
    elif all_disabled:
        available, availability = False, "disabled"
    elif "timeout" in states:
        available, availability = False, "timeout"
    else:
        available, availability = False, "untested"
    names = [r["name"] for r in ordered]
    return {
        "name": best["name"],
        "names": names,
        "aliases": len(names),
        "type": best["type"],
        "geo": best.get("geo"),
        "geo_source": best.get("geo_source", ""),
        "lat": best.get("lat"),
        "lon": best.get("lon"),
        "ip_ts": best.get("ip_ts"),
        "info_ts": best.get("info_ts"),
        "path": best.get("path", []),
        "chain": best.get("chain"),
        "chain_delay_ms": best.get("chain_delay_ms"),
        "chain_path": list(best.get("chain_path") or []),
        "path_source": best.get("path_source", ""),
        "chain_error": best.get("chain_error", ""),
        "delay_ms": min(delays) if delays else None,
        "tested": any(r["tested"] for r in live),
        "quality": best["quality"],
        "ip_age_s": best["ip_age_s"],
        "quality_age_s": best["quality_age_s"],
        "score_parts": best.get("score_parts"),
        "quality_sources": list(best.get("quality_sources") or []),
        "disabled": all_disabled,
        "source": best["source"],
        "sources": sources,
        "match": any(r["match"] for r in group),
        "ip": ip,
        "country": best["country"],
        "city": best["city"],
        "isp": best["isp"],
        "as": best["as"],
        "tags": best["tags"],
        "available": available,
        "availability": availability,
    }


def _ref_dedupe_rows(rows):
    groups = {}
    order = []
    out = [r for r in rows if not r.get("ip")]
    for row in rows:
        ip = row.get("ip") or ""
        if not ip:
            continue
        if ip not in groups:
            groups[ip] = []
            order.append(ip)
        groups[ip].append(row)
    for ip in order:
        group = groups[ip]
        out.append(group[0] if len(group) == 1 else _ref_merge_rows(ip, group))
    return out


def _ref_normalize_entry(raw):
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
    return {
        "port": port,
        "name": str(raw.get("name") or "").strip()[:60],
        "mode": mode if mode in m.ENTRY_MODES else "random",
        "members": members,
        "users": users,
        "via": str(raw.get("via") or "").strip(),
        "note": str(raw.get("note") or "").strip()[:200],
        "enabled": bool(raw.get("enabled", True)),
        "auto_country": (str(raw.get("auto_country") or "").strip().upper()
                         if str(raw.get("auto_country") or "").strip().upper()
                         in m.COUNTRY_CENTROID else ""),
    }


def _ref_entry_plan(entries, names, port_range, chain_states, delays, max_ms,
                    disabled, when):
    names = set(names or ())
    chain_bad = {t: str(s.get("error") or "链式配置不可用")
                 for t, s in (chain_states or {}).items() if not s.get("effective")}
    first, last = port_range
    plan = []
    skips = {}
    skip_kinds = {}
    for entry in sorted(entries, key=lambda e: e["port"]):
        port = entry["port"]
        if not entry.get("enabled", True):
            skips[port] = "已停用"
            continue
        if not (first <= port <= last):
            skips[port] = "端口超出范围 %d-%d" % (first, last)
            continue
        mode = entry["mode"]
        members = []
        dropped = []
        for name in entry["members"]:
            if names and name not in names:
                dropped.append(name)
                continue
            if mode == "specify" and "," in name:
                dropped.append(name)
                continue
            members.append(name)
        if not members:
            if mode == "chain" and entry["members"]:
                skips[port] = "落点节点不可用: %s" % entry["members"][0]
                skip_kinds[port] = "landing_dead"
            else:
                skips[port] = "成员都被禁用或不可用"
            continue
        via = entry.get("via") or ""
        hints = []
        if mode == "chain":
            if not via and len(members) > 1:
                via = members[1]
            if not via:
                skips[port] = "chain 缺少 via"
                continue
            if names and via not in names:
                skips[port] = "via 节点不可用: %s" % via
                skip_kinds[port] = "via_dead"
                continue
            if via == members[0]:
                skips[port] = "via 与落点节点相同"
                continue
            if via in chain_bad:
                skips[port] = "节点链式不可用: %s（%s）" % (via, chain_bad[via])
                skip_kinds[port] = "node_chain_dead"
                continue
            _, landing_hint = _ref_delay_state(members[0], delays, max_ms, disabled, when)
            _, via_hint = _ref_delay_state(via, delays, max_ms, disabled, when)
            if landing_hint:
                hints.append(("landing_slow", "落点" + landing_hint))
            if via_hint:
                hints.append(("via_slow", "via " + via_hint))
        else:
            bad = [(x, chain_bad[x]) for x in members if x in chain_bad]
            if bad:
                skips[port] = "节点链式不可用: %s" % "；".join(
                    "%s（%s）" % (x, why) for x, why in bad)
                skip_kinds[port] = "node_chain_dead"
                continue
        plan.append({
            "entry": entry,
            "port": port,
            "mode": mode,
            "group": "POOL-" + str(port),
            "members": members,
            "users": dict(entry.get("users") or {}),
            "via": via,
            "dropped": dropped,
            "hints": hints,
            "reason": "；".join(text for _kind, text in hints),
        })
    return plan, skips, skip_kinds


# ── 夹具 ───────────────────────────────────────────────────────────────
QUALITY = {
    "hk-01": {"ip": "1.1.1.1", "country": "HK", "city": "Hong Kong", "lat": 22.3, "lon": 114.2},
    "hk-02": {"ip": "1.1.1.2", "country": "香港", "city": "Hong Kong"},
    "jp-01": {"ip": "2.2.2.2", "country": "JP", "city": "Tokyo", "lat": 35.6, "lon": 139.7},
    "us-01": {"ip": "3.3.3.3", "country": "", "city": ""},
    "bad-01": "不是 dict",
    "sg-01": {"ip": "4.4.4.4", "country": "SG", "city": "Singapore", "lat": 1.35, "lon": 103.8},
}

NODES = ["hk-01", "hk-02", "jp-01", "us-01", "sg-01", "未知名-01", "x-01",
         "新节点-没测过"]

DELAYS = {
    "hk-01": 120, "hk-02": 300, "jp-01": 900, "us-01": 2000,
    "sg-01": 480, "未知名-01": "x", "x-01": None,
}

ENTRIES = [
    {"port": 20001, "name": "随机", "mode": "random", "members": ["hk-01", "jp-01"],
     "users": {}, "via": "", "note": "", "enabled": True, "auto_country": ""},
    {"port": 20002, "name": "指定", "mode": "specify",
     "members": ["hk-01", "带,逗号"], "users": {}, "via": "", "note": "",
     "enabled": True, "auto_country": ""},
    {"port": 20003, "name": "粘性", "mode": "sticky", "members": ["jp-01"],
     "users": {"alice": "jp-01", "bob": "跑掉了"}, "via": "", "note": "",
     "enabled": True, "auto_country": ""},
    {"port": 20004, "name": "链", "mode": "chain", "members": ["hk-01"],
     "users": {}, "via": "missing-node", "note": "", "enabled": True, "auto_country": ""},
    {"port": 20005, "name": "停用", "mode": "random", "members": ["hk-01"],
     "users": {}, "via": "", "note": "", "enabled": False, "auto_country": ""},
    {"port": 99999, "name": "越界", "mode": "random", "members": ["hk-01"],
     "users": {}, "via": "", "note": "", "enabled": True, "auto_country": ""},
    {"port": 20006, "name": "死成员", "mode": "random", "members": ["gone-a", "gone-b"],
     "users": {}, "via": "", "note": "", "enabled": True, "auto_country": ""},
    {"port": 20007, "name": "自动分区 · 香港", "mode": "random", "members": ["hk-01"],
     "users": {}, "via": "", "note": "", "enabled": True, "auto_country": "HK"},
    {"port": 20008, "name": "链-落点没了", "mode": "chain", "members": ["gone-a"],
     "users": {}, "via": "", "note": "", "enabled": True, "auto_country": ""},
    # via 在名单里但这一批测速里没有它：条目照样生成，只记「未测速」提示。
    {"port": 20009, "name": "链-未测速", "mode": "chain", "members": ["hk-01"],
     "users": {}, "via": "新节点-没测过", "note": "", "enabled": True, "auto_country": ""},
]

CHAIN_STATES = {
    "jp-01": {"effective": False, "error": "via 节点不在池里", "via": "gone", "path": []},
}

PORT_RANGE = (20000, 20010)


def _busy_none(_port):
    return False


def _busy_some(port):
    return port in (20000, 20001, 20005)


class TestFixtureSanity(unittest.TestCase):
    def test_fixture_covers_the_branches_it_claims(self):
        # 夹具本身要真的走到那些分支，否则下面的差分是空转。
        plan, skips, kinds = d_entries.entry_plan(
            ENTRIES, NODES, PORT_RANGE, CHAIN_STATES, DELAYS, 500, (), "；按 10 分钟前那次测速")
        self.assertTrue(plan, "夹具一个条目都没生成")
        self.assertIn(20005, skips)          # 停用
        self.assertIn(99999, skips)          # 越界
        self.assertIn(20006, skips)          # 成员全没
        self.assertIn(20004, skips)          # chain 的 via 死了
        self.assertIn(20008, skips)          # chain 的落点没了
        self.assertEqual("via_dead", kinds[20004])
        self.assertEqual("landing_dead", kinds[20008])
        self.assertEqual(20009, [x["port"] for x in plan if x["port"] == 20009][0])
        self.assertIn("未测速", "".join(r["reason"] for r in plan) + "".join(skips.values()))


# ── 1) 差分：config / geo ──────────────────────────────────────────────
class TestConfigAndGeoDifferential(unittest.TestCase):
    def test_state_file_consequence_takes_full_path(self):
        # 旧签名收完整路径（内部取 basename），domain 版只收 basename：
        # 包装层必须等价，且已知文件名要给得出具体后果（不是兜底那句）。
        for path in ("/a/b/port_entries.json", "settings.json", "", "/x/未知文件.json"):
            self.assertEqual(
                d_config.state_file_consequence(os.path.basename(path)),
                m.state_file_consequence(path), path)
        self.assertIn("端口条目", m.state_file_consequence("/a/b/port_entries.json"))
        self.assertNotEqual(m.state_file_consequence("/a/b/port_entries.json"),
                            m.state_file_consequence("/a/b/未知.json"))

    def test_default_settings_is_a_fresh_mutable_dict(self):
        s1 = d_config.default_settings()
        s2 = d_config.default_settings()
        self.assertIsInstance(s1, dict)
        self.assertIsNot(s1, s2)
        self.assertIsNot(s1["country_bindings"], s2["country_bindings"])
        self.assertEqual(s1, s2)
        self.assertEqual(dict(m.DEFAULT_SETTINGS), s1)
        # 改一份不能污染默认值（M1-1 起这条有测试盯着，这里再守一次）。
        s1["country_bindings"]["HK"] = 20001
        self.assertEqual({}, d_config.default_settings()["country_bindings"])
        self.assertEqual({}, m.DEFAULT_SETTINGS["country_bindings"])

    def test_geo_tables_are_read_only_and_complete(self):
        for table in (d_geo.COUNTRY_CENTROID, d_geo.COUNTRY_LABELS,
                      d_geo.COUNTRY_NAME_CODES):
            with self.assertRaises(TypeError):
                table["XX"] = 1  # type: ignore[index]
        self.assertEqual(m.COUNTRY_CENTROID, dict(d_geo.COUNTRY_CENTROID))
        self.assertEqual(m.COUNTRY_LABELS, dict(d_geo.COUNTRY_LABELS))
        self.assertEqual(m.COUNTRY_NAME_CODES, dict(d_geo.COUNTRY_NAME_CODES))


class TestQualityDifferential(unittest.TestCase):
    def test_availability_and_counts(self):
        for delay in (None, "x", 0, 100, 500, 501, -1, 1.5):
            for disabled in (False, True):
                for tested in (False, True):
                    self.assertEqual(
                        _ref_node_availability(delay, 500, disabled, tested),
                        d_quality.node_availability(delay, 500, disabled, tested),
                        (delay, disabled, tested))
        self.assertEqual(_ref_auto_test_counts(DELAYS, 500, NODES, {"hk-02"}),
                         d_quality.auto_test_counts(DELAYS, 500, NODES, {"hk-02"}))
        extra = dict(DELAYS)
        extra["已删除节点"] = 100
        self.assertEqual(_ref_auto_test_counts(extra, 500, NODES),
                         d_quality.auto_test_counts(extra, 500, names=NODES))


class TestEntriesDifferential(unittest.TestCase):
    def test_normalize_entry_field_by_field(self):
        cases = [None, [], {}, {"port": "abc"}, {"port": 20001},
                 {"port": 20001, "mode": "CHAIN", "members": [" a ", "a", "b", ""],
                  "users": {"u": "n", " ": "x"}, "name": "x" * 80,
                  "note": "y" * 300, "enabled": 0, "auto_country": "hk"},
                 {"port": 20001, "mode": "不存在", "auto_country": "ZZ"},
                 {"port": 20001, "members": "不是列表"}, {"port": 20001, "users": []}]
        for raw in cases:
            want = _ref_normalize_entry(raw)
            got = m.Pool._normalize_entry(raw)
            self.assertEqual(want, got, raw)
            # 键顺序也是回执的一部分（JSON 原样透出），比一次顺序。
            if want is not None:
                self.assertEqual(list(want), list(got), raw)

    def test_delay_state_text_is_identical(self):
        when = "；按 10 分钟前那次测速"
        for name in list(DELAYS) + ["从来没测过"]:
            self.assertEqual(
                _ref_delay_state(name, DELAYS, 500, {"hk-02"}, when),
                d_entries.delay_state(name, DELAYS, 500, {"hk-02"}, when), name)
        # 包装层：不传 batch 时自己读一次可见延迟，返回同一个元组形状。
        pool = m.Pool.__new__(m.Pool)
        pool.settings = dict(m.DEFAULT_SETTINGS)
        pool.disabled_nodes = set()
        pool.last_delays = dict(DELAYS)
        pool.last_delays_ts = None
        self.assertEqual((True, ""), m.Pool._delay_state(pool, "hk-01", (DELAYS, None)))
        self.assertEqual(
            _ref_delay_state("jp-01", DELAYS, 500, set(), "；不知道是哪次测的"),
            m.Pool._delay_state(pool, "jp-01", (DELAYS, None)))

    def test_entry_password_and_specify_users(self):
        for port in (20001, 0, 65535):
            for user in ("alice", "", "香港"):
                self.assertEqual(_ref_entry_password("s3cret", port, user),
                                 d_entries.entry_password("s3cret", port, user))
        self.assertEqual(_ref_entry_password(None, 1, "a"),
                         d_entries.entry_password(None, 1, "a"))
        members = ["香港-01", "hk 01", "Hk01", "", "a" * 40, "同名", "同名"]
        self.assertEqual(_ref_specify_users(20001, members),
                         d_entries.specify_users(20001, members))

    def test_entry_plan_differential(self):
        for names in (NODES, [], None):
            for disabled in ((), ("hk-01",)):
                for chain_states in (CHAIN_STATES, {}):
                    want = _ref_entry_plan(ENTRIES, names, PORT_RANGE, chain_states,
                                           DELAYS, 500, disabled,
                                           "；按 10 分钟前那次测速")
                    got = d_entries.entry_plan(ENTRIES, names, PORT_RANGE, chain_states,
                                               DELAYS, 500, disabled,
                                               "；按 10 分钟前那次测速")
                    self.assertEqual(want, got, (names, disabled, bool(chain_states)))

    def test_entry_plan_chain_survives_slow_via(self):
        # 线上 20004 反证过的语义：测速说死 ≠ 死。via 在名单里就照样生成，只记提示。
        plan, skips, _kinds = d_entries.entry_plan(
            [{"port": 20004, "mode": "chain", "members": ["hk-01", "jp-01"], "users": {},
              "via": "jp-01", "name": "", "note": "", "enabled": True, "auto_country": ""}],
            NODES, PORT_RANGE, {}, {"hk-01": "x", "jp-01": "x"}, 500, (),
            "；不知道是哪次测的")
        self.assertEqual({}, {p: r for p, r in skips.items()})
        self.assertEqual(20004, plan[0]["port"])
        kinds = [k for k, _t in plan[0]["hints"]]
        self.assertEqual(["landing_slow", "via_slow"], kinds)
        self.assertIn("timeout", plan[0]["reason"])

    def test_entry_skip_reasons_filters_disabled(self):
        skips = {20005: "已停用", 20004: "via 节点不可用: x"}
        self.assertEqual([{"port": 20004, "reason": "via 节点不可用: x"}],
                         d_entries.entry_skip_reasons(skips))
        self.assertEqual(2, len(d_entries.entry_skip_reasons(skips, keep_disabled=True)))

    def test_reasons_log_shape(self):
        self.assertEqual("", d_entries.reasons_log({}))
        self.assertEqual("", d_entries.reasons_log(None))
        stats = {"entry_reasons": [{"port": 20004, "kind": "via_slow", "reason": "偏慢"}]}
        self.assertIn("20004", d_entries.reasons_log(stats))


# ── 4) 差分：zones ────────────────────────────────────────────────────


# ── 4) 差分：zones ────────────────────────────────────────────────────
class TestZonesDifferential(unittest.TestCase):
    def test_zone_threshold(self):
        for settings in ({"country_threshold_ms": 800}, {"country_threshold_ms": "800"},
                         {"country_threshold_ms": 0}, {"country_threshold_ms": -5},
                         {"country_threshold_ms": "abc"}, {"country_threshold_ms": None},
                         {}):
            self.assertEqual(_ref_zone_threshold(settings),
                             d_zones.zone_threshold(settings), settings)

    def test_parse_zone_threshold(self):
        for value in (50, 1000, 10000, "500", 49, 10001, "abc", None):
            try:
                want = m.Pool._parse_zone_threshold(value)
            except Exception as exc:  # noqa: BLE001
                want = (type(exc), str(exc))
            try:
                got = d_zones.parse_zone_threshold(value)
            except Exception as exc:  # noqa: BLE001
                got = (type(exc), str(exc))
            self.assertEqual(want, got, value)

    def test_country_groups_and_totals(self):
        for threshold in (500, 1000, 0, 10000):
            for disabled in (set(), {"hk-01", "jp-01"}):
                self.assertEqual(
                    _ref_country_groups(NODES, disabled, DELAYS, QUALITY, threshold),
                    d_zones.country_groups(NODES, disabled, DELAYS, QUALITY, threshold),
                    (threshold, disabled))
        self.assertEqual(_ref_country_totals(NODES, QUALITY),
                         d_zones.country_totals(NODES, QUALITY))

    def test_allocate_zone_port(self):
        entries = [{"port": 20002}, {"port": 20003}]
        entry_ports = {e["port"] for e in entries}
        for used, bindings, busy in (
                ({20002}, {}, _busy_none),
                ({20002}, {"HK": 20003}, _busy_none),
                ({20002}, {"HK": 20005}, _busy_some),
                (set(), {"HK": 20003}, _busy_none),
                (set(), {"HK": 99999}, _busy_none),
        ):
            self.assertEqual(
                _ref_alloc(used, bindings, "HK", PORT_RANGE, entry_ports, busy),
                d_zones.allocate_zone_port(used, bindings, "HK", PORT_RANGE,
                                           entry_ports, busy), (used, bindings))
        full = (20000, 20001)
        with self.assertRaises(PoolError) as a:
            _ref_alloc({20000, 20001}, {}, "HK", full, set(), _busy_none)
        with self.assertRaises(PoolError) as b:
            d_zones.allocate_zone_port({20000, 20001}, {}, "HK", full, set(), _busy_none)
        self.assertEqual(str(a.exception), str(b.exception))

    def test_zone_plan(self):
        wanted = {"HK": ["hk-01"], "JP": ["jp-01"], "SG": ["sg-01"]}
        for entries, bindings, busy in (
                ([], {}, _busy_none),
                ([{"port": 20001, "auto_country": ""},
                  {"port": 20002, "auto_country": "HK"}],
                 {"HK": 20003, "JP": 20004}, _busy_none),
                ([{"port": 20001, "auto_country": "HK"}], {"HK": 20001}, _busy_some),
        ):
            self.assertEqual(
                _ref_zone_plan(wanted, entries, bindings, PORT_RANGE, busy),
                d_zones.zone_plan(wanted, entries, bindings, PORT_RANGE, busy),
                (entries, bindings))

    def test_zone_entries_are_sorted_and_identified_by_country(self):
        wanted = {"SG": ["sg-01"], "HK": ["hk-01"]}
        ports = {"HK": 20001, "SG": 20004}
        made = d_zones.zone_entries(wanted, ports, 1000)
        self.assertEqual([20001, 20004], [e["port"] for e in made])
        self.assertEqual(["HK", "SG"], [e["auto_country"] for e in made])
        self.assertEqual("random", made[0]["mode"])
        self.assertIn("自动分区", made[0]["name"])
        self.assertEqual(["hk-01"], made[0]["members"])
        self.assertIs(made[0]["enabled"], True)

    def test_preview_and_view_rows(self):
        members = {"HK": ["hk-01"], "JP": ["jp-01", "jp-02"]}
        totals = {"HK": 2, "JP": 2, "US": 1}
        rows = d_zones.preview_rows(members, totals, {"HK": 20001, "JP": 20002})
        self.assertEqual(["HK", "JP"], [r["code"] for r in rows])
        self.assertEqual([1, 2], [r["members"] for r in rows])
        self.assertEqual([2, 2], [r["total"] for r in rows])
        view = d_zones.zone_rows(members, totals, {"US": 20009},
                                 {"HK": {"port": 20001, "enabled": True,
                                         "auto_country": "HK"}},
                                 1000, {"HK": d_listeners.LISTENER_FOREIGN})
        self.assertEqual(["HK", "JP", "US"], [r["code"] for r in view])
        hk = view[0]
        self.assertEqual(20001, hk["port"])
        self.assertIn("别人的服务", hk["listen_note"])
        self.assertEqual(20009, view[2]["port"])
        self.assertFalse(view[2]["active"])


# ── 5) 差分：views ────────────────────────────────────────────────────
def _row(**kw):
    row = {
        "name": "n", "type": "vmess", "quality": None, "geo": "日本", "geo_source": "name",
        "lat": None, "lon": None, "ip_ts": None, "info_ts": None, "path": [],
        "chain": None, "chain_delay_ms": None, "chain_path": [], "path_source": "",
        "chain_error": "", "delay_ms": None, "tested": False, "ip_age_s": None,
        "quality_age_s": None, "score_parts": None, "quality_sources": [],
        "disabled": False, "source": "clash", "sources": ["clash"], "match": False,
        "ip": "", "country": "", "city": "", "isp": "", "as": "", "tags": [],
        "available": False, "availability": "untested",
    }
    row.update(kw)
    return row


class TestViewsDifferential(unittest.TestCase):
    def test_chain_state(self):
        now = 1_700_000_000
        age_text = lambda s: "；%d 秒前测的" % s  # noqa: E731
        for item, probe in (
                ({"reason": ""}, None),
                ({"reason": "偏慢：x"}, None),
                ({}, {"ts": now - 10, "ok": True}),
                ({}, {"ts": now - 10, "ok": False, "error": "timeout"}),
                ({}, {"ts": now - 700, "ok": False, "error": "timeout"}),
                ({"reason": "偏慢"}, {"ts": now - 700, "ok": True}),
                ({}, {"ts": None, "ok": True}),
        ):
            self.assertEqual(_ref_chain_state(item, probe, now, age_text),
                             d_views.chain_state(item, probe, now, age_text), (item, probe))

    def test_members_state_and_notes(self):
        for entry, node_list, runtime_ok in (
                ({"members": ["a"]}, ["a"], True),
                ({"members": ["a"]}, ["b"], True),
                ({"members": ["a", "b"]}, ["a"], True),
                ({"members": []}, ["a"], True),
                ({"members": ["a"]}, [], True),
                ({"members": ["a"]}, ["a"], False),
        ):
            self.assertEqual(_ref_entry_members_state(entry, node_list, runtime_ok),
                             d_views.entry_members_state(entry, node_list, runtime_ok))
        self.assertEqual(([], False), d_views.entry_members_state({"members": ["a"]}, [], True))
        self.assertEqual("内核没就绪，判不了成员是否失效",
                         d_views.ready_note("成员都被禁用或不可用", False))
        self.assertEqual("内核没就绪，判不了落点节点是否失效",
                         d_views.ready_note("落点节点不可用: x", False))
        self.assertEqual("成员都被禁用或不可用",
                         d_views.ready_note("成员都被禁用或不可用", True))
        self.assertEqual("其它原因", d_views.ready_note("其它原因", False))

    def test_stale_users(self):
        for entry in ({"mode": "sticky", "members": ["a"], "users": {"u": "a"}},
                      {"mode": "sticky", "members": ["a"], "users": {"u": "b"}},
                      {"mode": "sticky", "members": ["a"], "users": {"u": ""}},
                      {"mode": "specify", "members": ["a"], "users": {"u": "b"}},
                      {"mode": "sticky", "members": [], "users": {}}):
            self.assertEqual(_ref_entry_stale_users(entry), d_views.entry_stale_users(entry))

    def test_delay_rank_and_row_key(self):
        rows = [_row(), _row(delay_ms=100), _row(delay_ms=50, available=True),
                _row(available=True, quality={"score": 90}),
                _row(quality={"score": 90}, delay_ms=10), _row(name=""),
                _row(quality={"score": "9"}, delay_ms=0)]
        for row in rows:
            self.assertEqual(_ref_delay_rank(row), d_views.delay_rank(row))
            self.assertEqual(_ref_node_row_key(row), d_views.node_row_key(row))
        ordered = sorted(rows, key=d_views.node_row_key)
        self.assertEqual(sorted(rows, key=_ref_node_row_key), ordered,
                         "排序结果必须与改前逐位相同")
        self.assertTrue(ordered[0]["available"], "可用行必须排在最前")

    def test_merge_and_dedupe(self):
        group = [_row(name="a", ip="1.1.1.1", delay_ms=100, available=True,
                      availability="ok"),
                 _row(name="b", ip="1.1.1.1", delay_ms=300, source="sub2",
                      sources=["sub2"])]
        self.assertEqual(_ref_merge_rows("1.1.1.1", group),
                         d_views.merge_rows("1.1.1.1", group))
        disabled_group = [_row(name="a", ip="1.1.1.1", disabled=True, delay_ms=100,
                               availability="disabled"),
                          _row(name="b", ip="1.1.1.1", disabled=True,
                               availability="disabled")]
        self.assertEqual(_ref_merge_rows("1.1.1.1", disabled_group),
                         d_views.merge_rows("1.1.1.1", disabled_group))
        self.assertTrue(d_views.merge_rows("1.1.1.1", disabled_group)["disabled"])
        rows = [_row(name="a", ip="1.1.1.1"), _row(name="b", ip="1.1.1.1"),
                _row(name="c"), _row(name="d"), _row(name="e", ip="2.2.2.2")]
        self.assertEqual(_ref_dedupe_rows(rows), d_views.dedupe_rows(rows))
        merged = d_views.dedupe_rows(rows)
        self.assertEqual(4, len(merged), "两个无 IP 的行不能被并成一个出口")

    def test_member_preserved_contract_merge_keeps_live_delay(self):
        # item 84：合并行的延迟只能来自未停用的别名，否则同一行自相矛盾。
        group = [_row(name="a", ip="1.1.1.1", delay_ms=100, available=True,
                      availability="ok"),
                 _row(name="b", ip="1.1.1.1", delay_ms=900, disabled=True,
                      availability="disabled")]
        self.assertEqual(100, d_views.merge_rows("1.1.1.1", group)["delay_ms"])

    def test_node_chain_row(self):
        self.assertIsNone(d_views.node_chain_row("x", {}, {}, {}))
        self.assertIsNone(d_views.node_chain_row("x", None, None, None))
        row = d_views.node_chain_row("x", {"x": {"via": "y"}},
                                     {"x": {"via": "y", "effective": True,
                                            "path": ["x", "y"]}}, {})
        self.assertEqual("untested", row["status"])
        self.assertEqual(["x", "y"], row["configured_path"])
        bad = d_views.node_chain_row("x", {"x": {"via": "y"}},
                                     {"x": {"effective": False, "error": "坏"}}, {})
        self.assertFalse(bad["effective"])
        self.assertEqual("坏", bad["error"])


# ── 6) 差分：sources（ts_source 三态）→ 见 §10 的独立金标 ────────────
def _base_doc():
    return {
        "proxies": [{"name": "hk-01", "type": "vmess", "server": "a"},
                    {"name": "jp-01", "type": "vmess", "server": "b"}],
        "proxy-groups": [{"name": "HUB-PROBE", "type": "select", "proxies": []},
                         {"name": "POOL-29999", "type": "select", "proxies": ["x"]},
                         {"name": "PROXY", "type": "select", "proxies": ["hk-01"]}],
        "rules": ["MATCH,PROXY"],
        "listeners": [{"name": "old", "port": 1}],
    }


class TestPhase2DocDifferential(unittest.TestCase):
    def _plan(self, entries, names=None, chain_states=None):
        return d_entries.entry_plan(entries, names or NODES, PORT_RANGE,
                                    chain_states or {}, DELAYS, 500, (),
                                    "；按 10 分钟前那次测速")

    def _run(self, entries, names=None, chain_states=None):
        doc = _base_doc()
        plan, skips, _kinds = self._plan(entries, names, chain_states)
        made = d_entries.phase2_doc(
            doc, plan, skips, names or NODES, chain_states or {},
            [{"name": "BASE-LISTENER", "port": 20099}],
            lambda node: [node], lambda node: node,
            lambda port, user: "pw-%d-%s" % (port, user), d_entries.specify_users,
            "HUB-PROBE")
        return doc, made, skips

    def test_doc_is_rebuilt_not_appended(self):
        doc, made, _skips = self._run(ENTRIES[:1])
        names = [g["name"] for g in doc["proxy-groups"]]
        self.assertNotIn("POOL-29999", names, "上一轮的 POOL-* 组必须清掉")
        self.assertIn("POOL-20001", names)
        self.assertIn("PROXY", names, "别人的组一个都不能动")
        self.assertEqual("BASE-LISTENER", doc["listeners"][0]["name"],
                         "listener 基线要照传进来的那份排在最前")
        self.assertEqual(["MATCH,PROXY"], doc["rules"][-1:])
        self.assertEqual([20001], [x["port"] for x in made])

    def test_four_modes_produce_expected_doc(self):
        doc, made, skips = self._run(ENTRIES)
        ports = [x["port"] for x in made]
        self.assertIn(20001, ports)                         # random
        self.assertIn(20003, ports)                         # sticky
        self.assertIn(20002, ports)                         # specify
        listeners = {x["port"]: x for x in doc["listeners"] if x.get("port") in ports}
        # random 用 proxy 绑组
        self.assertEqual("POOL-20001", listeners[20001].get("proxy"))
        # sticky 不写 proxy，用账号 + IN-USER 钉住
        self.assertNotIn("proxy", listeners[20003])
        self.assertEqual([{"username": "alice", "password": "pw-20003-alice"},
                          {"username": "bob", "password": "pw-20003-bob"}],
                         listeners[20003]["users"])
        self.assertTrue(any(r.startswith("IN-USER,alice,jp-01") for r in doc["rules"]))
        self.assertTrue(any(r == "IN-PORT,20003,POOL-20003" for r in doc["rules"]))
        # specify 每成员一个账号，不带逗号的才进规则
        self.assertTrue(listeners[20002]["users"])
        self.assertFalse(any("带,逗号" in (u.get("username") or "")
                             for u in listeners[20002]["users"]))
        # 停用 / 越界 / 成员全没的条目一条 listener 都不建
        for port in (20005, 99999, 20006):
            self.assertNotIn(port, [x.get("port") for x in doc["listeners"]], port)
            self.assertIn(port, skips)

    def test_chain_entry_splices_via(self):
        entries = [{"port": 20004, "name": "链", "mode": "chain",
                    "members": ["hk-01", "jp-01"], "users": {}, "via": "jp-01",
                    "note": "", "enabled": True, "auto_country": ""}]
        doc, made, _skips = self._run(entries)
        self.assertEqual([20004], [x["port"] for x in made])
        chained = next(p for p in doc["proxies"] if p["name"] == "POOL-20004-CHAIN")
        self.assertEqual("jp-01", chained["dialer-proxy"])
        group = next(g for g in doc["proxy-groups"] if g["name"] == "POOL-20004")
        self.assertEqual(["POOL-20004-CHAIN", "DIRECT"], group["proxies"])

    def test_chain_entry_skipped_when_landing_not_in_proxies(self):
        # 落点在节点名单里（provider 来的），但不在配置的 proxies 里：复制不了它的
        # 传输参数，chain 就建不出来——这时必须明说原因，不能静默跳过。
        entries = [{"port": 20004, "name": "链", "mode": "chain",
                    "members": ["幽灵节点", "jp-01"], "users": {}, "via": "jp-01",
                    "note": "", "enabled": True, "auto_country": ""}]
        doc, made, skips = self._run(entries, names=["幽灵节点", "jp-01"])
        self.assertEqual([], made)
        self.assertIn("proxy-providers", skips[20004], "落点不在 proxies 里要说清为什么")

    def test_probe_group_gets_all_live_nodes(self):
        doc, _made, _skips = self._run(ENTRIES[:1], names=NODES,
                                      chain_states=CHAIN_STATES)
        probe = next(g for g in doc["proxy-groups"] if g["name"] == "HUB-PROBE")
        self.assertNotIn("jp-01", probe["proxies"], "无效链式的节点不进探测组")
        self.assertIn("DIRECT", probe["proxies"])


# ── 8) 委托与红线 ─────────────────────────────────────────────────────
DELEGATED = {
    "parse_port_range": "config", "backoff_delay": "config", "size_text": "config",
    "keywords_split": "config", "keywords_match": "config",
    "clean_country_bindings": "config", "quality_tags": "quality",
    "node_availability": "quality", "auto_test_counts": "quality",
    "stable_index": "quality", "ipq_score": "quality", "ipq_score_sources": "quality",
    "ipq_record_sources": "quality", "ipq_info_geo_ts": "quality",
    "ipq_geo_complete": "quality", "ipq_risk_label": "quality", "ipq_asn_kw": "quality",
    "haversine_km": "geo", "name_region_hint": "geo", "country_code": "geo",
    "country_label": "geo",
}


def _domain_refs_of(source):
    """一段方法源码里对 `_domain_*` 的引用（AST 级）：`[(模块别名, 属性), …]`。"""
    import textwrap
    refs = []
    for node in ast.walk(ast.parse(textwrap.dedent(source))):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id.startswith("_domain_")):
            refs.append((node.value.id, node.attr))
    return refs


class TestDelegationIsThin(unittest.TestCase):
    def test_mihomo_mgr_symbols_are_the_domain_objects(self):
        for name, mod in DELEGATED.items():
            self.assertIs(getattr(m, name), getattr(globals()["d_" + mod], name),
                          "%s 不是 domain 的那个对象（复制了一份实现？）" % name)

    def test_exception_identity(self):
        from mihomo_pool.domain import errors
        self.assertIs(m.PoolError, errors.PoolError)
        self.assertIs(m.ConfigError, errors.ConfigError)
        self.assertIs(m.SourceFetchError, errors.SourceFetchError)
        self.assertIs(m.ControllerError, errors.ControllerError)
        self.assertIs(m.LocalNodeUnavailable, errors.LocalNodeUnavailable)
        self.assertTrue(issubclass(m.SourceFetchError, m.PoolError))

    def test_constants_are_shared_not_copied(self):
        self.assertIs(m.COUNTRY_CENTROID, d_geo.COUNTRY_CENTROID)
        self.assertIs(m.COUNTRY_LABELS, d_geo.COUNTRY_LABELS)
        self.assertIs(m.COUNTRY_NAME_CODES, d_geo.COUNTRY_NAME_CODES)
        self.assertIs(m.POOL_PREFIX, d_entries.POOL_PREFIX)
        self.assertEqual("POOL-", m.POOL_PREFIX)
        self.assertEqual(m.DEFAULT_PORT_RANGE, d_config.DEFAULT_PORT_RANGE)
        self.assertEqual(m.ENTRY_MODES, d_config.ENTRY_MODES)

    def test_pool_methods_delegate(self):
        """方法体对 domain 的引用**恰好一次**且目标正确——AST 级，不靠子串。

        子串检查放得过「同时调两个 domain 函数」或「调了 A 又用 B 的结果」，而
        「薄委托」正是 M1-2 的核心承诺（check-m1-2 建议加强）。
        """
        import inspect
        for meth, mod, target in (
                ("_entry_plan", "_domain_entries", "entry_plan"),
                ("_delay_state", "_domain_entries", "delay_state"),
                ("_normalize_entry", "_domain_entries", "normalize_entry"),
                ("_specify_users", "_domain_entries", "specify_users"),
                ("_zone_threshold", "_domain_zones", "zone_threshold"),
                ("_country_groups", "_domain_zones", "country_groups"),
                ("_chain_state", "_domain_views", "chain_state"),
                ("_merge_rows", "_domain_views", "merge_rows"),
                ("_dedupe_rows", "_domain_views", "dedupe_rows"),
                ("_node_row_key", "_domain_views", "node_row_key"),
                ("_node_chain_row_info", "_domain_views", "node_chain_row"),
                ("_source_meta", "_domain_sources", "source_meta"),
                ("_source_schedule_view", "_domain_sources", "source_schedule_view")):
            refs = _domain_refs_of(inspect.getsource(getattr(m.Pool, meth)))
            self.assertEqual([(mod, target)], refs,
                             "%s 对 domain 的引用应恰好一次 %s.%s，实得 %r"
                             % (meth, mod, target, refs))

    def test_delegation_detector_catches_double_or_wrong_reference(self):
        good = "def f(self):\n    return _domain_views.merge_rows(ip, group)\n"
        self.assertEqual([("_domain_views", "merge_rows")], _domain_refs_of(good))
        double = ("def f(self):\n    a = _domain_views.merge_rows(ip, g)\n"
                  "    return _domain_views.dedupe_rows(a)\n")
        self.assertEqual(2, len(_domain_refs_of(double)), "同一方法调两个 domain 函数要被抓")
        wrong = "def f(self):\n    return _domain_entries.merge_rows(ip, group)\n"
        self.assertNotEqual([("_domain_views", "merge_rows")], _domain_refs_of(wrong))


# ── 红线：domain 里没有任何 IO / 时钟 / 环境 / 可变模块级容器 ──────────
FORBIDDEN_IMPORTS = {
    "os", "io", "pathlib", "socket", "threading", "subprocess", "urllib", "urllib3",
    "http", "sqlite3", "tempfile", "shutil", "glob", "ssl", "multiprocessing",
    "concurrent", "asyncio", "requests", "yaml",
    # 时钟 / 随机 / 动态导入 / 环境：M1-2 的纯领域层一律注入，不许自己取。
    "time", "datetime", "random", "uuid", "secrets", "importlib",
    "logging", "platform", "getpass", "sys",
}
MUTABLE_BUILDERS = {"set", "dict", "list", "bytearray", "defaultdict", "Counter",
                    "deque", "OrderedDict"}
FORBIDDEN_CALLS = {
    "open", "time.time", "time.monotonic", "time.perf_counter", "time.sleep",
    "time.localtime", "time.gmtime", "datetime.now", "datetime.utcnow",
    "datetime.today", "os.getenv", "os.environ.get", "os.listdir", "os.walk",
    "os.remove", "os.unlink", "os.makedirs", "os.mkdir", "os.stat",
    "os.path.exists", "os.path.isfile", "os.path.isdir", "socket.socket",
    "time.time_ns",
    "time.monotonic_ns",
    "time.process_time",
    "time.process_time_ns",
    "time.ctime",
    "time.strftime",
    "time.strptime",
    "time.mktime",
    "time.asctime",
    "time.perf_counter_ns",
    "datetime.datetime.now",
    "datetime.datetime.utcnow",
    "datetime.datetime.today",
    "datetime.datetime.fromtimestamp",
    "datetime.date.today",
    "random.random",
    "random.randint",
    "random.randrange",
    "random.choice",
    "random.choices",
    "random.shuffle",
    "random.sample",
    "random.uniform",
    "random.seed",
    "uuid.uuid1",
    "uuid.uuid3",
    "uuid.uuid4",
    "uuid.uuid5",
    "secrets.token_hex",
    "secrets.token_bytes",
    "secrets.token_urlsafe",
    "secrets.choice",
    "secrets.randbits",
    "secrets.randbelow",
    "importlib.import_module",
    "sys.exit",
    "os.getcwd",
    "os.getpid",
    "os.environ",
    "getpass.getuser",
    "platform.system",
    "platform.platform",
}


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return ("%s.%s" % (base, node.attr)) if base else node.attr
    return ""


def _io_violations(src, filename="<test>"):
    """返回 domain 违规点（导入 / IO 调用 / 可变模块级容器）。"""
    tree = ast.parse(src, filename=filename)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    out.append("import %s (L%d)" % (alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in FORBIDDEN_IMPORTS:
                out.append("from %s import … (L%d)" % (node.module, node.lineno))
        elif isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name in FORBIDDEN_CALLS:
                out.append("%s() (L%d)" % (name, node.lineno))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if isinstance(node.value, (ast.Dict, ast.List, ast.Set, ast.DictComp,
                                       ast.ListComp, ast.SetComp)):
                out.append("模块级可变容器 (L%d)" % node.lineno)
            elif (isinstance(node.value, ast.Call)
                  and _dotted(node.value.func) in MUTABLE_BUILDERS):
                out.append("模块级可变容器 %s() (L%d)"
                           % (_dotted(node.value.func), node.lineno))
    return out


class TestDomainHasNoIo(unittest.TestCase):
    def test_detector_catches_synthetic_violations(self):
        bad = {
            "import os": "import os\nX = 1\n",
            "open()": "def f():\n    return open('x')\n",
            "time.time()": "import time\ndef f():\n    return time.time()\n",
            "os.getenv()": "import os\ndef f():\n    return os.getenv('X')\n",
            "threading": "import threading\nT = threading.Thread\n",
            "module dict": "CACHE = {}\n",
            "module list": "CACHE = []\n",
            "module set": "CACHE = set()\n",
            "module comp": "CACHE = {k: 1 for k in (1,)}\n",
            # check-m1-2 实测漏网的三种写法：从模块里挑名字、随机数、动态导入。
            "from time import time": "from time import time\ndef f():\n    return time()\n",
            "random.random()": "import random\ndef f():\n    return random.random()\n",
            "importlib": ("import importlib\ndef f():\n"
                          "    return importlib.import_module('os')\n"),
            "datetime.datetime.now()": ("import datetime\ndef f():\n"
                                        "    return datetime.datetime.now()\n"),
            "uuid.uuid4()": "import uuid\ndef f():\n    return uuid.uuid4()\n",
            "secrets.token_hex()": ("import secrets\ndef f():\n"
                                    "    return secrets.token_hex()\n"),
        }
        for label, src in bad.items():
            self.assertTrue(_io_violations(src), "守卫没抓住：%s" % label)
        # 清单本身也要钉住：上面这些反例靠的就是这张表，别哪天被删回去。
        need = {"time", "datetime", "random", "uuid", "secrets", "importlib"}
        self.assertEqual(set(), need - FORBIDDEN_IMPORTS)
        self.assertEqual(set(), {"random.random", "importlib.import_module",
                                 "datetime.datetime.now"} - FORBIDDEN_CALLS)

    def test_domain_modules_are_clean(self):
        paths = sorted(os.path.join(DOMAIN_DIR, n) for n in os.listdir(DOMAIN_DIR)
                       if n.endswith(".py"))
        self.assertTrue(paths)
        for path in paths:
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            rel = os.path.relpath(path, ROOT)
            self.assertEqual([], _io_violations(src, path), "%s 里有 IO/可变模块级状态" % rel)

    def test_domain_does_not_import_back(self):
        # domain 不许反向依赖 app/adapters/runtime/web，也不许 import mihomo_mgr
        # （那是循环导入，而且等于没抽出来）。
        for name in os.listdir(DOMAIN_DIR):
            if not name.endswith(".py"):
                continue
            path = os.path.join(DOMAIN_DIR, name)
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods = [node.module]
                for mod in mods:
                    self.assertNotEqual("mihomo_mgr", mod.split(".")[0],
                                        "%s 反过来 import 了 mihomo_mgr" % name)
                    if mod.startswith("mihomo_pool."):
                        parts = mod.split(".")
                        self.assertEqual("domain", parts[1],
                                         "%s 依赖了非 domain 层：%s" % (name, mod))


if __name__ == "__main__":
    unittest.main()


# ── 9) wrapper 级回归：`_phase2_doc` 的取值时机与未知 mode ────────────────
# 独立检查（check-m1-2）实测的两处行为漂移：
#   A. wrapper 在 domain 执行 apply 之前就取 chain_states，而 base 是
#      「先 _apply_node_chains，再 _chain_states」——于是 refresh 后的状态被丢弃，
#      HUB-PROBE 组成员与旧实现不同（reload 前 node_chain_state=None，常态可达）；
#   B. 未知 mode 的条目在 base 里照样进 made（统计口径），新实现静默丢掉了。
# 这两条只有走 **wrapper**（Pool._phase2_doc）才现形：直接给 domain 传 states 的
# 差分用例看不见它们。
class TestPhase2DocWrapperRegression(unittest.TestCase):
    """Pool 级回归：`_phase2_doc` 与 `reload()` 的联动（不是 domain 单测）。"""

    @staticmethod
    def _pool(entries, names, chains=None, chain_state="unset"):
        p = m.Pool.__new__(m.Pool)
        p.secret = "sec"
        p.controller_addr = "127.0.0.1:9090"
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.node_list = list(names)
        p.node_types = {}
        p.ipq_port = 7894
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": 17990, "cfws_port": 8443, "cf_base": ""}
        p.disabled_nodes = set()
        p.port_entries = [dict(e) for e in entries]
        p.entry_skips = {}
        p.entry_groups = {}
        p.runtime_ok = False
        p.proc = None
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = {"hk-01": 120, "jp-01": 200}
        p.last_delays_ts = None
        p.node_quality = {}
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.log = lambda s: None
        p.cache = m.DelayCache()
        p._last_probes = {}
        p.node_chains = dict(chains or {})
        if chain_state != "unset":
            p.node_chain_state = chain_state
        return p

    @staticmethod
    def _entry(port, mode="random", members=("hk-01",), **kw):
        entry = {"port": port, "name": "e%d" % port, "mode": mode,
                 "members": list(members), "users": {}, "via": "", "note": "",
                 "enabled": True, "auto_country": ""}
        entry.update(kw)
        return entry

    @staticmethod
    def _doc(proxies=("hk-01", "jp-01")):
        return {
            "proxies": [{"name": n, "type": "ss", "server": "%s.example" % n,
                         "port": 443, "cipher": "aes-128-gcm", "password": "x"}
                        for n in proxies],
            "proxy-groups": [{"name": "HUB-PROBE", "type": "select", "proxies": []},
                             {"name": "PROXY", "type": "select", "proxies": ["hk-01"]}],
            "rules": ["MATCH,PROXY"],
            "listeners": [{"name": "old", "type": "mixed", "port": 7899}],
        }

    @staticmethod
    def _probe(doc):
        return next(g for g in doc["proxy-groups"] if g["name"] == "HUB-PROBE")["proxies"]

    def test_provider_target_is_dropped_from_probe_group_after_refresh(self):
        """A-1：目标由 proxy-providers 提供时，apply 后的 fresh 状态必须立刻生效。

        reload 前会把 `node_chain_state` 置 None，所以这里也摆 None——这正是线上
        常态：apply 之前算出的状态认为链式「生效」，可注入时才发现目标节点在配置
        的 proxies 里根本没有定义，于是 apply 把它改成 invalid。拿 apply 之前的
        状态去筛 HUB-PROBE，就会把一个注定连不上的节点留在探测组里。
        """
        names = ["幽灵节点", "hk-01", "jp-01"]
        p = self._pool([self._entry(20001)], names,
                       chains={"幽灵节点": {"via": "hk-01"}}, chain_state=None)
        doc = self._doc(proxies=("hk-01", "jp-01"))   # 幽灵节点由 provider 提供
        p._phase2_doc(doc, names)
        self.assertEqual(["hk-01", "jp-01", "DIRECT"], self._probe(doc))
        self.assertFalse(p.node_chain_state["幽灵节点"]["effective"],
                         "apply 之后状态本身是 invalid（这条与旧实现一致）")

    def test_stale_chain_state_is_recomputed_not_trusted(self):
        """A-2：残留的 stale `node_chain_state` 不能顶替这次重算的结果。

        node_chains={} 时 apply 会算出 {}；若 wrapper 先把残留 dict 交给 domain，
        一个早就修好的节点会一直被挡在 HUB-PROBE 外面。
        """
        names = ["hk-01", "jp-01"]
        p = self._pool([self._entry(20001)], names, chains={},
                       chain_state={"hk-01": {"effective": False, "error": "stale"}})
        doc = self._doc()
        p._phase2_doc(doc, names)
        self.assertEqual(["hk-01", "jp-01", "DIRECT"], self._probe(doc))
        self.assertEqual({}, p.node_chain_state)

    def test_unknown_mode_entry_keeps_the_old_counting(self):
        """B：未知 mode 的旧口径是「照样进 made，但不生成组/listener」。

        正常加载路径会把它折成 random，可内存里的条目/直接调用不走归一化；抽取的
        承诺是同一输入同一输出，统计口径不许静默变。
        """
        p = self._pool([self._entry(20001, mode="weird")], ["hk-01", "jp-01"], chains={})
        doc = self._doc()
        stats = p._phase2_doc(doc, ["hk-01", "jp-01"])
        self.assertEqual(1, stats["port_entries"])
        self.assertEqual({20001: "POOL-20001"}, p.entry_groups)
        self.assertNotIn("POOL-20001", [g["name"] for g in doc["proxy-groups"]],
                         "未知 mode 不生成组（旧实现也不生成）")
        self.assertNotIn("PORT-20001", [x.get("name") for x in doc["listeners"]])


# ── 10) 真差分：独立金标 / 改前语义复刻（check-m1-2 点名的伪通过） ─────────
# 上面几节里凡 `assertEqual(m.foo(...), d_foo.foo(...))` 的写法都是**同一个对象调两次**
# （`mihomo_mgr` 把 21 个 domain 函数原样再导出，身份相同）——那不是差分，是自证。
# 这一节只认两种证据：
#   · 独立 `_ref_*`：`tests/diff_refs_m1_2.py` 里按 b594731 逐字复刻的实现（不 import
#     domain 的任何函数）；
#   · 手算金标：异常文案、边界值、键顺序这类直接写死期望值。
# 身份断言（`assertIs`）保留，但它只证明「薄委托」，不计入差分。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # tests/ 下同级模块
from diff_refs_m1_2 import (  # noqa: E402  （放在这里：与上面自证类的界线一眼可见）
    IPQ_KW as REF_IPQ_KW,
    IPQ_SOURCES as REF_IPQ_SOURCES,
)
import diff_refs_m1_2 as ref  # noqa: E402

CENTROID = d_geo.COUNTRY_CENTROID
NAME_CODES = d_geo.COUNTRY_NAME_CODES
LABELS = d_geo.COUNTRY_LABELS
LABEL_CODES = {label: code for code, label in LABELS.items()}   # 旧实现的最后命中语义


class TestGoldenTables(unittest.TestCase):
    """差分用的数据表本身要钉住：表被改了，上面那些 ref 就会跟着一起错。"""

    def test_country_tables_are_pinned(self):
        self.assertEqual(80, len(CENTROID))
        self.assertEqual(80, len(LABELS))
        self.assertEqual(97, len(NAME_CODES))
        self.assertEqual(("HK", "JP", "SG", "TW" ),
                         tuple(sorted(c for c in ("HK", "JP", "SG", "TW")
                                      if c in CENTROID)))
        for code, label in (("HK", "香港"), ("JP", "日本"), ("US", "美国"),
                            ("SG", "新加坡"), ("TW", "台湾"), ("DE", "德国")):
            self.assertEqual(label, LABELS[code])
        self.assertEqual((22.3, 114.2), tuple(CENTROID["HK"]))
        for raw, code in (("hong kong", "HK"), ("japan", "JP"), ("united states", "US"),
                          ("singapore", "SG"), ("taiwan", "TW")):
            self.assertEqual(code, NAME_CODES[raw], raw)
        self.assertEqual("HK", LABEL_CODES["香港"])

    def test_ipq_tables_are_pinned(self):
        self.assertEqual(REF_IPQ_SOURCES, tuple(d_quality.IPQ_SOURCES))
        self.assertEqual(REF_IPQ_KW, tuple(d_quality._IPQ_KW))
        self.assertEqual(("country", "city", "lat", "lon", "isp", "as",
                          "proxy", "hosting", "mobile"),
                         tuple(d_quality.IPQ_GEO_KEYS))
        self.assertEqual(("ok", "degraded", "dead"),
                         tuple(d_views.CHAIN_STATE_LABELS))


class TestConfigGoldenDifferential(unittest.TestCase):
    def _cmp_error(self, fn_new, fn_ref, *args, **kw):
        try:
            got = fn_new(*args, **kw)
        except Exception as exc:  # noqa: BLE001 - 差分要连异常类型与文案一起比
            got = (type(exc).__name__, str(exc))
        try:
            want = fn_ref(*args, **kw)
        except Exception as exc:  # noqa: BLE001
            want = (type(exc).__name__, str(exc))
        self.assertEqual(want, got, (args, kw))
        return got

    def test_parse_port_range_matches_old_implementation(self):
        cases = [
            "range = 20000-20999", "range=21000~21999", "  范围无关 = 1  ", "",
            "# 注释\nrange = 20000-20010\n# 尾注", "range = 2000-3000",
            "range = 30000-29999", "range = abc", "range = 20000", "range = 20000-",
            "range = 20000 - 20010", "range = 20000–20010",
            "range = 20000-20010\nrange = 20500-20600",
            "range = 20000-20010\nrange = 1-2",
            "range = 10000-65535", "range = 9999-20000", "range = 20000-65536",
        ]
        for text in cases:
            self._cmp_error(d_config.parse_port_range, ref.parse_port_range, text)
            self._cmp_error(d_config.parse_port_range, ref.parse_port_range,
                            text, (20000, 20010))

    def test_parse_port_range_non_range_keys_ignored(self):
        got = d_config.parse_port_range("other = 1-2\nrange = 20100-20200")
        self.assertEqual(((20100, 20200), True), got)

    def test_size_text_matches_old_implementation(self):
        values = [-1, 0, 1, 512, 999, 1023, 1024, 1025, 1536, 1024 * 1024,
                  1024 * 1024 - 1, int(3.2 * 1024 ** 2), 1024 ** 3,
                  1024 ** 3 - 1, int(3.7 * 1024 ** 3)]
        for n in values:
            self.assertEqual(ref.size_text(n), d_config.size_text(n), n)
        # 单位进位（旧实现的取舍）：差一字节就进到下一个单位，绝不印「1024.0 KB」。
        self.assertEqual("1.0 MB", d_config.size_text(1024 * 1024 - 1))
        self.assertEqual("1023.9 KB", d_config.size_text(1024 * 1024 - 102))
        for bad in (None, "abc"):
            self._cmp_error(d_config.size_text, ref.size_text, bad)

    def test_backoff_delay_matches_old_implementation(self):
        for attempt in (0, 1, 2, 3, 5, 10, 40):
            for base_s, cap_s in ((30, 300), (5, 60), (1, 1), ("10", "100")):
                self.assertEqual(ref.backoff_delay(attempt, base_s, cap_s),
                                 d_config.backoff_delay(attempt, base_s, cap_s))

    def test_keywords_match_matches_old_implementation(self):
        for raw in ("", "香港", " 香港 , HK ", "，日本,", None, "a,b"):
            self.assertEqual(ref.keywords_split(raw), d_config.keywords_split(raw), raw)
        for name in ("香港01", "HK-01", "x", ""):
            for kw in ("", "香港", "hk", "香港, jp", None):
                self.assertEqual(ref.keywords_match(name, kw),
                                 d_config.keywords_match(name, kw), (name, kw))

    def test_clean_country_bindings_matches_old_implementation(self):
        cases = [None, {}, {"HK": 20001}, {"HK": "20001"}, {"hk": 20001},
                 {"HK": 19999}, {"HK": 21000}, {"": 20001}, {"ZZ": 20001},
                 {"HK": "abc"}, {"HK": 20001, "JP": 20001},
                 {"JP": 20002, "HK": 20001}, "不是 dict", [("HK", 20001)]]
        for raw in cases:
            for strict in (False, True):
                self._cmp_error(
                    d_config.clean_country_bindings,
                    lambda *_a, **_k: ref.clean_country_bindings(
                        raw, (20000, 20999), strict, CENTROID),
                    raw, (20000, 20999), strict)

    def test_state_file_consequence_is_pinned(self):
        for name in ("port_entries.json", "settings.json", "sources.json",
                     "local.json", "disabled_nodes.json", "ipq.json",
                     "last_delays.json", "secret", "source_meta.json"):
            self.assertEqual(ref.state_file_consequence("/x/" + name),
                             d_config.state_file_consequence(name), name)
            self.assertEqual(d_config.state_file_consequence(name),
                             m.state_file_consequence("/x/" + name))
        self.assertEqual("这份状态按空的处理", d_config.state_file_consequence("未知.json"))


class TestGeoGoldenDifferential(unittest.TestCase):
    def test_haversine_matches_old_implementation(self):
        pairs = [((22.32, 114.17), (35.68, 139.69)), ((0, 0), (0, 0)),
                 ((90, 0), (-90, 0)), ((51.5, -0.12), (40.71, -74.0)),
                 ((1.35, 103.8), (22.32, 114.17))]
        for a, b in pairs:
            self.assertAlmostEqual(ref.haversine_km(a, b),
                                   d_geo.haversine_km(a, b), places=9, msg=(a, b))

    def test_name_region_hint_matches_old_implementation(self):
        for name in ("AE-slow", "JP-Tokyo-h-1", "HK_Central", "hk-01", "", None,
                     "香港01", "ZZ-x", "us", " SG "):
            self.assertEqual(ref.name_region_hint(name, CENTROID),
                             d_geo.name_region_hint(name), name)

    def test_country_code_matches_old_implementation(self):
        infos = [None, {}, {"country": "HK"}, {"country": "hk"}, {"country": "香港"},
                 {"country": "Hong Kong"}, {"country": "hong kong"},
                 {"country": "Japan"}, {"country": "日本"}, {"country": ""},
                 {"country": "Atlantis"}, {"country": "  SG  "}, "不是 dict"]
        names = ["香港01", "hk-01", "JP-Tokyo", "x", "", "US-Los Angeles", "未知"]
        for name in names:
            for info in infos:
                self.assertEqual(
                    ref.country_code(name, info, CENTROID, NAME_CODES, LABEL_CODES),
                    d_geo.country_code(name, info), (name, info))

    def test_country_label_matches_old_implementation(self):
        for code in ("HK", "hk", "JP", "", None, "ZZ", "香港"):
            self.assertEqual(ref.country_label(code, LABELS),
                             d_geo.country_label(code), code)


class TestQualityGoldenDifferential(unittest.TestCase):
    def test_quality_tags_matches_old_implementation(self):
        cases = [None, {}, "不是 dict", {"hosting": True}, {"hosting": False},
                 {"mobile": True}, {"proxy": True}, {"tor": True},
                 {"pc_type": "mobile"}, {"pc_type": "vpn"}, {"pc_type": "socks"},
                 {"pc_type": "proxy"}, {"pc_type": "tor"}, {"pc_type": "hosting"},
                 {"pc_type": " HOSTING "}, {"pc_type": "residential"},
                 {"hosting": True, "mobile": True, "proxy": True, "tor": True},
                 {"hosting": 1, "mobile": "yes"}]
        for q in cases:
            self.assertEqual(ref.quality_tags(q), d_quality.quality_tags(q), q)

    def test_node_availability_matches_old_implementation(self):
        for delay in (None, "x", 0, 1, 499, 500, 501, -1, 1.5, True):
            for max_ms in (500, 0, 1000):
                for disabled in (False, True):
                    for tested in (False, True):
                        self.assertEqual(
                            ref.node_availability(delay, max_ms, disabled, tested),
                            d_quality.node_availability(delay, max_ms, disabled, tested))

    def test_auto_test_counts_matches_old_implementation(self):
        delays = {"a": 100, "b": 900, "c": "x", "d": None, "e": 500}
        for names in (None, list(delays), ["a", "e"], [], ["a", "不存在"]):
            for disabled in ((), ("a",), ("b",)):
                self.assertEqual(
                    ref.auto_test_counts(delays, 500, names, disabled),
                    d_quality.auto_test_counts(delays, 500, names, disabled))

    def test_stable_index_matches_old_implementation(self):
        for key in ("", "alice", "香港-01", "bob", "x" * 40):
            for n in (1, 2, 3, 7, 301):
                self.assertEqual(ref.stable_index(key, n), d_quality.stable_index(key, n))
        with self.assertRaises(PoolError) as ctx:
            d_quality.stable_index("x", 0)
        self.assertEqual("没有可用节点", str(ctx.exception))

    def test_ipq_parts_and_score_match_old_implementation(self):
        infos = [
            {}, {"hosting": True}, {"proxy": True}, {"mobile": True},
            {"hosting": True, "proxy": True, "mobile": True},
            {"as": "AS16276 OVH SAS", "isp": "OVH"}, {"isp": "CHINANET"},
            {"org": "Hetzner Online GmbH"}, {"asn_org": "DigitalOcean, LLC"},
            {"company": {"name": "Leaseweb"}}, {"company": "不是 dict"},
            {"as": "中国电信"}, {"isp": "阿里云 数据中心"},
            {"risk_score": 0}, {"risk_score": 80}, {"risk_score": 100},
            {"risk_score": "50"}, {"risk_score": True},
            {"risk_score": 50, "is_datacenter": True},
            {"risk_score": 50, "is_vpn": True}, {"risk_score": 50, "is_tor": True},
            {"risk_score": 50, "is_abuser": True}, {"risk_score": 50, "is_proxy": True},
            {"pc_risk": 0}, {"pc_risk": 90}, {"pc_risk": 100, "pc_type": "vpn"},
            {"pc_risk": 100, "pc_type": "socks"}, {"pc_risk": 100, "pc_type": "hosting"},
            {"pc_risk": 100, "pc_type": "residential"}, {"pc_risk": True},
            {"sfs_appears": 0}, {"sfs_appears": 1}, {"sfs_appears": 4},
            {"sfs_appears": 10},
            {"hosting": True, "risk_score": 90, "pc_risk": 90, "sfs_appears": 4},
            {"proxy": True, "pc_type": "vpn"},
        ]
        for info in infos:
            self.assertEqual(ref.ipq_asn_kw(info), d_quality.ipq_asn_kw(info), info)
            self.assertEqual(ref.ipq_scored_parts(info),
                             d_quality.ipq_scored_parts(info), info)
            self.assertEqual(ref.ipq_score(info), d_quality.ipq_score(info), info)
            self.assertEqual(ref.ipq_score_sources(info),
                             d_quality.ipq_score_sources(info), info)

    def test_ipq_record_and_geo_helpers_match_old_implementation(self):
        for rec in (None, {}, [], {"risk": 1}, {"risk": True}, {"pc_risk": 0},
                    {"sfs_appears": 0}, {"risk": 5, "pc_risk": 5, "sfs_appears": 1},
                    {"risk": "x", "pc_risk": None}):
            self.assertEqual(ref.ipq_record_sources(rec),
                             d_quality.ipq_record_sources(rec), rec)
        for info in (None, {}, "不是 dict", {"ts": 5}, {"ts": 5.5}, {"geo_ts": 7},
                     {"geo_ts": "x", "ts": 5}, {"geo_ts": True, "ts": 5},
                     {"geo_ts": 0, "ts": 5}):
            self.assertEqual(ref.ipq_info_geo_ts(info),
                             d_quality.ipq_info_geo_ts(info), info)
        for info in (None, {}, "不是 dict", {"lat": 1, "lon": 2},
                     {"country": "HK"}, {"country": "HK", "lat": 1},
                     {"country": "HK", "lat": 1, "lon": 2},
                     {"city": "Tokyo", "lat": None, "lon": None},
                     {"country": "", "city": "", "lat": 0, "lon": 0},
                     {"country": "HK", "lat": "1", "lon": "2"},
                     {"country": "HK", "lat": True, "lon": True}):
            self.assertEqual(ref.ipq_geo_complete(info),
                             d_quality.ipq_geo_complete(info), info)
        for risk in (None, 0, 1, 39, 40, 74, 75, 100, True, "80"):
            self.assertEqual(ref.ipq_risk_label(risk), d_quality.ipq_risk_label(risk), risk)

    def test_finite_ts_or_none_rejects_non_finite_and_bool(self):
        # 旧实现是 `Pool._num_or_none` 这个 classmethod（base 4372）：bool 不算数、
        # nan/inf 当没有、int/float 归一成 float。手算金标钉住语义，并确认包装层
        # 就是它（委托，不是第二份实现）。
        for value in (None, True, False, "5", float("nan"), float("inf"),
                      float("-inf"), 0, 7, 1.5, -3.25):
            self.assertEqual(d_quality.finite_ts_or_none(value),
                             m.Pool._num_or_none(value), value)
        self.assertIsNone(d_quality.finite_ts_or_none(float("nan")))
        self.assertIsNone(d_quality.finite_ts_or_none(float("inf")))
        self.assertIsNone(d_quality.finite_ts_or_none(True))
        self.assertIsNone(d_quality.finite_ts_or_none("5"))
        self.assertIsNone(d_quality.finite_ts_or_none(None))
        self.assertEqual(7.0, d_quality.finite_ts_or_none(7))
        self.assertEqual(1.5, d_quality.finite_ts_or_none(1.5))
        self.assertEqual(0.0, d_quality.finite_ts_or_none(0))


class TestSourcesGoldenDifferential(unittest.TestCase):
    """sources：元信息三态 / 调度视图 / 来源行 / 合计 对改前实现（ref）差分。"""

    @staticmethod
    def _meta_stamp(ts):
        return None if ts is None else "STAMP(%s)" % ts

    @staticmethod
    def _at_to_epoch(at):
        return 111.0 if at == "2026-01-02 03:04:05" else None

    @staticmethod
    def _age_since(ts):
        return None if not isinstance(ts, (int, float)) else "AGE(%s)" % ts

    def test_content_meta_and_source_meta_match_old_implementation(self):
        for data in (b"", b"proxies: []", "文本".encode("utf-8")):
            for name in ("a.yaml", "", None):
                self.assertEqual(ref.content_meta(data, name),
                                 d_sources.content_meta(data, name))
                for record in (None, {}, {"imported_ts": 5}, {"imported_at": "x"},
                               {"imported_ts": 5, "imported_at": "STAMP(5)", "name": "n"},
                               {"imported_at": "y"}):
                    for file_mtime in (None, 0, 12.5):
                        want = ref.source_meta(data, name, record, file_mtime,
                                               self._meta_stamp, self._age_since)
                        got = d_sources.source_meta(
                            data, name, record, file_mtime,
                            self._meta_stamp, self._age_since)
                        self.assertEqual(want, got, (name, record, file_mtime))
                        self.assertEqual(list(want), list(got))

    def test_source_meta_record_matches_old_implementation(self):
        for data in (None, [], "不是 dict", {}, {"name": " a ", "imported_ts": 5},
                     {"name": "  ", "imported_at": "2026-01-02 03:04:05"},
                     {"imported_at": "坏格式"}, {"imported_ts": True, "imported_at": "y"},
                     {"imported_ts": "abc"}, {"name": 3, "imported_ts": 0},
                     {"imported_ts": 5, "imported_at": "2026-01-02 03:04:05"}):
            self.assertEqual(
                ref.source_meta_record(data, self._meta_stamp, self._at_to_epoch),
                d_sources.source_meta_record(data, self._meta_stamp, self._at_to_epoch),
                data)

    def test_source_meta_view_recomputes_age(self):
        self.assertIsNone(d_sources.source_meta_view(None, self._age_since))
        self.assertIsNone(d_sources.source_meta_view([], self._age_since))
        state = {"name": "a", "imported_ts": 5, "imported_age_s": "旧"}
        got = d_sources.source_meta_view(state, self._age_since)
        self.assertEqual("AGE(5)", got["imported_age_s"])
        self.assertEqual("旧", state["imported_age_s"], "不许原地改调用方那份")

    def test_source_schedule_view_matches_old_implementation(self):
        def cron_valid(text):
            return text == "*/30 * * * *"

        def num_or_none(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

        def epoch_text(ts):
            return None if ts is None else "AT(%s)" % ts

        srcs = [
            {}, {"cron": "  */30 * * * *  "}, {"cron": "bad"}, {"cron": 3},
            {"cron": "*/30 * * * *", "next_run": 100},
            {"cron": "bad", "next_run": 100},
            {"last_attempt": 5, "last_run": True, "last_status": "ok"},
            {"last_status": "failed", "last_error": 12, "last_diff": {"a": 1}},
            {"last_status": "running", "last_diff": "不是 dict"},
            {"last_status": "怪", "next_run": "5"},
        ]
        for src in srcs:
            want = ref.source_schedule_view(src, num_or_none, epoch_text, cron_valid)
            got = d_sources.source_schedule_view(src, num_or_none, epoch_text, cron_valid)
            self.assertEqual(want, got, src)
            self.assertEqual(list(want), list(got), src)

    def test_source_row_matches_old_implementation(self):
        audit_ok = {"file_state": "ok", "file_error": "",
                    "names": ["hk-01", "hk-02", "jp-01", "x-01"],
                    "merged_count": 3, "skipped_count": 1, "duplicate_count": 0,
                    "other_source_duplicate_count": 0, "name_conflict_count": 0,
                    "invalid_count": 1, "skip_reason": ""}
        audits = [None, {}, {"file_state": "missing", "file_error": "文件没了"},
                  {"file_state": "unreadable", "file_error": ""}, audit_ok,
                  dict(audit_ok, merged_count=None, skipped_count=None)]
        srcs = [{"id": "s1", "enabled": True, "url": "http://x"},
                {"id": "s2", "enabled": False}, {"id": "s3"}]
        for src in srcs:
            for audit in audits:
                for loaded in (set(), {"hk-01", "jp-01"}):
                    for disabled in (set(), {"hk-02"}):
                        want = ref.source_row(src, {"cron": ""}, audit, loaded,
                                              DELAYS, 500, disabled)
                        got = d_sources.source_row(src, {"cron": ""}, audit, loaded,
                                                   DELAYS, 500, disabled)
                        self.assertEqual(want, got, (src, audit))
                        self.assertEqual(list(want), list(got))

    def test_source_row_bad_counters_fail_the_same_way(self):
        """计数器不是整数时，新旧都给不出行（同样的异常），不许一边静默吞掉。"""
        audit = {"file_state": "ok", "names": ["hk-01"], "merged_count": "x"}
        got = want = None
        try:
            got = d_sources.source_row({"id": "s"}, {}, audit, set(), DELAYS, 500, set())
        except Exception as exc:  # noqa: BLE001
            got = (type(exc).__name__, str(exc))
        try:
            want = ref.source_row({"id": "s"}, {}, audit, set(), DELAYS, 500, set())
        except Exception as exc:  # noqa: BLE001
            want = (type(exc).__name__, str(exc))
        self.assertEqual(want, got)

    def test_sources_totals_matches_old_implementation(self):
        rows_sets = [
            [], [{"enabled": True, "file_state": "ok", "merged_count": 3}],
            [{"enabled": True, "file_state": "ok", "merged_count": 3},
             {"enabled": True, "file_state": "ok", "merged_count": 4}],
            [{"enabled": False, "file_state": "ok", "merged_count": 9}],
            [{"enabled": True, "file_state": "missing", "merged_count": None}],
            [{"enabled": True, "file_state": "ok", "merged_count": None}],
            [{"enabled": True, "file_state": "ok", "merged_count": 3},
             {"enabled": True, "file_state": "unreadable", "merged_count": None}],
            [{"enabled": False, "file_state": "missing", "merged_count": None}],
        ]
        for rows in rows_sets:
            for runtime in (None, 0, 7):
                self.assertEqual(ref.sources_totals(rows, runtime),
                                 d_sources.sources_totals(rows, runtime), (rows, runtime))


class TestViewsRowGoldenDifferential(unittest.TestCase):
    """views 的行级差分：`node_row` 与 `port_entry_row` 对改前实现（ref）。"""

    Q = {"ip": "1.2.3.4", "sources": ["ip-api", "ipapi.is"], "score_parts": 80,
         "country": "香港", "city": "HK", "isp": "HKT", "as": "AS1",
         "lat": 22.3, "lon": 114.2, "ip_ts": 100, "info_ts": 200,
         "hosting": True, "pc_type": "hosting"}

    def test_node_row_matches_old_implementation(self):
        quality_opts = [None, "不是 dict", {}, self.Q,
                        dict(self.Q, sources=None, score_parts=None)]
        fresh_opts = [None, "x", 0, 120, 900, 1.5]
        chain_opts = [None, {"delay_ms": 80, "path": ["a", "b"],
                             "path_source": "kernel", "error": ""},
                      {"delay_ms": None, "path": ["a"], "path_source": "config",
                       "error": "坏"}]
        for q in quality_opts:
            for fresh in fresh_opts:
                for disabled in (False, True):
                    for tested in (False, True):
                        for chain_row in chain_opts:
                            want = ref.node_row(
                                "hk-01", "ss", q, fresh, disabled, tested, "sub1",
                                (22.3, 114.2) if q else None,
                                "ip-api" if q else "", 22.3, 114.2, 100, None,
                                None if q else None, None, True,
                                ["hk-01", "jp-01"], chain_row,
                                ref.quality_tags(q if isinstance(q, dict) else None),
                                500)
                            got = d_views.node_row(
                                "hk-01", "ss", q if isinstance(q, dict) else q, fresh,
                                disabled, tested, "sub1",
                                (22.3, 114.2) if q else None,
                                "ip-api" if q else "", 22.3, 114.2, 100, None,
                                None if q else None, None, True,
                                ["hk-01", "jp-01"], chain_row,
                                d_quality.quality_tags(q if isinstance(q, dict) else None),
                                500)
                            self.assertEqual(want, got, (q, fresh, disabled, tested,
                                                          chain_row))
                            self.assertEqual(list(want), list(got))

    def test_node_row_delay_marker_never_leaks(self):
        row = d_views.node_row("a", "ss", None, "x", False, True, "", None, "",
                               None, None, None, None, None, None, False, ["a"],
                               None, d_quality.quality_tags(None), 500)
        self.assertIsNone(row["delay_ms"])
        self.assertEqual((False, "timeout"), (row["available"], row["availability"]))

    def test_port_entry_row_matches_old_implementation(self):
        entry_sticky = {"port": 20003, "mode": "sticky", "members": ["hk-01", "jp-01"],
                        "users": {"u1": "hk-01", "gone": "x-01", "empty": ""},
                        "via": "", "name": "n", "note": "", "enabled": True,
                        "auto_country": ""}
        entry_chain = {"port": 20004, "mode": "chain", "members": ["hk-01"],
                       "users": {}, "via": "jp-01", "name": "c", "note": "",
                       "enabled": True, "auto_country": ""}
        entry_spec = {"port": 20005, "mode": "specify", "members": ["hk-01", "jp-01"],
                      "users": {}, "via": "", "name": "s", "note": "",
                      "enabled": True, "auto_country": "HK"}
        entry_rand = {"port": 20001, "mode": "random", "members": ["hk-01", "已删"],
                      "users": {}, "via": "", "name": "r", "note": "",
                      "enabled": True, "auto_country": ""}
        item_sticky = {"port": 20003, "mode": "sticky", "group": "POOL-20003",
                       "members": ["hk-01", "jp-01"], "dropped": ["x-01"],
                       "users": {"u1": "hk-01", "gone": "x-01", "empty": ""}}
        item_chain_ok = {"port": 20004, "mode": "chain", "group": "POOL-20004",
                         "members": ["POOL-20004-CHAIN"], "dropped": [], "reason": ""}
        item_chain_slow = dict(item_chain_ok, reason="落点测速 timeout")
        item_chain_missing = {"port": 20004, "mode": "chain",
                              "group": "POOL-20004", "members": ["hk-01"],
                              "dropped": [], "reason": "落点慢"}
        item_spec = {"port": 20005, "mode": "specify", "group": "POOL-20005",
                     "members": ["hk-01", "jp-01"], "dropped": []}
        item_rand = {"port": 20001, "mode": "random", "group": "POOL-20001",
                     "members": ["hk-01", "已删"], "dropped": ["已删"]}
        proxies_sets = [{}, {"POOL-20004": {"now": "CHAIN-NOW"},
                             "POOL-20001": {"now": "NODE"}}]
        probes = [None, {}, {"ok": True, "ts": 1000, "error": ""},
                  {"ok": False, "ts": 1000, "error": "timeout"},
                  {"ok": False, "ts": 0, "error": "旧"}]
        cases = [
            (entry_sticky, item_sticky, set()),
            (entry_chain, item_chain_ok, set()),
            (entry_chain, item_chain_slow, set()),
            (entry_chain, item_chain_missing, {"20004"}),
            (entry_chain, None, {"20004"}),
            (entry_spec, item_spec, set()),
            (entry_rand, item_rand, set()),
            (entry_rand, None, set()),
            ({"port": 20001, "mode": "random", "members": [], "users": {},
              "via": "", "name": "空", "note": "", "enabled": False,
              "auto_country": "HK"}, item_rand, set()),
        ]
        for entry, item, skipped in cases:
            for pool_names in (set(), {"hk-01", "jp-01"}):
                for runtime_ok in (False, True):
                    for proxies in proxies_sets:
                        for probe in probes:
                            want = ref.port_entry_row(
                                entry, item,
                                dict.fromkeys(skipped, "成员不可用"),
                                pool_names, runtime_ok, DELAYS,
                                probe, proxies, True, 1000.0,
                                lambda age: "%d 秒前" % age,
                                lambda p, u: ref.entry_password("sec", p, u),
                                ref.specify_users,
                                m.CHAIN_STATE_LABELS)
                            got = d_views.port_entry_row(
                                entry, item,
                                dict.fromkeys(skipped, "成员不可用"),
                                pool_names, runtime_ok, DELAYS,
                                probe, proxies, True, 1000.0,
                                lambda age: "%d 秒前" % age,
                                lambda p, u: d_entries.entry_password("sec", p, u),
                                d_entries.specify_users)
                            self.assertEqual(want, got, (entry["port"], item, probe))
                            self.assertEqual(list(want), list(got))


class TestPhase2DocGoldenDifferential(unittest.TestCase):
    """`phase2_doc` 整份文档对改前实现（ref）逐字节差分（含未知 mode 与 apply 时序）。"""

    def _run(self, plan_entries, names=None, chain_states=None, chains=None,
             extra_chains=()):
        names = list(names or NODES)
        plan, skips, _kinds = d_entries.entry_plan(
            plan_entries, names, PORT_RANGE, chain_states or {}, DELAYS, 500, (),
            "；按 10 分钟前那次测速")
        made_plan = list(plan)

        def eff(n):
            return ("E:" + n) if n in names else ("X:" + n)

        def resolve_path(n):
            return [n, "hk-02"] if n == "hk-01" else [n]

        states = {"hk-01": {"effective": True, "path": ["hk-01", "hk-02"]}}

        def apply_chains(doc, _names):
            if chains is None:
                return None
            return dict(states)

        arg_sets = [
            ({"chain": []}, {}),
        ]
        doc_new = _base_doc()
        doc_ref = _base_doc()
        listeners_new = []
        listeners_ref = []
        made_new = d_entries.phase2_doc(
            doc_new, made_plan, dict(skips), names, chain_states,
            list(extra_chains) + [{"name": "HUB-IN-PROBE"}],
            resolve_path, eff,
            lambda p, u: d_entries.entry_password("sec", p, u),
            d_entries.specify_users, "HUB-PROBE", apply_chains)
        made_ref = ref.phase2_doc(
            doc_ref, made_plan, dict(skips), names, chain_states,
            list(extra_chains) + [{"name": "HUB-IN-PROBE"}],
            resolve_path, eff,
            lambda p, u: ref.entry_password("sec", p, u),
            ref.specify_users, "HUB-PROBE", apply_chains)
        self.assertEqual(made_ref, made_new)
        self.assertEqual(skips, dict(skips))
        for key in ("proxies", "proxy-groups", "listeners", "rules"):
            self.assertEqual(doc_ref[key], doc_new[key], key)
        self.assertEqual(list(doc_ref), list(doc_new))

    def test_four_modes_full_doc_matches_old_implementation(self):
        plan = [
            {"port": 20001, "mode": "random", "group": "POOL-20001",
             "members": ["hk-01", "jp-01"], "users": {}},
            {"port": 20002, "mode": "chain", "group": "POOL-20002",
             "members": ["hk-01"], "via": "jp-01", "users": {}},
            {"port": 20003, "mode": "sticky", "group": "POOL-20003",
             "members": ["hk-01", "jp-01"], "users": {"u1": "hk-01", "u2": "x-01",
                                                      "u3": "hk-01,jp-01"}},
            {"port": 20005, "mode": "specify", "group": "POOL-20005",
             "members": ["hk-01", "jp-01"], "users": {}},
        ]
        for chain_states in ({}, {"hk-01": {"effective": True,
                                            "path": ["hk-01", "hk-02"]}}):
            for chains in (None, {"hk-01": {"via": "hk-02"}}):
                self._run(plan, chain_states=chain_states, chains=chains)

    def test_unknown_mode_counts_like_old_implementation(self):
        plan = [
            {"port": 20001, "mode": "weird", "group": "POOL-20001",
             "members": ["hk-01"], "users": {}},
            {"port": 20002, "mode": "random", "group": "POOL-20002",
             "members": ["hk-01"], "users": {}},
        ]
        self._run(plan)

    def test_apply_timing_refresh_matches_old_implementation(self):
        """apply 已返回 fresh states 时，domain 不该还用传进来的旧 states 筛探测组。"""
        plan = [{"port": 20001, "mode": "random", "group": "POOL-20001",
                 "members": ["hk-01"], "users": {}}]
        for chains in (None, {"hk-01": {"via": "hk-02"}}):
            self._run(plan, chain_states={"ghost": {"effective": False}}, chains=chains)
