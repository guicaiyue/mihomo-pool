"""格式/视图模型纯派生（M1-2）：条目行、节点行、链式行、概览计数。

只做「已经读出来的数据 → 面板/接口要的形状」：不读文件/环境、不取时钟、不探网络。
探测结果、controller 读回的 ``/proxies``、可见延迟、当前时刻都由调用方传入；
listener 到底是谁在应答仍由 `mihomo_mgr.Pool` 现探（socket 是 IO）。
"""
from types import MappingProxyType

from mihomo_pool.domain.quality import auto_test_counts, node_availability

# chain 条目的三态（面板状态列直接用）：测速不达标只落「慢但可用」，出口路径不变；
# 「实测不通」只认「测通」明确失败，且结果要在这个秒数内（过期就退回测速口径）。
PROBE_STATE_TTL_S = 600
CHAIN_STATE_LABELS = MappingProxyType({"ok": "可用", "degraded": "慢但可用", "dead": "实测不通"})


def chain_state(item, probe, now_ts, age_text):
    """chain 条目的三态：``(state, 可读依据, alive)``。

    · ``dead``（实测不通）：只认「测通」明确失败、且结果还在 ``PROBE_STATE_TTL_S``
      内。这是唯一能说「这条路真的不通」的证据。
    · ``degraded``（慢但可用）：测速超门限 / timeout / 没测过。**出口路径不变**，
      只是把依据写出来——测速不达标不等于死（线上 20004）。
    · ``ok``（可用）：测速达标，或「测通」成功（实测比测速可信）。

    两种「测通」结果都按 TTL 判新鲜：过期的既不能判死，也不能一直冒充可用，
    一律退回测速口径。
    """
    if probe:
        age = int(max(0, now_ts - float(probe.get("ts") or 0)))
        if age <= PROBE_STATE_TTL_S:
            if probe.get("ok"):
                return "ok", "", 1
            return "dead", "实测不通：%s（%s测的）" % (
                probe.get("error") or "未知原因", age_text(age)), 0
    if item.get("reason"):
        return "degraded", item["reason"], 1
    return "ok", "", 1


def probe_view(probe, now_ts):
    """条目回执里的 ``probe``：最近一次「测通」+ 距今多少秒；没测过就是 ``{}``。"""
    if probe:
        age = int(max(0, now_ts - float(probe.get("ts") or 0)))
        return dict(probe, age_s=age)
    return {}


def entry_members_state(entry, pool_names, runtime_ok):
    """条目成员相对「当前池」的状态：``(缺失名单, 判得了吗)``。

    判据只用 ``node_list``——reload 成功后由内核 ``/proxies`` 给出的那份，并要求
    ``runtime_ok``。内核还没起来 / 节点名单还没建立时，条目里的名字看起来「全都不
    在池里」，那只是没加载，不是成员失效：这时必须答「判不了」，绝不给重挑开绿灯。
    """
    pool = set(pool_names or ())
    if not runtime_ok or not pool:
        return [], False
    missing = [str(m) for m in (entry.get("members") or []) if str(m) not in pool]
    return missing, True


def entry_stale_users(entry):
    """sticky 里指向成员之外节点的账号（账号映射失效，与「成员失效」是两件事）。

    只回答「映射还指不指得着成员」：账号值为空是「不指定节点、走哈希兜底」，
    属于正常用法，不算失效。
    """
    if entry.get("mode") != "sticky":
        return []
    members = {str(m) for m in (entry.get("members") or [])}
    users = entry.get("users") or {}
    return [str(acct) for acct in sorted(users)
            if str(users.get(acct) or "") and str(users.get(acct)) not in members]


def members_state(entry, missing, known):
    """成员三态：ok / partial（丢了一部分，仍生成）/ dead（一个都不在池里）/ empty / unknown。"""
    present = [m for m in (entry.get("members") or []) if m not in missing]
    if not known:
        return "unknown"
    if not entry.get("members"):
        return "empty"
    if not present:
        return "dead"
    if missing:
        return "partial"
    return "ok"


def ready_note(skip_reason, known):
    """内核没就绪时，skip 原因是拿空池比出来的——不能说成「成员失效」那个事实。"""
    if known:
        return skip_reason
    if skip_reason == "成员都被禁用或不可用":
        return "内核没就绪，判不了成员是否失效"
    if skip_reason.startswith("落点节点不可用:"):
        return "内核没就绪，判不了落点节点是否失效"
    return skip_reason


def entry_credentials(entry, item, entry_password_fn, specify_users_fn):
    """条目的账号密码（sticky 用账号映射、specify 用每成员派生用户名）。"""
    creds = []
    if entry["mode"] == "sticky":
        for acct in entry["users"]:
            creds.append({
                "user": acct,
                "node": entry["users"].get(acct, ""),
                "password": entry_password_fn(entry["port"], acct),
            })
    elif entry["mode"] == "specify":
        members = item["members"] if item else entry["members"]
        for pair in specify_users_fn(entry["port"], members):
            creds.append({
                "user": pair["username"],
                "node": pair["node"],
                "password": entry_password_fn(entry["port"], pair["username"]),
            })
    return creds


