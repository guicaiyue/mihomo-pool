"""端口条目纯逻辑（M1-2）：归一化、入口计划（entry plan）、凭据派生、文档变换。

这里只做「给定输入算出输出」：条目、节点名单、端口范围、链式状态、可见延迟都由
调用方读好传进来；时间文案（「按 10 分钟前那次测速」）由调用方算好传进来。
不读文件/环境、不取时钟、不探网络、不写盘。
"""
import hashlib
import re

from mihomo_pool.domain.config import ENTRY_MODES
from mihomo_pool.domain.errors import PoolError
from mihomo_pool.domain.geo import COUNTRY_CENTROID
from mihomo_pool.domain.quality import node_availability

POOL_PREFIX = "POOL-"


def normalize_entry(raw):
    """一条落盘条目 → 规范形状；不是 dict / 没有可用端口就返回 None（丢掉这一行）。"""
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
        "mode": mode if mode in ENTRY_MODES else "random",
        "members": members,
        "users": users,
        "via": str(raw.get("via") or "").strip(),
        "note": str(raw.get("note") or "").strip()[:200],
        "enabled": bool(raw.get("enabled", True)),
        # 自动分区条目：两位国家码就是身份，名字只是给人看的。空串 = 手写条目。
        # 不认识的国家码按手写处理，免得生成一条谁也同步不到的僵尸条目。
        "auto_country": (str(raw.get("auto_country") or "").strip().upper()
                         if str(raw.get("auto_country") or "").strip().upper() in COUNTRY_CENTROID
                         else ""),
    }


def entry_password(secret, port, username):
    """条目的账号密码：由安装密钥 + 端口 + 用户名派生，重载后不变。

    存进 port_entries.json 也可以，但那样密码会跟着条目到处复制；派生值
    只在本机算得出来，重载/重启后仍然一致，客户端不用重配。
    """
    salt = str(secret or "mihomo-pool")
    raw = "%s:%d:%s" % (salt, int(port), username)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def specify_users(port, members):
    """specify 条目每个成员一个用户名：u<端口>-<短名>-<hash4>。

    用端口而不是条目序号：序号会随新增/删除条目变化，客户端的用户名就
    跟着变；端口是条目的身份，永远不变。用户名只留 ASCII，避免逗号规则
    和 Basic Auth 的编码问题。
    """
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


def delay_state(name, delays, max_ms, disabled, when_text):
    """测速口径的状态：``(measured_ok, 可读片段)``，片段空串表示测速达标。

    **这不是生死判据。** 测速一次打几百个节点、超时 3s 就记 ``"x"``，慢节点很容易
    被记成超时——所以这里的结果只用来写「偏慢 / 未测速」的提示，不用来决定要不要把
    via 从拨号链里摘掉（线上 20004 反证过：测速说死、实测 3.7s 仍通）。

    ``when_text`` 是「这批测速是哪一刻的」后缀（由调用方按注入时钟算好）：
    ``"；按 10 分钟前那次测速"`` 或 ``"；不知道是哪次测的"``。
    """
    delays = delays or {}
    delay = delays.get(name)
    disabled = name in (disabled or ())
    ok, reason = node_availability(delay, max_ms, disabled, name in delays)
    if ok:
        return True, ""
    if reason == "disabled":
        return False, "已停用：%s" % name
    if reason == "untested":
        # 「没测过」也是这批测速说的事：它是哪一刻的，就得说哪一刻。
        return False, "未测速：%s（这批测速里没有它的结果%s）" % (name, when_text)
    if isinstance(delay, int):
        return False, "偏慢：%s（%dms > 门限 %dms%s）" % (name, delay, max_ms, when_text)
    return False, "偏慢：%s（测速 timeout，门限 %dms%s）" % (name, max_ms, when_text)


def chain_bad_map(chain_states):
    """无效的节点级链式：``{节点: 可读原因}``。"""
    return {t: str(s.get("error") or "链式配置不可用")
            for t, s in (chain_states or {}).items() if not s.get("effective")}


def _filter_members(entry, names):
    """成员过滤：不在本次名单里的、specify 里带逗号的都记进 dropped。"""
    mode = entry["mode"]
    members = []
    dropped = []
    for name in entry["members"]:
        if names and name not in names:
            dropped.append(name)
            continue
        if mode == "specify" and "," in name:
            # 规则用逗号分隔，节点名带逗号会把 IN-USER 拆坏。
            dropped.append(name)
            continue
        members.append(name)
    return members, dropped


def _member_chain_bad(members, chain_bad, port, skips, skip_kinds):
    """非 chain 条目的成员里有无效节点级链式 → 整条跳过（返回 False）。"""
    bad = [(m, chain_bad[m]) for m in members if m in chain_bad]
    if not bad:
        return True
    skips[port] = "节点链式不可用: %s" % "；".join(
        "%s（%s）" % (m, why) for m, why in bad)
    skip_kinds[port] = "node_chain_dead"
    return False


