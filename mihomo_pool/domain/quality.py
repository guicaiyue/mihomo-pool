"""评分 / 可用性纯逻辑（M1-2）。

可用性判据、测速计数、稳定选点、出口纯度（IPQ）打分与来源标注，全部是纯变换：
输入是已经读出来的数据（延迟表、出口情报 dict），不读文件/环境、不取时钟。
"""
import hashlib

from mihomo_pool.domain.errors import PoolError

_IPQ_KW = (
    "hosting", "datacenter", "data center", "vps", "vpn", "cloud",
    "dedicated", "server", "colo", "机房", "数据中心", "托管", "云",
    "digitalocean", "ovh", "hetzner", "linode", "vultr", "leaseweb", "contabo",
)

# 纯度分的四个数据源。名字同时用于「哪几个源参与了这个分」的标注与运行日志，
# 所以只在这里写一遍——日志、回执、面板数的是同一份清单。
IPQ_SOURCES = ("ip-api", "ipapi.is", "proxycheck", "stopforumspam")
IPQ_GEO_KEYS = ("country", "city", "lat", "lon", "isp", "as",
                "proxy", "hosting", "mobile")


def quality_tags(q):
    """把出口 IP 探测结果收敛成面板标签。

    机房与家宽互斥：hosting 为真只给 hosting，否则给 residential；
    mobile / proxy / tor 可以和它们共存。没有探测结果时返回空数组。
    """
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
    """可用性判据只有一条：未禁用、延迟存在且 ≤ max_ms。

    返回值第二项是面板直接显示的原因：
    ok / timeout（超时或超过门限）/ untested（没测过）/ disabled（已停用）。
    """
    if disabled:
        return False, "disabled"
    if not isinstance(delay_ms, int):
        return False, "timeout" if tested else "untested"
    if delay_ms <= int(max_ms):
        return True, "ok"
    return False, "timeout"


def auto_test_counts(delays, max_ms, names=None, disabled=()):
    """把一轮测速结果拆成两个口径：measured（测出数值）与 usable（真可用）。

    只有拿到数字的才进 measured；usable 再叠一条门限：未停用且 delay_ms <= max_ms。
    两者不是一回事——2026-12-12 的线上快照是 total=301、measured=64、usable=2，把
    measured 当 usable 读会把可用数放大 32 倍（面板「64/301 可用」就是这么来的）。

    names 给了就只统计这些节点（node_list），否则按 delays 的键统计。
    """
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
        raise PoolError("没有可用节点")
    digest = hashlib.md5(str(key).encode("utf-8")).hexdigest()
    return int(digest, 16) % n


def num_or_none(value):
    """数值就原样返回，其余（含 bool/字符串/None）一律 None。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def finite_ts_or_none(value):
    """时间戳口径：非数字/布尔/NaN/±inf 一律 None，其余折成 float。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return float(value)


def ipq_asn_kw(info):
    texts = []
    for k in ("as", "isp", "org", "asn_org", "company"):
        v = info.get(k)
        if isinstance(v, str):
            texts.append(v)
        elif k == "company" and isinstance(v, dict):
            texts.append(str(v.get("name") or ""))
    blob = " ".join(texts).lower()
    return sorted({kw for kw in _IPQ_KW if kw in blob})


def ipq_scored_parts(info):
    """一次算分用到的 parts，**连同来源**一起给出来。

    `ipq_score()` 的算法不在这里改：它原本就是把 1-4 个 part 求平均，这里只是
    把每个 part 标上是哪一路上报的。为什么必须标（item 115）：四个源里只有 ip-api
    批量挂了的时候，剩下 1 个源算出来的 100 与 4 个源的 100 在面板上长得一模一样，
    而「这个 100 有几个源支撑」正是读的人当场要判断的事。
    """
    out = []
    s1 = 100
    kw_hit = bool(ipq_asn_kw(info))
    if kw_hit:
        s1 -= 15
    if info.get("hosting"):
        s1 -= 35
    if info.get("proxy"):
        s1 -= 25
    if info.get("mobile"):
        s1 = min(100, s1 + 5)
    # 第一个 part 是 ip-api 批量那一行（含 ASN/ISP 关键词扣分）：算法里它恒在，
    # 哪怕批量接口这次没答上来——所以覆盖度最低也是 1/4，不是 0/4。
    out.append(("ip-api", max(0, min(100, s1))))
    if isinstance(info.get("risk_score"), int):
        s2 = 100 - int(info["risk_score"])
        if info.get("is_datacenter") or info.get("is_vpn") or info.get("is_proxy") or info.get("is_tor") or info.get("is_abuser"):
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
    """这个分是哪几个源算出来的（顺序固定，与 :data:`IPQ_SOURCES` 一致）。"""
    return [src for src, _part in ipq_scored_parts(info)]


def ipq_record_sources(rec):
    """从一条已落盘的 ``node_quality`` 记录反推来源标注（老缓存补字段用）。

    判据与新记录同一套：ip-api 那一路的 part 恒在；其余看这条记录里有没有
    那一源才写得出的字段（``risk`` = ipapi.is、``pc_risk`` = proxycheck、
    ``sfs_appears`` = stopforumspam）。旧 ``ipq.json`` 没有来源标注，但字段
    本身还在，所以不用编一个数出来。
    """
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
    """一条 ``ips[ip]`` 缓存里地理/位置情报是什么时候查的。

    旧 ``ipq.json`` 只有 ``ts``（当时四源一起查）；解耦后纯度关闭的轮次只查
    ip-api 地理，把它记在 ``geo_ts``，不把旧纯度情报的 ``ts`` 刷新成刚查过。
    """
    if not isinstance(info, dict):
        return None
    for key in ("geo_ts", "ts"):
        val = info.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    return None


def ipq_geo_complete(info):
    """这条 IP 情报够不够回答「出口 IP 的国家/城市与经纬度」。

    旧 ``ipq.json`` 里有些记录只有 country/city、``lat/lon`` 是 null：即使 ts 还在
    48h 内也不能算地理缓存命中，否则生产升级后这批节点永远补不齐经纬度。完全没有
    地理字段的旧记录按原 48h 复用行为（兼容旧缓存与既有纯度用例）。
    """
    if not isinstance(info, dict):
        return False
    lat = num_or_none(info.get("lat"))
    lon = num_or_none(info.get("lon"))
    where = (str(info.get("country") or "").strip()
             or str(info.get("city") or "").strip())
    if where:
        # 有国家/城市却没有经纬度：不算地理缓存命中，下一轮要补查（旧
        # ipq.json 里这类记录很多，lat/lon 是 null）。
        return lat is not None and lon is not None
    # 完全没有地理字段的旧缓存记录：兼容旧行为，按 ts 的 48h 复用，
    # 不因为这次解耦把已有纯度测试/旧文件统统判成过期。
    return True


def ipq_risk_label(risk_score):
    if not isinstance(risk_score, int):
        return None
    if risk_score >= 75:
        return "高风险"
    if risk_score >= 40:
        return "中风险"
    return "低风险"
