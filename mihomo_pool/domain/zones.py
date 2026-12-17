"""国家分区纯规划（M1-2）：阈值、成员分组、端口分配、自动条目与预览行。

`sync_country_zones` / `preview_country_zones` 的**只读部分**都在这里：成员分组、
阈值归一、端口分配、自动条目与预览行的构造。写盘、`apply_port_entries`、失败回滚、
`last_error` 记账仍留在 `mihomo_mgr.Pool`（那些是 IO 与上层状态）。

端口「空闲」的两道闸之一（宿主上别的进程占着）由调用方以 `busy(port)` 回调注入：
`socket.bind` 是 IO，domain 不碰。
"""
from mihomo_pool.domain.config import default_settings
from mihomo_pool.domain.errors import PoolError
from mihomo_pool.domain.geo import country_code, country_label
from mihomo_pool.domain.listeners import listen_note

# 自动条目的名字前缀；auto_country 才是身份，名字只是给人看的。
ZONE_NAME_PREFIX = "自动分区 · "


def zone_threshold(settings):
    """阈值（毫秒）：延迟 ≤ 它的节点才进分区；配坏了退回默认 1000。"""
    default = int(default_settings()["country_threshold_ms"])
    try:
        val = int((settings or {}).get("country_threshold_ms"))
    except (TypeError, ValueError):
        return default
    return val if val > 0 else default


def parse_zone_threshold(value):
    """预览传入的阈值：与设置页同一套 50-10000 校验，报错文案也同一族。"""
    try:
        val = int(value)
    except (TypeError, ValueError):
        raise PoolError("threshold_ms 需为整数（毫秒）") from None
    if not 50 <= val <= 10000:
        raise PoolError("threshold_ms 需在 50-10000 之间")
    return val


def node_country(name, quality):
    """一个节点属于哪个国家：出口情报优先、节点名兜底。"""
    q = quality.get(name) if isinstance(quality, dict) else None
    return country_code(name, q if isinstance(q, dict) else None)


def country_groups(node_list, disabled, delays, quality, threshold):
    """国家 → 阈值内成员（按延迟排）。

    禁用 / 测速超时（`"x"`）/ 超阈值的节点都不进组：分区要的是「现在能用」的节点，
    留一个已经挂掉的成员只会让整条分区的出口时好时坏。
    """
    off = set(disabled or ())
    threshold = int(threshold)
    groups = {}
    for name in (node_list or ()):
        if name in off:
            continue
        delay = (delays or {}).get(name)
        if not isinstance(delay, int) or delay > threshold:
            continue
        code = node_country(name, quality)
        if not code:
            continue
        groups.setdefault(code, []).append((delay, name))
    return {code: [n for _, n in sorted(rows)] for code, rows in groups.items()}


def country_totals(node_list, quality):
    """国家 → 节点总数（含超阈值的），面板「节点」列显示 可用/总数。"""
    totals = {}
    for name in (node_list or ()):
        code = node_country(name, quality)
        if code:
            totals[code] = totals.get(code, 0) + 1
    return totals


def allocate_zone_port(used, bindings, code, port_range, entry_ports, busy):
    """给一个国家找端口：绑定的先试（没被占就复用），否则取范围内最小的空闲口。

    「空闲」是两道闸：``used``（本池已有条目 / 本轮已分配）与 ``busy(port)``
    （宿主上别的进程占着，由调用方用 socket 探测后注入）。后一道不能省：内核不会
    因为 listener 端口被占就回滚，``PUT /configs`` 照样回 204，把一个别人正在应答
    的口分给某个国家，等于让面板说谎。
    """
    first, last = port_range
    bound = (bindings or {}).get(code)
    if (isinstance(bound, int) and first <= bound <= last
            and bound not in used
            # 绑定口是「上次定的口」：本池有条目在用（我们自己的 listener 让 bind
            # 失败，那是正常的）就照用；不归我们且被别人占着才换口，换完
            # zone_plan 会把新口写回绑定表。
            and (bound in entry_ports or not busy(bound))):
        return bound
    for port in range(first, last + 1):
        if port not in used and not busy(port):
            return port
    raise PoolError("端口范围 %d-%d 已经用满，没法定国家分区" % (first, last))


def zone_plan(wanted, entries, bindings_raw, port_range, busy):
    """只读分配：算出 wanted（国家→成员）里每个国家该占哪个端口，返回 (ports, bindings)。

    sync 与 preview 共用这一份，预览报的端口就是同步真会用的那批（两处各写一份
    迟早会出现「预览说 20001、同步却建在 20002」）。全程只读：不改 entries、
    不改 settings、不写盘、不 apply。
    """
    manual = [e for e in (entries or ()) if not e.get("auto_country")]
    old_auto = {e.get("auto_country"): e for e in (entries or ()) if e.get("auto_country")}
    entry_ports = {e["port"] for e in (entries or ())}
    # 绑定表永远整体替换成新 dict：模块默认值是可变对象，原地改会污染默认值。
    bindings = {code: int(port) for code, port in
                (bindings_raw or {}).items() if code in wanted}
    used = {e["port"] for e in manual}
    ports = {}
    for code in sorted(wanted):
        prev = old_auto.get(code)
        if prev is not None:
            port = int(prev["port"])
            if port in used:  # 手写条目或别的国家已经占了（手改过文件才会发生）
                port = allocate_zone_port(used, {}, code, port_range, entry_ports, busy)
        else:
            port = allocate_zone_port(used, bindings, code, port_range, entry_ports, busy)
        used.add(port)
        bindings[code] = port
        ports[code] = port
    return ports, bindings


def zone_entry(code, members, port, threshold):
    """一条自动分区条目（身份是 auto_country，名字只是给人看的）。"""
    return {
        "port": port,
        "name": ZONE_NAME_PREFIX + country_label(code),
        "mode": "random",
        "members": list(members),
        "users": {},
        "via": "",
        "note": "阈值 %dms 内 %d 个节点，自动维护" % (threshold, len(members)),
        "enabled": True,
        "auto_country": code,
    }


def zone_entries(wanted, ports, threshold):
    """wanted（国家→成员）+ ports → 排好序的自动条目列表（按端口升序）。"""
    out = [zone_entry(code, wanted[code], ports[code], threshold) for code in sorted(wanted)]
    return sorted(out, key=lambda e: e["port"])


def preview_rows(members, totals, ports):
    """预览行：只列「会建条目」的国家（阈值内没有节点的国家不建）。"""
    rows = []
    for code in sorted(members or ()):
        rows.append({
            "code": code,
            "label": country_label(code),
            "members": len(members[code]),
            "total": (totals or {}).get(code, 0),
            "port": (ports or {}).get(code, 0),
        })
    return rows


def zone_rows(members, totals, bindings, entries, threshold, listener=None):
    """`zones_view` 的行：分区表与条目表画的是同一批 listener（`listener` 是那份证据）。"""
    rows = []
    for code in sorted(set(totals or ()) | set(entries or ()) | set(bindings or ())):
        entry = (entries or {}).get(code)
        port = int(entry["port"]) if entry else int((bindings or {}).get(code) or 0)
        state = (listener or {}).get(code)
        zone_members = (members or {}).get(code) or []
        rows.append({
            "code": code,
            "label": country_label(code),
            "members": len(zone_members),
            "total": (totals or {}).get(code, 0),
            "threshold_ms": threshold,
            "port": port,
            "active": bool(entry and entry.get("enabled", True) and zone_members),
            "listener_state": state,
            "listen_note": listen_note(port, state) if state else "",
        })
    return rows