def _chain_plan(entry, members, names, chain_bad, delays, max_ms, disabled,
                when_text, port, skips, skip_kinds):
    """chain 条目的 via 判定与提示文本；返回 ``(via, hints)`` 或 None（整条跳过）。"""
    via = entry.get("via") or ""
    if not via and len(members) > 1:
        via = members[1]
    if not via:
        skips[port] = "chain 缺少 via"
        return None
    if names and via not in names:
        skips[port] = "via 节点不可用: %s" % via
        skip_kinds[port] = "via_dead"
        return None
    if via == members[0]:
        skips[port] = "via 与落点节点相同"
        return None
    # 节点级链式对 chain 条目的落点让位（显式 via 优先）；但显式 via 自己若配置了
    # 无效链式，作为尾链同样明确跳过，不静默退直连。
    if via in chain_bad:
        skips[port] = "节点链式不可用: %s（%s）" % (via, chain_bad[via])
        skip_kinds[port] = "node_chain_dead"
        return None
    # 只要提示文本：测速口径**不用来**决定 via 的去留（见 delay_state）。
    hints = []
    _, landing_hint = delay_state(members[0], delays, max_ms, disabled, when_text)
    _, via_hint = delay_state(via, delays, max_ms, disabled, when_text)
    if landing_hint:
        hints.append(("landing_slow", "落点" + landing_hint))
    if via_hint:
        hints.append(("via_slow", "via " + via_hint))
    return via, hints


def entry_plan(entries, names, port_range, chain_states, delays, max_ms, disabled, when_text):
    """把 port_entries 解析成可生成的条目：``(plan, skips, skip_kinds)``。

    ``skip_kinds`` 给「没生成」的原因一个机器可读的类别（``via_dead`` /
    ``landing_dead`` / ``node_chain_dead``，其余不记），面板与自动化不用猜文案。

    chain 条目的生死判据只有一条：via 还在不在本次加载的节点名单里（不在就整条
    跳过，原因「via 节点不可用」）。测速不达标只记提示（``hints``），**不改出口路径**
    ——测速 timeout 不等于死，线上 20004 就是测速说死、实测 3.8s 通的。

    ``names`` 是本次加载的节点集合；``chain_states`` 由调用方按节点级链式配置算好
    （没有配置就传空 dict）；``delays``/``max_ms``/``disabled``/``when_text`` 是同一批
    可见延迟与它的时刻说明，一次回执里的数字与时刻必须出自同一次读取。
    """
    names = set(names or ())
    chain_bad = chain_bad_map(chain_states)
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
        members, dropped = _filter_members(entry, names)
        if not members:
            # chain 的落点没了要单独说清：和「via 挂了」是两件事。
            if mode == "chain" and entry["members"]:
                skips[port] = "落点节点不可用: %s" % entry["members"][0]
                skip_kinds[port] = "landing_dead"
            else:
                skips[port] = "成员都被禁用或不可用"
            continue
        via = entry.get("via") or ""
        hints = []
        if mode == "chain":
            planned = _chain_plan(entry, members, names, chain_bad, delays, max_ms,
                                  disabled, when_text, port, skips, skip_kinds)
            if planned is None:
                continue
            via, hints = planned
        elif not _member_chain_bad(members, chain_bad, port, skips, skip_kinds):
            continue
        plan.append({
            "entry": entry,
            "port": port,
            "mode": mode,
            "group": POOL_PREFIX + str(port),
            "members": members,
            "users": dict(entry.get("users") or {}),
            "via": via,
            "dropped": dropped,
            # 测速口径只写成提示文本（不改出口路径）：空 = 测速达标。
            "hints": hints,
            "reason": "；".join(text for _kind, text in hints),
        })
    return plan, skips, skip_kinds


def _reset_pool_doc(doc):
    """把上一次生成留下的 POOL-* 组与代理清掉（重载是重建，不是叠加）。"""
    groups = doc.get("proxy-groups")
    if not isinstance(groups, list):
        groups = []
        doc["proxy-groups"] = groups
    groups[:] = [
        g for g in groups
        if not (isinstance(g, dict) and str(g.get("name") or "").startswith(POOL_PREFIX))
    ]
    proxies = doc.get("proxies")
    if not isinstance(proxies, list):
        proxies = []
        doc["proxies"] = proxies
    proxies[:] = [
        p for p in proxies
        if not (isinstance(p, dict) and str(p.get("name") or "").startswith(POOL_PREFIX))
    ]
    return groups, proxies