def port_entry_row(entry, item, skips, pool_names, runtime_ok, fresh, probe, proxies,
                   core_up, now_ts, age_text, entry_password_fn, specify_users_fn):
    """`port_entries_view` 的一行（纯派生部分）。

    listener 到底是谁在应答（``listener_state`` / ``bind_note``）是 socket IO，由调用方
    探完后回填到这两个已经存在的键上（键位置不变）。
    """
    view = dict(entry)
    view["group"] = item["group"] if item else ""
    view["members_active"] = list(item["members"]) if item else []
    view["dropped_members"] = list(item["dropped"]) if item else []
    # 条目没生成才叫 skip；生成成功但测速不达标走 state/warn_reason，
    # 两个概念别混——前者是「这条端口不存在」，后者是「存在但偏慢」。
    view["skip_reason"] = skips.get(entry["port"], "")
    members_missing, members_known = entry_members_state(entry, pool_names, runtime_ok)
    view["members_missing"] = members_missing
    view["members_state"] = members_state(entry, members_missing, members_known)
    # 「内核没起来 / 名单没建立」时，这一轮的 skip_reason 是拿空池比出来的，
    # 不能说成「成员都被禁用或不可用」——那不是这一轮的事实。
    view["skip_reason"] = ready_note(view["skip_reason"], members_known)
    view["users_stale"] = (entry_stale_users(entry) if members_known else [])
    # 手写条目才给这个动作：自动分区条目的成员由同步每轮重算，面板不该插手。
    view["repair_available"] = bool(
        members_known and not entry.get("auto_country")
        and (members_missing or view["users_stale"]))
    view["probe"] = probe_view(probe, now_ts)
    if item and item["mode"] == "chain":
        state, warn_reason, alive = chain_state(item, probe, now_ts, age_text)
        view["state"] = state
        view["state_label"] = CHAIN_STATE_LABELS[state]
        # warn_reason = 「为什么这条不是纯绿」：慢但可用是黄条提示，
        # 实测不通是红的失败依据（颜色看 state）。
        view["warn_reason"] = warn_reason
        view["alive"] = alive
    else:
        view["state"] = ""
        view["state_label"] = ""
        view["warn_reason"] = ""
        view["alive"] = sum(
            1 for m in (view["members_active"] or []) if isinstance(fresh.get(m), int))
    # listener 不在 /proxies 里，但它的组在；组存在就说明这一轮生成成功。
    view["listener_ok"] = bool(item and item["group"] in proxies)
    # listener_ok 只证明「配置被内核收下了」：端口被别人占着时内核照样回 204、
    # 只在日志里打一行 listen err。所以要真去那个口上问一句——那一步由调用方做。
    view["listener_state"] = None
    view["bind_note"] = ""
    now = ""
    if item:
        info = proxies.get(item["group"]) or {}
        now = str(info.get("now") or "")
        if item["mode"] == "chain" and not now:
            now = item["group"] + "-CHAIN"
    view["now"] = now
    view["credentials"] = entry_credentials(entry, item, entry_password_fn, specify_users_fn)
    return view


def delay_rank(row):
    """延迟排序键：有数值的在前、按数值升序；没数值的在后。"""
    delay = row.get("delay_ms")
    return (0, delay) if isinstance(delay, int) else (1, 0)