def _retarget_probe_group(groups, probe_group, names, chain_bad):
    """探测组只收非无效链式的节点 + DIRECT（顺序按传入名单）。"""
    for g in groups:
        if isinstance(g, dict) and g.get("name") == probe_group:
            g["proxies"] = [n for n in names if n not in chain_bad] + ["DIRECT"]


def _build_chain(item, proxies, groups, listeners, top_rules, skips,
                 chain_states, resolve_path, eff, entry_password_fn, specify_users_fn):
    """chain 条目：落点复制一份 + dialer-proxy 指向 [落点, 自动中转…] + 手写 via。"""
    port = item["port"]
    group = item["group"]
    members = item["members"]
    src = next(
        (p for p in proxies if isinstance(p, dict) and p.get("name") == members[0]),
        None)
    if src is None:
        skips[port] = "落点节点不在配置的 proxies 里（proxy-providers 不支持 chain）"
        return False
    chain_name = group + "-CHAIN"
    chained = dict(src)
    chained["name"] = chain_name
    # 落点节点自己也有最短路径时，把这条链接在它后面：
    # [落点, 自动中转…] + [手写 via] → 最多 AUTO_PATH_MAX_HOPS 跳。
    # 端口条目显式 via 优先于落点节点的节点级链式：落点配了节点级链式
    # 时也不把落点自己的 via 塞进这条条目的路径。
    if members[0] in (chain_states or {}):
        path = [members[0]]
    else:
        path = resolve_path(members[0])
    # 手写 via 一律照拼：测速不达标（超门限 / timeout / 没测过）**不摘它**。
    # 线上 20004 反证过——两个节点测速都 timeout，实测 3.7s 仍通，出口还是
    # 落点自己的 IP；摘掉 via 等于把一条能用的链静默换成别的出口路径。
    # 只有「via 不在本次节点名单」才是确凿死，那一步在 entry_plan 里整条跳过。
    via_eff = eff(item["via"])
    if via_eff not in path:
        path = path + [via_eff]
    chained["dialer-proxy"] = path[1] if len(path) > 1 else item["via"]
    proxies.append(chained)
    groups.append({"name": group, "type": "select", "proxies": [chain_name, "DIRECT"]})
    listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port, "proxy": group})
    return True


def _build_random(item, proxies, groups, listeners, top_rules, skips,
                  chain_states, resolve_path, eff, entry_password_fn, specify_users_fn):
    """random 条目：一个 round-robin 组 + 直接绑组的 mixed listener。"""
    port = item["port"]
    groups.append({
        "name": item["group"], "type": "load-balance",
        "strategy": "round-robin", "proxies": [eff(m) for m in item["members"]],
    })
    listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port,
                      "proxy": item["group"]})
    return True


def _build_sticky(item, proxies, groups, listeners, top_rules, skips,
                  chain_states, resolve_path, eff, entry_password_fn, specify_users_fn):
    """sticky：consistent-hashing 组 + IN-USER 钉账号 + IN-PORT 兜底。"""
    port = item["port"]
    group = item["group"]
    members = item["members"]
    groups.append({
        "name": group, "type": "load-balance",
        "strategy": "consistent-hashing", "hash-key": "in-user",
        "proxies": [eff(m) for m in members],
    })
    users = [
        {"username": acct, "password": entry_password_fn(port, acct)}
        for acct in item["users"]
    ]
    # 耦合点：listener 一旦写了 proxy，规则就不再生效（实测），pick 报的节点会和
    # 实际出口不一致。所以 sticky 的 listener 不写 proxy，账号→节点用 IN-USER
    # 钉住，组只做未映射账号的兜底；IN-PORT 把该端口的其余流量兜回这个哈希组。
    listener = {"name": "PORT-%d" % port, "type": "mixed", "port": port}
    if users:
        listener["users"] = users
    listeners.append(listener)
    for acct, node in item["users"].items():
        if node in members and "," not in node:
            top_rules.append("IN-USER,%s,%s" % (acct, eff(node)))
    top_rules.append("IN-PORT,%d,%s" % (port, group))
    return True


def _build_specify(item, proxies, groups, listeners, top_rules, skips,
                   chain_states, resolve_path, eff, entry_password_fn, specify_users_fn):
    """specify：每成员一个 IN-USER 账号（用户名用端口派生，重载不变）。"""
    port = item["port"]
    members = item["members"]
    groups.append({
        "name": item["group"], "type": "load-balance",
        "strategy": "round-robin", "proxies": [eff(m) for m in members],
    })
    users = []
    for pair in specify_users_fn(port, members):
        users.append({
            "username": pair["username"],
            "password": entry_password_fn(port, pair["username"]),
        })
        top_rules.append("IN-USER,%s,%s" % (pair["username"], eff(pair["node"])))
    listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port, "users": users})
    top_rules.append("IN-PORT,%d,%s" % (port, item["group"]))
    return True


def phase2_builder(mode):
    """条目模式 → 对应的文档变换函数（没有就 None）。"""
    if mode == "chain":
        return _build_chain
    if mode == "random":
        return _build_random
    if mode == "sticky":
        return _build_sticky
    if mode == "specify":
        return _build_specify
    return None


def _resolve_listeners(listeners):
    """listener 基线：可以是现成的列表，也可以是「去取它」的回调。

    base 在 ``_apply_node_chains`` **之后**才取基线（``_probe_listener()`` +
    ``_local_listeners()``）。这两个只读 local / ipq_port，不看 node chain，但取值点
    放在 apply 之后才与 base 逐句对齐——同一个顺序偶合过一次就够了。
    """
    return list(listeners() if callable(listeners) else (listeners or ()))


def phase2_doc(doc, plan, skips, names, chain_states, listeners, resolve_path, eff,
               entry_password_fn, specify_users_fn, probe_group, apply_node_chains=None):
    """按端口条目生成组、listener、规则与链式代理（纯文档变换）。

    约定（v1.19.33 实测）：
      · listener 写了 ``proxy`` 就走该代理，规则不生效——所以 random /
        sticky / chain 用 proxy 绑组，specify 不写 proxy、靠 IN-USER 选节点；
      · IN-USER 是全局规则，用户名要全局唯一（用端口做前缀）；
      · 同一个端口必须兜底到自己的池组，用 IN-PORT（全局只有一个 MATCH）。

    调用方负责的（都是 IO / 时钟 / 上层状态）：`apply_node_chains`、listener 基线
    （`probe_listener()` + `local_listeners()`，作为 `listeners` 传进来，列表或回调都行）、
    `resolve_path`、`eff`（成员 → 实际代理名，必要时合成自动链式代理并 append 到
    ``doc["proxies"]``）、凭据派生。返回生成成功的条目列表（`made`）。

    **两个时机，别弄反**：`apply_node_chains` 会重新评估每条节点级链式并写回上层状态，
    它返回的那份（fresh）才是这一轮该用的；传进来的 ``chain_states`` 只是 apply 缺席
    时（纯函数单测）的兜底。listener 基线同样在 apply 之后取。base 就是这个顺序：
    先 apply、再取 chain_states、再筛 HUB-PROBE、最后取 listener——拿 apply 之前的
    状态筛探测组，会把一个注定连不上的节点留在探测组里。
    """
    groups, proxies = _reset_pool_doc(doc)
    if apply_node_chains is not None:
        fresh = apply_node_chains(doc, names)
        if isinstance(fresh, dict):
            chain_states = fresh
    chain_bad = {n for n, st in (chain_states or {}).items() if not st.get("effective")}
    _retarget_probe_group(groups, probe_group, names, chain_bad)
    listeners = _resolve_listeners(listeners)
    top_rules = []
    made = []
    for item in plan:
        builder = phase2_builder(item["mode"])
        if builder is None:
            # 未知 mode：旧实现什么都不生成，但**照样把它算进 made**（统计口径与
            # entry_groups 都按它算）。正常加载路径会折成 random，可内存里的条目、
            # 直接调用都不走归一化——同一输入同一输出，口径不许静默变。
            made.append(item)
            continue
        if builder(item, proxies, groups, listeners, top_rules, skips,
                   chain_states, resolve_path, eff,
                   entry_password_fn, specify_users_fn):
            made.append(item)
    rules = doc.get("rules")
    if not isinstance(rules, list):
        rules = []
    doc["rules"] = top_rules + rules
    doc["listeners"] = listeners
    return made


def entry_reasons(made, skips, skip_kinds, probe_ok):
    """条目「不是纯绿」的原因清单，带 kind，面板与自动化不用猜文案。"""
    out = []
    for item in made:
        if probe_ok(item["port"]):
            continue
        for kind, text in item.get("hints") or ():
            out.append({"port": item["port"], "kind": kind, "reason": text})
    for port in sorted(skip_kinds):
        out.append({"port": port, "kind": skip_kinds[port], "reason": skips.get(port, "")})
    return out


def reasons_log(stats):
    """生成结果里的提示写进日志：不开面板也能看见原因，不静默。"""
    reasons = (stats or {}).get("entry_reasons") or []
    if not reasons:
        return ""
    return "，提示 " + " | ".join(
        "%d %s" % (r["port"], r["reason"]) for r in reasons)


def entry_skip_reasons(skips, keep_disabled=False):
    """``skips`` → 面板/接口要的 ``[{"port", "reason"}]``（默认滤掉「已停用」）。"""
    return [{"port": p, "reason": r} for p, r in sorted(skips.items())
            if keep_disabled or r != "已停用"]