def merge_rows(ip, group):
    """同一出口 IP 的多行合并成一行：名字、延迟、测没测过都只取**启用的**那些别名。

    停用的节点不参加自动测速（`refresh_delays()` 的名单是 `node_list`，停用的不在
    里面），它手里那个延迟是**停用之前**测到的，之后再也不会更新。按「组内最优」
    把它算进合并行，就会出现同一个出口 IP「延迟 100ms、门限内」而可用性判据说
    超时——因为可用性要求组里有**未停用**且达标的行。一个数的来源必须和判据的来源
    是同一批别名，否则这一行自己和自己打架（2026-12-13，item 84）。

    整组都停用时没有「启用的」可取，就照旧给组内最优延迟：那时可用性写 disabled，
    面板上这一格写「已禁用」，数字只是它上次测到的值。
    """
    ordered = sorted(
        group,
        key=lambda r: (bool(r["disabled"]), delay_rank(r), str(r.get("name") or "")),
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
        # 年龄跟着 quality/ip 走（都取自代表行）：合并行显示哪个 IP，就报那个 IP 的年龄。
        "ip_age_s": best["ip_age_s"],
        "quality_age_s": best["quality_age_s"],
        # 覆盖度同理：合并行显示的是代表节点的那个纯度分，就报它来自几个源。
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


def dedupe_rows(rows):
    """按出口 IP 合并；没有 IP 的行各自保留（「都没 IP」不是同一个出口）。"""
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
        out.append(group[0] if len(group) == 1 else merge_rows(ip, group))
    return out


def node_row_key(row):
    """默认顺序：可用优先 → 纯度降序 → 延迟升序 → 名字。"""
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


def node_chain_row(name, config, states, chain_delays):
    """节点行里的链式字段；没配置返回 None。"""
    config = config if isinstance(config, dict) else {}
    states = states if isinstance(states, dict) else {}
    if name not in config and name not in states:
        return None
    st = states.get(name) or {}
    rec = config.get(name) or {}
    via = str(st.get("via") or
              (rec.get("via") if isinstance(rec, dict) else rec) or "").strip()
    configured_path = list(st.get("path") or [])
    info = chain_delays.get(name) if isinstance(chain_delays, dict) else None
    if not isinstance(info, dict):
        info = {}
    effective = bool(st.get("effective")) if st else False
    error = ""
    if st and not effective:
        error = str(st.get("error") or "链式配置不可用")
        status = st.get("status") or "invalid"
        path, path_source, delay_ms, measured_ts = [], "", None, None
    elif info:
        status = str(info.get("status") or ("ok" if isinstance(info.get("delay_ms"), int)
                                            else "fail"))
        error = str(info.get("error") or (st.get("error") if st else "") or "")
        delay_ms = info.get("delay_ms") if isinstance(info.get("delay_ms"), int) else None
        path = list(info.get("path") or [])
        path_source = str(info.get("path_source") or "")
        measured_ts = info.get("measured_ts")
    else:
        status = "untested"
        path = configured_path
        path_source = ""
        delay_ms = None
        measured_ts = None
    return {
        "node": name, "via": via, "path": path, "configured_path": configured_path,
        "effective": effective, "status": status, "error": error,
        "delay_ms": delay_ms, "chain_delay_ms": delay_ms,
        "path_source": path_source, "measured_ts": measured_ts,
        "hops": max(0, len(configured_path) - 1) if configured_path else 0,
    }


def node_row(name, node_type, quality, fresh_value, disabled, tested, source, geo,
             geo_source, lat, lon, ip_ts, info_ts, ip_age_s, quality_age_s,
             match, path, chain_row, tags, max_ms):
    """一行节点（纯派生）：延迟 ``"x"``/None 一律对外 null，内部标记不漏给接口。"""
    delay = fresh_value
    if delay == "x" or not isinstance(delay, (int, type(None))):
        # last_delays 的 "x" 与 cache 的 None 都表示「测过但超时」。
        delay = None
    q = quality if isinstance(quality, dict) else None
    row = {
        "name": name,
        "names": [name],
        "aliases": 1,
        "geo": geo,
        "geo_source": geo_source,
        # 实测坐标与各自的时刻（item 206）：缺字段是 null，不拿质心/0 顶替。
        "lat": lat,
        "lon": lon,
        "ip_ts": ip_ts,
        "info_ts": info_ts,
        "type": node_type,
        "delay_ms": delay,
        "tested": tested,
        "quality": q,
        # 出口 IP / 纯度各是什么时候量的：不知道就是 None，面板据此决定说不说。
        "ip_age_s": ip_age_s,
        "quality_age_s": quality_age_s,
        "disabled": disabled,
        "source": source,
        "sources": [source] if source else [],
        "match": match,
        "ip": str((q or {}).get("ip") or ""),
        # 这个纯度是哪几个源算出来的（记录里的来源标注）：1/4 源的 100
        # 与 4/4 的 100 在格子里从此长得不一样（item 115）。别和上面的
        # "sources"（订阅来源）混为一谈，所以这里叫 quality_sources。
        "score_parts": (q or {}).get("score_parts"),
        "quality_sources": list((q or {}).get("sources") or []),
        "country": str((q or {}).get("country") or ""),
        "city": str((q or {}).get("city") or ""),
        "isp": str((q or {}).get("isp") or ""),
        "as": str((q or {}).get("as") or ""),
        "tags": tags,
        # 最短路径：空数组 = 直连；[节点, 中转, …] = 自动链式（端口默认就走它）
        "path": path if len(path) > 1 else [],
        # 节点级链式（item 207）：路径/延迟必须来自内核 /proxies 读回；
        # 未配置为 null，失败时 chain_error / path_source 说明原因。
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


def status_cache_counts(fresh, names, max_ms, disabled):
    """概览卡的四个缓存计数：``(measured, usable, fresh, stale)``。

    ``measured``/``usable`` 与 `auto_test_counts` 同一把尺（测出数值 ≠ 可用）；
    ``fresh`` 数的是有记录的名字（超时记的 ``"x"``/None 也算一条），
    ``stale`` 是缓存里、但已经不在节点名单里的记录数（换订阅/删节点之后会有一批）。
    """
    known = set(names or ())
    measured, usable = auto_test_counts(fresh, max_ms, names=list(names or ()),
                                       disabled=disabled)
    fresh_count = sum(1 for n in (names or ()) if n in fresh)
    stale = sum(1 for n in fresh if n not in known)
    return measured, usable, fresh_count, stale


def enabled_entries_count(entries):
    """启用着的端口条目数（概览卡 `port_entries` 那一格）。"""
    return len([e for e in (entries or ()) if e.get("enabled", True)])
