#!/usr/bin/env python3
"""mihomo-pool: turn a mihomo instance into a multi-port exit pool.

一个端口 = 一条端口条目（random / sticky / specify / chain）；端口只在
``configs/ports.conf`` 的 ``range``（默认 20000-20999）里开，数量不随节点数增长。
"""
import copy
import errno
import datetime
import hashlib
import ipaddress
import json
import os
import random
import re
import secrets
import socket
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import yaml

IPQ_TTL = 172800
NODE_IP_TTL = 21600
# 每轮探测的时间/数量预算：294 个节点 × 每个多端点/每节点上限 16.5 秒会把一轮
# 拉到几十分钟，期间控制器被探测占满，任何「保存条目 / 重载」都要排队。宁可分几轮做完。
IPQ_BUDGET_S = 45
IPQ_MAX_IPS = 40
# 出口 IP 探测：固定多端点（HTTP/HTTPS 混合、不同服务），不从外部输入拼接；
# 逐个尝试，单端点失败/超时/回非 IP 就换下一个（item 206 追加修复）。
EXIT_IP_ENDPOINTS = (
    "http://api.ipify.org",
    "https://api.ipify.org",
    "http://ifconfig.me/ip",
    "https://ipinfo.io/ip",
    "http://icanhazip.com",
)
EXIT_IP_MIN_TIMEOUT_S = 8.0     # 单次尝试下限（不低于原有 8s）
EXIT_IP_MAX_TIMEOUT_S = 15.0    # 单次尝试上限（按已知延迟放宽后的封顶）
EXIT_IP_DELAY_FACTOR = 3.0      # 已知延迟的 3 倍覆盖握手/慢链路
IPQ_NODE_ATTEMPT_BUDGET_S = 16.5  # 每节点总尝试上限（两次 8s 最短尝试 + 调度余量）
# 后台自动测速首轮 geo 被预算截断时的跟随补齐上限（item 226）：最多再跑 2 遍
# （总 3 遍），每遍只分析刚测出的有延迟节点，不重测延迟。
AUTO_GEO_FOLLOWUP_MAX = 2
GROUP_PROBE = "HUB-PROBE"
PREFIX = "HUB-"
# 端口条目生成的组/代理名一律用这个前缀；Controller.nodes() 不把它们当节点。
POOL_PREFIX = "POOL-"
ENTRY_MODES = ("random", "sticky", "specify", "chain")
DEFAULT_PORT_RANGE = (20000, 20999)
# 端口必须是 5 位数（10000-65535）；范围本身也在这里面校验。
PORT_RANGE_MIN = 10000
PORT_RANGE_MAX = 65535
PORT_KEYS = ("port", "socks-port", "mixed-port", "redir-port", "tproxy-port")
GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay"}
SPECIAL_PROXIES = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL", "PASS-RULE"}
BUILTIN_TYPES = {"Direct", "Reject", "RejectDrop", "Pass", "PassRule", "Compatible"}
DEFAULT_TEST_URL = "http://www.gstatic.com/generate_204"

# ── 订阅来源 cron 定时刷新（item 209，stdlib 实现） ──────────────────────────
# 支持 5 段（分 时 日 月 周）：* / 列表 , / 范围 - / 步长 /；周几 0-7（0/7=周日）。
# 不支持名称（MON/JAN）、秒字段/6 段与 @daily 等快捷语法；按服务器本地时区解释。
CRON_FIELD_NAMES = ("分钟", "小时", "日", "月", "周")
CRON_FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _cron_parse_field(text, name, lo, hi):
    text = str(text if text is not None else "")
    if not text:
        raise ValueError("%s字段不能为空" % name)
    values = set()
    for part in text.split(","):
        if not part:
            raise ValueError("%s字段有空的列表项：%r" % (name, text))
        if "/" in part:
            base, _sep, step_text = part.partition("/")
            if "/" in step_text or not base or not step_text:
                raise ValueError("%s字段步长写法不对：%s（应为 值/正整数）" % (name, part))
            if not re.fullmatch(r"\d+", step_text):
                raise ValueError("%s字段步长需为正整数：%s" % (name, part))
            step = int(step_text)
            if step <= 0:
                raise ValueError("%s字段步长需大于 0：%s" % (name, part))
            has_step = True
        else:
            base = part
            step = 1
            has_step = False
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            left, _sep, right = base.partition("-")
            if (not left or not right or "-" in right
                    or not re.fullmatch(r"\d+", left)
                    or not re.fullmatch(r"\d+", right)):
                raise ValueError("%s字段范围写法不对：%s（应为 起-止 且都是数字）" % (name, part))
            start, end = int(left), int(right)
            if start > end:
                raise ValueError("%s字段范围起点大于终点：%s" % (name, part))
        else:
            if not re.fullmatch(r"\d+", base):
                raise ValueError(
                    "%s字段含不支持的写法：%s（只支持数字、*、列表、范围、步长；"
                    "不支持英文名称/秒字段/@daily）" % (name, part))
            start = int(base)
            end = hi if has_step else start
        if not (lo <= start <= hi and lo <= end <= hi):
            raise ValueError("%s字段超出范围 %d-%d：%s" % (name, lo, hi, part))
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError("%s字段没有匹配值：%r" % (name, text))
    return values


def parse_cron(expr):
    """解析 5 段 cron；返回规范化结构，非法抛 ValueError（中文可读原因）。"""
    if not isinstance(expr, str):
        raise ValueError("cron 需为字符串（5 段：分 时 日 月 周）")
    raw = expr.strip()
    if not raw:
        raise ValueError("cron 不能为空（不定时更新请留空/清空）")
    if raw.startswith("@"):
        raise ValueError("不支持 %s 这类快捷语法，请写 5 段 cron（分 时 日 月 周）" % raw.split()[0])
    parts = raw.split()
    if len(parts) != 5:
        raise ValueError("cron 需为 5 段（分 时 日 月 周），当前是 %d 段" % len(parts))
    parsed = []
    for text, name, (lo, hi) in zip(parts, CRON_FIELD_NAMES, CRON_FIELD_RANGES):
        parsed.append(_cron_parse_field(text, name, lo, hi))
    weekdays = set(parsed[4])
    if 7 in weekdays:
        weekdays.discard(7)
        weekdays.add(0)
    if not weekdays:
        # 只写 7 的情况已被归一成 0；这里兜底避免空集合。
        weekdays = {0}
    return {
        "expr": " ".join(parts),
        "minutes": sorted(parsed[0]),
        "hours": sorted(parsed[1]),
        "days": parsed[2],
        "months": parsed[3],
        "weekdays": weekdays,
        "dom_star": parts[2] == "*",
        "dow_star": parts[4] == "*",
    }


def normalize_cron(expr):
    """校验并规范化 cron：空/None → ""；非法抛 ValueError；合法返回 5 段文本。"""
    if expr is None:
        return ""
    if not isinstance(expr, str):
        raise ValueError("cron 需为字符串（5 段：分 时 日 月 周）")
    text = expr.strip()
    if not text:
        return ""
    try:
        return parse_cron(text)["expr"]
    except ValueError as exc:
        raise ValueError("cron 表达式无效：%s" % exc) from None


def cron_next_run(expr, after_ts):
    """返回严格晚于 after_ts 的下一个匹配时刻 epoch（服务器本地时区）。"""
    spec = parse_cron(expr)
    if isinstance(after_ts, bool) or not isinstance(after_ts, (int, float)):
        raise ValueError("cron_next_run 需要数字时刻 after_ts")
    origin = float(after_ts)
    start = datetime.date(*time.localtime(origin)[:3])
    # 12 年足以覆盖闰年/星期组合；找不到说明这个表达式在现实中永不匹配（如 2 月 31 日）。
    for offset in range(0, 366 * 12 + 2):
        day = start + datetime.timedelta(days=offset)
        if day.month not in spec["months"]:
            continue
        dom_ok = day.day in spec["days"]
        dow = (day.weekday() + 1) % 7  # cron：0=周日，1=周一…6=周六
        dow_ok = dow in spec["weekdays"]
        if spec["dom_star"] and spec["dow_star"]:
            day_ok = True
        elif spec["dom_star"]:
            day_ok = dow_ok
        elif spec["dow_star"]:
            day_ok = dom_ok
        else:
            day_ok = dom_ok or dow_ok
        if not day_ok:
            continue
        for hour in spec["hours"]:
            for minute in spec["minutes"]:
                ts = time.mktime((day.year, day.month, day.day,
                                  hour, minute, 0, 0, 0, -1))
                if ts > origin:
                    return float(ts)
    raise ValueError("cron 在可预见范围内没有匹配时刻：%s" % spec["expr"])


def _epoch_text(ts):
    """epoch → 服务器本地时区字符串；给不出时刻返回 None（不编 0/假时间）。"""
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (OSError, OverflowError, ValueError):
        return None


def _server_timezone_label():
    """服务器本地时区的可读说明（面板/接口用，不写死 Asia/Shanghai）。"""
    try:
        name = time.strftime("%Z") or time.tzname[0] or ""
    except Exception:  # noqa: BLE001
        name = ""
    return ("服务器本地时区（%s）" % name) if name else "服务器本地时区"

# configs/history：每次导入 / 刷新 / 恢复都往这里写一份完整副本，而盘点满之后
# 先坏的是所有状态写盘（条目、设置都存不进），不是留档本身（item 98）。
# 条数默认 50；总字节上限默认关（0），需要时用 MPOOL_HISTORY_MAX_BYTES 打开。
HISTORY_MAX_FILES = 50
HISTORY_MAX_BYTES = 0
# 面板那张表只列最近这么多份；目录里实际有几份由 history_usage 单独报。
HISTORY_LIST_LIMIT = 50
# 「最近一次清理」的记录：点文件，不算留档条数，也不进列表。
HISTORY_STATE_NAME = ".prune-state.json"


def looks_like_ip(value):
    """是不是一个 IP（v4 或 v6 都算）。

    别再用 `all(c.isdigit() or c in ".:")` 手写判断：IPv6 里带 a-f，
    `2403:27c0:c03:1::71` 会被判成「不是 IP」，探测结果被丢掉。
    """
    try:
        ipaddress.ip_address(str(value).strip())
    except (ValueError, TypeError):
        return False
    return True

# 内核看护：面板自己起的 mihomo 退出后没人管，运行态会一直「看起来是绿的」。
# 自动测速线程每秒醒一次，内部限频去探控制口；真没了就拉起来。
SUPERVISE_INTERVAL_S = 5.0
SUPERVISE_RETRY_MIN_S = 10
SUPERVISE_RETRY_MAX_S = 300
# 连不上内核时自动测速按指数退避，别每 30s 往日志里刷一行。
AUTO_RETRY_MIN_S = 30
AUTO_RETRY_MAX_S = 300

# 内核日志（runtime/mihomo.log）的容量约定：它是内核 stdout/stderr，`ensure_running()`
# 只管 `open(..., "ab")` 追写，全仓库没有轮转/截断/上限，而 `runtime/` 是持久卷。
# 写满之后**第一件坏的事是所有状态写盘**（端口条目、设置、订阅索引都存不进去），
# 不是日志本身没了——所以上限这件事必须在面板这一侧管起来。
CORE_LOG_MAX_BYTES = 8 * 1024 * 1024    # 超过这个数就轮转一次
CORE_LOG_KEEP_BYTES = 1 * 1024 * 1024   # 轮转只把最后这么多字节另存为 mihomo.log.1
CORE_LOG_TAIL_BYTES = 16 * 1024         # 尾读上限：异常信息只取最后 800 字节，最多读这么多
CORE_LOG_TAIL_SHOW_BYTES = 800          # 尾读返回给异常信息的字节数（保持既有语义）
CORE_LOG_CHECK_S = 60.0                 # _supervise() 里这条定期检查的限频


# 国家/地区质心（粗，够用来估 RTT）。节点名字里通常带地区前缀（AE-slow、JP-fiber…），
# 拿不到实测地理时用它兜底；键是两位码，值是该国大致中心点。
COUNTRY_CENTROID = {
    "AE": (24.0, 54.0), "AR": (-34.0, -64.0), "AT": (47.5, 14.5), "AU": (-25.0, 134.0),
    "BE": (50.8, 4.5), "BG": (42.7, 25.5), "BO": (-17.0, -65.0), "BR": (-10.0, -55.0),
    "CA": (56.0, -106.0), "CH": (46.8, 8.2), "CL": (-33.0, -70.0), "CN": (35.0, 105.0),
    "CO": (4.0, -73.0), "CZ": (49.8, 15.5), "DE": (51.0, 10.0), "DK": (56.0, 10.0),
    "EE": (58.6, 25.0), "EG": (27.0, 30.0), "ES": (40.0, -4.0), "FI": (64.0, 26.0),
    "FR": (46.0, 2.0), "GB": (54.0, -2.0), "GE": (42.0, 43.5), "GR": (39.0, 22.0),
    "HK": (22.3, 114.2), "HR": (45.1, 15.2), "HU": (47.0, 19.5), "ID": (-2.0, 118.0),
    "IE": (53.0, -8.0), "IL": (31.5, 34.9), "IN": (21.0, 78.0), "IR": (32.0, 53.0),
    "IT": (42.8, 12.5), "JP": (36.2, 138.3), "KE": (0.0, 37.9), "KH": (12.6, 104.9),
    "KR": (36.5, 127.9), "KZ": (48.0, 67.0), "LA": (19.9, 102.5), "LK": (7.9, 80.8),
    "LT": (55.2, 23.9), "LU": (49.8, 6.1), "LV": (56.9, 24.6), "MA": (32.0, -6.0),
    "MD": (47.4, 28.4), "MM": (19.8, 96.1), "MN": (46.9, 103.8), "MX": (23.6, -102.6),
    "MY": (4.2, 102.0), "NG": (9.1, 8.7), "NL": (52.2, 5.3), "NO": (61.0, 8.5),
    "NP": (28.4, 84.1), "NZ": (-41.0, 174.0), "PA": (8.5, -80.8), "PE": (-10.0, -76.0),
    "PH": (12.9, 121.8), "PK": (30.4, 69.3), "PL": (52.0, 19.4), "PT": (39.6, -8.0),
    "PY": (-23.4, -58.4), "QA": (25.3, 51.2), "RO": (45.9, 24.9), "RS": (44.0, 21.0),
    "RU": (61.5, 105.0), "SA": (24.0, 45.0), "SE": (62.0, 15.0), "SG": (1.35, 103.8),
    "SI": (46.1, 14.8), "SK": (48.7, 19.7), "TH": (15.0, 101.0), "TR": (39.0, 35.0),
    "TW": (23.7, 121.0), "UA": (49.0, 32.0), "US": (39.0, -98.0), "UY": (-33.0, -56.0),
    "UZ": (41.4, 64.6), "VE": (8.0, -66.0), "VN": (16.0, 108.0), "ZA": (-29.0, 24.0),
}

# 国家分区的展示名。键必须和 COUNTRY_CENTROID 一致：节点能算出地理位置才谈得上
# 「这个国家」，两张表各写各的会造出「能分区但估不出 RTT」的幽灵国家。
COUNTRY_LABELS = {
    "AE": "阿联酋", "AR": "阿根廷", "AT": "奥地利", "AU": "澳大利亚", "BE": "比利时",
    "BG": "保加利亚", "BO": "玻利维亚", "BR": "巴西", "CA": "加拿大", "CH": "瑞士",
    "CL": "智利", "CN": "中国", "CO": "哥伦比亚", "CZ": "捷克", "DE": "德国",
    "DK": "丹麦", "EE": "爱沙尼亚", "EG": "埃及", "ES": "西班牙", "FI": "芬兰",
    "FR": "法国", "GB": "英国", "GE": "格鲁吉亚", "GR": "希腊", "HK": "香港",
    "HR": "克罗地亚", "HU": "匈牙利", "ID": "印度尼西亚", "IE": "爱尔兰", "IL": "以色列",
    "IN": "印度", "IR": "伊朗", "IT": "意大利", "JP": "日本", "KE": "肯尼亚",
    "KH": "柬埔寨", "KR": "韩国", "KZ": "哈萨克斯坦", "LA": "老挝", "LK": "斯里兰卡",
    "LT": "立陶宛", "LU": "卢森堡", "LV": "拉脱维亚", "MA": "摩洛哥", "MD": "摩尔多瓦",
    "MM": "缅甸", "MN": "蒙古", "MX": "墨西哥", "MY": "马来西亚", "NG": "尼日利亚",
    "NL": "荷兰", "NO": "挪威", "NP": "尼泊尔", "NZ": "新西兰", "PA": "巴拿马",
    "PE": "秘鲁", "PH": "菲律宾", "PK": "巴基斯坦", "PL": "波兰", "PT": "葡萄牙",
    "PY": "巴拉圭", "QA": "卡塔尔", "RO": "罗马尼亚", "RS": "塞尔维亚", "RU": "俄罗斯",
    "SA": "沙特阿拉伯", "SE": "瑞典", "SG": "新加坡", "SI": "斯洛文尼亚", "SK": "斯洛伐克",
    "TH": "泰国", "TR": "土耳其", "TW": "台湾", "UA": "乌克兰", "US": "美国",
    "UY": "乌拉圭", "UZ": "乌兹别克斯坦", "VE": "委内瑞拉", "VN": "越南", "ZA": "南非",
}

# 纯度探测走 ip-api，它给的是英文全名（Hong Kong / Japan / United States），
# 而名字兜底给的是两位码（HK）——不折成同一套键，同一个国家会被拆成两个分区。
COUNTRY_NAME_CODES = {
    "hong kong": "HK", "hongkong": "HK", "hong kong sar": "HK",
    "japan": "JP", "singapore": "SG", "taiwan": "TW", "china": "CN",
    "mainland china": "CN", "south korea": "KR", "korea": "KR", "republic of korea": "KR",
    "united states": "US", "united states of america": "US", "usa": "US",
    "united kingdom": "GB", "great britain": "GB", "england": "GB", "uk": "GB",
    "russia": "RU", "russian federation": "RU", "ukraine": "UA",
    "netherlands": "NL", "the netherlands": "NL", "germany": "DE", "france": "FR",
    "italy": "IT", "spain": "ES", "portugal": "PT", "switzerland": "CH",
    "austria": "AT", "belgium": "BE", "denmark": "DK", "sweden": "SE",
    "norway": "NO", "finland": "FI", "poland": "PL", "czechia": "CZ",
    "czech republic": "CZ", "slovakia": "SK", "slovenia": "SI", "hungary": "HU",
    "romania": "RO", "bulgaria": "BG", "greece": "GR", "croatia": "HR",
    "serbia": "RS", "estonia": "EE", "latvia": "LV", "lithuania": "LT",
    "luxembourg": "LU", "ireland": "IE", "georgia": "GE", "moldova": "MD",
    "canada": "CA", "mexico": "MX", "brazil": "BR", "argentina": "AR",
    "chile": "CL", "colombia": "CO", "peru": "PE", "venezuela": "VE",
    "uruguay": "UY", "paraguay": "PY", "bolivia": "BO", "panama": "PA",
    "australia": "AU", "new zealand": "NZ", "india": "IN", "indonesia": "ID",
    "malaysia": "MY", "thailand": "TH", "vietnam": "VN", "viet nam": "VN",
    "philippines": "PH", "turkey": "TR", "turkiye": "TR", "türkiye": "TR",
    "israel": "IL", "united arab emirates": "AE", "uae": "AE", "qatar": "QA",
    "saudi arabia": "SA", "egypt": "EG", "morocco": "MA", "nigeria": "NG",
    "kenya": "KE", "south africa": "ZA", "uzbekistan": "UZ", "kazakhstan": "KZ",
    "nepal": "NP", "pakistan": "PK", "sri lanka": "LK", "cambodia": "KH",
    "laos": "LA", "mongolia": "MN", "myanmar": "MM", "iran": "IR",
}
COUNTRY_LABEL_CODES = {label: code for code, label in COUNTRY_LABELS.items()}

# 国家分区条目的可见状态前缀：失败写进 last_error（面板顶部与来源卡片都会显示），
# 成功时只清自己写进去的那条，不动 reload 留下的错误。
ZONE_ERR_PREFIX = "国家分区同步失败："
# 自动条目的名字前缀；auto_country 才是身份，名字只是给人看的。
ZONE_NAME_PREFIX = "自动分区 · "

# 光纤往返约 100km/ms；再给每条链加一个固定握手开销（中转要再拨一次上游）。
KM_PER_MS = 100.0
CHAIN_OVERHEAD_MS = 60.0
# 链式推荐的两个「只取一段」：有延迟的节点里只拿最快的 TRANSIT_POOL 个当中转
# （第 21 快的哪怕地理上更近也不会进候选），每条目标只给 CANDIDATES_PER_TARGET 个
# 候选（真实值要 probe，多给只是多花时间）。这两个值本来就是取舍，本轮只提成常量
# 并如实报出来（回执的 transits_used 与每条实际候选数），不改判据。
TRANSIT_POOL = 20
CANDIDATES_PER_TARGET = 3
# 一次性链路实测（item 162）：临时把「目标经中转」下发给内核、从 /proxies 读回真实
# dialer-proxy、测一次延迟，再删掉临时配置并重载回原配置。持久状态（端口条目、来源
# 索引）全程只读。三个常数是同一个承诺：一次实测最多多久、最多跟几跳。
CHAIN_PROBE_PREFIX = POOL_PREFIX + "PROBE-"
CHAIN_PROBE_LOAD_TIMEOUT_S = 8.0     # 每次 PUT /configs 的上限
CHAIN_PROBE_MAX_HOPS = 4             # 跟随 /proxies 里 dialer-proxy 的最大跳数
CHAIN_PROBE_MAX_S = 30               # 对外承诺的上限：探活 1 + 两次重载 8 + 8 + /proxies 5 + 测速 8
# 自动链式最多几跳（含落点）：再多只会更慢，也更容易在某一跳挂掉。
AUTO_PATH_MAX_HOPS = 3
# 节点级链式（item 207）最多几跳：与一次性链路实测跟随 dialer-proxy 的上限一致。
NODE_CHAIN_MAX_HOPS = 4

# chain 条目的三态（面板状态列直接用）：测速不达标只落「慢但可用」，出口路径不变；
# 「实测不通」只认「测通」明确失败，且结果要在这个秒数内（过期就退回测速口径）。
PROBE_STATE_TTL_S = 600
CHAIN_STATE_LABELS = {"ok": "可用", "degraded": "慢但可用", "dead": "实测不通"}


def haversine_km(a, b):
    """两点大圆距离（km）。a/b 都是 (lat, lon)。"""
    from math import asin, cos, radians, sin, sqrt
    lat1, lon1 = radians(a[0]), radians(a[1])
    lat2, lon2 = radians(b[0]), radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(min(1.0, h)))


def name_region_hint(name):
    """从节点名里猜地区码：`AE-slow`、`JP-Tokyo-h-…`、`HK-Central-h-…` 都取头两段。"""
    token = str(name or "").strip()
    if not token:
        return ""
    head = token.split("-")[0].split("_")[0].strip().upper()
    return head if head in COUNTRY_CENTROID else ""


def country_code(name, info=None):
    """节点属于哪个国家（两位码，空串 = 算不出）。

    实测出口国家优先、名字里的地区码兜底。三种写法都要折成同一把键：ip-api 给英文
    全名（Hong Kong）、ipapi.is 给两位码、面板/节点名给中文名或两位码。不折的话同一个
    国家会被拆成两个分区，端口也就白白多占一个。
    """
    raw = str((info or {}).get("country") or "").strip() if isinstance(info, dict) else ""
    if raw:
        key = raw.lower()
        if key in COUNTRY_NAME_CODES:
            return COUNTRY_NAME_CODES[key]
        if raw in COUNTRY_LABEL_CODES:
            return COUNTRY_LABEL_CODES[raw]
        head = raw.upper()
        if head in COUNTRY_CENTROID:
            return head
    return name_region_hint(name)


def country_label(code):
    """国家码 → 中文展示名；不认识的原样返回（两位码总比空白强）。"""
    code = str(code or "").upper()
    return COUNTRY_LABELS.get(code) or code


def clean_country_bindings(raw, port_range, strict=False):
    """国家→端口绑定：只收两位国家码 + 落在端口范围里的整数端口。

    返回**新 dict**。两个调用点都要它：读 settings（宽容，坏行丢掉）与写 settings
    （严格，坏行报错）。DEFAULT_SETTINGS 里的 {} 是模块级可变默认值，dict() 只复制
    引用——所以任何地方都不许原地改，一律换成这里造的新 dict。
    """
    out = {}
    if raw is None:
        return out
    if not isinstance(raw, dict):
        if strict:
            raise PoolError("country_bindings 要写成 {国家码: 端口}")
        return out
    first, last = port_range
    for code, port in raw.items():
        code = str(code or "").strip().upper()
        if code not in COUNTRY_CENTROID:
            if strict:
                raise PoolError("country_bindings 里的国家码 %r 不认识（用两位码，如 JP）" % code)
            continue
        try:
            port = int(port)
        except (TypeError, ValueError):
            if strict:
                raise PoolError("country_bindings 里 %s 的端口不是整数：%r" % (code, port)) from None
            continue
        if not (first <= port <= last):
            if strict:
                raise PoolError("country_bindings 里 %s 的端口 %d 不在允许范围 %d-%d 内"
                                % (code, port, first, last))
            continue
        if port in out.values() and strict:
            # 一个端口只能属于一个国家：绑重了要么静默丢一个，要么两条 listener 撞口。
            other = next(k for k, v in out.items() if v == port)
            raise PoolError("country_bindings 里 %s 和 %s 都绑到了端口 %d" % (other, code, port))
        out[code] = port
    return out


def backoff_delay(attempt, base_s, cap_s):
    """第 attempt 次（从 1 开始）连续失败后等多久再试。"""
    attempt = max(1, int(attempt))
    return min(int(cap_s), int(base_s) * (2 ** (attempt - 1)))


def size_text(n):
    """把字节数写成人话（3.2 MB / 512.0 KB）。

    只有给得出来的数才调用它：日志大小读不出来时 ``logs_view`` 给 ``None``，
    面板照实说「读不出来」，这里不替它编一个 0 B。
    """
    n = int(n)
    if n < 1024:
        return "%d B" % n
    value = n / 1024.0
    for unit in ("KB", "MB", "GB"):
        rounded = round(value, 1)
        # 差一个字节时 %.1f 会印成「1024.0 KB」：单位要跟着进位，别显示一个比下一秒还大的数。
        if rounded < 1024 or unit == "GB":
            return "%.1f %s" % (rounded, unit)
        value /= 1024.0
    return "%.1f GB" % value


DEFAULT_SETTINGS = {
    "max_ms": 500,
    "keywords": "",
    "test_url": DEFAULT_TEST_URL,
    "ttl_s": 30,
    "node_name": "",
    "auto_test_s": 300,
    # 测速全部时的真实并发上限（item 221）：同时最多探测的节点数，1=严格逐个串行。
    "test_parallel": 8,
    "ipq_enabled": 1,
    "ipq_ipapi_key": "",
    # 国家分区（item 44）：开着就每轮自动测速后按国家重算自动端口条目。
    # country_bindings 是可变对象（{}），dict(DEFAULT_SETTINGS) 只复制引用，
    # 所以任何写入都必须整体替换成新 dict，绝不原地改——否则会污染模块默认值。
    "country_zones": 0,
    "country_threshold_ms": 1000,
    "country_bindings": {},
}


# 状态文件读不出来时，**丢了什么**、代价是什么。以前这些文件一律 `except ...: pass`，
# 坏掉的表现是「第一次跑的样子」：没有端口条目、默认设置、没有订阅、一套新身份。
# 这几句是这个对话框里唯一能让人立刻明白「不是我没配，是盘上那份读不出来」的东西。
STATE_FILE_CONSEQUENCE = {
    "port_entries.json": "所有端口条目都按没有处理，下一次重载会把 listener 全拆掉",
    "settings.json": "设置按出厂值启动（分区开关、门限、测速间隔都回到默认）",
    "sources.json": "订阅来源列表按空处理；sources/ 下的文件还在，但要人工找回",
    "local.json": "本地节点身份重新生成，之前复制到客户端里的地址会连不上",
    "disabled_nodes.json": "禁用的节点按「都没禁用」处理，会重新参与选路",
    "ipq.json": "出口 IP / 纯度缓存丢失，下一轮会全部重探",
    "last_delays.json": "上一批测速结果丢失，重启后要等首轮测速才有数",
    "secret": "控制口密钥重新生成（内核要跟着重建，面板 Token 不受影响）",
    "source_meta.json": "合并来源的名称与导入时间丢失：重启后按文件 mtime 说时间、名字退回文件名",
}


def state_file_consequence(path):
    return STATE_FILE_CONSEQUENCE.get(os.path.basename(path), "这份状态按空的处理")


def parse_port_range(text, default=DEFAULT_PORT_RANGE):
    """解析 ports.conf，返回 ((first, last), 是否来自文件)。

    只认 ``range = 20000-20999`` 这一项；空行与 ``#`` 注释忽略。文件写坏了
    直接报错而不是悄悄退回默认值——运维改小范围时不能让它看起来生效了。
    """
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
            raise ConfigError(
                "ports.conf 的 range 要写成 <first>-<last>（如 20000-20999），实际是 %r" % val)
        first, last = int(match.group(1)), int(match.group(2))
        found = True
    if not (PORT_RANGE_MIN <= first <= last <= PORT_RANGE_MAX):
        raise ConfigError(
            "端口范围 %d-%d 非法：两端都要是 5 位数且在 %d-%d 之间，first 不能大于 last"
            % (first, last, PORT_RANGE_MIN, PORT_RANGE_MAX))
    return (first, last), found


def host_port_busy(port):
    """端口是不是已经被宿主上**别的**进程占着。

    为什么要自己查：mihomo v1.19.33 实测（2026-12-13），listener 端口被外人占着时
    ``PUT /configs?force=true`` **照样回 204**，只在日志里打一行
    ``Listener PORT-20998 listen err: listen tcp 0.0.0.0:20998: bind: address already
    in use``——面板会以为条目开通了、把配置落盘，而那个端口上应答的是别人的服务。
    同一天 NAS 上 Home Assistant 占着 21063，也是这一类。

    做法：在本进程里对 ``0.0.0.0:port`` 和 ``[::]:port``（best-effort，没有 IPv6 就跳过）
    各做一次 ``bind + listen``，成功立刻 close 并返回 False；``EADDRINUSE`` 返回 True。
    不读 ``ss`` / ``/proc``：镜像里不一定有，而且要跨环境可用。

    两个细节：
    - 只认 ``EADDRINUSE``。其他 errno（权限、协议不支持……）说明「判断不了」，
      这时返回 False：查不清就把人挡在门外，比漏查更糟。
    - 设 ``SO_REUSEADDR`` 而不是 ``SO_REUSEPORT``：前者让 TIME_WAIT 不算占用
      （刚关掉的口不该被当成别人的），后者会让我们和真监听者一起 bind 成功、
      把「已占用」误报成空闲。
    """
    try:
        port = int(port)
    except (TypeError, ValueError):
        return False
    for family, addr in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:  # 没有 IPv6 协议栈
            continue
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((addr, port))
            sock.listen(1)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return True
        finally:
            sock.close()
    return False


LISTENER_OK = "ok"           # 这个口上是本池内核的 mixed listener 在应答
LISTENER_FOREIGN = "foreign"  # 有人在听，但不是我们的监听器（别人的服务占着）
LISTENER_NONE = "none"        # 根本没人听：这条 listener 没建成
LISTENER_UNKNOWN = "unknown"  # 判不了（连上不回话 / 超时），不据此报警
# 一次 port_entries_view 里探 listener 的总预算（秒）：探的是 127.0.0.1，本机都是
# 亚毫秒；只有「接得上却不回话」的端口会各花 0.5s，分区多的时候会把面板拖住。
# 超出预算的条目留 None（面板按「没查」渲染），下一次轮询再轮到它们。
LISTEN_PROBE_BUDGET_S = 2.0
# 重载之后先问「这个口上是谁在应答」时的宽限：reload 走的是内核的 PUT /configs，
# 内核把 listener 拆了重建，落盘回执之后到真正 bind 完有一小段窗口。第一次就问不准时
# 隔一小会儿再问（最多 3 次），宁可多花 0.4s，也不要在重载回执里写一句假故障。
LISTEN_SETTLE_S = 0.2
LISTEN_SETTLE_TRIES = 3
# `GET /api/v1/listeners`（给程序的那个证据入口）的预算边界。面板那份 2s 是「不许被
# 调用方拖住」的轮询预算；核对脚本要的是「全都查一遍」，所以允许传更大的预算——但要
# 封顶：一个 GET 请求不能凭一个参数就把 HTTP 线程挂上几分钟。下限 0.5s 是因为一个
# 「接得上却不回话」的口就要花 0.5s，比它还小等于保证一个都查不完。
LISTEN_SWEEP_MIN_S = 0.5
LISTEN_SWEEP_MAX_S = 10.0


def listener_answer(port, timeout=0.5):
    """从 ``127.0.0.1:<port>`` 的应答判断这个口上到底是**谁**在听。

    mihomo 的 ``mixed`` listener 同时说 SOCKS5 与 HTTP，用一句 SOCKS5 问候
    （``05 01 00`` = 版本 5、1 种方法、无认证）问一句就能分清：

    · 回 ``05 00``（免认证）或 ``05 02``（要账号——sticky / specify 条目就是这种）
      → 本池内核在前面应答；
    · 回 ``05 ff`` → 是个 SOCKS5 代理但方法对不上，判不了（``unknown``）；
    · 回别的字节（HTTP banner、别的协议的乱码）→ 这个口上是**别人的服务**；
    · 连不上（ECONNREFUSED）→ 根本没人听，这条 listener 没建成；
    · 连上不回话 / 超时 → 判不了（``unknown``），不据此报警。

    为什么需要它：内核遇到被占的端口照样回 204、只在日志里打一行 ``listen err``
    （见 ``host_port_busy``），所以「配置收下了」不等于「这个口由我们应答」——
    NAS 上 Home Assistant 占着 21063 就是这种形态：条目在面板上是绿的，问答的却是 HA。
    只 bind 一次（判「有没有人在听」）证不出「有人在听的是谁」，而「有别人在听」恰恰
    是最难发现的那种——start/重启那一刻口被抢走、内核 bind 失败，之后一直静默。

    两种已知局限，都故意选在「不误报」这一侧：
    · 别人的 SOCKS5 代理（同机另一个 mihomo）问答与我们的完全一样，会被认成本池的；
      端口段已经避开另一个 mihomo 的那一段，撞上的概率低，但并非不可能。
    · 超时算 ``unknown``：查不清就不报警，免得内核正在重建 listener 时报一堆假故障。
    """
    try:
        port = int(port)
    except (TypeError, ValueError):
        return LISTENER_UNKNOWN
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout)
    except ConnectionRefusedError:
        return LISTENER_NONE
    except OSError:
        return LISTENER_UNKNOWN
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        data = sock.recv(2)
    except OSError:
        return LISTENER_UNKNOWN
    finally:
        sock.close()
    if len(data) == 2 and data[0] == 0x05:
        return LISTENER_OK if data[1] in (0x00, 0x02) else LISTENER_UNKNOWN
    if not data:
        return LISTENER_UNKNOWN
    return LISTENER_FOREIGN


def _listen_note(port, state):
    """``listener_state`` 的人话解释（空串 = 没什么要说的）。

    这段文本有两个去处，都不是 Markdown 渲染：面板的 ``title`` 属性（原样显示）与
    「测通」的 toast / 条目的 ``warn_reason``。所以这里不写 ``**加粗**``——那样只会
    在 tooltip 里看见两个星号。
    """
    if state == LISTENER_NONE:
        return ("端口 %d 上没有任何进程在监听：内核这次没建成这条 listener"
                "（这个口在启动那一刻被别人占了，或内核还没加载完）。"
                "看 runtime/mihomo.log 里的 `listen err`；点面板的「重载」重建 listener，"
                "或把这条条目换个端口" % port)
    if state == LISTENER_FOREIGN:
        return ("端口 %d 上是别人的服务在应答（回话不是本池内核的 SOCKS5 握手）："
                "内核这条 listener 没建成，配置却已经收下了。"
                "先停掉占着这个口的服务，再点面板的「重载」重建 listener；"
                "或给这条条目换个端口——"
                "现在连到 %d 的不是本池的出口" % (port, port))
    if state == LISTENER_UNKNOWN:
        return ("端口 %d 没问清是谁在应答（超时或回复不认识）：可能正赶上内核重建 "
                "listener；一直这样说明这个口上不是本池内核" % port)
    return ""


_IPQ_KW = (
    "hosting", "datacenter", "data center", "vps", "vpn", "cloud",
    "dedicated", "server", "colo", "机房", "数据中心", "托管", "云",
    "digitalocean", "ovh", "hetzner", "linode", "vultr", "leaseweb", "contabo",
)

# 纯度分的四个数据源。名字同时用于「哪几个源参与了这个分」的标注与运行日志，
# 所以只在这里写一遍——日志、回执、面板数的是同一份清单。
IPQ_SOURCES = ("ip-api", "ipapi.is", "proxycheck", "stopforumspam")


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


def _ipq_scored_parts(info):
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
    parts = [part for _src, part in _ipq_scored_parts(info)]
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
    return [src for src, _part in _ipq_scored_parts(info)]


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


IPQ_GEO_KEYS = ("country", "city", "lat", "lon", "isp", "as",
                "proxy", "hosting", "mobile")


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
    lat = _num_or_none(info.get("lat"))
    lon = _num_or_none(info.get("lon"))
    where = (str(info.get("country") or "").strip()
             or str(info.get("city") or "").strip())
    if where:
        # 有国家/城市却没有经纬度：不算地理缓存命中，下一轮要补查（旧
        # ipq.json 里这类记录很多，lat/lon 是 null）。
        return lat is not None and lon is not None
    # 完全没有地理字段的旧缓存记录：兼容旧行为，按 ts 的 48h 复用，
    # 不因为这次解耦把已有纯度测试/旧文件统统判成过期。
    return True


def _num_or_none(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def ipq_error_reason(exc):
    """一次外部请求的失败原因，收敛成三句人话：超时 / HTTP 状态 / 回执不是 JSON。

    以前三个细化源的 ``except Exception`` 只 ``return None``：超时、403、HTML 错误页
    与「这个 IP 没有数据」在回执里完全一样，于是整轮是「部分成功」还是「全挂」
    只能靠猜（item 115）。
    """
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP %s" % (exc.code,)
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "超时"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "超时"
        text = str(reason or "").strip()
        return "连不上（%s）" % (text[:60] or "没有说明")
    if isinstance(exc, json.JSONDecodeError):
        return "回执不是 JSON"
    return "%s: %s" % (type(exc).__name__, str(exc)[:60])


def ipq_risk_label(risk_score):
    if not isinstance(risk_score, int):
        return None
    if risk_score >= 75:
        return "高风险"
    if risk_score >= 40:
        return "中风险"
    return "低风险"


class PoolError(Exception):
    pass


class SourceFetchError(PoolError):
    """拉取/转换订阅失败：消息给人读，convert 保留结构化失败原因（可空）。"""

    def __init__(self, message, convert=None):
        super().__init__(str(message))
        self.convert = convert


class ConfigError(PoolError):
    pass


class LocalNodeUnavailable(PoolError):
    """「本机当节点」这条路一个能连上的地址都给不出（没有任何人在听）。

    和 ``/api/v1/pick`` 口上是别人的服务时回 409 是同一个道理：地址递出去就再也
    收不回来——用户把它粘进客户端、粘进订阅，面板上那句「这个口上没人听」他再也
    看不见了。所以宁可不给文件，也不给一个语法正确、永远连不上的节点。
    """


class ControllerError(PoolError):
    pass


def keywords_split(raw):
    return [k.strip().lower() for k in re.split(r"[,，]", str(raw or "")) if k.strip()]


def keywords_match(name, keywords):
    kws = keywords_split(keywords)
    if not kws:
        return True
    low = str(name).lower()
    return any(k in low for k in kws)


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

    `refresh_delays()` 把测速超时的节点记成字符串 "x"，只有拿到数字的才进
    measured；usable 再叠一条门限：未停用且 delay_ms <= max_ms。两者不是一回事
    ——2026-12-12 的线上快照是 total=301、measured=64、usable=2，把 measured
    当 usable 读会把可用数放大 32 倍（面板「64/301 可用」就是这么来的）。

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


class Controller:
    def __init__(self, addr, secret, timeout=5.0):
        self.addr = addr
        self.secret = secret
        self.timeout = timeout

    def _req(self, method, path, body=None, timeout=None):
        url = "http://%s%s" % (self.addr, path)
        data = None
        headers = {"Authorization": "Bearer %s" % self.secret}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise ControllerError("controller %s %s -> %s %s" % (method, path, exc.code, detail)) from None
        except Exception as exc:
            raise ControllerError("controller %s %s 失败: %s" % (method, path, exc)) from None
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            return raw

    def version(self, timeout=None):
        return self._req("GET", "/version", timeout=timeout)

    def load_config(self, path, timeout=15.0):
        # timeout 可给调用方收紧：一次性链路实测的两次重载共用一个 25 秒的对外预算，
        # 不能沿用全量 reload 的 15 秒。
        return self._req("PUT", "/configs?force=true", {"path": os.path.abspath(path)},
                         timeout=timeout)

    def proxies(self):
        data = self._req("GET", "/proxies")
        return data.get("proxies") or {}

    def nodes(self):
        out = {}
        for name, info in self.proxies().items():
            if name.startswith((PREFIX, POOL_PREFIX)) or name in SPECIAL_PROXIES:
                continue
            ptype = (info or {}).get("type", "")
            if ptype in GROUP_TYPES or ptype in BUILTIN_TYPES:
                continue
            out[name] = info or {}
        return out

    def select(self, group, name):
        return self._req("PUT", "/proxies/%s" % urllib.parse.quote(group, safe=""), {"name": name})

    def selected(self, group):
        info = self._req("GET", "/proxies/%s" % urllib.parse.quote(group, safe=""))
        return (info or {}).get("now") or ""

    def group_delay(self, group, url, timeout_ms):
        path = "/group/%s/delay?%s" % (
            urllib.parse.quote(group, safe=""),
            urllib.parse.urlencode({"url": url, "timeout": int(timeout_ms)}),
        )
        data = self._req("GET", path, timeout=45.0)
        return data if isinstance(data, dict) else {}

    def proxy_delay_detail(self, name, url, timeout_ms):
        """一次节点延迟测量的原始回执：``{"delay": int|None, "error": str}``。

        ``proxy_delay`` 把失败折叠成 None，全量测速不需要原因；但面板上的一次性链路
        实测要告诉用户「不通」是哪一种（内核 503 = 真打不通，超时 = 没测出来），
        所以失败原因要能带出去，不能只剩一个 None。
        """
        path = "/proxies/%s/delay?%s" % (
            urllib.parse.quote(name, safe=""),
            urllib.parse.urlencode({"url": url, "timeout": int(timeout_ms)}),
        )
        try:
            data = self._req("GET", path, timeout=max(5.0, timeout_ms / 1000.0 + 5.0))
        except ControllerError as exc:
            return {"delay": None, "error": str(exc)}
        if isinstance(data, dict) and isinstance(data.get("delay"), int):
            return {"delay": data["delay"], "error": ""}
        return {"delay": None, "error": "内核 delay 回执里没有 delay 数值：%r" % (data,)}

    def proxy_delay(self, name, url, timeout_ms):
        return self.proxy_delay_detail(name, url, timeout_ms).get("delay")


class DelayCache:
    def __init__(self):
        self._d = {}
        self._lock = threading.Lock()

    def put(self, name, ms):
        with self._lock:
            self._d[name] = (time.time(), ms)

    def bulk_put(self, mapping):
        now = time.time()
        with self._lock:
            for name, ms in (mapping or {}).items():
                self._d[name] = (now, ms if isinstance(ms, int) else None)

    def fresh(self, ttl):
        cutoff = time.time() - max(1, int(ttl))
        with self._lock:
            return {name: ms for name, (ts, ms) in self._d.items() if ts >= cutoff}

    def all(self):
        with self._lock:
            return {name: ms for name, (ts, ms) in self._d.items()}

    def newest_ts(self):
        """这份缓存最新一条是什么时候测的：条数给不出「多久以前」，时间戳才能。

        整轮测速是 bulk_put 一次写进去的，所以正常情况下所有条目同一个 ts；
        取 max 是为了「单点补测」之后仍然说最新那一刻，而不是最旧那一刻。
        """
        with self._lock:
            if not self._d:
                return None
            return max(ts for ts, _ms in self._d.values())

    def clear(self):
        with self._lock:
            self._d.clear()

    def drop(self, names):
        """删掉指定节点的内存延迟记录（节点已从所有来源删除时用）。"""
        wanted = set(str(n) for n in (names or ()))
        if not wanted:
            return
        with self._lock:
            for n in list(self._d):
                if n in wanted:
                    self._d.pop(n, None)


class DelayRefresh(dict):
    """``refresh_delays()`` 的回执：本体仍是 ``{节点: 延迟}``，ipq 的证据挂在 ``.ipq``。

    ``ipq`` 不能塞进映射当键：``len()``、遍历与 JSON 都会把它当成一个叫 "ipq" 的
    节点（「测速完成 302 个」、回执的 ``delays`` 里多一个不是节点的键）。属性是唯一
    不改变既有形状、又能把 ``check_ip_quality()`` 的回执带出去的位置（item 115）。
    """

    ipq = None
    chains = None


# 假池子（Pool.__new__）第一次并发测速时创建 single-flight 守卫用。
_POOL_ATTR_LOCK = threading.Lock()


class Pool:
    def __init__(self, root, bin_path, controller_addr, log=None, mixed_port=7893, vless_port=17990, cfws_port=8443, singbox_bin=None, ipq_port=7894, port_range=None, history_max_files=None, history_max_bytes=None):
        self.root = os.path.abspath(root)
        # 这次进程是什么时候起的：只在这里取一次。面板上所有「本进程 / 这一次启动」
        # 的计数都要有同一个落点——以前服务端从来没给过这个时刻，那句「本进程轮转过
        # 3 次」就只能读成「累计」，而重启面板之后「这次起来还没坏过」与「从来没坏过」
        # 在卡上长得一模一样（item 140）。
        self.started_ts = time.time()
        self.bin_path = os.path.abspath(bin_path)
        self.singbox_bin = os.path.abspath(singbox_bin) if singbox_bin else os.path.join(os.path.dirname(os.path.abspath(bin_path)), "sing-box")
        self.controller_addr = controller_addr
        self.ipq_port = int(ipq_port)
        self.log = log or (lambda msg: None)
        self.cfg_dir = os.path.join(self.root, "configs")
        self.hist_dir = os.path.join(self.cfg_dir, "history")
        # configs/history 的上限（item 98）。None = 没配，调用时再看环境变量 / 默认值；
        # server.py 会把 .env 里的 MPOOL_HISTORY_* 显式传进来（.env 不进 os.environ）。
        self.history_max_files = history_max_files
        self.history_max_bytes = history_max_bytes
        self.runtime_dir = os.path.join(self.root, "runtime")
        self.source_path = os.path.join(self.cfg_dir, "source.yaml")
        # 多来源：每个配置文件/订阅单独存一份，合并后才写 source_path。
        # source_path 仍是 mihomo 唯一读取的入口，reload 逻辑不用改。
        self.sources_dir = os.path.join(self.cfg_dir, "sources")
        self.sources_index_path = os.path.join(self.cfg_dir, "sources.json")
        self.runtime_path = os.path.join(self.runtime_dir, "config.yaml")
        self.settings_path = os.path.join(self.runtime_dir, "settings.json")
        self.secret_path = os.path.join(self.runtime_dir, "secret")
        self.local_path = os.path.join(self.runtime_dir, "local.json")
        self.port_conf_path = os.path.join(self.cfg_dir, "ports.conf")
        for d in (self.cfg_dir, self.hist_dir, self.runtime_dir, self.sources_dir):
            os.makedirs(d, exist_ok=True)
        # 这次启动时读不出来的状态文件（见 _read_state_json）。必须排在所有 loader
        # 之前建好：它们往里写，而面板要读。
        self.state_errors = []
        # 写盘失败这本账：本进程的计数与最后一次失败；重启归零（上面读侧的错误是
        # 「这次启动读不出来」，这两本账必须分开记，面板也分两条横幅）。
        self.state_write_failures = 0
        self.state_write_last = None
        # item 209：来源 cron 调度与刷新事务用的锁/时钟/线程（都不碰全局 _lock 做网络）。
        self._now_fn = time.time
        self._source_refresh_guard = threading.Lock()
        self._source_refresh_inflight = {}
        self._cron_stop = threading.Event()
        self._cron_thread = None
        self._ipq_run_lock = threading.Lock()
        self.settings = dict(DEFAULT_SETTINGS)
        self._load_settings()
        self.secret = self._load_secret()
        self.local = self._load_local(mixed_port, vless_port, cfws_port)
        self.port_range, self.port_range_source = self._load_port_range(port_range)
        self._entries_path = os.path.join(self.runtime_dir, "port_entries.json")
        self.port_entries = self._load_port_entries()
        # 生成运行配置时，被跳过的条目（端口 → 原因）与端口 → 组名，供面板展示。
        self.entry_skips = {}
        self.entry_groups = {}
        # 端口 → 最近一次「测通」结果（内存里，重启就没了；判「实测不通」的唯一凭据）。
        self._last_probes = {}
        self.singbox_proc = None
        self.ctrl = Controller(controller_addr, self.secret)
        self.cache = DelayCache()
        self.node_list = []
        self.node_types = {}
        # 落盘的测速结果 + 它是什么时候写下的：只有数值没有时间，重启后
        # 面板就无法说「这是多久以前的测速」，只能一律当现在（见 _visible_delays_with_ts）。
        self.last_delays, self.last_delays_ts = self._load_last_delays()
        self.node_quality = {}
        self._ipq_path = os.path.join(self.runtime_dir, "ipq.json")
        # 禁用节点：配置里保留、运行时不加载。按名字持久化，重载/重启后沿用。
        self._disabled_path = os.path.join(self.runtime_dir, "disabled_nodes.json")
        self.disabled_nodes = self._load_disabled()
        # 节点级链式（item 207）：目标 ← 中转。独立状态文件，不混 port_entries 与
        # chains/probe 临时状态；测速结果只在进程内存，重启后等下一轮重新从内核读路径。
        self._node_chains_path = os.path.join(self.runtime_dir, "node_chains.json")
        self.node_chains = self._load_node_chains()
        self.node_chain_state = None
        self.chain_delays = {}
        # 测速 single-flight：同一范围并发共享一轮结果；不同范围/改配置时明确拒绝。
        self._measure_lock = threading.Lock()
        self._measure_guard = threading.Lock()
        # key -> 在途测速条目；全量 key=()，scoped key=(节点名, ...)。同一范围共享一轮，
        # 不同 scoped 范围按 test_parallel 受控并发（item 221）。
        self._measure_inflight = {}
        self._ipq_cache = {"ips": {}, "node_ip": {}}
        self._load_ipq()
        # 出口 IP / 纯度这条后台路的证据（``status.ipq_health``）：这条路由
        # ``refresh_delays()`` 每轮调用一次，以前失败时面板与 status 一个字都不说，
        # 唯一痕迹是 service.log 里一行 ``ipq error`` 加四行 traceback（item 115）。
        # 与 core_health / auto_health 一样：只在本进程内存里，重启后「上次运行」
        # 不知道就是 None（而 ipq.json 里已有的纯度记录由 has_data 说出来）。
        self.ipq_health = {
            "last_run_ts": None,     # 最近一次真跑（不是「跳过」）是什么时候
            "last_ok_ts": None,      # 最近一次四个源全绿是什么时候
            "failures": 0,           # 连续没全绿的轮数（全绿一轮清零）
            "last_fail": {"ts": None, "reason": "", "source": ""},
            "last_status": "none",   # ok / partial / fail / skip / none
            "last_run": None,        # 这一轮的计数：探到几个 IP、写盘没有、纯度更新没有
            "last_skip": None,       # 最近一次「根本没跑」：没有可测节点
            "sources": {},           # 四个源各答了几个 IP、谁挂了 / 为什么
            # 节点出口 IP / 地理位置分析独立于纯度开关（item 206）：它自己的
            # 最近运行 / 失败 / 截断证据，面板行内说明与概览都读这一份。
            "geo": {
                "last_run_ts": None, "last_ok_ts": None, "failures": 0,
                "last_fail": {"ts": None, "reason": "", "source": ""},
                "last_status": "none", "last_run": None, "last_skip": None,
            },
        }
        self.proc = None
        self.runtime_ok = False
        # 成功加载过一次运行配置，才谈得上「看护」：没导入配置时内核本来就不该在。
        self._ever_ok = False
        self._next_supervise = 0.0
        self._supervise_fail = 0
        self._core_retry_at = 0.0
        self._auto_fail = 0
        self.last_error = ""
        # 内核看护这条路上的证据（以前只有 runtime/service.log 知道）：
        #   · 起不来时失败了几次、为什么、多久再试——`_core_lost()` 只留一句
        #     「内核未运行（控制口连不上）」，真正的原因（内核起不来 / 二进制不在）
        #     只进日志，面板只会一直写「自动重启中」；
        #   · 起来了之后那些端口还在不在——`_supervise` 的重启路径连重载回执都不生成，
        #     `startup()` 拿到了 reload 的回执却把它丢掉，于是「内核回来了」被当成
        #     「端口都回来了」（口在这几秒里被别人抢走时，内核照样回 204、只在
        #     runtime/mihomo.log 打一行 listen err）。
        self.core_health = {
            "restarts": 0,            # 这次进程里自动拉起成功的次数
            "last_restart_ts": None,
            "failures": 0,            # 连续失败次数（成功一次就清零）
            "last_fail": "",          # 最近一次失败的原因（人话）
            "last_fail_ts": None,
            # 最近一次自动重建 listener 之后逐口问到的结果。None = 没核对，
            # 不是「查过、没问题」——这两件事在面板上是两句不同的话。
            "listeners": None,
            "listeners_ts": None,
            "check_kind": "",         # core-restart / startup
            "check_error": "",        # 没核对成的原因
        }
        self.source_meta = self._scan_source_meta()
        self.sources = self._load_sources()
        self.source_groups = []
        self._lock = threading.RLock()
        self._auto_stop = threading.Event()
        self._auto_thread = None
        self._next_auto = 0.0
        # reload() 成功后置位：自动测速线程下一拍先对盘上已有延迟节点跑一次
        # 出口 IP/地理分析（启动/重载路径不靠人工点按钮，item 206）。
        self._geo_pending = False
        self.last_auto_test = None
        # 自动测速这条路上的证据（``status.auto_health``）：连续失败了几次、最近一次
        # 为什么 / 什么时候、上一次**成功**是哪一刻。以前这四件事只有
        # ``runtime/service.log`` 知道，面板上的「上次测速」卡一失败就整块换成
        # 「上次出错: …」——连同「上次成功是什么时候、那时测出多少个数」一起删掉，
        # 而页面上每一处「按 N 分钟前那次测速」用的正是那批数。
        # 失败次数只在 ``_auto_fail`` 一处数（两处各数一次迟早打脸），这里只记时点与原因。
        self.auto_health = {
            "last_fail": "",       # 最近一次失败的原因（人话）
            "last_fail_ts": None,
        }
        # 内核日志这条路的证据（``status.logs``）：本进程轮转过几次、一共从 mihomo.log
        # 上截掉多少字节、最近一次轮转/失败是哪一刻。以前 ``runtime/mihomo.log`` 只增
        # 不减，盘写满之后所有状态写盘都失败，而日志里一个字都不会说「为什么」。
        # 轮转 = copytruncate（.1 先落稳，再截断原文件）。
        self.log_health = {
            "rotations": 0,          # 本进程成功轮转的次数
            # 本进程累计从 mihomo.log 上截掉的字节：其中最多 1 MiB 随后被写进
            # mihomo.log.1（没有从盘上消失）。它既不是「丢了多少」，也不是「还能查到
            # 多少」——.1 每次轮转被覆盖，更早的保留同样不在了。措辞按这个读。
            "truncated_bytes": 0,
            "last_rotate_ts": None,  # 本进程最近一次成功轮转的时刻
            "failures": 0,           # 本进程轮转失败次数（连成功一起看才知道是不是一直坏）
            "last_error": "",        # 最近一次检查/轮转失败的原因（人话）
            "last_error_ts": None,
        }
        # _supervise() 里那条定期检查自己的时间戳：与 _next_supervise 分开，
        # 否则 5 秒的探活限频会把「60 秒才看一眼日志」整个吃掉。
        self._next_log_check = 0.0

    def _delays_stamp(self):
        """`self.last_delays` 这批延迟是什么时候测的：(ts, age_s)。

        分区分预算、链式推荐都按它算成员与排序——给出结论时得能说清依据是哪一刻的。
        时间不知道就给 (None, None)：宁可说不知道，也不拿 0（=「刚测的」）冒充。
        """
        ts = getattr(self, "last_delays_ts", None)
        if not isinstance(ts, (int, float)):
            return None, None
        return ts, int(max(0, time.time() - ts))

    @staticmethod
    def _age_since(stamp):
        """某个测量时点距今多少秒；给不出时点就是 None（绝不写 0 =「刚刚」）。"""
        if not isinstance(stamp, (int, float)):
            return None
        return int(max(0, time.time() - float(stamp)))

    def _quality_ages(self, q):
        """一条出口记录的两种年龄（秒）：出口 IP 测了多久、纯度情报查了多久。

        两套缓存各自的过期时间不同（IP 6 小时、情报 48 小时），复用时既不重探也不
        标注——面板上「1.2.3.4 · 纯度 92」于是看着永远像此刻的。这里把它们各自的
        年龄算出来交给 view；旧记录没有 ip_ts/info_ts 就返回 None，让面板说「不知道」，
        而不是拿这一轮的刷新时刻冒充测量时刻。
        """
        if not isinstance(q, dict):
            return None, None
        return (self._age_since(q.get("ip_ts")), self._age_since(q.get("info_ts")))

    def _load_port_range(self, env_value=None):
        """端口范围：configs/ports.conf 优先，其次环境变量，最后默认 20000-20999。"""
        if os.path.exists(self.port_conf_path):
            try:
                with open(self.port_conf_path, "r", encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as exc:
                raise ConfigError("读不到 %s: %s" % (self.port_conf_path, exc)) from None
            parsed, found = parse_port_range(text)
            return parsed, ("file" if found else "default")
        if env_value:
            parsed, _ = parse_port_range("range = %s" % str(env_value).strip())
            return parsed, "env"
        return DEFAULT_PORT_RANGE, "default"

    def _last_delays_path(self):
        return os.path.join(self.runtime_dir, "last_delays.json")

    # ---------- 写盘失败：只记一处 ----------
    # 读侧有 state_errors（读不出来）与 logs.truncated（日志轮转）；写侧以前什么都没有：
    # 吞掉的地方照样回「已保存」，抛出去的地方只回一句 500，而「内存改了、盘没改」
    # 这件事没有任何一处回答。下面这张表是**后果**的唯一来源：同一个文件在回执、
    # status.state_write、service.log 里说的是同一句后果，不各写一份。
    STATE_WRITE_CONSEQUENCE = {
        "disabled_nodes.json": "重启后会退回上一份：停用/启用只在内存里生效",
        "last_delays.json": "重启后要重新学：上一批测速结果没写进盘，得等下一轮测速",
        "local.json": "重启后要重新学：CF 域名基址没写进盘，下次启动会重新推导，可能换一个",
        "settings.json": "只在内存里生效：重启后会退回上一份设置",
        "port_entries.json": "只在内存里生效：重启后会退回上一份端口条目，listener 会按旧表重建",
        "sources.json": "只在内存里生效：重启后来源索引会退回上一份",
        "ipq.json": "重启后要重新探测：出口 IP 与纯度缓存没写进盘",
        "node_chains.json": "重启后会退回上一份：节点级链式配置只在内存里生效",
        # 写不下这一份不会丢内容（sha/size 随时能重算），丢的是「这份东西什么时候
        # 进来的」：下次启动只能按文件 mtime 说时间、名字退回文件名。
        "source_meta.json": "重启后要重新猜：合并来源的名称与导入时间没写进盘，下次启动按文件 mtime 说时间、名字退回文件名",
    }
    # 三个「会抛」的保存点（条目 / 设置 / 来源索引）共用这一句：内存改了、盘没改时
    # 不滚回内存，而是在回执里明说只活到重启。三处必须是同一个字符串，不是抄三遍。
    MEMORY_ONLY_CONSEQUENCE = "只在内存里生效：重启后会退回上一份"

    # ---------- 状态文件：读不出来 ≠ 没有状态 ----------
    # runtime/ 与 configs/ 下这些 JSON 是这台机器上唯一的记录：端口条目、设置、
    # 订阅索引、本地节点身份、禁用的节点。它们的读法长期是
    #
    #     except (OSError, ValueError):
    #         return []          # 或者 set()/{}、pass
    #
    # 于是「文件半截」和「第一次跑」长得一模一样：面板说「0 条端口条目」、设置回到
    # 出厂值、本地节点换一套 uuid。更糟的是第一次保存就把坏文件整份盖掉——里面
    # 90% 的内容本来是能手工救回来的。落盘又都是 `open(path,"w")` 直接写，容器
    # 被 kill（`docker compose up -d` 是 SIGTERM 后 SIGKILL）正好能造出半截文件。
    #
    # 所以两条规矩：
    #   1) 读不出来 → 把原文件**整份挪到 <name>.broken-<时间戳>**（留证据，绝不就地
    #      覆盖），记进 self.state_errors，接口把「丢了什么、代价是什么」说出来；
    #   2) 写盘一律先写 .tmp、fsync、再 os.replace：进程任意时刻被杀，盘上要么是
    #      旧内容、要么是新内容，不会是半截。

    def _keep_broken_state_file(self, path, exc):
        """把一份读不出来的状态文件挪到旁边留证据，返回错误记录。"""
        base = os.path.basename(path)
        stamp = int(time.time())
        kept, moved = "", False
        for i in range(1000):
            candidate = "%s.broken-%d%s" % (path, stamp, ("-%d" % i) if i else "")
            if os.path.exists(candidate):
                continue
            try:
                os.replace(path, candidate)
            except OSError:
                break
            kept, moved = os.path.basename(candidate), True
            break
        reason = "%s: %s" % (type(exc).__name__, str(exc).strip()[:160])
        info = {
            "file": base,
            "reason": reason,
            "kept": kept,
            # 挪不动（只读盘 / 权限）时原文件还在原处：这句决定面板让人「去改它」还是
            # 「去救它」，不许含糊。
            "kept_moved": moved,
            "consequence": state_file_consequence(path),
        }
        self.state_errors.append(info)
        self.log("state file unreadable: %s (%s)%s"
                 % (base, reason, ("，已另存为 %s" % kept) if moved else "，原文件未移动"))
        return info

    def _read_state_json(self, path):
        """读一份 JSON 状态文件，返回 (数据, 错误记录或 None)。

        「文件不存在」= 第一次跑，不是坏状态：给 (None, None)。
        「文件在、内容读不出来」= 状态坏了：留证据 + 记进 state_errors。
        空的（0 字节）文件也算坏：它是「写到一半被 kill」的典型形状，不是「没有状态」。
        """
        if not os.path.exists(path):
            return None, None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh), None
        except (OSError, ValueError) as exc:
            return None, self._keep_broken_state_file(path, exc)

    @staticmethod
    def _write_state_text(path, text):
        """整段写一份状态文件：先写同目录 .tmp + fsync，再 os.replace。"""
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        try:
            # 目录项也落一下盘：否则断电时「rename 过但没落盘」，盘上还是旧的。
            dir_fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

    @staticmethod
    def _write_state_bytes(path, data):
        """``_write_state_text`` 的二进制版（内核日志 .1 用）。

        同一套规矩：同目录 .tmp + fsync + ``os.replace``。轮转不能写一半就 rename——
        那是「证据写了一半」，比没有证据更糟。
        """
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        try:
            dir_fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

    @staticmethod
    def _write_state_json(path, data, **dump_kw):
        Pool._write_state_text(path, json.dumps(data, **dump_kw))

    @staticmethod
    def _with_age(info):
        """把一条失败记录补成「多久以前」。给不出时刻就是 None，绝不写 0。"""
        out = dict(info)
        ts = out.get("ts")
        out["age_s"] = int(max(0, time.time() - ts)) if isinstance(ts, (int, float)) else None
        return out

    def _note_state_write_failure(self, path, exc, consequence):
        """写盘失败唯一记录点：file / reason / ts / consequence，并打一行 service.log。

        `saved` 为 False 的回执、`status.state_write.last`、日志里那一行，三处都取自
        这一条记录；不许每个 `_save_*` 各拼一份。
        """
        name = os.path.basename(str(path)) or str(path)
        reason = "%s: %s" % (type(exc).__name__, str(exc).strip()[:160])
        info = {
            "file": name,
            "reason": reason,
            "ts": time.time(),
            "consequence": consequence,
        }
        self.state_write_failures = int(getattr(self, "state_write_failures", 0) or 0) + 1
        self.state_write_last = info
        logger = getattr(self, "log", None)
        if logger:
            try:
                logger("state write failed: %s (%s)；%s" % (name, reason, consequence))
            except Exception:  # noqa: BLE001 - 记日志失败不该盖住「写盘失败」本身
                pass
        return info

    def _persist_state(self, path, writer, consequence):
        """执行一次状态写盘，失败只记账、不再抛。

        返回 ``(saved, write)``：成功是 ``(True, None)``；失败是 ``(False, 带 age_s 的
        记录)``。`writer` 里调 ``_write_state_json`` / ``_write_state_text``，门禁在
        这两个原语上按路径注入 OSError。
        """
        try:
            writer()
        except OSError as exc:
            return False, self._with_age(self._note_state_write_failure(path, exc, consequence))
        return True, None

    def state_write_view(self):
        """status.state_write：本进程失败了几次、最后一次是什么。

        ``failures`` 是 0 且 ``last`` 是 None = 这个进程一次都没失败过；
        对象连计数都没有（老对象 / 非真实 Pool）= 不知道，`failures` 给 None。
        `last.age_s` 给不出时刻时是 None，不是 0（0 会被读成「刚失败的」）。
        """
        if not hasattr(self, "state_write_failures"):
            return {"failures": None, "last": None}
        last = getattr(self, "state_write_last", None)
        return {
            "failures": int(getattr(self, "state_write_failures", 0) or 0),
            "last": self._with_age(last) if isinstance(last, dict) else None,
        }

    def state_reports(self):
        """(这次启动时读不出来的文件, 盘上留着的历史证据)。

        前者属于当前进程：重启后如果它不再出现，说明新文件已经能读了。
        后者是**盘上事实**（runtime/、configs/ 下的 *.broken-*）：证据不会因为
        重启而消失，面板也就不该因为「这次没坏」就当没发生过。
        """
        errors = [dict(e) for e in getattr(self, "state_errors", [])]
        seen = {e.get("kept") for e in errors if e.get("kept")}
        history = []
        now = time.time()
        # 两个目录在真实 Pool 里 __init__ 第一段就建好了；缺了说明这个对象不是真实的
        # 池子（用例里的假池子），跳过即可——status() 500 会让整页连别的数都看不到，
        # 而「目录不存在」在这里不可能是一份「查过、确实没有」的结论。
        dirs = [d for d in (getattr(self, "runtime_dir", ""), getattr(self, "cfg_dir", "")) if d]
        for d in dirs:
            try:
                names = sorted(os.listdir(d))
            except OSError:
                continue
            for name in names:
                if ".broken-" not in name or name in seen:
                    continue
                full = os.path.join(d, name)
                try:
                    mtime = os.path.getmtime(full)
                except OSError:
                    mtime = None
                age = int(max(0, now - mtime)) if mtime else None
                history.append({
                    "file": name,
                    "dir": os.path.basename(d),
                    "age_s": age,
                    "age_text": self._age_text(age) if age is not None else "",
                })
        history.sort(key=lambda h: h.get("age_s") if h.get("age_s") is not None else 1 << 62)
        return errors, history[:10]

    def _load_last_delays(self):
        """返回 (测速结果, 这份结果什么时候写下的)。

        文件里只有「节点名 → 延迟」一套键（历史格式，别的工具也照这个读），
        没有时间字段；所以时间取文件的 mtime——对这个文件来说，mtime 就是
        上一次把整轮测速结果写下来的那一刻。拿不到文件/内容不是 dict 时给
        None，别用「现在」冒充：不知道时间就要说不知道。
        """
        data, err = self._read_state_json(self._last_delays_path())
        if err is not None or not isinstance(data, dict) or not data:
            return {}, None
        try:
            ts = os.path.getmtime(self._last_delays_path())
        except OSError:
            ts = None
        return data, ts

    def _save_last_delays(self, mapping):
        return self._persist_state(
            self._last_delays_path(),
            lambda: self._write_state_json(self._last_delays_path(), mapping),
            self.STATE_WRITE_CONSEQUENCE["last_delays.json"])

    def _port_order(self, names):
        if not self.last_delays:
            return names
        alive = {n: v for n, v in self.last_delays.items() if isinstance(v, int)}
        dead = {n for n, v in self.last_delays.items() if v == "x"}
        order = sorted(alive, key=self._qkey)
        order += [n for n in names if n not in alive and n not in dead]
        order += sorted(n for n in names if n in dead)
        return order

    # ---- 端口条目（runtime/port_entries.json） ----

    @staticmethod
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

    def _load_port_entries(self):
        data, _err = self._read_state_json(self._entries_path)
        raw = data.get("entries") if isinstance(data, dict) else data
        out = []
        seen = set()
        for item in raw if isinstance(raw, list) else []:
            entry = self._normalize_entry(item)
            if entry is None or entry["port"] in seen:
                continue
            seen.add(entry["port"])
            out.append(entry)
        return sorted(out, key=lambda e: e["port"])

    def _save_port_entries(self):
        return self._persist_state(
            self._entries_path,
            lambda: self._write_state_json(
                self._entries_path, {"entries": self.port_entries},
                ensure_ascii=False, indent=2),
            self.MEMORY_ONLY_CONSEQUENCE)

    def port_in_range(self, port):
        first, last = self.port_range
        return first <= int(port) <= last

    def _require_port(self, port):
        if not str(port).strip().isdigit():
            raise ValueError("端口需为整数")
        port = int(port)
        if not self.port_in_range(port):
            first, last = self.port_range
            raise PoolError("端口 %d 不在允许范围 %d-%d 内（改 configs/ports.conf 的 range）"
                            % (port, first, last))
        return port

    def _find_entry(self, port):
        for entry in self.port_entries:
            if entry["port"] == int(port):
                return entry
        return None

    def _check_port_free_on_enable(self, port, was_enabled, will_enable):
        """「停用 → 启用」这一跳要自己查一次端口占用。

        停用期间那条 listener 不在内核里，端口是空着的：宿主上别的进程可以在这个
        窗口把它占走（NAS 上 Home Assistant 占着 21063 就是这么被发现的）。内核
        遇到被占的口照样回 204、只在日志里报一行（见 ``host_port_busy``），所以
        面板会说「已启用」而那个端口上应答的是别人的服务——和新建条目那条路一样，
        必须面板自己拦。抛在改表/落盘之前：被占的端口既不落盘，条目也留在停用态。

        已经是启用态的条目不用查：那个口正是我们自己的 mihomo 在听，查了必然
        误报成「被外人占用」。
        """
        if was_enabled or not will_enable:
            return
        if host_port_busy(port):
            raise PoolError(
                "端口 %d 已被别的进程占用：这条条目停用期间那个口被占走了。"
                "先停掉占着它的服务再启用，或删掉这条条目换个端口" % port)

    def save_port_entry(self, patch):
        """新增或修改一条端口条目（端口就是身份）。越界端口 409。"""
        with self._lock:
            if not isinstance(patch, dict):
                raise PoolError("请求体要是一条端口条目")
            port = self._require_port(patch.get("port"))
            existing = self._find_entry(port)
            if existing and existing.get("auto_country"):
                raise PoolError(
                    "端口 %d 是国家分区「%s」的自动条目：成员由同步维护，不能手改。"
                    "要改分区去设置页（开关 / 阈值 / 国家→端口绑定），或换一个没被占用的端口"
                    % (port, country_label(existing["auto_country"])))
            if existing is None and host_port_busy(port):
                # 只对新条目查：本池任何一条现有条目占着的口都不进这个分支——那种「占用」
                # 是我们自己 mihomo 的 listener，属于正常。抛在改表/落盘之前，
                # 所以被占的端口既不动现有条目，也不会写 port_entries.json。
                # 为什么必须自己查（而不是信内核）：见 host_port_busy 的注释——内核回 204。
                raise PoolError("端口 %d 已被别的进程占用（本池没有这个端口上的条目）："
                                "换个端口，或先停掉占着它的服务" % port)
            if existing is not None:
                # 停用条目再启用是第二扇门：这时那个口不在内核里，宿主上别的进程可以占走。
                self._check_port_free_on_enable(
                    port, existing.get("enabled", True),
                    bool(patch.get("enabled", existing.get("enabled", True))))
            mode = str(patch.get("mode", existing["mode"] if existing else "random") or "").strip().lower()
            if mode not in ENTRY_MODES:
                raise PoolError("mode 只能是 %s" % " / ".join(ENTRY_MODES))
            members = []
            for name in patch.get("members", existing["members"] if existing else []):
                name = str(name or "").strip()
                if name and name not in members:
                    members.append(name)
            if not members:
                raise PoolError("至少选一个成员节点")
            known = set(getattr(self, "node_list", None) or []) | set(getattr(self, "disabled_nodes", set()) or set())
            if known:
                missing = [n for n in members if n not in known]
                if missing:
                    raise PoolError("节点不存在: %s" % "、".join(missing[:5]))
            via = str(patch.get("via", existing["via"] if existing else "") or "").strip()
            if mode == "chain":
                if not via and len(members) > 1:
                    via = members[1]
                if not via:
                    raise PoolError("chain 条目要指定 via（先用哪个节点中转）")
                if via == members[0]:
                    raise PoolError("via 不能和落点节点 %s 相同" % via)
                if known and via not in known:
                    raise PoolError("via 节点不存在: %s" % via)
                if via not in members:
                    # via 可以是条目外的节点，但必须在当前池里；面板只列成员和全部节点。
                    pass
            users = {}
            raw_users = patch.get("users", existing["users"] if existing else {})
            if isinstance(raw_users, dict):
                for acct, node in raw_users.items():
                    acct = str(acct or "").strip()
                    if not acct:
                        continue
                    if "," in acct or any(ord(c) < 32 for c in acct):
                        raise PoolError("账号名不能含逗号或控制字符: %r" % acct)
                    node = str(node or "").strip()
                    if node and node not in members:
                        raise PoolError("账号 %s 指的节点 %s 不在成员里" % (acct, node))
                    users[acct] = node
            entry = {
                "port": port,
                "name": str(patch.get("name", existing["name"] if existing else "") or "").strip()[:60],
                "mode": mode,
                "members": members,
                "users": users,
                "via": via if mode == "chain" else "",
                "note": str(patch.get("note", existing["note"] if existing else "") or "").strip()[:200],
                "enabled": bool(patch.get("enabled", existing["enabled"] if existing else True)),
                # 面板/API 建的一律是手写条目；自动条目只由 sync_country_zones 生成。
                "auto_country": "",
            }
            before = [dict(e) for e in self.port_entries]
            if existing is None:
                self.port_entries.append(entry)
            else:
                self.port_entries[self.port_entries.index(existing)] = entry
            self.port_entries.sort(key=lambda e: e["port"])
            saved, write = self._save_port_entries()
            try:
                applied = self.apply_port_entries()
            except Exception:
                self.port_entries = before
                self._save_port_entries()
                raise
            return {"entry": dict(entry), "applied": applied,
                    "saved": saved, "write": write}

    def _repair_candidates(self, entry):
        """从当前池挑替补成员：先门限内「可用」，再其余；同档按池里的顺序。

        重挑策略是 item 153 定稿前的暂定值，刻意写得可复现、可解释：先把已经有整数
        延迟且 ≤ max_ms 的节点排前面（与节点页「可用」同一判据，同档按延迟升序），
        没有测速数据或超门限的排后面（同档按 ``node_list`` 顺序）——那只是「还没证明
        可用」，不是判死（测速 timeout 不等于不通，线上 20004 反证过）。排序全序、
        可复现，所以回执里写的替换名就是真写进 port_entries.json 的那批。
        """
        settings = getattr(self, "settings", None) or {}
        max_ms = int(settings.get("max_ms") or 500)
        delays = getattr(self, "last_delays", None) or {}
        avoid = {str(m) for m in (entry.get("members") or [])}
        # chain 的 via 不能当落点（_entry_plan 里 via == 落点 会整条跳过）。
        if str(entry.get("mode")) == "chain" and entry.get("via"):
            avoid.add(str(entry["via"]))
        pool = []
        for raw in (getattr(self, "node_list", None) or []):
            name = str(raw)
            if not name or name in avoid or name in self.disabled_nodes:
                continue
            if entry.get("mode") == "specify" and "," in name:
                # 规则用逗号分隔，带逗号的节点名会把 IN-USER 拆坏（见 _entry_plan）。
                continue
            if name not in pool:
                pool.append(name)

        def rank(row):
            idx, name = row
            delay = delays.get(name)
            usable = isinstance(delay, int) and delay <= max_ms
            return (0 if usable else 1, delay if usable else 0, idx)

        return [name for _, name in sorted(enumerate(pool), key=rank)]

    def repair_port_entry(self, port):
        """显式重挑一条手写条目里失效的成员（订阅换名后条目整条失效的那个动作）。

        为什么是「显式动作」而不是合成配置时自动改盘：成员是运维在条目里选的，自动
        换掉会让人下次打开面板时看到一份自己没写过的成员表；而当前规模下（线上三条
        条目）一次点击比一轮猜策略便宜。重挑策略仍是暂定值（见 ``_repair_candidates``），
        item 153 定稿后只改那一个函数。

        三件必须说清的事：

        · **判不了就不动**：内核没就绪 / 节点名单没建立（``_entry_members_state`` 答
          ``False``）时直接 409，绝不把「没加载」当成「成员失效」重挑；
        · **只补缺的那几个**：还在池里的成员原地保留，不整条换血；
        · **账号映射跟着成员走且回执可见**：sticky 的账号→节点映射重指到新成员，
          specify 的用户名由成员派生、自动跟着变；两种都把「谁换成了谁」写进回执与
          日志，绝不静默改。
        """
        port = self._require_port(port)
        with self._lock:
            entry = self._find_entry(port)
            if entry is None:
                raise PoolError("端口 %d 没有条目" % port)
            self._reject_auto_entry(entry, "重挑成员")
            missing, known = self._entry_members_state(entry)
            if not known:
                raise PoolError(
                    "内核还没就绪 / 节点名单还没建立：现在判不了成员是否失效，也不重挑"
                    "（等内核起来、节点加载完再试；这不是「成员全死了」）")
            old_members = [str(m) for m in (entry.get("members") or [])]
            picked = self._repair_candidates(entry)[:len(missing)]
            slot_map = {}
            unfilled = []
            new_members = []
            for name in old_members:
                if name not in missing:
                    new_members.append(name)
                elif picked:
                    repl = picked.pop(0)
                    slot_map[name] = repl
                    new_members.append(repl)
                else:
                    unfilled.append(name)
            if not new_members:
                raise PoolError(
                    "当前池里没有可用节点，重挑端口 %d 的成员会得到一条空条目：先把节点"
                    "恢复 / 等内核加载完再试" % port)
            users = dict(entry.get("users") or {})
            users_changed = []
            if entry.get("mode") == "sticky":
                dead = [acct for acct in sorted(users)
                        if (users.get(acct) or "") and str(users[acct]) not in new_members]
                for i, acct in enumerate(dead):
                    node = str(users[acct])
                    # 换掉的成员有明确接班人就跟它走；账号指向的节点根本不是成员时，
                    # 按账号顺序均摊到成员上（同一账号仍然恒定同一节点）。
                    target = slot_map.get(node) or new_members[i % len(new_members)]
                    users[acct] = target
                    users_changed.append({"user": acct, "from": node, "to": target})
            credentials_changed = []
            if entry.get("mode") == "specify":
                # specify 的用户名不是存下来的，而是每次由成员名派生：重挑后自动变。
                # 回执里仍要把「旧用户名 → 新用户名」列出来，运维才知道客户端要重配哪个。
                old_users = {u["node"]: u["username"]
                             for u in self._specify_users(port, old_members)}
                new_users = {u["node"]: u["username"]
                             for u in self._specify_users(port, new_members)}
                for old_node, new_node in slot_map.items():
                    credentials_changed.append({
                        "from_node": old_node, "from_user": old_users.get(old_node, ""),
                        "to_node": new_node, "to_user": new_users.get(new_node, ""),
                    })
            if not slot_map and not users_changed:
                return {"changed": False, "port": port,
                        "reason": "成员都在当前池里，账号映射也都指着成员，不用重挑",
                        "members_before": old_members, "members_after": old_members,
                        "replaced": [], "unfilled": [], "users_changed": [],
                        "credentials_changed": [],
                        "entry": dict(entry), "applied": None, "saved": True, "write": None}
            replacement = dict(entry)
            replacement["members"] = new_members
            replacement["users"] = users
            before_entries = [dict(e) for e in self.port_entries]
            self.port_entries[self.port_entries.index(entry)] = replacement
            saved, write = self._save_port_entries()
            try:
                applied = self.apply_port_entries()
            except Exception:
                self.port_entries = before_entries
                self._save_port_entries()
                raise
            details = []
            if unfilled:
                details.append("unfilled " + ", ".join(unfilled))
            if users_changed:
                details.append("sticky users " + ", ".join(
                    "%s: %s -> %s" % (x["user"], x["from"], x["to"])
                    for x in users_changed))
            if credentials_changed:
                details.append("specify usernames " + ", ".join(
                    "%s -> %s" % (x["from_user"], x["to_user"])
                    for x in credentials_changed))
            self.log("repair port entry %d: %d missing member(s); replaced %s%s" % (
                port, len(missing),
                ", ".join("%s -> %s" % (o, n) for o, n in slot_map.items()) or "none",
                ("; " + "; ".join(details)) if details else ""))
            return {"changed": True, "port": port, "reason": "",
                    "members_before": old_members, "members_after": new_members,
                    "replaced": [{"from": o, "to": n} for o, n in slot_map.items()],
                    "unfilled": unfilled,
                    "users_changed": users_changed,
                    "credentials_changed": credentials_changed,
                    "entry": dict(replacement),
                    "applied": applied, "saved": saved, "write": write}

    def _probe_credentials(self, entry):
        """测通该用哪个账号：random / chain 的 listener 不认证，sticky / specify 认证。

        mihomo 的 listener 一旦写了 users，没有凭据的请求就只会拿到 407。所以测通
        不能只连端口，得拿条目自己的账号：sticky 用条目里第一个已有账号（listener
        的 users 就是这些键），specify 的用户名由端口 + 节点名派生，取 listener 里
        第一个（与 _entry_plan 的成员表对齐，跳过被禁用/带逗号的成员）。
        """
        mode = entry.get("mode")
        if mode == "sticky":
            users = dict(entry.get("users") or {})
            if not users:
                return {}
            acct = next(iter(users))
            return {"user": acct, "password": self._entry_password(entry["port"], acct)}
        if mode == "specify":
            port = int(entry["port"])
            members = [n for n in (entry.get("members") or []) if "," not in str(n)]
            plan, _skips, _kinds = self._entry_plan()
            for item in plan:
                if item["port"] == port:
                    members = item["members"]
                    break
            if not members:
                return {}
            user = self._specify_users(port, members)[0]["username"]
            return {"user": user, "password": self._entry_password(port, user)}
        return {}

    def node_geo(self, name):
        """节点地理坐标：实测出口 IP 的经纬度优先，其次按名字里的地区码取国家质心。"""
        q = self.node_quality.get(name) if isinstance(getattr(self, "node_quality", None), dict) else None
        if isinstance(q, dict):
            lat, lon = q.get("lat"), q.get("lon")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                return (float(lat), float(lon)), "measured"
        code = name_region_hint(name)
        if code:
            return COUNTRY_CENTROID[code], "region:" + code
        return None, ""

    def suggest_chains(self, limit=10, target_ms=None):
        """给「超时 / 慢」的节点挑中转，估一条最快能通的链。

        判据（都能量出来，不靠感觉）：
        - 中转只能是**当前有延迟**的节点（实测活着），而且只拿延迟最低的 TRANSIT_POOL 个；
        - 目标节点的位置优先用实测出口 IP 的经纬度，没有就按名字里的地区码取国家质心；
        - 估算总延迟 = 中转延迟 + 大圆距离/100km/ms + 固定握手开销；
        - 同一个目标**最多**给 CANDIDATES_PER_TARGET 个中转（池里可用中转不够时更少），
          估算值只是排序依据，真实值必须 probe。

        回执里的数都是「到底取了多大一段」的实数，不许拿截断后的条数冒充全部：
        - alive：有测速数值的节点数（**不是**中转数，超门限的也在里面）；
        - transits_used：真正被当中转算过的池大小（min(TRANSIT_POOL, alive)）；
        - needing：截断前需要救的节点数（超时 + 超门限），**含**后面三种没进 targets 的；
        - shown：这次 targets 实际几条（受 limit 截断）；
        - candidates_min / candidates_max：这次列出的各行实际给了几个候选
          （没有行时都报 None，不拿上限顶替）；
        - no_candidates：猜得出位置、但中转池里一个候选都排不出来的条数（算在 needing 里）；
        - not_improved：慢节点链式只会更慢、被筛掉的条数（算在 needing 里）；
        - skipped_no_geo：猜不出位置、没法救的节点数（算在 needing 里）。
        因此 needing = skipped_no_geo + no_candidates + not_improved + len(out)，
        shown = min(len(out), limit)；受 limit 截断的量由调用方按这几个数相减，不再混成一个差。
        """
        max_ms = int(target_ms or self.settings.get("max_ms") or 500)
        alive = []
        for name in self.node_list:
            delay = self.last_delays.get(name)
            if isinstance(delay, int):
                alive.append((name, delay))
        alive.sort(key=lambda x: x[1])
        pool = alive[:TRANSIT_POOL]          # 真正被当中转算过的那一段
        needing = 0
        skipped_no_geo = 0
        no_candidates = 0
        not_improved = 0
        out = []
        for name in self.node_list:
            delay = self.last_delays.get(name)
            delay = delay if isinstance(delay, int) else None
            if isinstance(delay, int) and delay <= max_ms:
                continue  # 本来就够快，不需要救
            needing += 1
            geo, geo_src = self.node_geo(name)
            if geo is None:
                # 连位置都猜不出来就不硬推荐，免得给个没意义的数；但它仍然「需要救」。
                skipped_no_geo += 1
                continue
            cands = []
            for tname, tdelay in pool:
                if tname == name:
                    continue
                tgeo, _ = self.node_geo(tname)
                if tgeo is None:
                    continue
                km = haversine_km(tgeo, geo)
                est = tdelay + km / KM_PER_MS + CHAIN_OVERHEAD_MS
                cands.append({"transit": tname, "transit_ms": tdelay,
                              "distance_km": round(km), "est_ms": round(est)})
            cands.sort(key=lambda c: c["est_ms"])
            if not cands:
                no_candidates += 1
                continue
            best = cands[0]
            kind = "timeout" if delay is None else "slow"
            if kind == "slow" and best["est_ms"] >= delay:
                # 本来就能通、链式只会更慢：不推荐（省得把「能用的」换成「更慢的」）
                not_improved += 1
                continue
            out.append({
                "target": name,
                "kind": kind,
                "target_delay_ms": delay,
                "gain_ms": (delay - best["est_ms"]) if kind == "slow" else None,
                "target_geo": [round(geo[0], 2), round(geo[1], 2)],
                "geo_source": geo_src,
                "candidates": cands[:CANDIDATES_PER_TARGET],
            })
        # 超时的先列（它们最需要救），其次是「链式能变快」的慢节点，按预估收益降序
        out.sort(key=lambda t: (0 if t["kind"] == "timeout" else 1,
                                -(t["gain_ms"] if isinstance(t.get("gain_ms"), int) else 0),
                                t["target"]))
        shown = out[:limit]
        candidate_counts = [len(t["candidates"]) for t in shown]
        ts, age = self._delays_stamp()
        return {"targets": shown, "alive": len(alive), "max_ms": max_ms,
                "transits_used": len(pool),
                "needing": needing,
                "shown": len(shown),
                "candidates_min": min(candidate_counts) if candidate_counts else None,
                "candidates_max": max(candidate_counts) if candidate_counts else None,
                "no_candidates": no_candidates,
                "not_improved": not_improved,
                "skipped_no_geo": skipped_no_geo,
                # 中转是「当前有延迟的节点」里挑的、排序也按那批延迟：带上时间。
                "delays_ts": ts, "delays_age_s": age}

    def apply_chain_plans(self, plans, name_prefix="链式", try_each=True):
        """按计划批量建链式条目，并可**逐个实测**：失败就删掉换下一个候选。

        为什么必须实测：地理距离只是排序，中转能不能把流量带到落地节点，取决于那条
        链路本身。2026-12-12 实测：AU-slow 经 JP 中转通、经更近的 ID 中转不通——
        估算模型给不出这个答案，只能打一次。
        """
        results = []
        for plan in plans or []:
            target = str((plan or {}).get("target") or "").strip()
            cands = [str(x).strip() for x in ((plan or {}).get("candidates") or []) if str(x).strip()]
            if not target or not cands:
                results.append({"target": target, "ok": False, "error": "target/candidates 都要给"})
                continue
            outcome = None
            for transit in (cands if try_each else cands[:1]):
                res = self.create_chain_entries([{"target": target, "transit": transit}],
                                                name_prefix=name_prefix)
                if not res["created"]:
                    outcome = {"target": target, "ok": False, "transit": transit,
                               "error": (res["failed"] or [{}])[0].get("error", "建条目失败")}
                    continue
                port = res["created"][0]["port"]
                probe = self.probe_port_entry(port)
                if probe.get("ok"):
                    outcome = {"target": target, "ok": True, "port": port, "transit": transit,
                               "ip": probe.get("ip"), "ms": probe.get("ms")}
                    break
                # 这条链不通：删掉条目，换下一个候选（不留一堆死在范围里的端口）
                try:
                    self.remove_port_entry(port)
                except Exception:  # noqa: BLE001 - 删不掉也不该让整轮失败
                    pass
                outcome = {"target": target, "ok": False, "transit": transit,
                           "error": probe.get("error") or "probe 失败"}
            results.append(outcome or {"target": target, "ok": False, "error": "没有候选"})
        return {"results": results,
                "ok_count": sum(1 for r in results if r.get("ok")),
                "fail_count": sum(1 for r in results if not r.get("ok"))}

    def create_chain_entries(self, pairs, name_prefix="链式"):
        """按 [{"target": ..., "transit": ...}] 批量建链式条目，端口取范围内空闲的第一个。

        只建条目、不 probe：真实延迟由调用方逐条 probe（估算值不写进配置）。
        """
        created, failed = [], []
        with self._lock:
            used = {e["port"] for e in self.port_entries}
            first, last = self.port_range
            free = iter([p for p in range(first, last + 1) if p not in used])
        for item in pairs or []:
            target = str((item or {}).get("target") or "").strip()
            transit = str((item or {}).get("transit") or "").strip()
            if not target or not transit:
                failed.append({"target": target, "transit": transit, "error": "target/transit 都要给"})
                continue
            port = next(free, None)
            if port is None:
                failed.append({"target": target, "error": "端口范围已用满"})
                break
            try:
                res = self.save_port_entry({
                    "port": port, "name": "%s-%s" % (name_prefix, target[:20]),
                    "mode": "chain", "members": [target], "via": transit,
                    "note": "链式推荐创建",
                })
                created.append({"port": port, "target": target, "transit": transit,
                                "entry": res.get("entry")})
            except Exception as exc:  # noqa: BLE001 - 单条失败不影响其余
                failed.append({"target": target, "error": str(exc)})
        return {"created": created, "failed": failed}

    @staticmethod
    def _chain_probe_first_line(text):
        text = str(text or "").strip()
        return text.splitlines()[0] if text else ""

    def _restore_after_chain_probe(self, tmp_path, meta):
        """一次性链路实测的收尾：重载回原配置、删临时文件。**绝不抛**。

        临时配置只比原配置多一条 ``POOL-PROBE-*`` 代理，但它是内核正在读的那份：
        测完必须 ``PUT /configs`` 回 ``runtime/config.yaml`` 再删临时文件。任何一步
        失败都只记账、进回执（``restore_ok`` / ``restore_error`` / ``note``），不许
        盖住已经测出来的结果，也不许装作清理干净了。
        """
        restore_ok = None
        restore_error = ""
        if meta.get("loaded"):
            try:
                self.ctrl.load_config(self.runtime_path,
                                      timeout=CHAIN_PROBE_LOAD_TIMEOUT_S)
                restore_ok = True
            except Exception as exc:  # noqa: BLE001 - 清理失败只记账，不盖住测量结果
                restore_ok = False
                restore_error = str(exc)[:300]
                self.log("chain probe restore failed: %s" % restore_error)
        removed = None
        if meta.get("written"):
            try:
                os.unlink(tmp_path)
                removed = True
            except FileNotFoundError:
                removed = True
            except OSError as exc:
                removed = False
                self.log("chain probe temp remove failed: %s" % exc)
        parts = []
        if meta.get("written"):
            parts.append("临时建了 %s（%s 经 %s）"
                         % (meta["name"], meta["target"], meta["transit"]))
        if removed is True:
            parts.append("已删除临时配置文件")
        elif removed is False:
            parts.append("临时配置文件删除失败，残留在 runtime/ 下")
        if restore_ok is True:
            parts.append("已重载回原配置")
        elif restore_ok is False:
            parts.append("重载回原配置失败：%s" % (restore_error or "没给原因"))
        elif meta.get("written"):
            parts.append("内核没载入临时配置，原配置未动")
        meta["restore_ok"] = restore_ok
        meta["restore_error"] = restore_error
        meta["removed"] = removed
        meta["note"] = "；".join(parts)

    def probe_chain(self, target, transit):
        """指定「目标经中转」打一次真实链路（item 162）。

        用户要的是「手动选目标 + 中转，打一次实测并回显真实路径」，不是又建一条端口
        条目。做法：

        · 读当前 ``runtime/config.yaml``，追加一条临时 ``POOL-PROBE-*``（复制目标节点
          的字段 + ``dialer-proxy: 中转``），写临时文件下发给内核；
        · 从内核 ``GET /proxies`` 读回这条临时代理的 ``dialer-proxy``——**这是唯一
          的路径来源**，内核没给就明说「内核没给路径」，绝不拿请求里的中转冒充；
        · 延迟走 ``Controller`` 的 ``/proxies/<name>/delay``，URL 取设置里的
          ``test_url``、超时与 ``refresh_delays()`` 同一公式，不另立判据；
        · 无论成败都在 ``finally`` 里重载回原配置、删临时文件。``runtime/port_entries.json``
          与 ``configs/sources.json`` 全程只读。

        收尾之后即使重载失败，也照实回 ``temp.restore_ok=false``；测量结果不因此作废。
        """
        target = str(target or "").strip()
        transit = str(transit or "").strip()
        started = time.time()
        if not target:
            raise ValueError("缺少目标节点（target）")
        if not transit:
            raise ValueError("缺少中转节点（transit）")
        if target == transit:
            raise ValueError("目标和中转不能是同一个节点")
        with self._lock:
            if not getattr(self, "runtime_ok", False):
                raise PoolError("内核不可用：运行时未就绪（先导入配置 / 等内核起来）")
            names = list(getattr(self, "node_list", None) or [])
            off = set(getattr(self, "disabled_nodes", None) or ())
            for label, name in (("目标", target), ("中转", transit)):
                # 先判「已停用」：node_list 本身已经剔掉了停用节点，顺序反了会把
                # 「停用」说成「不在池里」，用户会去查一个不存在的名单问题。
                if name in off:
                    raise ValueError("%s节点已停用：%s" % (label, name))
                if name not in names:
                    raise ValueError("%s节点不在当前池里：%s" % (label, name))
            # 与节点页/链式推荐同一份延迟：这批数字是什么时候的，回执照旧由调用方
            # 从别处读（这里只回答「目标/中转有没有测过」）。
            delays, _ts = self._visible_delays_with_ts()
            if target not in delays:
                raise PoolError("目标没有测速值：%s 还没有任何测速结果（先跑一轮测速再来）"
                                % target)
            target_delay = delays.get(target)
            target_delay = target_delay if isinstance(target_delay, int) else None
            max_ms = int(self.settings.get("max_ms") or 500)
            if target_delay is None:
                target_state = "timeout"
            elif target_delay <= max_ms:
                target_state = "ok"
            else:
                target_state = "slow"
            transit_delay = delays.get(transit)
            if not isinstance(transit_delay, int):
                raise PoolError("中转不可用：%s 这批测速没有数值（timeout / 未测），"
                                "没法当拨号链" % transit)
            if not os.path.exists(self.runtime_path):
                raise PoolError("配置拒绝：运行时配置还没生成（%s 不存在）"
                                % self.runtime_path)
            try:
                with open(self.runtime_path, "rb") as fh:
                    doc = yaml.safe_load(fh.read().decode("utf-8-sig", "replace"))
            except Exception as exc:  # noqa: BLE001 - 读不出来也是「配置拒绝」
                raise PoolError("配置拒绝：读不了运行时配置（%s: %s）"
                                % (type(exc).__name__, exc)) from None
            if not isinstance(doc, dict):
                raise PoolError("配置拒绝：运行时配置根节点不是映射")
            proxies = doc.get("proxies")
            if not isinstance(proxies, list):
                proxies = []
                doc["proxies"] = proxies
            src = next((p for p in proxies
                        if isinstance(p, dict) and str(p.get("name") or "") == target), None)
            if src is None:
                # 与 chain 端口条目同一条限制：proxy-providers 的节点在运行时配置里
                # 没有字段可复制，临时链路建不出来。
                raise PoolError(
                    "配置拒绝：%s 由 proxy-providers 提供，运行时配置的 proxies 里"
                    "没有它的字段，临时链路建不出来" % target)
            try:
                self.ctrl.version(timeout=1.0)
            except Exception as exc:  # noqa: BLE001 - 内核不可用与配置拒绝要分开说
                raise PoolError("内核不可用：控制口连不上（%s）" % exc) from None
            temp_name = CHAIN_PROBE_PREFIX + hashlib.sha1(
                ("%s|%s|%s" % (target, transit, time.time())).encode("utf-8")).hexdigest()[:8]
            temp_meta = {"name": temp_name, "target": target, "transit": transit,
                         "written": False, "loaded": False, "removed": None,
                         "restore_ok": None, "restore_error": "", "note": ""}
            tmp_path = self.runtime_path + ".chainprobe.%s.tmp" % temp_name[-8:]
            try:
                try:
                    chained = dict(src)
                    chained["name"] = temp_name
                    chained["dialer-proxy"] = transit
                    proxies.append(chained)
                    try:
                        self._dump(doc, tmp_path)
                    except Exception as exc:  # noqa: BLE001 - runtime 目录写不了
                        raise PoolError("配置拒绝：写不了临时链路配置（%s: %s）"
                                        % (type(exc).__name__, exc)) from None
                    temp_meta["written"] = True
                    try:
                        self.ctrl.load_config(tmp_path,
                                              timeout=CHAIN_PROBE_LOAD_TIMEOUT_S)
                    except Exception as exc:  # noqa: BLE001 - 内核拒收临时配置
                        raise PoolError("配置拒绝：内核没收下临时链路配置（%s）"
                                        % exc) from None
                    temp_meta["loaded"] = True
                    try:
                        kernel_proxies = self.ctrl.proxies()
                    except Exception as exc:  # noqa: BLE001 - 读不到 /proxies
                        raise PoolError("内核不可用：读不到 /proxies（%s）"
                                        % exc) from None
                    if not (kernel_proxies.get(temp_name) or {}):
                        raise PoolError(
                            "配置拒绝：内核 /proxies 里没有临时代理 %s（配置没生效）"
                            % temp_name)
                    # 路径只认内核回执：从临时代理开始顺着 dialer-proxy 往上读，
                    # 最多 CHAIN_PROBE_MAX_HOPS 跳；读到什么写什么。
                    dialers = []
                    seen = set()
                    hop = temp_name
                    for _ in range(CHAIN_PROBE_MAX_HOPS):
                        info = kernel_proxies.get(hop) or {}
                        dialer = str(info.get("dialer-proxy") or "").strip()
                        if not dialer or dialer in seen:
                            break
                        seen.add(dialer)
                        dialers.append(dialer)
                        hop = dialer
                    timeout_ms = min(3000, max(1000, max_ms * 3))
                    test_url = str(self.settings.get("test_url") or DEFAULT_TEST_URL)
                    detail = self.ctrl.proxy_delay_detail(temp_name, test_url, timeout_ms)
                    latency = (detail or {}).get("delay")
                    latency = latency if isinstance(latency, int) else None
                    delay_error = str((detail or {}).get("error") or "")
                finally:
                    self._restore_after_chain_probe(tmp_path, temp_meta)
            except PoolError as exc:
                note = str(temp_meta.get("note") or "")
                raise PoolError("%s；%s" % (exc, note) if note else str(exc)) from None
            path = None
            path_source = "kernel-missing"
            path_note = ""
            if dialers:
                path = [target] + dialers
                path_source = "kernel"
                if dialers[0] != transit:
                    path_note = ("内核给的拨号链是 %s，不是请求里的中转 %s（按内核回执写）"
                                 % (" → ".join(dialers), transit))
            else:
                path_note = ("内核没给路径：/proxies 的 %s 没有 dialer-proxy，"
                             "不拿请求里的中转冒充" % temp_name)
            reachable = latency is not None
            if reachable:
                reason = ""
            else:
                reason = "链路实测不通：%s" % (
                    self._chain_probe_first_line(delay_error)
                    or "内核 %dms 内没给出延迟" % timeout_ms)
            return {
                "reachable": reachable,
                "status": "ok" if reachable else "fail",
                "target": target, "transit": transit,
                "latency_ms": latency,
                "target_delay_ms": target_delay, "target_state": target_state,
                "transit_delay_ms": transit_delay,
                "transit_slow": transit_delay > max_ms,
                "path": path, "path_source": path_source, "path_note": path_note,
                "kernel_dialer": (dialers[0] if dialers else ""),
                "reason": reason,
                "detail": "" if reachable else delay_error,
                "test_url": test_url, "timeout_ms": timeout_ms,
                "max_s": CHAIN_PROBE_MAX_S,
                "started_ts": started, "probed_at": time.time(),
                "elapsed_ms": int((time.time() - started) * 1000),
                "temp": temp_meta,
            }

    def _probe_listener_state(self, port):
        """「测通」前的第一问：这个口上到底是本池内核、别人的服务，还是没人听。

        ``foreign`` / ``none`` 都说明这条 listener 没建成。这时再经这个口打一次 HTTP，
        报回来的是别人的服务给的错误——线上实测（NAS 上 Home Assistant 占着 21063）：
        「测通」回 ``URLError: Tunnel connection failed: 400 Bad Request``，看着像
        「这条链不通」，于是去换节点，诊断方向整个错掉；更糟的是万一对面也是个能
        CONNECT 的代理，它给的出口 IP 会被当成这条条目的出口。

        判据与 ``port_entries_view`` 同源（``listener_answer`` 的 SOCKS5 握手）；判到
        故障先隔 150ms 再问一次，别把 reload 拆了重建的那一瞬间当故障。
        """
        state = listener_answer(port)
        if state in (LISTENER_FOREIGN, LISTENER_NONE):
            time.sleep(0.15)
            state = listener_answer(port)
        return state

    def _ensure_our_listener(self, port):
        """``pick`` 出手之前先问一句：这个口上应答的是不是本池内核。

        ``pick`` 递出去的是**程序会真的拿去用**的地址（路由拼成 ``proxy_url``），
        与「测通」、面板「连接」对话框是同一类东西：口上不是我们的时候，把地址交出去
        等于把用户的流量交给别人的服务，sticky / specify 还会连代理凭据一起交出去。
        而内核在端口被占时照样回 204、只在 ``runtime/mihomo.log`` 打一行 ``listen
        err``，所以「条目在 plan 里」证不出这个口由我们应答。

        判据与 ``_probe_listener_state`` 同源（一次 SOCKS5 握手），取舍也一样：只在
        ``foreign`` / ``none`` 这两个证据确凿的故障上下手，``unknown``（超时 / 判不了）
        照旧放行——不能拿一次超时把正常的取路拦死，内核重建 listener 那几秒天天超时。
        """
        state = self._probe_listener_state(port)
        if state in (LISTENER_FOREIGN, LISTENER_NONE):
            raise PoolError(_listen_note(port, state))
        return state

    def probe_port_entry(self, port, timeout_s=12, user=None, password=None):
        """从本机经这条端口条目发一次请求，回出口 IP 与耗时。

        「条目在听」不等于「条目能用」：成员可能全超时、凭据可能配错、链式的
        via 可能挂了。面板给一个「测通」按钮，答案只能来自真打一次。
        走 127.0.0.1:<port> 的 mixed 口；sticky / specify 的 listener 要账号密码，
        没显式给就按条目自己的账号带上（_probe_credentials），否则永远只会拿到 407。

        还有一层比「在听」更靠前：这个口上**是谁**在听（``_probe_listener_state``）。
        别人的服务占着这个口时，真打一次只会拿到对方的错误码，把「这条端口不存在」
        说成「这条链不通」；所以那两种情况直接按故障回，不再往别人的服务上发 CONNECT。
        """
        port = self._require_port(port)
        entry = self._find_entry(port)
        if entry is None:
            raise PoolError("没有端口 %d 的条目" % port)
        if not entry.get("enabled", True):
            raise PoolError("端口 %d 的条目已停用" % port)
        started = time.time()
        listener_state = self._probe_listener_state(port)
        if listener_state in (LISTENER_FOREIGN, LISTENER_NONE):
            out = {"ok": False, "port": port,
                   "ms": int((time.time() - started) * 1000),
                   "error": _listen_note(port, listener_state),
                   "listener_state": listener_state,
                   "mode": entry.get("mode"), "user": ""}
            # 这条失败也是「实测不通」的证据：chain 条目的第三态据此变红，
            # warn_reason 里说的就是「端口上是谁在应答」，而不是一条看不懂的 URLError。
            self._record_probe(port, out)
            return out
        creds = self._probe_credentials(entry)
        if user is not None:
            user = str(user)
            creds = {"user": user,
                     "password": str(password) if password is not None
                     else self._entry_password(port, user)}
        proxy = "http://127.0.0.1:%d" % port
        if creds:
            proxy = "http://%s:%s@127.0.0.1:%d" % (
                urllib.parse.quote(creds["user"], safe=""),
                urllib.parse.quote(creds["password"], safe=""),
                port,
            )
        url = "https://ifconfig.me/ip"
        started = time.time()
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        req = urllib.request.Request(url, headers={"User-Agent": "mihomo-pool"})
        try:
            with opener.open(req, timeout=timeout_s) as resp:
                ip = resp.read().decode("utf-8", "replace").strip()
        except Exception as exc:  # noqa: BLE001 - 超时/连接失败都给可读原因
            ms = int((time.time() - started) * 1000)
            reason = "%s: %s" % (type(exc).__name__, exc)
            if "407" in reason:
                reason = ("条目要账号密码，认证没过（%s）" % reason) if creds else (
                    "条目要账号密码，但条目里还没有账号可用")
            out = {"ok": False, "port": port, "ms": ms, "error": reason,
                   "listener_state": listener_state,
                   "mode": entry.get("mode"), "user": (creds or {}).get("user", "")}
            self._record_probe(port, out)
            return out
        ms = int((time.time() - started) * 1000)
        if not ip or not looks_like_ip(ip):
            out = {"ok": False, "port": port, "ms": ms,
                   "error": "回包不是 IP: %r" % ip[:40],
                   "listener_state": listener_state,
                   "mode": entry.get("mode"), "user": (creds or {}).get("user", "")}
            self._record_probe(port, out)
            return out
        out = {"ok": True, "port": port, "ip": ip, "ms": ms,
               "mode": entry.get("mode"), "name": entry.get("name") or "",
               "listener_state": listener_state,
               "user": (creds or {}).get("user", "")}
        # 记下来给条目状态用：「实测不通」只能靠这个证据，不额外探活。
        self._record_probe(port, out)
        return out

    def remove_port_entry(self, port):
        with self._lock:
            port = self._require_port(port)
            entry = self._find_entry(port)
            if entry is None:
                raise PoolError("没有端口 %d 的条目" % port)
            self._reject_auto_entry(entry, "删除")
            before = [dict(e) for e in self.port_entries]
            self.port_entries.remove(entry)
            saved, write = self._save_port_entries()
            try:
                applied = self.apply_port_entries()
            except Exception:
                self.port_entries = before
                self._save_port_entries()
                raise
            return {"removed": port, "applied": applied,
                    "saved": saved, "write": write}

    def toggle_port_entry(self, port, enabled):
        with self._lock:
            port = self._require_port(port)
            entry = self._find_entry(port)
            if entry is None:
                raise PoolError("没有端口 %d 的条目" % port)
            self._reject_auto_entry(entry, "停用 / 启用")
            enabled = bool(enabled)
            self._check_port_free_on_enable(port, entry.get("enabled", True), enabled)
            before = [dict(e) for e in self.port_entries]
            entry["enabled"] = enabled
            saved, write = self._save_port_entries()
            try:
                applied = self.apply_port_entries()
            except Exception:
                self.port_entries = before
                self._save_port_entries()
                raise
            return {"port": port, "enabled": entry["enabled"], "applied": applied,
                    "saved": saved, "write": write}

    # ---- 国家分区（item 44）：一个国家一条自动端口条目 ----

    def _reject_auto_entry(self, entry, action):
        """自动条目的成员/启停只能由同步改：手写删掉或停用只撑到下一轮同步。"""
        code = (entry or {}).get("auto_country")
        if not code:
            return
        raise PoolError(
            "端口 %d 是国家分区「%s」的自动条目，不支持手写%s：成员和启停都由同步维护"
            "（关掉设置里的国家分区会整体清掉）"
            % (entry["port"], country_label(code), action))

    def _zone_threshold(self):
        """阈值（毫秒）：延迟 ≤ 它的节点才进分区；配坏了退回默认 1000。"""
        try:
            val = int(self.settings.get("country_threshold_ms"))
        except (TypeError, ValueError):
            return int(DEFAULT_SETTINGS["country_threshold_ms"])
        return val if val > 0 else int(DEFAULT_SETTINGS["country_threshold_ms"])

    def _node_country(self, name):
        q = self.node_quality.get(name) if isinstance(getattr(self, "node_quality", None), dict) else None
        return country_code(name, q if isinstance(q, dict) else None)

    def _country_groups(self, threshold=None):
        """国家 → 阈值内成员（按延迟排）。

        禁用 / 测速超时（`"x"`）/ 超阈值的节点都不进组：分区要的是「现在能用」的节点，
        留一个已经挂掉的成员只会让整条分区的出口时好时坏。
        """
        threshold = self._zone_threshold() if threshold is None else int(threshold)
        groups = {}
        for name in self.node_list:
            if name in getattr(self, "disabled_nodes", set()):
                continue
            delay = self.last_delays.get(name)
            if not isinstance(delay, int) or delay > threshold:
                continue
            code = self._node_country(name)
            if not code:
                continue
            groups.setdefault(code, []).append((delay, name))
        return {code: [n for _, n in sorted(rows)] for code, rows in groups.items()}

    def _country_totals(self):
        """国家 → 节点总数（含超阈值的），面板「节点」列显示 可用/总数。"""
        totals = {}
        for name in self.node_list:
            code = self._node_country(name)
            if code:
                totals[code] = totals.get(code, 0) + 1
        return totals

    def _allocate_zone_port(self, used, bindings, code):
        """给一个国家找端口：绑定的先试（没被占就复用），否则取范围内最小的空闲口。

        「空闲」是两道闸：``used``（本池已有条目 / 本轮已分配）与 ``host_port_busy()``
        （宿主上别的进程占着）。后一道不能省：内核不会因为 listener 端口被占就回滚，
        ``PUT /configs`` 照样回 204（见 ``host_port_busy`` 的注释），把一个别人正在应答
        的口分给某个国家，等于让面板说谎。
        """
        bound = bindings.get(code)
        if (isinstance(bound, int) and self.port_in_range(bound)
                and bound not in used
                # 绑定口是「上次定的口」：本池有条目在用（我们自己的 listener 让 bind
                # 失败，那是正常的）就照用；不归我们且被别人占着才换口，换完
                # ``_zone_plan`` 会把新口写回绑定表。
                and (self._find_entry(bound) is not None or not host_port_busy(bound))):
            return bound
        first, last = self.port_range
        for port in range(first, last + 1):
            if port not in used and not host_port_busy(port):
                return port
        raise PoolError("端口范围 %d-%d 已经用满，没法定国家分区" % (first, last))

    def _set_zone_error(self, exc):
        line = ZONE_ERR_PREFIX + str(exc)
        keep = [ln for ln in str(getattr(self, "last_error", "") or "").splitlines()
                if ln.strip() and not ln.startswith(ZONE_ERR_PREFIX)]
        self.last_error = "\n".join(keep + [line])
        self.log("country zones: %s" % line)

    def _clear_zone_error(self):
        # 只清自己写的那一行：reload / 内核看护留下的错误还归它们管。
        lines = [ln for ln in str(getattr(self, "last_error", "") or "").splitlines()
                 if ln.strip() and not ln.startswith(ZONE_ERR_PREFIX)]
        self.last_error = "\n".join(lines)

    def zones_view(self, listener=None):
        """面板用：每个国家几条成员、阈值多少、当前占哪个端口、那个口上是谁在应答。

        ``listener`` 是 ``{国家码: listener_state}``：由 ``port_entries_view`` 把它**已经
        探到**的那份证据传进来。分区表与条目表画的是同一批 listener，别让这里自己再探
        一遍——同一个口一轮探两次、还要各分一份超时预算，两处结果还可能不一样。

        ``listener`` 为 ``None``（单独调 ``GET /api/v1/zones``、同步/预览回执）时没有
        这份证据：``listener_state`` / ``listen_note`` 留 None / 空串，面板按「没查」
        渲染、不报警。``active`` 只说「条目在、启用着、有成员」，与这个口通不通无关
        ——那个判断看 ``listener_state``。
        """
        threshold = self._zone_threshold()
        members = self._country_groups(threshold)
        totals = self._country_totals()
        bindings = dict(self.settings.get("country_bindings") or {})
        entries = {e.get("auto_country"): e for e in self.port_entries if e.get("auto_country")}
        rows = []
        for code in sorted(set(totals) | set(entries) | set(bindings)):
            entry = entries.get(code)
            port = int(entry["port"]) if entry else int(bindings.get(code) or 0)
            state = (listener or {}).get(code)
            rows.append({
                "code": code,
                "label": country_label(code),
                "members": len(members.get(code) or []),
                "total": totals.get(code, 0),
                "threshold_ms": threshold,
                "port": port,
                "active": bool(entry and entry.get("enabled", True) and members.get(code)),
                "listener_state": state,
                "listen_note": _listen_note(port, state) if state else "",
            })
        ts, age = self._delays_stamp()
        return {
            "enabled": bool(int(self.settings.get("country_zones") or 0)),
            "threshold_ms": threshold,
            "bindings": {k: int(v) for k, v in bindings.items()},
            # 成员数/threshold 内的判断都是按这批延迟算的：带上时间，别让看的人
            # 以为是此刻的测速（换订阅/重启之后这可能是几小时前的）。
            "delays_ts": ts,
            "delays_age_s": age,
            "zones": rows,
        }

    def _zone_plan(self, wanted):
        """只读分配：算出 wanted（国家→成员）里每个国家该占哪个端口，返回 (ports, bindings)。

        sync 与 preview 共用这一份，预览报的端口就是同步真会用的那批（两处各写一份
        迟早会出现「预览说 20001、同步却建在 20002」）。全程只读：不改 port_entries、
        不改 settings、不调 _save_port_entries / save_settings / apply_port_entries。
        """
        manual = [e for e in self.port_entries if not e.get("auto_country")]
        old_auto = {e.get("auto_country"): e for e in self.port_entries if e.get("auto_country")}
        # 绑定表永远整体替换成新 dict：模块默认值是可变对象，原地改会污染默认值。
        bindings = {code: int(port) for code, port in
                    (self.settings.get("country_bindings") or {}).items() if code in wanted}
        used = {e["port"] for e in manual}
        ports = {}
        for code in sorted(wanted):
            prev = old_auto.get(code)
            if prev is not None:
                port = int(prev["port"])
                if port in used:  # 手写条目或别的国家已经占了（手改过文件才会发生）
                    port = self._allocate_zone_port(used, {}, code)
            else:
                port = self._allocate_zone_port(used, bindings, code)
            used.add(port)
            bindings[code] = port
            ports[code] = port
        return ports, bindings

    def preview_country_zones(self, threshold_ms=None):
        """只读预算：给定阈值下会分几个国家、每条自动条目各几个成员、预计占哪个端口。

        面板「关闭状态下点『立即同步』看会分几个国家」的那句假文案靠它改成真话。
        刻意零写入：不动 port_entries / settings / country_bindings，也不调
        apply_port_entries / _save_port_entries / save_settings——预览填错阈值不该
        把线上分区改掉（关闭状态下 sync 会清空自动条目，那个语义是对的，不改）。
        """
        threshold = (self._zone_threshold() if threshold_ms in (None, "")
                     else self._parse_zone_threshold(threshold_ms))
        members = self._country_groups(threshold)
        totals = self._country_totals()
        ports, _bindings = self._zone_plan(members)
        rows = []
        for code in sorted(members):
            rows.append({
                "code": code,
                "label": country_label(code),
                "members": len(members[code]),
                "total": totals.get(code, 0),
                "port": ports.get(code, 0),
            })
        ts, age = self._delays_stamp()
        return {
            "enabled": bool(int(self.settings.get("country_zones") or 0)),
            "threshold_ms": threshold,
            # 阈值内没有节点的国家不会建条目，所以 rows 只列「会建」的那些；
            # entries 与 len(rows) 相等，留着是为了把「一条条目的预算」说清楚。
            "delays_ts": ts,
            "delays_age_s": age,
            "zones": rows,
            "entries": len(ports),
            "ports": ports,
        }

    @staticmethod
    def _parse_zone_threshold(value):
        """预览传入的阈值：与设置页同一套 50-10000 校验，报错文案也同一族。"""
        try:
            val = int(value)
        except (TypeError, ValueError):
            raise PoolError("threshold_ms 需为整数（毫秒）") from None
        if not 50 <= val <= 10000:
            raise PoolError("threshold_ms 需在 50-10000 之间")
        return val

    def sync_country_zones(self):
        """按国家重算自动端口条目；自动测速之后跑（阈值只对刚测出来的延迟有意义）。

        - 每个国家一条 `random` 条目，身份是 `auto_country`，名字只是给人看的；
        - 阈值内没有节点（超时 / 超阈值 / 全被禁用）就删条目，端口随之归还；
        - 国家→端口已绑定就复用；绑定的口被手写条目占了就换一个空闲口并改绑定；
        - 失败写 last_error（ZONE_ERR_PREFIX 前缀）并回滚条目与绑定，成功只清自己那行。
        """
        with self._lock:
            threshold = self._zone_threshold()
            enabled = bool(int(self.settings.get("country_zones") or 0))
            wanted = self._country_groups(threshold) if enabled else {}
            manual = [e for e in self.port_entries if not e.get("auto_country")]
            old_auto = {e.get("auto_country"): e for e in self.port_entries if e.get("auto_country")}
            before_entries = [dict(e) for e in self.port_entries]
            before_bindings = dict(self.settings.get("country_bindings") or {})
            entries = list(manual)
            saved, write = True, None
            try:
                # 端口分配与「预览」共用一份（_zone_plan）：绑定表永远整体替换成新 dict
                # （模块默认值是可变对象，原地改会污染默认值）；只留「这一轮还有条目」
                # 的国家——国家归零就删条目、连绑定一起放掉，端口才算真的归还。
                ports, bindings = self._zone_plan(wanted)
                for code in sorted(wanted):
                    members = wanted[code]
                    port = ports[code]
                    entries.append({
                        "port": port,
                        "name": ZONE_NAME_PREFIX + country_label(code),
                        "mode": "random",
                        "members": list(members),
                        "users": {},
                        "via": "",
                        "note": "阈值 %dms 内 %d 个节点，自动维护" % (threshold, len(members)),
                        "enabled": True,
                        "auto_country": code,
                    })
                entries.sort(key=lambda e: e["port"])
                changed = entries != before_entries or bindings != before_bindings
                self.port_entries = entries
                self.settings["country_bindings"] = bindings
                if changed:
                    saved, write = self._save_port_entries()
                    settings_saved, settings_write = self.save_settings()
                    saved = saved and settings_saved
                    write = write or settings_write
                    try:
                        applied = self.apply_port_entries()
                    except Exception:
                        self.port_entries = before_entries
                        self.settings["country_bindings"] = before_bindings
                        self._save_port_entries()
                        self.save_settings()
                        raise
                else:
                    applied = {"applied": False, "reason": "无变化"}
            except Exception as exc:  # noqa: BLE001 - 同步失败只报错，不打断自动测速线程
                self._set_zone_error(exc)
                return {"ok": False, "error": str(exc), "enabled": enabled,
                        "zones": 0, "threshold_ms": threshold, "removed": [], "ports": {},
                        "saved": saved, "write": write}
            self._clear_zone_error()
            removed = sorted(set(old_auto) - set(wanted))
            return {"ok": True, "enabled": enabled, "zones": len(wanted),
                    "threshold_ms": threshold, "removed": removed, "ports": ports,
                    "applied": applied, "saved": saved, "write": write}

    def _load_disabled(self):
        """Names of nodes the operator disabled.

        Disabled nodes stay in the source config but are dropped before the
        runtime config is built, so they never become selectable exits and are
        filtered out of every port entry. Persisted by name so the choice
        survives reload and restart.
        """
        data, _err = self._read_state_json(self._disabled_path)
        return set(str(x) for x in data) if isinstance(data, list) else set()

    def _save_disabled(self):
        return self._persist_state(
            self._disabled_path,
            lambda: self._write_state_json(
                self._disabled_path, sorted(self.disabled_nodes),
                ensure_ascii=False, indent=1),
            self.STATE_WRITE_CONSEQUENCE["disabled_nodes.json"])

    # ---- 节点级链式（item 207）：runtime/node_chains.json ----
    # 目标节点 ← 中转节点（via）。配置持久化，测速结果只在进程内存（chain_delays）；
    # 不混 port_entries 的 via/members，也不混 chains/probe 的临时状态。
    @staticmethod
    def _normalize_chain_record(raw):
        if isinstance(raw, dict):
            via = str(raw.get("via") or "").strip()
            rec = {"via": via}
            ts = raw.get("updated_ts")
            if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                rec["updated_ts"] = ts
            return rec
        if isinstance(raw, str) and raw.strip():
            return {"via": raw.strip()}
        return None

    def _load_node_chains(self):
        data, _err = self._read_state_json(self._node_chains_path)
        if not isinstance(data, dict):
            return {}
        raw = data.get("chains") if isinstance(data.get("chains"), dict) else data
        if not isinstance(raw, dict):
            return {}
        out = {}
        for target, item in raw.items():
            target = str(target or "").strip()
            rec = self._normalize_chain_record(item)
            if target and rec and rec.get("via"):
                out[target] = rec
        return out

    def _save_node_chains(self, chains=None):
        mapping = self.node_chains if chains is None else chains
        payload = {"chains": {
            str(k): {"via": str((v or {}).get("via") or ""),
                     **({"updated_ts": v.get("updated_ts")}
                        if isinstance(v, dict) and isinstance(v.get("updated_ts"), (int, float))
                        else {})}
            for k, v in sorted((mapping or {}).items())}}
        return self._persist_state(
            self._node_chains_path,
            lambda: self._write_state_json(
                self._node_chains_path, payload, ensure_ascii=False, indent=2),
            self.STATE_WRITE_CONSEQUENCE["node_chains.json"])

    def _resolve_node_chain_path(self, node, chains, names, off, proxies=None):
        """按 chains 算出 node 的完整链路径与错误：``(path, error, kind)``。"""
        path = [node]
        seen = {node}
        cur = node
        while isinstance(chains, dict) and cur in chains:
            rec = chains.get(cur) or {}
            via = str((rec.get("via") if isinstance(rec, dict) else rec) or "").strip()
            if not via:
                return [], "链式缺少中转节点（via）", "missing"
            if via in seen:
                return [], "链式会成环：%s" % " → ".join(path + [via]), "cycle"
            if via in off:
                return [], "中转节点已停用：%s" % via, "disabled"
            if names is not None and via not in names:
                return [], "中转节点不在当前池里：%s" % via, "missing"
            path.append(via)
            seen.add(via)
            cur = via
            if len(path) - 1 > NODE_CHAIN_MAX_HOPS:
                return [], "链式超过最多 %d 跳" % NODE_CHAIN_MAX_HOPS, "too_long"
        if proxies is not None:
            # 需要注入 dialer-proxy 的是链上的非叶子节点；叶子可以是 proxy-providers
            # 提供的节点（只作为拨号目标被引用，不需要改它的定义）。
            for name in path[:-1]:
                if name not in proxies:
                    return ([], "节点 %s 由 proxy-providers 提供或配置里没有定义，"
                            "无法注入 dialer-proxy" % name, "no_definition")
        return path, "", ""

    def _evaluate_node_chains(self, names, doc_proxies=None):
        """按当前节点名单/禁用名单判定每条节点级链式是否生效，返回 target→状态。"""
        chains = getattr(self, "node_chains", None)
        if not isinstance(chains, dict):
            chains = {}
        off = set(getattr(self, "disabled_nodes", None) or ())
        active = set(names) if names else None
        states = {}
        for target in chains:
            rec = chains.get(target) or {}
            via = str((rec.get("via") if isinstance(rec, dict) else rec) or "").strip()
            if target in off:
                states[target] = {
                    "node": target, "via": via, "path": [], "effective": False,
                    "status": "disabled", "error": "目标节点已停用", "kind": "disabled"}
                continue
            if active is not None and target not in active:
                states[target] = {
                    "node": target, "via": via, "path": [], "effective": False,
                    "status": "invalid", "error": "目标节点不在当前池里", "kind": "missing"}
                continue
            path, err, kind = self._resolve_node_chain_path(
                target, chains, active, off, proxies=doc_proxies)
            if err:
                states[target] = {
                    "node": target, "via": via, "path": [], "effective": False,
                    "status": "invalid", "error": err, "kind": kind}
            else:
                states[target] = {
                    "node": target, "via": via, "path": path, "effective": True,
                    "status": "ok", "error": "", "kind": ""}
        return states

    def _apply_node_chains(self, doc, names):
        """把节点级链式注入运行配置的 proxy 定义（只改内存里的运行配置 doc）。"""
        proxies = doc.get("proxies")
        if not isinstance(proxies, list):
            proxies = []
            doc["proxies"] = proxies
        by_name = {str(p.get("name")): p for p in proxies
                   if isinstance(p, dict) and p.get("name")}
        states = self._evaluate_node_chains(names, by_name)
        for target, st in states.items():
            if not st.get("effective"):
                continue
            path = list(st.get("path") or [])
            for i in range(len(path) - 1):
                proxy = by_name.get(path[i])
                if proxy is None:
                    st.update({"effective": False, "status": "invalid",
                               "error": "节点 %s 由 proxy-providers 提供或配置里没有定义，"
                                        "无法注入 dialer-proxy" % path[i],
                               "path": [], "kind": "no_definition"})
                    break
                proxy["dialer-proxy"] = path[i + 1]
        self.node_chain_state = states
        return states

    def _chain_states(self):
        states = getattr(self, "node_chain_state", None)
        if isinstance(states, dict):
            return states
        states = self._evaluate_node_chains(list(getattr(self, "node_list", None) or []))
        self.node_chain_state = states
        return states

    def _explicit_proxy_names_from_source(self):
        """source.yaml 里显式 proxies 的名字集合；读不到返回 None（不拦）。"""
        path = getattr(self, "source_path", "")
        if not path or not os.path.exists(path):
            return None
        try:
            with open(path, "rb") as fh:
                doc = yaml.safe_load(fh.read().decode("utf-8-sig", "replace"))
        except Exception:  # noqa: BLE001 - 读不出来交给 reload 报错
            return None
        if not isinstance(doc, dict):
            return None
        proxies = doc.get("proxies")
        if not isinstance(proxies, list):
            return set()
        return {str(p.get("name")) for p in proxies
                if isinstance(p, dict) and p.get("name")}

    def _chain_kernel_paths(self, states):
        """从内核 /proxies 读回每条有效链式的实际 dialer-proxy 链并与配置比对。"""
        targets = [t for t, s in (states or {}).items() if s.get("effective")]
        if not targets:
            return {}
        try:
            kernel_proxies = self.ctrl.proxies()
        except Exception as exc:  # noqa: BLE001 - 读不到 /proxies 是失败态
            err = "内核不可用：读不到 /proxies（%s）" % str(exc)[:160]
            return {t: {"ok": False, "path": [], "path_source": "kernel-unavailable",
                        "error": err, "kernel_dialer": ""} for t in targets}
        out = {}
        for target in targets:
            expected = list((states.get(target) or {}).get("path") or [])[1:]
            dialers, seen = [], {target}
            hop = target
            err = ""
            for _ in range(NODE_CHAIN_MAX_HOPS + 1):
                info = kernel_proxies.get(hop) if isinstance(kernel_proxies, dict) else None
                if not isinstance(info, dict):
                    if not dialers:
                        err = "内核 /proxies 里没有 %s" % hop
                    break
                dialer = str(info.get("dialer-proxy") or "").strip()
                if not dialer:
                    break
                if dialer in seen:
                    err = "内核 dialer-proxy 成环：%s → %s" % (hop, dialer)
                    break
                seen.add(dialer)
                dialers.append(dialer)
                hop = dialer
            if err:
                out[target] = {"ok": False, "path": [target] + dialers,
                               "path_source": "kernel-missing", "error": err,
                               "kernel_dialer": dialers[0] if dialers else ""}
            elif not dialers:
                out[target] = {
                    "ok": False, "path": [],
                    "path_source": "kernel-missing",
                    "error": "内核 /proxies 读不到预期的 dialer-proxy：%s 没有 dialer-proxy"
                             "（配置没生效）" % target,
                    "kernel_dialer": ""}
            elif dialers != expected:
                out[target] = {
                    "ok": False, "path": [target] + dialers,
                    "path_source": "kernel-mismatch",
                    "error": "内核 dialer-proxy 链是 %s，不是配置的 %s"
                             % (" → ".join([target] + dialers),
                                " → ".join([target] + expected)),
                    "kernel_dialer": dialers[0]}
            else:
                out[target] = {"ok": True, "path": [target] + dialers,
                               "path_source": "kernel", "error": "",
                               "kernel_dialer": dialers[0]}
        return out

    def _prune_missing_node_chains(self, names):
        """删掉已从来源里删除的目标节点链式配置（禁用节点保留为显式无效）。"""
        chains = getattr(self, "node_chains", None)
        if not isinstance(chains, dict) or not chains:
            return []
        known = set(names or ()) | set(getattr(self, "disabled_nodes", None) or ())
        removed = sorted(t for t in chains if t not in known)
        if not removed:
            return []
        new = {t: dict(v) for t, v in chains.items() if t in known}
        saved, _write = self._save_node_chains(new)
        if not saved:
            return []
        self.node_chains = new
        self.node_chain_state = None
        delays = getattr(self, "chain_delays", None)
        if isinstance(delays, dict):
            for t in removed:
                delays.pop(t, None)
        return removed

    def _clear_chain_measurements_for(self, nodes):
        """清掉指定节点（及链路径经过它们的节点）的旧链式测速证据。"""
        affected = set(str(n) for n in (nodes or ()) if str(n))
        if not affected:
            return
        try:
            states = self._chain_states()
        except Exception:  # noqa: BLE001 - 清理失败不该盖住主操作
            states = {}
        for target, st in states.items():
            if target in affected or affected & set(st.get("path") or []):
                affected.add(target)
        delays = getattr(self, "chain_delays", None)
        if isinstance(delays, dict):
            for target in affected:
                delays.pop(target, None)
        cache_obj = getattr(self, "cache", None)
        if cache_obj is not None and callable(getattr(cache_obj, "drop", None)):
            # 可见延迟以 last_delays 为底、cache 覆盖同名：只 pop last_delays 会让
            # cache 里的旧值在合并后复活，必须两边一起清。
            cache_obj.drop(affected)
        last_delays = getattr(self, "last_delays", None)
        if isinstance(last_delays, dict) and any(n in last_delays for n in affected):
            for n in affected:
                last_delays.pop(n, None)
            saver = getattr(self, "_save_last_delays", None)
            if callable(saver):
                try:
                    saver(dict(last_delays))
                except Exception as exc:  # noqa: BLE001 - 写盘失败已记 state_write
                    self.log("node chain clear last_delays failed: %s" % exc)

    def set_node_chain(self, node, via):
        """配置/修改/清除一个节点的链式，持久化并 reload；失败回滚。"""
        node = str(node or "").strip()
        via = str(via or "").strip()
        if not node:
            raise ValueError("缺少节点名（node）")
        with self._lock:
            inflight = getattr(self, "_measure_inflight", None)
            if inflight:
                raise PoolError("测速正在进行中，等这一轮结束再改链式配置")
            if not getattr(self, "runtime_ok", False):
                raise PoolError("运行时未就绪：先导入配置并等内核起来")
            names = list(getattr(self, "node_list", None) or [])
            off = set(getattr(self, "disabled_nodes", None) or ())
            active = set(names)
            if node in off:
                raise PoolError("目标节点已停用：%s" % node)
            if node not in active:
                raise PoolError("目标节点不在当前池里：%s" % node)
            old = {k: dict(v) for k, v in
                   (getattr(self, "node_chains", None) or {}).items()}
            if via:
                if via == node:
                    raise ValueError("目标和中转不能是同一个节点")
                if via in off:
                    raise PoolError("中转节点已停用：%s" % via)
                if via not in active:
                    raise PoolError("中转节点不在当前池里：%s" % via)
                explicit = self._explicit_proxy_names_from_source()
                if explicit is not None and (node not in explicit or via not in explicit):
                    bad = node if node not in explicit else via
                    raise PoolError(
                        "配置拒绝：节点 %s 由 proxy-providers 提供或来源里没有定义，"
                        "无法注入 dialer-proxy" % bad)
                new = dict(old)
                new[node] = {"via": via, "updated_ts": time.time()}
            else:
                new = {k: v for k, v in old.items() if k != node}
            if via:
                # 逐条校验候选配置里的所有链：成环、超 4 跳、链上节点缺失/禁用都拒绝。
                for target in new:
                    _path, err, kind = self._resolve_node_chain_path(
                        target, new, active, off, proxies=None)
                    if not err:
                        continue
                    if kind in ("cycle", "too_long"):
                        raise ValueError(err)
                    if kind == "missing" and "缺少" in err:
                        raise ValueError(err)
                    raise PoolError(err)
            try:
                old_states = self._chain_states()
            except Exception:  # noqa: BLE001
                old_states = {}
            affected = {node}
            for target, st in (old_states or {}).items():
                if node in set(st.get("path") or []) or target == node:
                    affected.add(target)
            saved, write = self._save_node_chains(new)
            if not saved:
                reason = (write or {}).get("reason") or "写盘失败"
                raise PoolError("链式配置没写进盘（%s）；已回滚，未改内存" % reason)
            prev_chains, prev_state = self.node_chains, self.node_chain_state
            self.node_chains = new
            self.node_chain_state = None
            self._clear_chain_measurements_for(affected)
            try:
                reload_res = self.reload()
            except Exception as exc:  # noqa: BLE001 - 重载失败必须回滚
                self.node_chains = prev_chains
                self.node_chain_state = prev_state
                self._save_node_chains(prev_chains)
                raise PoolError("链式配置已回滚：重载失败（%s）" % exc) from None
            self.node_chain_state = None
            chain = self._node_chain_row_info(node)
            return {
                "node": node, "via": via, "cleared": not bool(via),
                "chain": chain, "chains": self.node_chains_view(),
                "saved": True, "write": None, "reload": reload_res,
            }

    def _node_chain_row_info(self, name):
        """节点行里的链式字段；没配置返回 None。"""
        config = getattr(self, "node_chains", None)
        config = config if isinstance(config, dict) else {}
        states = self._chain_states()
        if name not in config and name not in states:
            return None
        st = states.get(name) or {}
        rec = config.get(name) or {}
        via = str(st.get("via") or
                  (rec.get("via") if isinstance(rec, dict) else rec) or "").strip()
        configured_path = list(st.get("path") or [])
        delays = getattr(self, "chain_delays", None)
        info = delays.get(name) if isinstance(delays, dict) else None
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

    def node_chains_view(self):
        config = getattr(self, "node_chains", None)
        config = config if isinstance(config, dict) else {}
        states = self._chain_states()
        names = sorted(set(config) | set(states))
        rows = []
        for name in names:
            row = self._node_chain_row_info(name)
            if row is not None:
                rows.append(row)
        effective = sum(1 for r in rows if r.get("effective"))
        return {"configured": len(rows), "effective": effective,
                "broken": len(rows) - effective, "chains": rows}

    def set_node_disabled(self, name, disabled):
        """Enable/disable one node and persist it.

        Returns the new state. Enabling a node only takes effect on the next
        reload (the runtime config must be rebuilt), so the caller decides
        whether to reload; the API layer reloads on change.
        """
        return self._apply_node_disabled(name, disabled)["disabled"]

    def set_node_disabled_with_report(self, name, disabled):
        """同 ``set_node_disabled``，但把「内存改了、盘没改成」的回执一起给。

        enable/disable 的既有语义保持不变：内存里的改动算数（用户要的就是它现在
        生效，调用方随后 reload）；写盘失败只说明它活不过重启，不再是静默的。
        """
        return self._apply_node_disabled(name, disabled)

    def _apply_node_disabled(self, name, disabled):
        name = str(name or "").strip()
        if not name:
            raise PoolError("节点名不能为空")
        # 只允许操作已知节点，避免把拼错的名字写进禁用表再触发一次无谓的重载。
        # node_list 为空时（还没成功 reload 过）无法校验，放行。
        known = set(getattr(self, "node_list", None) or []) | set(self.disabled_nodes)
        if known and name not in known:
            raise PoolError("未知节点: %s" % name)
        with self._lock:
            if disabled:
                self.disabled_nodes.add(name)
            else:
                self.disabled_nodes.discard(name)
            saved, write = self._save_disabled()
        return {"disabled": bool(disabled), "saved": saved, "write": write}

    def _load_ipq(self):
        data, _err = self._read_state_json(self._ipq_path)
        if not isinstance(data, dict):
            self.node_quality = {}
            return
        self.node_quality = data.get("nodes") if isinstance(data.get("nodes"), dict) else {}
        # 老 ipq.json 里的记录没有「这个分用了几个源」：字段本身还在（risk/pc_risk/
        # sfs_appears 各是一路源才写得出的），所以按同一套判据补标注，而不是留空
        # 让面板把 1/4 源的 100 当成全量的 100（item 115）。
        for rec in self.node_quality.values():
            if not isinstance(rec, dict):
                continue
            if isinstance(rec.get("score_parts"), int) and isinstance(rec.get("sources"), list):
                continue
            srcs = ipq_record_sources(rec)
            rec["score_parts"] = len(srcs)
            rec["sources"] = srcs
        ips = data.get("ips")
        if isinstance(ips, dict):
            self._ipq_cache["ips"] = ips
        nip = data.get("node_ip")
        if isinstance(nip, dict):
            self._ipq_cache["node_ip"] = nip

    def _save_ipq(self):
        return self._persist_state(
            self._ipq_path,
            lambda: self._write_state_json(self._ipq_path, {
                "nodes": self.node_quality,
                "ips": self._ipq_cache.get("ips", {}),
                "node_ip": self._ipq_cache.get("node_ip", {}),
            }, ensure_ascii=False),
            self.STATE_WRITE_CONSEQUENCE["ipq.json"])

    def _qscore(self, name):
        q = self.node_quality.get(name)
        if not q:
            return 60
        # 分数的新鲜度看「这条 IP 的情报是什么时候查的」（info_ts），不是「这一轮
        # 什么时候刷的」（ts）：48 小时内复用情报是省外部接口的设计，但复用来的分数
        # 和刚查的一模一样地参与选端口/选链，就等于拿两天前的结论当此刻的判断。
        # 旧记录没有 info_ts，退回 ts（那正是以前的语义）；字段在但为 None = 不知道，
        # 按「不可信」处理（宁可退回中性 60，也不替一条来路不明的分数担保）。
        stamp = q.get("info_ts", q.get("ts"))
        if not isinstance(stamp, (int, float)) or time.time() - float(stamp) > IPQ_TTL:
            return 60
        return int(q.get("score") or 60)

    def _exit_ip_timeout(self, node):
        """单次出口 IP 探测的超时：8s 下限、按已知节点延迟 3× 放宽、15s 封顶。"""
        delay = None
        delays = getattr(self, "last_delays", None)
        if isinstance(delays, dict):
            delay = delays.get(node)
        if isinstance(delay, int) and not isinstance(delay, bool) and delay > 0:
            return max(EXIT_IP_MIN_TIMEOUT_S,
                       min(EXIT_IP_MAX_TIMEOUT_S,
                           (float(delay) / 1000.0) * EXIT_IP_DELAY_FACTOR))
        return EXIT_IP_MIN_TIMEOUT_S

    def _exit_ip_via_port(self, port):
        """经共享探测口依次尝试固定出口 IP 端点，返回合法 IP 或 None。

        - 端点：``EXIT_IP_ENDPOINTS``（固定常量，HTTP/HTTPS 混合），单个失败/超时/
          非 IP/空回执就换下一个；回执必须过 ``looks_like_ip``，不把 HTML 当 IP。
        - 超时：单次尝试不低于 8s，按节点已知延迟 3× 放宽、封顶 15s（由
          ``_exit_ip_via_probe`` 写进上下文）。
        - 每节点上限：``IPQ_NODE_ATTEMPT_BUDGET_S``（约 16.5s，保证两次最短 8s 尝试）；
          同时受全局 ``IPQ_BUDGET_S`` 截止时刻约束，剩余不足 8s 不再发起新尝试。
        - 失败原因：写进 ``self._last_exit_probe`` 的 ``tried``（端点+错误类别）与
          ``reason``，由本轮汇总进 ``ipq_health.geo.node_failures``；不编造结果。
        """
        ctx = getattr(self, "_exit_probe_ctx", None)
        if not isinstance(ctx, dict):
            ctx = {}
        timeout = ctx.get("timeout")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
            timeout = EXIT_IP_MIN_TIMEOUT_S
        timeout = max(EXIT_IP_MIN_TIMEOUT_S,
                      min(EXIT_IP_MAX_TIMEOUT_S, float(timeout)))
        record = ctx.get("record") if isinstance(ctx.get("record"), dict) else None
        if record is None:
            record = {"node": "", "ts": time.time(), "timeout_s": timeout,
                      "tried": [], "reason": ""}
            self._last_exit_probe = record
        tried = record.get("tried")
        if not isinstance(tried, list):
            tried = record["tried"] = []
        deadline = ctx.get("deadline")
        if not isinstance(deadline, (int, float)) or isinstance(deadline, bool):
            deadline = time.time() + IPQ_NODE_ATTEMPT_BUDGET_S
        proxy = urllib.request.ProxyHandler({
            "http": "http://127.0.0.1:%d" % int(port),
            "https": "http://127.0.0.1:%d" % int(port),
        })
        try:
            opener = urllib.request.build_opener(proxy)
            opener.addheaders = [("User-Agent", "mihomo-pool")]
        except Exception as exc:  # noqa: BLE001 - 构建失败也是一次有原因的结果
            record["reason"] = ("出口 IP 探测失败：代理 opener 构建失败（%s）"
                                % ipq_error_reason(exc))
            return None
        last_err = ""
        for endpoint in EXIT_IP_ENDPOINTS:
            remaining = float(deadline) - time.time()
            if remaining < EXIT_IP_MIN_TIMEOUT_S:
                if not last_err:
                    last_err = "每节点探测总上限已用完（已尝试 %d 个端点）" % len(tried)
                break
            attempt_timeout = max(EXIT_IP_MIN_TIMEOUT_S,
                                  min(timeout, remaining))
            entry = {"endpoint": endpoint, "error": ""}
            try:
                req = urllib.request.Request(endpoint, method="GET")
                with opener.open(req, timeout=attempt_timeout) as resp:
                    text = resp.read().decode("utf-8", "replace").strip()
                if text and looks_like_ip(text):
                    return text
                entry["error"] = "回执不是 IP" if text else "回执为空"
                last_err = entry["error"]
            except Exception as exc:  # noqa: BLE001 - 单端点失败就换下一个
                entry["error"] = ipq_error_reason(exc)
                last_err = entry["error"]
            tried.append(entry)
        if tried:
            detail = "；".join("%s %s" % (t["endpoint"], t["error"]) for t in tried)
            reason = "出口 IP 探测失败：%s" % detail
        else:
            reason = "出口 IP 探测失败：%s" % (last_err or "没有可尝试的端点")
        record["reason"] = reason[:300]
        return None

    def _ipq_query(self, ips):
        """ip-api 批量（主源）：返回 ``(按 IP 的情报, 失败原因)``。

        这是四个源里唯一一次请求覆盖整批 IP 的源，以前也是唯一**没有** try/except
        的：它一抛错就把 ``check_ip_quality()`` 整个带走（连这一轮已经探到的出口 IP
        都不落盘），调用方只留下一行 traceback（item 115）。现在失败只作为一个原因
        返回，由调用方决定「继续用旧情报」还是「这一轮没有纯度」。
        """
        if not ips:
            return {}, None
        fields = "query,proxy,hosting,mobile,isp,as,country,city,lat,lon"
        try:
            req = urllib.request.Request(
                "http://ip-api.com/batch?fields=%s" % fields,
                data=json.dumps(ips).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                rows = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001 - 源失败是一种结果，不是本轮的终点
            return {}, ipq_error_reason(exc)
        if not isinstance(rows, list):
            return {}, "回执不是 JSON 数组"
        out = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            ip = str(row.get("query") or "")
            if ip:
                out[ip] = row
        return out, None

    def _ipq_query_ipapi(self, ip):
        """ipapi.is：返回 ``(数据, 失败原因)``。

        ``(None, None)`` = 问到了、但这个 IP 没有可用情报（例如 bogon）；那和
        「请求压根没成」是两件事，回执与面板要分得开。
        """
        try:
            key = str(self.settings.get("ipq_ipapi_key") or "").strip()
            url = "https://api.ipapi.is/?q=%s" % urllib.parse.quote(ip)
            if key:
                url += "&key=" + urllib.parse.quote(key)
            req = urllib.request.Request(url, headers={"User-Agent": "mihomo-pool"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if not isinstance(data, dict) or data.get("is_bogon"):
                return None, None
            return data, None
        except Exception as exc:  # noqa: BLE001
            return None, ipq_error_reason(exc)

    def _ipq_query_proxycheck(self, ip):
        """proxycheck.io：返回 ``(三字段, 失败原因)``（形状不变，只是多了原因）。"""
        try:
            req = urllib.request.Request(
                "https://proxycheck.io/v2/%s?vpn=1&asn=1&risk=1" % urllib.parse.quote(ip),
                headers={"User-Agent": "mihomo-pool"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if not isinstance(data, dict):
                return None, "回执不是 JSON 对象"
            # HTTP 200 也可能是「今天配额用完了」：那种响应没有这个 IP 的行，
            # 只有一句 status/message——照「没数据」返回会把限额当成「这个 IP 干净」。
            if str(data.get("status") or "").lower() in ("error", "denied"):
                return None, "接口回：%s" % (str(data.get("message") or data.get("status") or "")[:60] or "错误")
            row = data.get(ip)
            if not isinstance(row, dict):
                return None, None
            return {"type": str(row.get("type") or ""), "risk": row.get("risk"),
                    "isp": str(row.get("isp") or "")}, None
        except Exception as exc:  # noqa: BLE001
            return None, ipq_error_reason(exc)

    def _ipq_query_sfs(self, ip):
        """StopForumSpam：返回 ``(出现次数, 失败原因)``。"""
        try:
            req = urllib.request.Request(
                "https://api.stopforumspam.org/api?ip=%s&json" % urllib.parse.quote(ip),
                headers={"User-Agent": "mihomo-pool"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            row = data.get("ip") if isinstance(data, dict) else None
            if not isinstance(row, dict):
                return None, None
            appears = row.get("appears")
            return (int(appears) if isinstance(appears, (int, float)) else 0), None
        except Exception as exc:  # noqa: BLE001
            return None, ipq_error_reason(exc)

    def _exit_ip_via_probe(self, node):
        """把 HUB-PROBE 组切到目标节点，经共享探测口（仅 127.0.0.1）量出口 IP。

        无需独享端口；失败原因留在 ``self._last_exit_probe``，供本轮汇总进
        ``ipq_health.geo.node_failures``（切换探测组失败也单独记原因）。
        """
        timeout = self._exit_ip_timeout(node)
        now = time.time()
        deadline = now + IPQ_NODE_ATTEMPT_BUDGET_S
        global_deadline = getattr(self, "_ipq_probe_deadline", None)
        if (isinstance(global_deadline, (int, float))
                and not isinstance(global_deadline, bool)):
            deadline = min(deadline, float(global_deadline))
        rec = {"node": node, "ts": now, "timeout_s": timeout,
               "tried": [], "reason": ""}
        self._last_exit_probe = rec
        self._exit_probe_ctx = {"timeout": timeout, "deadline": deadline,
                                "record": rec}
        try:
            try:
                self.ctrl.select(GROUP_PROBE, node)
            except ControllerError as exc:
                rec["reason"] = ("出口 IP 探测失败：切换 HUB-PROBE 到节点失败（%s）"
                                 % (str(exc)[:60] or "控制器错误"))
                return None
            ip = self._exit_ip_via_port(self.ipq_port)
            if isinstance(ip, str) and ip.strip() and looks_like_ip(ip.strip()):
                return ip.strip()
            if ip:
                rec["reason"] = (rec["reason"]
                                 or "出口 IP 探测失败：回执不是有效 IP")
            elif not rec["reason"]:
                rec["reason"] = "出口 IP 探测失败：这一轮没有探到出口 IP"
            return None
        finally:
            self._exit_probe_ctx = None

    # ---------- ipq 健康：这条后台路失败时要有人说话（item 115） ----------
    def _ipq_health_state(self):
        """ipq 健康那份字典本体（缺了就补一个：``Pool.__new__`` 摆的用例池没有）。"""
        h = getattr(self, "ipq_health", None)
        if not isinstance(h, dict):
            h = {"last_run_ts": None, "last_ok_ts": None, "failures": 0,
                 "last_fail": {"ts": None, "reason": "", "source": ""},
                 "last_status": "none", "last_run": None, "last_skip": None,
                 "sources": {}}
            self.ipq_health = h
        return h

    def _geo_health_state(self, h=None):
        """节点出口 IP / 地理分析那份健康证据（与纯度开关解耦，item 206）。"""
        h = h if isinstance(h, dict) else self._ipq_health_state()
        g = h.get("geo")
        if not isinstance(g, dict):
            g = {"last_run_ts": None, "last_ok_ts": None, "failures": 0,
                 "last_fail": {"ts": None, "reason": "", "source": ""},
                 "last_status": "none", "last_run": None, "last_skip": None,
                 "node_failures": {}}
            h["geo"] = g
        return g

    def _ipq_note_skip(self, reason, purity_enabled=True):
        """一次「根本没跑」的运行（没有可测节点）：不记失败，只记为什么没跑。

        纯度关闭时这只是一次地理路径的 skip：只进 ``geo`` 账本，不动纯度顶层
        的 ``last_skip``（``ipq_enabled=0`` 不改纯度账本）。
        """
        h = self._ipq_health_state()
        ts = time.time()
        if purity_enabled:
            h["last_skip"] = {"ts": ts, "reason": reason}
        self._geo_health_state(h)["last_skip"] = {"ts": ts, "reason": reason}

    def _ipq_save(self):
        """写 ipq.json，返回值收敛成 ``(saved, write)``（用例池的桩可能什么都不返回）。"""
        res = self._save_ipq()
        if isinstance(res, tuple) and len(res) == 2:
            return bool(res[0]), res[1]
        return True, None

    def _ipq_note_run(self, rec):
        """把一轮的结果记进 ``ipq_health``：只有四个源全绿的一轮才清零连续失败。"""
        h = self._ipq_health_state()
        ts = rec["ts"]
        run = {
            "ts": ts, "status": rec["status"],
            "checked": rec["checked"], "candidates": rec["candidates"],
            "updated": rec["updated"], "probed": rec["probed"], "new": rec["new"],
            "ips_saved": rec["ips_saved"], "quality_updated": rec["quality_updated"],
            "skipped_budget": rec["skipped_budget"], "skipped_cap": rec["skipped_cap"],
            "reason": rec.get("reason") or "", "write": rec.get("write"),
        }
        if "geo_updated" in rec:
            run["geo_updated"] = rec["geo_updated"]
        # 纯度关闭时这一轮只跑地理：顶层是纯度账本（last_ok_ts/failures/last_run/
        # sources/skip…），一律原样保留，只记进 ``geo`` 账本。
        if rec.get("purity_enabled") is not False:
            h["last_run_ts"] = ts
            h["last_run"] = run
            h["sources"] = rec["sources"]
            h["last_status"] = rec["status"]
            h["skipped_budget"] = rec["skipped_budget"]
            h["skipped_cap"] = rec["skipped_cap"]
            # 真跑过一轮之后，旧的「没有可测节点」不再代表现状。
            h["last_skip"] = None
            if rec["status"] == "ok":
                h["failures"] = 0
                h["last_ok_ts"] = ts
            else:
                h["failures"] = int(h.get("failures") or 0) + 1
                h["last_fail"] = {"ts": ts, "reason": rec.get("reason") or "",
                                  "source": rec.get("source") or ""}
        # 地理路径与纯度同一次运行（或纯度关闭时只跑地理）都更新自己的账本。
        g = self._geo_health_state(h)
        g["last_run_ts"] = ts
        g["last_run"] = dict(run)
        g["sources"] = rec["sources"]
        g["last_status"] = rec["status"]
        g["skipped_budget"] = rec["skipped_budget"]
        g["skipped_cap"] = rec["skipped_cap"]
        g["last_skip"] = None
        if isinstance(rec.get("node_failures"), dict):
            g["node_failures"] = {
                str(name): dict(fail)
                for name, fail in rec["node_failures"].items()
                if isinstance(fail, dict)
            }
        else:
            g.setdefault("node_failures", {})
        if rec["status"] == "ok":
            g["failures"] = 0
            g["last_ok_ts"] = ts
        else:
            g["failures"] = int(g.get("failures") or 0) + 1
            g["last_fail"] = {"ts": ts, "reason": rec.get("reason") or "",
                              "source": rec.get("source") or ""}

    def _ipq_log_line(self, rec):
        """每次运行一行：成功 / 部分成功 / 失败 + 各源计数 + 被预算与上限截掉多少。

        以前这条路只有一句 ``ipq error: …`` 加四行 traceback；现在谁挂了、为什么挂
        是每个源自己的字段，源全挂也仍然只是一行。
        """
        counts = []
        for name in IPQ_SOURCES:
            s = rec["sources"].get(name) or {}
            if not s.get("asked"):
                continue
            counts.append("%s %d/%d%s" % (
                name, s.get("answered", 0), s.get("asked", 0),
                ("（%s）" % s.get("reason")) if s.get("reason") else ""))
        head = {"ok": "成功", "partial": "部分成功",
                "fail": "失败"}.get(rec["status"], rec["status"])
        if rec.get("purity_enabled") is False:
            msg = ("ipq 地理 %s（纯度关闭）：有延迟节点 %d 个；出口 IP 探到 %d；"
                   "查地理 %d 个 IP；更新位置 %d 个；"
                   "预算截掉 %d 个节点、上限截掉 %d 个 IP"
                   % (head, rec["candidates"], rec["probed"], rec["new"],
                      rec.get("geo_updated", rec["updated"]),
                      rec["skipped_budget"], rec["skipped_cap"]))
        else:
            msg = ("ipq %s：纯度 %d/%d 节点（这一轮更新 %d）；出口 IP 探到 %d；"
                   "查情报 %d 个 IP；预算截掉 %d 个节点、上限截掉 %d 个 IP"
                   % (head, rec["checked"], rec["candidates"], rec["updated"],
                      rec["probed"], rec["new"], rec["skipped_budget"], rec["skipped_cap"]))
        if counts:
            msg += "；源 " + "、".join(counts)
        if rec.get("reason"):
            msg += "；原因：%s" % rec["reason"]
        return msg

    def ipq_health_view(self):
        """``status.ipq_health``：出口 IP / 纯度是哪一刻刷的、后来失败了几次、为什么。

        与 ``core_health_view`` / ``auto_health_view`` 同一副骨架，三条约定：

        · 时点/年龄给不出就是 ``None``，绝不写 0（0 读起来是「刚刚」）；
        · ``enabled=false`` 是「关掉了」，不是「没有数据」；
        · ``has_data`` 说的是**有没有**纯度记录：重启后 ``last_run_ts`` 会是 None
          而记录还在（``ipq.json`` 落盘），那时面板该说「不知道是哪次刷的」，
          不是「还没有刷新过」。
        """
        h = self._ipq_health_state()
        last = h.get("last_run") if isinstance(h.get("last_run"), dict) else None
        run_ts = h.get("last_run_ts")
        ok_ts = h.get("last_ok_ts")
        fail = h.get("last_fail") if isinstance(h.get("last_fail"), dict) else {}
        fail_ts = fail.get("ts")
        skip = h.get("last_skip") if isinstance(h.get("last_skip"), dict) else None
        raw = h.get("sources") if isinstance(h.get("sources"), dict) else {}
        sources = {}
        for name in IPQ_SOURCES:
            rec = raw.get(name) if isinstance(raw.get(name), dict) else {}
            sources[name] = {
                # asked=0 = 这一轮没问过它（例如批量源挂了就不再打三个逐 IP 源）：
                # ok 是 None（不知道），不是「成功」。
                "ok": rec.get("ok"),
                "asked": int(rec.get("asked") or 0),
                "answered": int(rec.get("answered") or 0),
                "failed": int(rec.get("failed") or 0),
                "reason": str(rec.get("reason") or ""),
            }
        quality = self.node_quality if isinstance(getattr(self, "node_quality", None), dict) else {}
        g = self._geo_health_state(h)
        g_last = g.get("last_run") if isinstance(g.get("last_run"), dict) else None
        g_fail = g.get("last_fail") if isinstance(g.get("last_fail"), dict) else {}
        g_fail_ts = g_fail.get("ts")
        g_skip = g.get("last_skip") if isinstance(g.get("last_skip"), dict) else None
        g_failures_raw = (g.get("node_failures")
                          if isinstance(g.get("node_failures"), dict) else {})
        node_failures = {}
        for name, fail in sorted(g_failures_raw.items()):
            if not isinstance(fail, dict):
                continue
            fail_ts = fail.get("ts")
            if not isinstance(fail_ts, (int, float)) or isinstance(fail_ts, bool):
                fail_ts = None
            tried = []
            for item in (fail.get("tried") or []):
                if not isinstance(item, dict):
                    continue
                tried.append({
                    "endpoint": str(item.get("endpoint") or ""),
                    "error": str(item.get("error") or ""),
                })
            node_failures[str(name)] = {
                "ts": fail_ts,
                "age_s": self._age_since(fail_ts),
                "reason": str(fail.get("reason") or ""),
                "tried": tried,
            }
        return {
            "enabled": bool(int(self.settings.get("ipq_enabled") or 0)),
            # 出口 IP / 地理位置分析独立于纯度开关，始终开启（item 206）。
            "geo_enabled": True,
            "last_run_ts": run_ts if isinstance(run_ts, (int, float)) else None,
            "last_run_age_s": self._age_since(run_ts),
            "last_ok_ts": ok_ts if isinstance(ok_ts, (int, float)) else None,
            "last_ok_age_s": self._age_since(ok_ts),
            "failures": int(h.get("failures") or 0),
            "last_fail": {
                "ts": fail_ts if isinstance(fail_ts, (int, float)) else None,
                "age_s": self._age_since(fail_ts),
                "reason": str(fail.get("reason") or ""),
                "source": str(fail.get("source") or ""),
            },
            "last_status": str(h.get("last_status") or "none"),
            "last_run": last,
            "last_skip": ({"ts": skip.get("ts"),
                           "age_s": self._age_since(skip.get("ts")),
                           "reason": str(skip.get("reason") or "")} if skip else None),
            # 最近一轮被预算 / 上限截掉多少：正常运营里这两个数常常不是 0
            # （294 个节点 × 8 秒探测 vs 45 秒预算），它们不是失败，但要说出来。
            "skipped_budget": int((last or {}).get("skipped_budget") or 0),
            "skipped_cap": int((last or {}).get("skipped_cap") or 0),
            "sources": sources,
            "has_data": bool(quality),
            "quality_records": len(quality),
            # 面板「还有没有下一次」：auto_test_s=0 时只有手动测速才会重试，
            # 不许假装有个定时器（item 115 第 6 条）。
            "auto_test_s": int(self.settings.get("auto_test_s") or 0),
            "budget_s": IPQ_BUDGET_S,
            "max_ips": IPQ_MAX_IPS,
            "ttl_s": IPQ_TTL,
            "ip_ttl_s": NODE_IP_TTL,
            "geo": {
                "enabled": True,
                "last_run_ts": g.get("last_run_ts") if isinstance(g.get("last_run_ts"), (int, float)) else None,
                "last_run_age_s": self._age_since(g.get("last_run_ts")),
                "last_ok_ts": g.get("last_ok_ts") if isinstance(g.get("last_ok_ts"), (int, float)) else None,
                "last_ok_age_s": self._age_since(g.get("last_ok_ts")),
                "failures": int(g.get("failures") or 0),
                "last_fail": {
                    "ts": g_fail_ts if isinstance(g_fail_ts, (int, float)) else None,
                    "age_s": self._age_since(g_fail_ts),
                    "reason": str(g_fail.get("reason") or ""),
                    "source": str(g_fail.get("source") or ""),
                },
                "last_status": str(g.get("last_status") or "none"),
                "last_run": g_last,
                "last_skip": ({"ts": g_skip.get("ts"),
                               "age_s": self._age_since(g_skip.get("ts")),
                               "reason": str(g_skip.get("reason") or "")} if g_skip else None),
                "skipped_budget": int((g_last or {}).get("skipped_budget") or 0),
                "skipped_cap": int((g_last or {}).get("skipped_cap") or 0),
                "sources": g.get("sources") if isinstance(g.get("sources"), dict) else {},
                "has_data": bool(quality),
                "records": len(quality),
                "node_failures": node_failures,
                "ttl_s": IPQ_TTL,
                "ip_ttl_s": NODE_IP_TTL,
            },
        }

    def check_ip_quality(self, scope=None):
        """探测出口 IP 与纯度。

        探测本身按节点串行、每节点总尝试上限 16.5 秒（单端点 8–15 秒、多个固定
        端点回退）：294 个节点能把整个流程拖到十几分钟。
        全局锁**不能**罩住探测——否则这十几分钟里所有写接口（保存端口条目、改设置、
        启停节点）都在等同一把锁。2026-12-11 在干净实例上就是这样：保存一条端口
        条目 90 秒没有返回，而生产实例秒回（那边探测早已缓存）。
        现在只把「读状态 / 写结果」放在锁里，探测在锁外跑。

        回执（item 115）不再只是 ``checked/probed/new``：四个源各答了几个 IP、
        哪几个挂了 / 为什么、预算与上限各截掉多少、出口 IP 有没有落盘、纯度有没有
        更新，都在这里；``refresh_delays()`` 把它挂在回执的 ``ipq`` 上，
        ``status.ipq_health`` 是同一份证据的视图。

        源失败**不是**本轮的终点：批量源挂了就用 ``ips_cache`` 里 48 小时内的旧情报
        算分，这一轮探到的出口 IP 照样落盘；连兜底都出错也只记一次失败、留一行，
        不再把整轮测速带走。
        """
        guard = self._ipq_run_guard_obj()
        try:
            with guard:
                return self._check_ip_quality(scope=scope)
        except Exception as exc:  # noqa: BLE001 - 兜底要留证据，不许让调用方的 except 当唯一知情人
            return self._ipq_internal_failure(exc)

    def _ipq_internal_failure(self, exc):
        """内部 bug 的兜底：记一次失败、把已经探到的出口 IP 尽力落盘、留一行。"""
        now = time.time()
        reason = "%s: %s" % (type(exc).__name__, (str(exc) or "没有说明")[:120])
        saved, write = False, None
        try:
            with self._lock:
                saved, write = self._ipq_save()
        except Exception:  # noqa: BLE001 - 兜底里再抛就真的只剩日志了
            saved = False
        rec = {
            "ts": now, "enabled": bool(int(self.settings.get("ipq_enabled") or 0)),
            "purity_enabled": bool(int(self.settings.get("ipq_enabled") or 0)),
            "geo_enabled": True, "status": "fail", "candidates": 0,
            "checked": 0, "updated": 0, "probed": 0, "new": 0,
            "geo_updated": 0,
            "skipped_budget": 0, "skipped_cap": 0, "sources": {},
            "ips_saved": saved, "quality_updated": False,
            "reason": reason, "source": "内部错误", "write": write,
        }
        try:
            with self._lock:
                self._ipq_note_run(rec)
        except Exception:  # noqa: BLE001
            pass
        h = self._ipq_health_state()
        fails = (h if rec.get("purity_enabled") else self._geo_health_state(h)).get("failures") or 0
        self.log("ipq 失败（内部错误，连续 %d 次）：%s" % (int(fails), reason))
        rec.pop("ts", None)
        return rec

    def _check_ip_quality(self, scope=None):
        """探测出口 IP、地理位置，并在 ``ipq_enabled=1`` 时算四源纯度。

        item 206 起把两条路解耦：

        · **出口 IP / 地理 / 经纬度**：始终运行（与纯度开关无关），只看
          ``node_list`` 里 ``last_delays`` 为整数的节点；同一出口 IP 多节点共用
          ``ips[ip]`` 一份情报，节点→IP 6h（``NODE_IP_TTL``）、IP 情报 48h
          （``IPQ_TTL``）内不重复外呼；复用旧 IP/旧情报不把 ``ip_ts``/``info_ts``
          写成现在；失败/超时/预算/上限/零结果不编造、保留同 IP 旧情报，原因进
          ``ipq_health.geo`` 与最近一次运行摘要。
        · **四源纯度评分**：只在 ``ipq_enabled=1`` 时执行（ip-api + ipapi.is +
          proxycheck + StopForumSpam）；``ipq_score()`` 口径/权重/源集合一字不改。
          ``ipq_enabled=0`` 时只查 ip-api 批量取地理，不调用另外三个源、不算不写
          纯度分（同 IP 旧纯度字段原样保留）。

        探测本身仍按节点串行、每节点尝试受 16.5 秒上限与全局 45 秒预算约束，
        锁不罩探测；只把读状态/写结果放锁里。
        """
        try:
            return self._check_ip_quality_impl(scope=scope)
        except Exception as exc:  # noqa: BLE001 - 兜底要留证据，不许让调用方的 except 当唯一知情人
            return self._ipq_internal_failure(exc)

    def _check_ip_quality_impl(self, scope=None):
        with self._lock:
            purity_enabled = bool(int(self.settings.get("ipq_enabled") or 0))
            ips_cache = self._ipq_cache.setdefault("ips", {})
            node_ip_cache = self._ipq_cache.setdefault("node_ip", {})
            now = time.time()
            live_nodes = list(getattr(self, "node_list", None) or [])
            live = set(live_nodes)
            # 已删节点不残留：node_quality / node_ip 只保留当前 node_list 的节点。
            quality_all = self.node_quality if isinstance(self.node_quality, dict) else {}
            pruned_quality = {k: v for k, v in quality_all.items() if k in live}
            pruned_node_ip = {k: v for k, v in node_ip_cache.items() if k in live}
            pruned = (len(pruned_quality) != len(quality_all)
                      or len(pruned_node_ip) != len(node_ip_cache))
            if pruned:
                self.node_quality = pruned_quality
                node_ip_cache = pruned_node_ip
                self._ipq_cache["node_ip"] = node_ip_cache
            scope_names = None
            if scope is not None:
                scope_names = {str(n) for n in scope if str(n)}
                # 新增节点即便暂无延迟也要分析；只分析 scope 内仍在合并池的节点。
                candidates = [n for n in live_nodes if n in scope_names]
            else:
                candidates = [n for n in live_nodes
                              if isinstance(self.last_delays.get(n), int)]
            node_ip = {}
            todo = []
            for node in candidates:
                ent = node_ip_cache.get(node)
                if (isinstance(ent, dict) and isinstance(ent.get("ip"), str)
                        and now - float(ent.get("ts") or 0) <= NODE_IP_TTL):
                    node_ip[node] = ent["ip"]
                else:
                    todo.append(node)
            quality_before = dict(self.node_quality or {})

        if not candidates:
            if scope_names is not None:
                reason = "这一轮没有需要分析的新增节点（不在合并池或已停用）"
            else:
                reason = "这一轮没有测出延迟的节点（没有可测的出口 IP）"
            saved, write = False, None
            with self._lock:
                if pruned:
                    saved, write = self._ipq_save()
                self._ipq_note_skip(reason, purity_enabled)
            return {"checked": 0, "enabled": purity_enabled, "geo_enabled": True,
                    "status": "skip", "skipped": "no_nodes", "reason": reason,
                    "ips_saved": bool(saved), "write": write}

        # 锁外探测：这段时间其它请求能正常进来。
        probed = 0
        probed_map = {}
        attempted = 0
        tested_failures = {}
        deadline = time.time() + IPQ_BUDGET_S
        self._ipq_probe_deadline = deadline
        try:
            for node in todo:
                # 剩余预算连一次最短尝试（8s）都不够：不启动新节点，按 skipped_budget 如实记。
                if deadline - time.time() < EXIT_IP_MIN_TIMEOUT_S:
                    break
                attempted += 1
                started = time.time()
                self._last_exit_probe = {
                    "node": node, "ts": started, "timeout_s": EXIT_IP_MIN_TIMEOUT_S,
                    "tried": [],
                    "reason": "出口 IP 探测失败：这一轮没有探到出口 IP",
                }
                ip = self._exit_ip_via_probe(node)
                if (isinstance(ip, str) and ip.strip()
                        and looks_like_ip(ip.strip())):
                    probed += 1
                    probed_map[node] = ip.strip()
                    continue
                rec_probe = getattr(self, "_last_exit_probe", None)
                if (not isinstance(rec_probe, dict)
                        or rec_probe.get("node") != node):
                    rec_probe = {
                        "node": node, "ts": started, "tried": [],
                        "reason": "出口 IP 探测失败：这一轮没有探到出口 IP",
                    }
                tried = []
                for item in (rec_probe.get("tried") or []):
                    if not isinstance(item, dict):
                        continue
                    tried.append({
                        "endpoint": str(item.get("endpoint") or ""),
                        "error": str(item.get("error") or ""),
                    })
                reason_probe = (str(rec_probe.get("reason") or "").strip()
                                or "出口 IP 探测失败：这一轮没有探到出口 IP")
                fail_ts = rec_probe.get("ts")
                if not isinstance(fail_ts, (int, float)) or isinstance(fail_ts, bool):
                    fail_ts = started
                tested_failures[node] = {
                    "ts": fail_ts,
                    "reason": reason_probe[:300],
                    "tried": tried[:len(EXIT_IP_ENDPOINTS)],
                }
        finally:
            self._ipq_probe_deadline = None
            self._exit_probe_ctx = None
        # 被时间预算截掉、这一轮根本没轮到探测的节点数（不是「探了没探到」）。
        skipped_budget = max(0, len(todo) - attempted)

        with self._lock:
            for node, ip in probed_map.items():
                node_ip[node] = ip
                node_ip_cache[node] = {"ip": ip, "ts": now}
            uniq = sorted(set(node_ip.values()))
            stale = set()
            for ip in uniq:
                ent = ips_cache.get(ip)
                if purity_enabled:
                    ts = ent.get("ts") if isinstance(ent, dict) else None
                    if (not isinstance(ent, dict)
                            or not isinstance(ts, (int, float))
                            or isinstance(ts, bool)
                            or now - float(ts) > IPQ_TTL):
                        stale.add(ip)
                geo_stamp = ipq_info_geo_ts(ent) if isinstance(ent, dict) else None
                if (geo_stamp is None or now - geo_stamp > IPQ_TTL
                        or not ipq_geo_complete(ent)):
                    stale.add(ip)
            stale = sorted(stale)
            pending = stale[:IPQ_MAX_IPS]
            # 被 IPQ_MAX_IPS 截掉的 IP 数（截断之后的 len(pending) 读不出这件事）。
            skipped_cap = max(0, len(stale) - len(pending))
            known_ips = {ip: dict(ips_cache[ip]) for ip in uniq
                         if isinstance(ips_cache.get(ip), dict)}

        # 锁外查 IP 情报：每个 IP 要打外部接口（各 8-15 秒超时），
        # 放在锁里就等于把整个面板的写接口按秒计地堵住。
        # 四个源分开记账：任何一个挂了都只进这一次的回执，不许把整轮带走。
        sources = {name: {"ok": None, "asked": 0, "answered": 0, "failed": 0, "reason": ""}
                   for name in IPQ_SOURCES}

        def note_source(name, answered, reason):
            rec = sources[name]
            rec["asked"] += 1
            if reason:
                rec["failed"] += 1
                if not rec["reason"]:
                    rec["reason"] = reason
            elif answered:
                rec["answered"] += 1

        infos, batch_err = self._ipq_query(pending) if pending else ({}, None)
        if pending:
            sources["ip-api"].update({
                "asked": len(pending),
                "answered": len(infos),
                "failed": 0 if batch_err is None else len(pending),
                "reason": batch_err or "",
                "ok": batch_err is None,
            })
        fetched = {}
        reused = []
        empty_pending = []
        if purity_enabled:
            if batch_err is not None:
                # 批量源是整轮的主源：它挂了就不再拿三个逐 IP 源硬撞（只会再拿回一串
                # 超时），改用 ips_cache 里 48 小时内的旧情报算分——出口 IP 这一轮照样
                # 落盘，只是纯度沿用旧情报（item 115 第 2、4 条）。
                known_ips = {}
                for ip in uniq:
                    ent = ips_cache.get(ip)
                    if isinstance(ent, dict) and now - float(ent.get("ts") or 0) <= IPQ_TTL:
                        known_ips[ip] = dict(ent)
                        reused.append(ip)
            else:
                for ip in pending:
                    info = dict(infos.get(ip) or {})
                    extra, err = self._ipq_query_ipapi(ip)
                    note_source("ipapi.is", bool(extra), err)
                    if extra:
                        info["risk_score"] = int(extra["risk_score"]) if isinstance(extra.get("risk_score"), (int, float)) else None
                        if info.get("risk_score") is None:
                            info.pop("risk_score")
                        for src_key, dst in (
                            ("is_datacenter", "is_datacenter"),
                            ("is_vpn", "is_vpn"),
                            ("is_proxy", "is_proxy_ipapi"),
                            ("is_tor", "is_tor"),
                            ("is_abuser", "is_abuser"),
                        ):
                            if extra.get(src_key):
                                info[dst] = True
                        if isinstance(extra.get("company"), dict):
                            info["company"] = str(extra["company"].get("name") or "")[:60]
                        elif isinstance(extra.get("company"), str) and extra["company"]:
                            info["company"] = extra["company"][:60]
                        if isinstance(extra.get("asn"), dict):
                            info["asn_org"] = str(extra["asn"].get("org") or "")[:60]
                        elif isinstance(extra.get("asn"), str) and extra["asn"]:
                            info["asn_org"] = extra["asn"][:60]
                    pc, err = self._ipq_query_proxycheck(ip)
                    note_source("proxycheck", bool(pc), err)
                    if pc:
                        info["pc_risk"] = int(pc["risk"]) if isinstance(pc.get("risk"), (int, float)) else None
                        if info.get("pc_risk") is None:
                            info.pop("pc_risk")
                        if pc.get("type"):
                            info["pc_type"] = str(pc["type"])[:20]
                        if pc.get("isp") and not info.get("isp"):
                            info["isp"] = str(pc["isp"])[:60]
                    sfs, err = self._ipq_query_sfs(ip)
                    note_source("stopforumspam", sfs is not None, err)
                    if sfs is not None:
                        info["sfs_appears"] = int(sfs)
                    if info.get("query") or info:
                        info["query"] = ip
                        info["ts"] = now
                        info["geo_ts"] = now
                        fetched[ip] = info
                    else:
                        empty_pending.append(ip)
        else:
            # 纯度关掉：只用 ip-api 批量拿出口 IP 的位置，不碰另外三个源、不算纯度分。
            if batch_err is None:
                for ip in pending:
                    row = infos.get(ip)
                    if not isinstance(row, dict) or not any(
                            row.get(k) not in (None, "") for k in IPQ_GEO_KEYS):
                        empty_pending.append(ip)
                        continue
                    old = dict(ips_cache.get(ip) or {})
                    for key in IPQ_GEO_KEYS:
                        if key in row and row.get(key) not in (None, ""):
                            old[key] = row.get(key)
                    old["query"] = ip
                    old["geo_ts"] = now
                    # 纯地理查询不刷新纯度情报时刻 ts：后续打开纯度开关时仍会补查三源。
                    if "ts" not in old:
                        old["ts"] = None
                    fetched[ip] = old
        for name, rec in sources.items():
            # 一轮里没被问过的源是「不知道」，不是「成功」。
            rec["ok"] = (rec["failed"] == 0) if rec["asked"] else None

        with self._lock:
            for ip, info in fetched.items():
                ips_cache[ip] = info
            known_ips.update(fetched)
            fresh = {}
            candidates_set = set(candidates)
            # 无延迟节点不分析，但盘上已有它的旧记录就留着（不清空旧情报）。
            for name in live_nodes:
                if name not in candidates_set:
                    old = quality_before.get(name)
                    if isinstance(old, dict):
                        fresh[name] = dict(old)
            updated = 0
            geo_updated = 0
            for node in candidates:
                ip = node_ip.get(node)
                old = quality_before.get(node)
                if purity_enabled:
                    info = known_ips.get(ip) if ip else None
                    if not isinstance(info, dict) or not info.get("query"):
                        # 这一轮拿不到情报：同一条出口 IP 上有上一次的记录就沿用，不清空
                        # ——「纯度没更新」要能从上一次的 info_ts 看出来，而不是变成「没有」。
                        if isinstance(old, dict) and (ip is None or old.get("ip") == ip):
                            fresh[node] = dict(old)
                        continue
                    score, kind = ipq_score(info)
                    # 三个时刻别混成一个（2026-12-13）：出口 IP 是这一轮探到的、还是
                    # node_ip_cache 里 6 小时内的旧值？纯度/ASN/风险是刚查的、还是
                    # ips_cache 里 48 小时内的旧情报？以前每条记录一律写 ts=now，
                    # 于是「复用 5 小时前的 IP」「用两天前的情报」和「刚探的」在节点页
                    # 上长得一模一样——面板显示 出口 IP 1.2.3.4 · 纯度 92 时，看的人
                    # 无从知道这两个数是不是此刻的。ts 保留为「这一轮什么时候刷的」，
                    # 另外两个字段才是「这两个数各自是什么时候量的」。
                    ip_ent = node_ip_cache.get(node) or {}
                    ip_ts = ip_ent.get("ts") if ip_ent.get("ip") == ip else None
                    info_ts = info.get("ts")
                    # 这个分用了几个源：与 ipq_score() 同一次 parts 计算，算法不动
                    # （item 115 第 3 条）——1 个源算出的 100 从此带着「1/4 源」出行。
                    score_sources = ipq_score_sources(info)
                    updated += 1
                    geo_updated += 1
                    fresh[node] = {
                        "ip": ip,
                        "score": score,
                        "score_parts": len(score_sources),
                        "sources": score_sources,
                        "kind": kind,
                        "isp": str(info.get("isp") or info.get("company") or info.get("asn_org") or "")[:60],
                        "as": str(info.get("as") or "")[:40],
                        "country": str(info.get("country") or ""),
                        "city": str(info.get("city") or "")[:40],
                        "lat": _num_or_none(info.get("lat")),
                        "lon": _num_or_none(info.get("lon")),
                        "proxy": bool(info.get("proxy") or info.get("is_proxy_ipapis") or info.get("is_vpn") or info.get("is_tor")),
                        "hosting": bool(info.get("hosting") or info.get("is_datacenter")),
                        "mobile": bool(info.get("mobile")),
                        "risk": info.get("risk_score"),
                        "risk_label": ipq_risk_label(info.get("risk_score")),
                        "pc_risk": info.get("pc_risk"),
                        "pc_type": info.get("pc_type"),
                        "sfs_appears": info.get("sfs_appears"),
                        "kw": ipq_asn_kw(info),
                        "ts": now,
                        "ip_ts": ip_ts if isinstance(ip_ts, (int, float)) else None,
                        "info_ts": info_ts if isinstance(info_ts, (int, float)) else None,
                    }
                    continue

                # 纯度关闭：只写出口 IP / 地理 / 经纬度；同 IP 的旧纯度记录原样保留。
                if ip is None:
                    if isinstance(old, dict):
                        fresh[node] = dict(old)
                    continue
                geo_info = known_ips.get(ip)
                lat = _num_or_none(geo_info.get("lat")) if isinstance(geo_info, dict) else None
                lon = _num_or_none(geo_info.get("lon")) if isinstance(geo_info, dict) else None
                country = str(geo_info.get("country") or "") if isinstance(geo_info, dict) else ""
                city = str(geo_info.get("city") or "")[:40] if isinstance(geo_info, dict) else ""
                if not (country or city or (lat is not None and lon is not None)):
                    if isinstance(old, dict) and old.get("ip") == ip:
                        fresh[node] = dict(old)
                    continue
                base = dict(old) if (isinstance(old, dict) and old.get("ip") == ip) else {}
                rec = dict(base)
                ip_ent = node_ip_cache.get(node) or {}
                # 旧纯度记录的新鲜度不能被地理刷新刷新：_qscore 按 info_ts（旧记录
                # 缺字段时退回 ts）判断分数过没过期，地理只更新位置，不动纯度分。
                if _num_or_none(base.get("score")) is not None:
                    info_ts = _num_or_none(base.get("info_ts", base.get("ts")))
                else:
                    info_ts = ipq_info_geo_ts(geo_info)
                rec.update({
                    "ip": ip,
                    "country": country,
                    "city": city,
                    "lat": lat,
                    "lon": lon,
                    "isp": str(geo_info.get("isp") or geo_info.get("company") or geo_info.get("asn_org") or "")[:60],
                    "as": str(geo_info.get("as") or "")[:40],
                    "proxy": bool(geo_info.get("proxy") or geo_info.get("is_proxy_ipapis") or geo_info.get("is_vpn") or geo_info.get("is_tor")),
                    "hosting": bool(geo_info.get("hosting") or geo_info.get("is_datacenter")),
                    "mobile": bool(geo_info.get("mobile")),
                    "ts": now,
                    "ip_ts": (ip_ent.get("ts") if ip_ent.get("ip") == ip
                              and isinstance(ip_ent.get("ts"), (int, float)) else None),
                    "info_ts": info_ts,
                })
                if _num_or_none(rec.get("score")) is None:
                    rec.update({"score": None, "kind": "", "score_parts": 0,
                                "sources": []})
                fresh[node] = rec
                updated += 1
                geo_updated += 1
            # 已删/无延迟节点不残留；失败时同 IP 旧记录已在上面原样留入 fresh。
            prev_failures = self._geo_health_state().get("node_failures")
            prev_failures = prev_failures if isinstance(prev_failures, dict) else {}
            node_failures = {}
            for name, fail in prev_failures.items():
                if (name in candidates_set and not node_ip.get(name)
                        and name not in probed_map
                        and name not in tested_failures
                        and isinstance(fail, dict)):
                    node_failures[name] = dict(fail)
            node_failures.update(tested_failures)
            self.node_quality = fresh
            changed = bool(fresh or probed_map or fetched or pruned)
            saved, write = False, None
            if changed:
                def _cache_stamp(ent):
                    vals = [v for v in (
                        _num_or_none(ent.get("ts")),
                        _num_or_none(ent.get("geo_ts")),
                    ) if v is not None]
                    return max(vals) if vals else 0.0
                self._ipq_cache["ips"] = {
                    k: v for k, v in ips_cache.items()
                    if now - _cache_stamp(v) <= IPQ_TTL * 7}
                self._ipq_cache["node_ip"] = {
                    k: v for k, v in node_ip_cache.items()
                    if now - float(v.get("ts") or 0) <= NODE_IP_TTL * 4}
                saved, write = self._ipq_save()
            failed = [(name, sources[name]["reason"] or "失败")
                      for name in IPQ_SOURCES if sources[name]["failed"]]
            if purity_enabled:
                if updated == 0:
                    status = "fail"
                    bits = []
                    if batch_err is not None:
                        bits.append("ip-api 批量失败：%s" % batch_err)
                        bits.append("没有 48 小时内的旧情报可复用")
                    elif not node_ip:
                        bits.append("这一轮没有探到任何节点的出口 IP")
                    for name, why in failed:
                        if name != "ip-api":
                            bits.append("%s %s" % (name, why))
                    reason = "；".join(bits) or "这一轮没有拿到任何 IP 情报"
                    source = "ip-api" if batch_err is not None else (failed[0][0] if failed else "探测")
                elif batch_err is not None:
                    status = "partial"
                    reason = ("ip-api 批量失败：%s；沿用 %d 个 IP 的 48 小时内旧情报"
                              % (batch_err, len(reused)))
                    source = "ip-api"
                elif failed:
                    status = "partial"
                    reason = "、".join("%s %s" % (name, why) for name, why in failed)
                    source = failed[0][0]
                else:
                    status, reason, source = "ok", "", ""
            else:
                missing_ip = [n for n in candidates if not node_ip.get(n)]
                if missing_ip:
                    attempted_set = set(todo[:attempted])
                    failed_attempted = [n for n in missing_ip
                                        if n in attempted_set]
                    bits = []
                    if failed_attempted:
                        bits.append("这一轮没有探到 %d 个节点的出口 IP"
                                    % len(failed_attempted))
                    if skipped_budget:
                        bits.append("另有 %d 个节点因时间预算这一轮没轮到"
                                    % skipped_budget)
                    if not bits:
                        bits.append("这一轮没有探到 %d 个节点的出口 IP"
                                    % len(missing_ip))
                    reason = "；".join(bits)
                    status = "fail" if geo_updated == 0 else "partial"
                    source = "探测"
                elif batch_err is not None:
                    if geo_updated == 0:
                        status = "fail"
                        reason = ("ip-api 批量失败：%s；没有可沿用的旧地理情报"
                                  % batch_err)
                    else:
                        status = "partial"
                        reason = "ip-api 批量失败：%s；沿用旧地理情报" % batch_err
                    source = "ip-api"
                elif empty_pending:
                    if geo_updated == 0:
                        status = "fail"
                        reason = "ip-api 没有返回任何 IP 的地理情报"
                    else:
                        status = "partial"
                        reason = "ip-api 没有返回 %d 个 IP 的地理情报" % len(empty_pending)
                    source = "ip-api"
                elif failed:
                    status = "partial"
                    reason = "、".join("%s %s" % (name, why) for name, why in failed)
                    source = failed[0][0]
                else:
                    status, reason, source = "ok", "", ""
            rec = {
                "ts": now, "enabled": purity_enabled,
                "purity_enabled": purity_enabled, "geo_enabled": True,
                "status": status,
                "candidates": len(candidates),
                "checked": len(fresh),
                "updated": updated, "geo_updated": geo_updated,
                "probed": probed, "new": len(pending),
                "skipped_budget": skipped_budget, "skipped_cap": skipped_cap,
                "sources": sources,
                "ips_saved": bool(saved and (probed_map or fetched or pruned)),
                "quality_updated": bool(purity_enabled and updated > 0),
                "reason": reason, "source": source, "write": write,
                "node_failures": node_failures,
            }
            self._ipq_note_run(rec)
            self.log(self._ipq_log_line(rec))
            return rec

    def _eff_score(self, name):
        """综合分 = 纯度 − min(50, 延迟ms/20) − 代理类型 8：快而干净的节点优先拿端口/固定出口。"""
        score = self._qscore(name)
        delay = self.last_delays.get(name)
        if isinstance(delay, int):
            score -= min(50, delay // 20)
        q = self.node_quality.get(name)
        if q and q.get("kind") == "代理":
            score -= 8
        return score

    def _qkey(self, name):
        delay = self.last_delays.get(name)
        return (-self._eff_score(name), delay if isinstance(delay, int) else 9999)

    def _load_secret(self):
        if os.path.exists(self.secret_path):
            try:
                with open(self.secret_path, "r", encoding="utf-8") as fh:
                    secret = fh.read().strip()
            except OSError as exc:
                secret = ""
                self._keep_broken_state_file(self.secret_path, exc)
            if secret:
                return secret
            if not any(e.get("file") == os.path.basename(self.secret_path)
                       for e in self.state_errors):
                # 文件在、内容空：写到一半被 kill 的典型形状。这里换新密钥是必须的
                # （空密钥等于控制口不设防），但必须说出来——不然「内核连不上控制口」
                # 会被当成内核挂了，重启还是同一个谜。
                self._keep_broken_state_file(
                    self.secret_path, ValueError("文件在但内容为空"))
        secret = hashlib.md5(os.urandom(32)).hexdigest()
        self._write_state_text(self.secret_path, secret)
        return secret

    def _load_local(self, mixed_port, vless_port, cfws_port):
        data = {
            "uuid": str(uuid.uuid4()),
            "path": "/ws-" + secrets.token_hex(4),
            "mixed_port": int(mixed_port),
            "vless_port": int(vless_port),
            "cfws_port": int(cfws_port),
            "cf_base": "",
        }
        stored, err = self._read_state_json(self.local_path)
        if err is None and isinstance(stored, dict) and stored.get("uuid") and stored.get("path"):
            data["uuid"] = stored["uuid"]
            data["path"] = stored["path"]
            data["cf_base"] = str(stored.get("cf_base") or "")
        # 存的身份读不出来时，这里会写下一套新身份。以前这等于**悄悄换掉**别人
        # 客户端里已经粘好的地址；现在原文件已经被挪到 .broken-<ts>，而丢了什么
        # 由 state_errors 说出来（面板顶部横幅）。
        self._write_state_json(self.local_path, data, ensure_ascii=False, indent=2)
        return data

    def learn_cf_base(self, host):
        host = str(host or "").strip().lower().split(":", 1)[0]
        if not host or host.replace(".", "").isdigit() or host == "localhost":
            return False
        first, _, rest = host.partition(".")
        segments = first.split("-")
        port_part = segments[0]
        if not port_part.isdigit() or not all(s.isalnum() for s in segments[1:]) or not rest:
            return False
        base = ".".join(segments[1:] + [rest])
        if self.local.get("cf_base") == base:
            return False
        self.local["cf_base"] = base
        saved, _write = self._persist_state(
            self.local_path,
            lambda: self._write_state_json(self.local_path, self.local,
                                           ensure_ascii=False, indent=2),
            self.STATE_WRITE_CONSEQUENCE["local.json"])
        self.log("learned cf domain base: %s%s"
                 % (base, "" if saved else "（没写进盘，重启后会重新学）"))
        return True

    def cf_domain(self):
        base = self.local.get("cf_base") or ""
        return "%s-%s" % (self.local["cfws_port"], base) if base else ""

    def node_display_name(self, public_ip=""):
        name = str(self.settings.get("node_name") or "").strip()
        return name or (public_ip or "vps")

    def _singbox_config(self):
        """CF WebSocket 隧道：只保留一个「本机 DIRECT」入口。

        以前还有三条桥（CF-固定/轮换/分配）分别转发到 7890/7891/7892；共享出口
        退场后它们没有终点了，一并删掉——留着一个必然连不上的节点比删掉更糟。
        """
        inbounds = [
            {
                "type": "vmess",
                "tag": "cfws-in",
                "listen": "::",
                "listen_port": int(self.local["cfws_port"]),
                "users": [{"uuid": self.local["uuid"], "alterId": 0}],
                "transport": {"type": "ws", "path": self.local["path"]},
            }
        ]
        outbounds = [{"type": "direct", "tag": "direct"}]
        return {"log": {"level": "warn", "timestamp": True}, "inbounds": inbounds, "outbounds": outbounds}

    def ensure_singbox(self):
        if self.singbox_proc and self.singbox_proc.poll() is None:
            return
        if not os.path.exists(self.singbox_bin):
            self.log("sing-box not found, cf-ws node disabled")
            return
        cfg_path = os.path.join(self.runtime_dir, "sing-box-config.json")
        self._write_state_json(cfg_path, self._singbox_config(), ensure_ascii=False, indent=2)
        log_fh = open(os.path.join(self.runtime_dir, "sing-box.log"), "ab")
        try:
            self.singbox_proc = subprocess.Popen(
                [self.singbox_bin, "run", "-c", cfg_path],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_fh.close()
        time.sleep(1)
        if self.singbox_proc.poll() is not None:
            tail = self._file_tail(os.path.join(self.runtime_dir, "sing-box.log"))
            self.singbox_proc = None
            raise ControllerError("sing-box 启动即退出: %s" % tail)
        self.log("sing-box started pid=%d cfws_port=%s" % (self.singbox_proc.pid, self.local["cfws_port"]))

    def stop_singbox(self):
        proc = self.singbox_proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.singbox_proc = None

    def _file_tail(self, path, n=800):
        try:
            with open(path, "rb") as fh:
                return fh.read()[-n:].decode("utf-8", "replace").replace("\n", " | ")
        except OSError:
            return ""

    def _local_listeners(self):
        return [
            {"name": "HUB-IN-LOCAL", "type": "mixed", "port": int(self.local["mixed_port"]), "proxy": "DIRECT"},
            {
                "name": "HUB-IN-LOCAL-VMESS",
                "type": "vmess",
                "port": int(self.local["vless_port"]),
                "proxy": "DIRECT",
                "udp": True,
                "users": [{"username": "local", "uuid": self.local["uuid"], "alterId": 0, "cipher": "auto"}],
            },
        ]

    # 「本地节点」页是把地址递给别人的地方：可复制的 vmess 链接、下载的订阅、合并
    # 订阅。这些东西一离开面板，用户就再也看不到「这个口现在有没有人在听」——所以
    # 每个节点先回答那个问题，答不出就不给地址，把原因写在原地。
    LOCAL_CF_NO_DOMAIN = ("CF 域名还没学习到：用平台域名访问过面板才会学（用 IP 访问学"
                          "不到），没有它就没有 CF 通道")
    LOCAL_CF_BOX_MISSING = "sing-box 没装（镜像里 .dockerignore 把 bin 排除了），%d 上从来没有 listener"
    LOCAL_CF_BOX_DOWN = "sing-box 没在运行，%d 上没有 listener"
    LOCAL_CF_PORT_CLOSED = "sing-box 进程在，但 %d 连不上"
    LOCAL_IP_UNKNOWN = "还没探到本机公网 IP（api.ipify.org 等源都没返回）"

    @staticmethod
    def port_listening(port, timeout=0.5):
        """去那个口上问一句「有没有人在听」。

        只做 TCP 连接：连上 = 有人在听，拒绝/超时 = 没有。这一族前面几处用的是
        SOCKS5 握手（``listener_answer``），因为那里要分清「是本池」还是「是别人」；
        这里只回答「有没有」，连得上就够了。

        为什么不能只看进程：`ensure_singbox` 在二进制不存在时只打一行日志就返回，
        容器里那个 8443 从来没有 listener——可 CF 节点照样被标成「推荐」递给用户。
        「进程对象存在」不等于「口上有人应答」，这条判据在这个仓库已经吃过十几次亏。
        """
        try:
            port = int(port)
        except (TypeError, ValueError):
            return False
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout)
        except OSError:
            return False
        sock.close()
        return True

    def singbox_state(self):
        """CF WebSocket 隧道（sing-box）现在是什么状态：missing / stopped / exited / running。"""
        binary = getattr(self, "singbox_bin", "") or ""
        if not binary or not os.path.exists(binary):
            return "missing"
        proc = getattr(self, "singbox_proc", None)
        if proc is None:
            return "stopped"
        return "running" if proc.poll() is None else "exited"

    def local_node_plan(self, public_ip, domain=""):
        """本机作为节点：每个节点「现在有没有人在听」由证据决定，给不出就说给不出。

        返回的每一项：``kind`` / ``label`` / ``available`` / ``server`` / ``port`` /
        ``reason``。``available`` 为假时 ``server`` 是 None——**不许退回占位符**
        （以前写死的 ``<服务器公网IP>``）：占位符会被原样复制进客户端，用户看到的是
        一个语法正确、永远连不上的节点，而且没有任何一句话告诉他。

        两种节点各有两种「没有」，分开说（合起来说就等于没说）：
        · CF：域名没学习到 / sing-box 不存在 / sing-box 没起来 / 起来了但口连不上；
        · 直连：公网 IP 没探到 / 内核没在应答。
        """
        domain = str(domain or "").strip()
        ip = str(public_ip or "").strip()
        vless_port = int(self.local["vless_port"])
        cf_up = bool(domain) and self.port_listening(self.local["cfws_port"])
        if not domain:
            cf_reason = self.LOCAL_CF_NO_DOMAIN
        elif self.singbox_state() == "missing":
            cf_reason = self.LOCAL_CF_BOX_MISSING % int(self.local["cfws_port"])
        elif not cf_up:
            cf_reason = (self.LOCAL_CF_PORT_CLOSED if self.singbox_state() == "running"
                         else self.LOCAL_CF_BOX_DOWN) % int(self.local["cfws_port"])
        else:
            cf_reason = ""
        direct_up = bool(ip) and self.port_listening(vless_port)
        if not ip:
            direct_reason = self.LOCAL_IP_UNKNOWN
        elif not direct_up:
            direct_reason = "mihomo 内核没在应答，%d 上没有 listener" % vless_port
        else:
            direct_reason = ""
        return [
            {"kind": "cf", "label": "CF", "available": cf_up,
             "server": domain if cf_up else None, "port": 443, "reason": cf_reason},
            {"kind": "direct", "label": "直连IP", "available": direct_up,
             "server": ip if direct_up else None, "port": vless_port, "reason": direct_reason},
        ]

    @staticmethod
    def local_node_header(plan):
        """订阅文件的开头：这份 yaml 里到底有几个真能连上的节点，没生成的为什么没生成。

        文件一离开面板就没人再解释它，所以「少了哪个节点、为什么」只能写在这里。
        """
        missing = [n for n in plan if not n["available"]]
        lines = [
            "# mihomo-pool 本地节点（出口 = 服务器本机 DIRECT）",
            "# 导入本地 clash/mihomo 后，本地 127.0.0.1:7890 即为服务器出口",
            "# CF 走平台域名 WebSocket（无需公网端口）；直连 IP 需平台放行原始端口",
        ]
        if missing:
            lines.append("# ⚠ 这次只生成了 %d/%d 个节点——" %
                         (len(plan) - len(missing), len(plan)))
            for node in missing:
                lines.append("# ⚠ %s 没生成：%s" % (node["label"], node["reason"]))
        return "\n".join(lines) + "\n"

    def _local_client_nodes(self, name, plan):
        """只把 ``available`` 的节点写成客户端配置——没有人在听的不生成。"""
        loc = self.local
        nodes = []
        for node in plan:
            if not node["available"]:
                continue
            if node["kind"] == "cf":
                domain = node["server"]
                nodes.append(
                    {
                        "name": "%s-CF(推荐)" % name,
                        "type": "vmess",
                        "server": domain,
                        "port": 443,
                        "uuid": loc["uuid"],
                        "alterId": 0,
                        "cipher": "auto",
                        "udp": True,
                        "network": "ws",
                        "tls": True,
                        "servername": domain,
                        "client-fingerprint": "chrome",
                        "ws-opts": {"path": loc["path"]},
                    }
                )
                continue
            nodes.append(
                {
                    "name": "%s-直连IP" % name,
                    "type": "vmess",
                    "server": node["server"],
                    "port": int(loc["vless_port"]),
                    "uuid": loc["uuid"],
                    "alterId": 0,
                    "cipher": "auto",
                    "udp": True,
                }
            )
        return nodes

    def local_node_yaml(self, public_ip, domain=""):
        plan = self.local_node_plan(public_ip, domain)
        if not any(n["available"] for n in plan):
            raise LocalNodeUnavailable(
                "本机现在没有任何能连上的节点，没有可下载的订阅：" +
                "；".join("%s（%s）" % (n["label"], n["reason"]) for n in plan))
        name = self.node_display_name(public_ip)
        proxies = self._local_client_nodes(name, plan)
        doc = {
            "mixed-port": 7890,
            "allow-lan": False,
            "mode": "rule",
            "log-level": "info",
            "proxies": proxies,
            "proxy-groups": [
                {"name": "PROXY", "type": "select", "proxies": [p["name"] for p in proxies]},
            ],
            "rules": ["MATCH,PROXY"],
        }
        return self.local_node_header(plan) + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)

    SELECT_GROUP_PAT = re.compile(r"proxy|节点|选择|手动|select|专线|力度", re.I)

    def merged_yaml(self, their_text, public_ip, domain=""):
        try:
            doc = yaml.safe_load(their_text)
        except yaml.YAMLError as exc:
            raise ConfigError("订阅不是有效的 clash yaml: %s" % str(exc).splitlines()[0]) from None
        if not isinstance(doc, dict):
            raise ConfigError("订阅内容不是 clash 配置（可能是 base64 节点列表，暂不支持）")
        name = self.node_display_name(public_ip)
        # 合并订阅是「你的机场 + 本机」：本机的节点给不出地址也不该把整份订阅废掉
        # （机场那些节点照样能用），但少加了哪个、为什么，必须在文件里写清楚。
        plan = self.local_node_plan(public_ip, domain)
        nodes = self._local_client_nodes(name, plan)
        proxies = doc.get("proxies")
        if not isinstance(proxies, list):
            proxies = []
            doc["proxies"] = proxies
        existing = {p.get("name") for p in proxies if isinstance(p, dict)}
        for node in nodes:
            if node["name"] not in existing:
                proxies.append(node)
        groups = doc.get("proxy-groups")
        if not isinstance(groups, list):
            groups = []
            doc["proxy-groups"] = groups
        names = [n["name"] for n in nodes]
        injected = False
        for group in groups:
            if not isinstance(group, dict) or group.get("type") != "select":
                continue
            members = group.get("proxies")
            if not isinstance(members, list):
                continue
            if self.SELECT_GROUP_PAT.search(str(group.get("name") or "")) or not injected:
                for n in names:
                    if n not in members:
                        members.append(n)
                injected = True
        if not injected:
            doc["proxy-groups"].append(
                {"name": "本地节点", "type": "select", "proxies": names + ["DIRECT"]}
            )
        return self.local_node_header(plan) + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)

    def _load_settings(self):
        data, _err = self._read_state_json(self.settings_path)
        if isinstance(data, dict):
            for key, default in DEFAULT_SETTINGS.items():
                if key in data:
                    self.settings[key] = data[key]
        # 绑定表读进来先折成新 dict：文件里可能是手改过的坏行，也可能直接是
        # DEFAULT_SETTINGS 里那个 {} 的引用（dict() 只复制一层）。端口范围此时可能
        # 还没读（__init__ 里 settings 先于 ports.conf），退回默认范围校验。
        self.settings["country_bindings"] = clean_country_bindings(
            self.settings.get("country_bindings"),
            getattr(self, "port_range", DEFAULT_PORT_RANGE))

    def save_settings(self):
        return self._persist_state(
            self.settings_path,
            lambda: self._write_state_json(self.settings_path, self.settings,
                                           ensure_ascii=False, indent=2),
            self.MEMORY_ONLY_CONSEQUENCE)

    def update_settings(self, patch):
        """存设置，回存下来的那份（老契约，调用方只关心值）。"""
        return self.update_settings_with_report(patch)["settings"]

    def update_settings_with_report(self, patch):
        """存设置，并把「这一步顺带做了什么」一起回。

        三个分区设置任一变，这里会当场重算自动端口条目（开关关掉 = 清掉自动条目、
        改阈值 = 当场改成员、改绑定 = 换端口）。这一步会建/删 listener，失败也只写
        ``last_error``——所以它的结果必须随回执一起出去，否则面板只能说一句「已保存」，
        而实际上「打开了 country_zones 却一个分区也没建起来」也长得一模一样。
        没动分区设置时 ``zone_sync`` 是 None（不是「同步了 0 个国家」）。
        """
        with self._lock:
            clean = {}
            if "max_ms" in patch:
                val = int(patch["max_ms"])
                if not 50 <= val <= 10000:
                    raise PoolError("max_ms 需在 50-10000 之间")
                clean["max_ms"] = val
            if "ttl_s" in patch:
                val = int(patch["ttl_s"])
                if not 5 <= val <= 600:
                    raise PoolError("ttl_s 需在 5-600 之间")
                clean["ttl_s"] = val
            if "auto_test_s" in patch:
                val = int(patch["auto_test_s"])
                if not 0 <= val <= 86400:
                    raise PoolError("auto_test_s 需在 0-86400 之间（0=关闭）")
                clean["auto_test_s"] = val
            if "test_parallel" in patch:
                raw = patch["test_parallel"]
                if isinstance(raw, bool):
                    raise PoolError("test_parallel 需为 1-64 的整数")
                if isinstance(raw, float):
                    if not raw.is_integer():
                        raise PoolError("test_parallel 需为 1-64 的整数")
                    raw = int(raw)
                elif isinstance(raw, str):
                    text = raw.strip()
                    if not re.fullmatch(r"[+-]?\d+", text):
                        raise PoolError("test_parallel 需为 1-64 的整数")
                    raw = int(text)
                elif not isinstance(raw, int):
                    raise PoolError("test_parallel 需为 1-64 的整数")
                if not 1 <= raw <= 64:
                    raise PoolError("test_parallel 需在 1-64 之间")
                clean["test_parallel"] = raw
            if "ipq_enabled" in patch:
                clean["ipq_enabled"] = 1 if patch["ipq_enabled"] in (1, True, "1", "true", "on") else 0
            if "ipq_ipapi_key" in patch:
                clean["ipq_ipapi_key"] = str(patch["ipq_ipapi_key"] or "").strip()[:80]
            if "keywords" in patch:
                clean["keywords"] = str(patch["keywords"] or "").strip()
            if "test_url" in patch:
                val = str(patch["test_url"] or "").strip()
                if not val.startswith(("http://", "https://")):
                    raise PoolError("test_url 需为 http(s) 地址")
                clean["test_url"] = val
            if "node_name" in patch:
                clean["node_name"] = str(patch["node_name"] or "").strip()[:60]
            zone_keys = ("country_zones", "country_threshold_ms", "country_bindings")
            if "country_zones" in patch:
                clean["country_zones"] = 1 if patch["country_zones"] in (1, True, "1", "true", "on") else 0
            if "country_threshold_ms" in patch:
                try:
                    val = int(patch["country_threshold_ms"])
                except (TypeError, ValueError):
                    raise PoolError("country_threshold_ms 需为整数（毫秒）") from None
                if not 50 <= val <= 10000:
                    raise PoolError("country_threshold_ms 需在 50-10000 之间")
                clean["country_threshold_ms"] = val
            if "country_bindings" in patch:
                clean["country_bindings"] = clean_country_bindings(
                    patch["country_bindings"], self.port_range, strict=True)
            self.settings.update(clean)
            saved, write = self.save_settings()
            # 三个分区设置任一变，就按新口径重算一次：开关关掉等于清掉自动条目，
            # 改阈值等于当场改成员。同步自己吞异常写 last_error，不连累设置保存。
            zone_sync = None
            if any(k in clean for k in zone_keys):
                try:
                    zone_sync = self.sync_country_zones()
                except Exception as exc:  # noqa: BLE001 - 设置已经存下，别让它回滚
                    self.log("country zones sync error: %s" % exc)
                    zone_sync = {"ok": False, "error": str(exc)}
            return {"settings": dict(self.settings), "zone_sync": zone_sync,
                    "saved": saved, "write": write}

    def _scan_source_meta(self):
        if not os.path.exists(self.source_path):
            return None
        with open(self.source_path, "rb") as fh:
            data = fh.read()
        # 启动（= 每次上线都会重启）只重算**内容**；时间从落盘记录或文件 mtime 拿。
        return self._source_meta(data, os.path.basename(self.source_path),
                                 record=self._source_meta_record())

    # ---------- 来源元信息：「文件现在长什么样」与「这份东西什么时候进来的」 ----------
    # 内容随时能重算（size / sha256 都是当前文件的事实），时间不能：它只能来自写它的
    # 那一刻。这里只认两种有据可查的时间来源——
    #   · runtime/source_meta.json：导入/合并成功时写下的记录（这个仓库已有的规矩：
    #     落盘的记录优先，见 configs/sources.json）；
    #   · source.yaml 本身的 mtime：没有记录时最直接的证据（同理 panel_version、
    #     last_delays.json 的年龄）。
    # 以前 `_source_meta()` 用 `datetime.datetime.now()` 现编一个，于是每次重启后面板
    # 都写「导入于 <重启那一刻>」、名字从「合并 N 个来源」退回 `source.yaml`——同一页上
    # 多来源表（sources.json 里导入时算好的 imported_at 是对的）与合并后那行对同一件事
    # 给出两个说法。第三种（从此刻编一个）是最坏的那种。
    SOURCE_META_FILE = "source_meta.json"

    def _source_meta_path(self):
        return os.path.join(self.runtime_dir, self.SOURCE_META_FILE)

    @staticmethod
    def _stamp_now():
        """此刻的双份写法：epoch（算年龄、比大小用）+ 老面板/老数据读的字符串。"""
        ts = time.time()
        return ts, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))

    @staticmethod
    def _meta_stamp(ts):
        """epoch → 面板那句「导入于 …」要的字符串；给不出时刻就是 None（不编一个）。"""
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            return None
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))

    def _source_meta_record(self):
        """读 ``runtime/source_meta.json`` 里那条记录；没有记录 = None。

        文件不存在 = 第一次跑（或这一路还没写过），退回 mtime，不是坏状态；文件在、
        内容读不出来 = 坏状态，`_read_state_json` 会按 item 91 把原文件整份挪成
        ``.broken-<ts>``、记进 state_errors，这里照它的结论返回 None。
        """
        data, _err = self._read_state_json(self._source_meta_path())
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
            # 老记录只有字符串：从这条记录自身换回 epoch（是记录里的事实，不是现编）。
            try:
                ts = time.mktime(time.strptime(at, "%Y-%m-%d %H:%M:%S"))
            except (ValueError, OverflowError):
                ts = None
        if at is None and ts is not None:
            at = self._meta_stamp(ts)
        if ts is None and at is None:
            return None
        return {"name": name,
                "imported_ts": float(ts) if ts is not None else None,
                "imported_at": at}

    @staticmethod
    def _content_meta(data, name):
        """只有「文件现在长什么样」：size / sha256 随时能重算，不冒充时间。"""
        return {
            "name": name,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()[:16],
        }

    def _source_meta(self, data, name, record=None):
        """一份来源的元信息：内容按 ``data`` 现算，时间只从 ``record`` 或文件 mtime 拿。

        ``record`` 是导入/合并那一刻写下的记录（``_source_meta_record()`` 的形状）。
        没有记录时退回 ``source_path`` 的 mtime；两者都给不出时刻时 ``imported_ts`` /
        ``imported_age_s`` 是 None，**绝不写 0**（0 会被读成「刚导入的」，正是这轮要
        修的那种假话），``ts_source`` 也照实说是哪种证据。
        """
        meta = self._content_meta(data, name)
        if isinstance(record, dict) and (record.get("imported_ts") is not None
                                         or record.get("imported_at")):
            meta["name"] = record.get("name") or meta["name"]
            meta["ts_source"] = "record"
            meta["imported_ts"] = record.get("imported_ts")
            meta["imported_at"] = record.get("imported_at") or self._meta_stamp(
                record.get("imported_ts"))
        else:
            mtime = None
            try:
                mtime = os.path.getmtime(self.source_path)
            except OSError:
                mtime = None
            meta["ts_source"] = "file" if mtime is not None else None
            meta["imported_ts"] = float(mtime) if mtime is not None else None
            meta["imported_at"] = self._meta_stamp(mtime)
        meta["imported_age_s"] = self._age_since(meta["imported_ts"])
        return meta

    def _save_source_meta(self, meta=None):
        """把「这份东西什么时候进来的 + 它叫什么」落盘，重启后原样读回。

        落不下按 item 101 的规矩记一笔（status.state_write + service.log），不抛：
        这份记录丢了不丢内容，只丢时间——下次启动退回文件 mtime 并标明 ``ts_source``。
        """
        meta = self.source_meta if meta is None else meta
        if not isinstance(meta, dict) or not getattr(self, "runtime_dir", ""):
            # 没有 runtime 目录 = 用例里的最小假池子（真实 Pool 在 __init__ 第一段就
            # 建好了它），与 state_reports() 里那条同样的判断。
            return True, None
        path = self._source_meta_path()
        payload = {key: meta.get(key)
                   for key in ("name", "imported_ts", "imported_at", "ts_source")}
        return self._persist_state(
            path,
            lambda: self._write_state_json(path, payload, ensure_ascii=False, indent=2),
            self.STATE_WRITE_CONSEQUENCE[self.SOURCE_META_FILE])

    def source_meta_view(self):
        """``status.source``：内容照 ``source_meta``，年龄由 ``imported_ts`` 现算。

        ``imported_ts`` 是启动时从盘上/文件上读到的那一刻，同一次启动内读几次 status
        都是同一个数（绝不每次调用现编）；``imported_age_s`` 随时间长，所以放在这里算。
        给不出时刻时 age 是 None（面板据此写「导入时间不明」），不是 0。
        """
        if not isinstance(self.source_meta, dict):
            return None
        view = dict(self.source_meta)
        view["imported_age_s"] = self._age_since(view.get("imported_ts"))
        return view

    def import_source(self, data, name="upload.yaml"):
        text = data.decode("utf-8-sig", "replace")
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ConfigError("YAML 解析失败: %s" % str(exc).splitlines()[0]) from None
        if not isinstance(doc, dict):
            raise ConfigError("配置根节点必须是映射")
        proxies = doc.get("proxies")
        if proxies is not None and not isinstance(proxies, list):
            raise ConfigError("proxies 必须是列表")
        if not proxies and not doc.get("proxy-providers"):
            raise ConfigError("配置里没有 proxies 或 proxy-providers")
        for item in proxies or []:
            if not isinstance(item, dict) or not item.get("name") or not item.get("type"):
                raise ConfigError("proxies 里存在缺少 name/type 的条目")
        # 老的单来源写入路径也必经同一个上限（否则目录还能从这里长起来）。
        self._write_history(data, name)
        with open(self.source_path, "wb") as fh:
            fh.write(data)
        # 时间取「这一刻」只因为此刻真的在导入：先写文件、再落记录，记录才不是假话。
        ts, at = self._stamp_now()
        meta = self._source_meta(data, name,
                                 record={"name": name, "imported_ts": ts, "imported_at": at})
        self.source_meta = meta
        self._save_source_meta(meta)
        self.log("config imported: %s (%d bytes)" % (name, len(data)))
        return meta

    # ---------- 多来源 ----------
    # 每个配置文件/订阅单独存成 configs/sources/<id>.yaml，索引在
    # configs/sources.json。合并结果写回 source_path，reload() 不用改。

    def _load_sources(self):
        data, _err = self._read_state_json(self.sources_index_path)
        if not isinstance(data, list):
            return []
        now = self._now_ts()
        out = []
        for s in data:
            if isinstance(s, dict) and s.get("id"):
                out.append(self._normalize_source_record(s, now=now))
        return out

    def _save_sources(self):
        return self._persist_state(
            self.sources_index_path,
            lambda: self._write_state_json(self.sources_index_path, self.sources,
                                           ensure_ascii=False, indent=2),
            self.MEMORY_ONLY_CONSEQUENCE)

    # ---------- 订阅来源 cron / 运行记录（item 209） ----------
    SOURCE_SCHEDULE_DEFAULTS = {
        "cron": "",
        "next_run": None,
        "last_attempt": None,
        "last_run": None,
        "last_status": "never",
        "last_error": "",
        "last_diff": None,
    }
    SOURCE_SCHEDULE_STATUSES = ("never", "running", "ok", "failed")

    def _now_ts(self):
        """调度/刷新用的当前时刻；用例可注入假时钟（`p._now_fn`）。"""
        fn = getattr(self, "_now_fn", None)
        if callable(fn):
            try:
                return float(fn())
            except Exception:  # noqa: BLE001 - 假时钟出错退回真实时钟
                pass
        return time.time()

    @classmethod
    def _num_or_none(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return float(value)

    def _normalize_source_record(self, raw, now=None):
        """旧/坏字段宽容归一：缺字段=未设置/未运行，不编时间；坏 cron 保留原文但 next_run=null。"""
        out = dict(raw)
        now = self._now_ts() if now is None else float(now)
        for key, default in self.SOURCE_SCHEDULE_DEFAULTS.items():
            out.setdefault(key, default)
        cron_raw = out.get("cron")
        cron = cron_raw.strip() if isinstance(cron_raw, str) else ""
        out["cron"] = cron
        # 兼容旧/坏记录：时间字段非数字一律 None。
        for key in ("next_run", "last_attempt", "last_run"):
            out[key] = self._num_or_none(out.get(key))
        status = out.get("last_status")
        if status not in self.SOURCE_SCHEDULE_STATUSES:
            status = "never"
        if status == "running":
            # 上次进程在刷新中途退出：重启后不能永远显示「进行中」。
            status = "failed"
            if not out.get("last_error"):
                out["last_error"] = "上次刷新在重启前未完成"
        out["last_status"] = status
        out["last_error"] = str(out.get("last_error") or "")
        if not isinstance(out.get("last_diff"), dict):
            out["last_diff"] = None
        if cron:
            try:
                out["cron"] = normalize_cron(cron)
                out["next_run"] = cron_next_run(out["cron"], now)
            except ValueError:
                # 坏表达式：照实保留原值供人修改/清空，不编下一次时间。
                out["next_run"] = None
        else:
            out["next_run"] = None
        return out

    def _source_schedule_view(self, src):
        """来源行/回执共用的调度视图字段：空值诚实 None/空，不编 0。"""
        cron = src.get("cron")
        cron = cron.strip() if isinstance(cron, str) else ""
        valid_cron = False
        if cron:
            try:
                parse_cron(cron)
                valid_cron = True
            except ValueError:
                valid_cron = False
        next_run = self._num_or_none(src.get("next_run")) if valid_cron and cron else None
        last_attempt = self._num_or_none(src.get("last_attempt"))
        last_run = self._num_or_none(src.get("last_run"))
        status = src.get("last_status")
        if status not in self.SOURCE_SCHEDULE_STATUSES:
            status = "never"
        last_diff = src.get("last_diff") if isinstance(src.get("last_diff"), dict) else None
        return {
            "cron": cron,
            "next_run": next_run,
            "next_run_at": _epoch_text(next_run),
            "last_attempt": last_attempt,
            "last_attempt_at": _epoch_text(last_attempt),
            "last_run": last_run,
            "last_run_at": _epoch_text(last_run),
            "last_status": status,
            "last_error": str(src.get("last_error") or ""),
            "last_diff": dict(last_diff) if last_diff is not None else None,
        }

    def _apply_schedule_fields(self, item, src):
        item.update(self._source_schedule_view(src))
        return item

    def resume_cron_schedules(self, now=None):
        """重启恢复：按 cron 重算下一次未来窗口并落盘（错过窗口不补跑）。"""
        now = self._now_ts() if now is None else float(now)
        for s in self.sources:
            norm = self._normalize_source_record(s, now=now)
            # 原地更新保留对象身份（sources 列表被其它视图/调用方引用）。
            s.clear()
            s.update(norm)
        if self.sources:
            # 启动时把归一/重算后的值写回盘：下次重启前盘上也是未来窗口，
            # 且旧 sources.json 缺的调度字段升级后一次补齐。
            saved, write = self._save_sources()
            return {"changed": True, "saved": saved, "write": write}
        return {"changed": False, "saved": True, "write": None}

    def _advance_source_next_run(self, src, now):
        cron = src.get("cron") if isinstance(src.get("cron"), str) else ""
        cron = cron.strip()
        if not cron:
            src["next_run"] = None
            return None
        try:
            nxt = cron_next_run(cron, float(now))
        except ValueError:
            nxt = None
        src["next_run"] = nxt
        return nxt

    def set_source_cron(self, source_id, cron, now=None):
        """设置/清空某条 URL 订阅来源的 cron；非法 400（ValueError），写盘失败回滚内存。"""
        source_id = str(source_id or "").strip()
        if not source_id:
            raise ValueError("缺少 id")
        target = self._find_source(source_id)
        if target is None:
            raise PoolError("来源不存在: %s" % source_id)
        if not target.get("url"):
            raise PoolError("只有 URL 订阅来源支持定时刷新（本地文件/粘贴来源请手动导入）")
        if cron is not None and not isinstance(cron, str):
            raise ValueError("cron 需为字符串（5 段：分 时 日 月 周）")
        normalized = normalize_cron(cron)
        now = self._now_ts() if now is None else float(now)
        next_run = cron_next_run(normalized, now) if normalized else None
        old = {key: target.get(key) for key in
               ("cron", "next_run", "last_status", "last_error", "last_diff",
                "last_attempt", "last_run")}
        target["cron"] = normalized
        target["next_run"] = next_run
        # 清空只取消定时，不抹掉最近的运行记录（那是历史事实）。
        if not normalized:
            target.setdefault("last_status", "never")
            target.setdefault("last_error", "")
        saved, write = self._save_sources()
        if not saved:
            for key, value in old.items():
                target[key] = value
        view = self._source_schedule_view(target)
        return {"source": self._source_public_dict(target),
                "cron": view["cron"], "next_run": view["next_run"],
                "next_run_at": view["next_run_at"],
                "saved": saved, "write": write}

    def _source_public_dict(self, src):
        """add/toggle/cron 等动作回执里的来源字典（含调度字段）。"""
        out = dict(src)
        self._apply_schedule_fields(out, src)
        return out

    def _source_file(self, source_id):
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(source_id or "")) or "source"
        return os.path.join(self.sources_dir, safe + ".yaml")

    def _find_source(self, source_id):
        for s in self.sources:
            if s.get("id") == source_id:
                return s
        return None

    @staticmethod
    def looks_like_clash(data):
        """这份内容能不能直接当 Clash 配置用。

        HTML 挑战页 / base64 订阅 / 分享链接都不行；先看内容再解析，
        不然会拿一堆无意义的 YAML 报错去糊弄人。
        """
        head = data[:400].lstrip().lower()
        if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
            return False
        try:
            doc = yaml.safe_load(data.decode("utf-8-sig", "replace"))
        except yaml.YAMLError:
            return False
        return isinstance(doc, dict) and bool(
            doc.get("proxies") or doc.get("proxy-providers"))

    def _new_source_id(self, name, url="", sha=""):
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-._").lower() or "source"
        # 去掉扩展名：_source_file() 会再补 .yaml，否则得到 x.yaml.yaml。
        base = re.sub(r"\.(yaml|yml)$", "", base) or "source"
        base = base[:40]
        taken = {s.get("id") for s in self.sources}
        if base not in taken:
            return base
        # base 已被占用：用这个来源自己的身份（URL，无 URL 时用内容 sha）做短后缀。
        # 这样「同名不同订阅」各占一条，不会互相顶掉，也不会因为改名字就换钥匙。
        ident = (url or sha or "").strip().rstrip("/")
        suffix = hashlib.sha256(ident.encode("utf-8")).hexdigest()[:6] if ident else ""
        candidate = "%s-%s" % (base, suffix) if suffix else base
        if candidate not in taken:
            return candidate
        n = 2
        while "%s-%d" % (candidate, n) in taken:
            n += 1
        return "%s-%d" % (candidate, n)

    def _ensure_sources_migrated(self):
        """把老的单一 source.yaml 收编成一个来源，旧部署升级后不丢配置。"""
        if self.sources:
            return
        if not os.path.exists(self.source_path):
            return
        with open(self.source_path, "rb") as fh:
            data = fh.read()
        if not data.strip():
            return
        try:
            self.add_source(data, "source.yaml", url="", merge=False)
        except PoolError:
            return

    # ---------- configs/history：上限、清理与用量（item 98） ----------
    # 这个目录每导入一次就多一份完整副本。上限只在写入路径触发（写完新留档之后），
    # GET /status 只读、绝不在这里删文件。
    # 事实只有一份实现：条数 / 字节 / 最老一份 / 上次清理都从盘上重算，
    # 不维护内存计数（重启后内存是 0，而盘上不是）。

    def _history_state_path(self):
        """最近一次清理的记录：放在留档目录里，与留档同生共死（点文件不计入用量）。"""
        return os.path.join(self.hist_dir, HISTORY_STATE_NAME)

    @staticmethod
    def _history_limit(value, env_name, default):
        # 构造参数（server.py 从 .env / 环境变量读来）优先，其次 os.environ，最后默认值。
        raw = value
        if raw is None or raw == "":
            raw = os.environ.get(env_name)
        if raw is None or raw == "":
            return int(default)
        try:
            n = int(str(raw).strip())
        except (TypeError, ValueError):
            return int(default)
        return n if n >= 0 else int(default)

    def history_limits(self):
        """(条数上限, 总字节上限)；字节上限 0 = 不限。"""
        return (self._history_limit(getattr(self, "history_max_files", None),
                                    "MPOOL_HISTORY_MAX_FILES", HISTORY_MAX_FILES),
                self._history_limit(getattr(self, "history_max_bytes", None),
                                    "MPOOL_HISTORY_MAX_BYTES", HISTORY_MAX_BYTES))

    def _history_scan(self):
        """盘上真正的留档：``[{file, size, ts}]``（老 → 新）+ 读不出来的原因。

        点文件是清理记录，不是留档。目录读不出来时返回 error，调用方必须把它说成
        「读不出来」，不许报 0 条——「查过、确实是空」与「没查成」是两句话。
        """
        hist_dir = getattr(self, "hist_dir", "")
        # 真实 Pool 在 __init__ 第一段就建好了；缺了说明这个对象不是真实的池子
        # （用例里的假池子）。status() 不能因此 500，但也绝不报 0 条。
        if not hist_dir:
            return [], "这个池子没有留档目录"
        try:
            names = os.listdir(hist_dir)
        except OSError as exc:
            return [], "%s" % exc
        entries, bad = [], []
        for name in names:
            if name.startswith("."):
                continue
            full = os.path.join(hist_dir, name)
            try:
                st = os.stat(full)
            except OSError as exc:
                bad.append("%s（%s）" % (name, exc))
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            entries.append({"file": name, "size": int(st.st_size),
                            "ts": float(st.st_mtime)})
        entries.sort(key=lambda e: (e["ts"], e["file"]))
        if bad:
            return entries, "%d 个留档读不出来：%s" % (len(bad), "；".join(bad[:3]))
        return entries, ""

    def _last_prune(self):
        """盘上那份「最近一次清理」的记录；没有记录不是错误。"""
        path = self._history_state_path()
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return None, ""
        except (OSError, ValueError) as exc:
            return None, "最近一次清理的记录读不出来：%s" % exc
        if not isinstance(data, dict) or not isinstance(data.get("ts"), (int, float)):
            return None, "最近一次清理的记录格式不对（没有 ts）"
        ts = float(data["ts"])
        age = self._age_since(ts)
        pruned = data.get("pruned")
        pruned_bytes = data.get("pruned_bytes")
        return {
            "ts": ts,
            "age_s": age,
            "age_text": self._age_text(age) if age is not None else "",
            "pruned": int(pruned) if isinstance(pruned, int) else None,
            "pruned_bytes": int(pruned_bytes) if isinstance(pruned_bytes, int) else None,
            "pruned_bytes_text": size_text(pruned_bytes) if isinstance(pruned_bytes, int) else "",
            "failed": int(data.get("failed") or 0),
            "reason": str(data.get("reason") or ""),
        }, ""

    def _history_usage(self, entries, error):
        """用量视图：数字与它的时刻出自同一次扫描。"""
        max_files, max_bytes = self.history_limits()
        if error:
            # 读不出来 ≠ 0 条：count/bytes/oldest 全部 null，原因单独给。
            count, total, oldest = None, None, None
        else:
            count = len(entries)
            total = sum(e["size"] for e in entries)
            oldest = entries[0] if entries else None
        oldest_ts = oldest["ts"] if oldest else None
        age = self._age_since(oldest_ts)
        last, last_error = (None, "") if not getattr(self, "hist_dir", "") else self._last_prune()
        return {
            "path": "configs/history",
            "count": count,
            "bytes": total,
            "bytes_text": size_text(total) if total is not None else "",
            "oldest_ts": oldest_ts,
            "oldest_age_s": age,
            "oldest_age_text": self._age_text(age) if age is not None else "",
            "oldest_file": oldest["file"] if oldest else None,
            "max_files": max_files,
            "max_bytes": max_bytes,
            "max_bytes_text": size_text(max_bytes) if max_bytes else "",
            "list_limit": HISTORY_LIST_LIMIT,
            "last_prune": last,
            "last_prune_error": last_error,
            "error": error,
        }

    def history_usage(self):
        """``configs/history`` 现在占多少、上限多少、最近一次清理删了什么。"""
        entries, error = self._history_scan()
        return self._history_usage(entries, error)

    def history_payload(self, limit=HISTORY_LIST_LIMIT):
        """给 ``GET /api/v1/config``：表格用的最近 ``limit`` 份 + 整个目录的用量。

        一次扫描同时得出两件事：列表和用量不会各扫一遍、各说各的。
        """
        entries, error = self._history_scan()
        usage = self._history_usage(entries, error)
        try:
            shown = max(0, int(limit))
        except (TypeError, ValueError):
            shown = HISTORY_LIST_LIMIT
        usage["list_limit"] = shown
        recent = entries[-shown:] if shown else []
        files = [{"file": e["file"], "size": e["size"]} for e in reversed(recent)]
        return {"files": files, "usage": usage}

    def _prune_history(self, keep_path=None):
        """把留档目录收进上限：最老的先删，**绝不删刚写的那一份**。

        返回回执段。删不动不抛：``failed`` 计数 + ``reason`` 带系统原文；目录读不出来
        时 ``kept`` 是 ``None``（不是 0）。上限没达到（刚写的那一份自己就超字节上限 /
        条数上限被设成 0）也算一次失败并说清，不假装清理成功。
        """
        max_files, max_bytes = self.history_limits()
        out = {"kept": None, "pruned": 0, "pruned_bytes": 0, "pruned_files": [],
               "failed": 0, "reason": "", "max_files": max_files, "max_bytes": max_bytes}
        entries, error = self._history_scan()
        if error:
            out["failed"] = 1
            out["reason"] = "configs/history 读不出来：%s" % error
            return out
        keep = os.path.basename(keep_path) if keep_path else ""
        total = sum(e["size"] for e in entries)
        kept = len(entries)
        problems = []
        for e in entries:
            if kept <= max_files and not (max_bytes and total > max_bytes):
                break
            if e["file"] == keep:
                continue
            try:
                os.unlink(os.path.join(self.hist_dir, e["file"]))
            except OSError as exc:
                problems.append("%s 删不掉：%s" % (e["file"], exc))
                continue
            kept -= 1
            total -= e["size"]
            out["pruned"] += 1
            out["pruned_bytes"] += e["size"]
            out["pruned_files"].append(e["file"])
        out["kept"] = kept
        keep_size = next((e["size"] for e in entries if e["file"] == keep), None)
        if kept > max_files and keep and kept == 1:
            # 只剩刚写的那一份仍超条数上限：不能删它，但必须说清楚。
            problems.append("条数上限是 %d 份，实际留下 1 份（刚写的那一份不能删）"
                            % max_files)
        if max_bytes and total > max_bytes:
            if keep_size is not None and not problems:
                problems.append("总字节超过总字节上限（现在 %s，上限 %s）；"
                                "刚写的那一份就有 %s，不能删"
                                % (size_text(total), size_text(max_bytes),
                                   size_text(keep_size)))
            else:
                problems.append("总字节超过总字节上限（现在 %s，上限 %s）"
                                % (size_text(total), size_text(max_bytes)))
        out["failed"] = len(problems)
        out["reason"] = "；".join(problems)
        # 有删除或失败才更新「最近一次清理」：什么都没发生时不刷这个时刻。
        if out["pruned"] or out["failed"]:
            record = {"ts": time.time(), "pruned": out["pruned"],
                      "pruned_bytes": out["pruned_bytes"],
                      "failed": out["failed"], "reason": out["reason"]}
            try:
                self._write_state_text(self._history_state_path(),
                                       json.dumps(record, ensure_ascii=False))
            except OSError as exc:
                out["failed"] += 1
                out["reason"] = (out["reason"] + "；" if out["reason"] else "") + \
                    "清理记录没写成：%s" % exc
        return out

    def _write_history(self, data, name):
        """写一份留档，然后按上限清理。

        留档写失败**不把导入判成失败**（来源本体照常写盘），但回执里 ``written:false``
        + ``write_error`` + ``reason`` 必须说出来；日志里 kept/pruned/pruned_bytes/
        failed/reason 五个字段一条不落。

        「写 + 清理」必须在 ``self._lock`` 里串行：ThreadingHTTPServer 里两条导入可以
        同时跑，A 清掉 B 刚写的那份、B 又清掉 A 的，两边回执都写 kept=1、盘上却可能
        一份不剩。``Pool._lock`` 是 RLock，reload 等已经在锁里的调用方重入不会死锁。
        同一秒内同名两次导入也要各留一份：文件名撞了就加 ``-2`` / ``-3`` 后缀，
        前面那段 ``YYYYmmdd-HHMMSS`` 的形状不变。
        """
        stamp = time.strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name) or "upload.yaml"
        lock = getattr(self, "_lock", None)
        if lock is None:
            # 用例里用 __new__ 拼的假池子没有锁；真实 Pool 在 __init__ 一定建了 RLock。
            lock = threading.RLock()
        with lock:
            fname = "%s-%s" % (stamp, safe)
            path = os.path.join(self.hist_dir, fname)
            seq = 1
            while os.path.exists(path):
                seq += 1
                fname = "%s-%s-%d" % (stamp, safe, seq)
                path = os.path.join(self.hist_dir, fname)
            written, write_error = False, ""
            try:
                with open(path, "wb") as fh:
                    fh.write(data)
                written = True
            except OSError as exc:
                write_error = str(exc)
            prune = self._prune_history(path if written else None)
        problems = []
        if write_error:
            problems.append("留档没写成（%s）：%s" % (fname, write_error))
        if prune["reason"]:
            problems.append(prune["reason"])
        receipt = {
            "written": written,
            "file": fname if written else "",
            "write_error": write_error,
            "kept": prune["kept"],
            "pruned": prune["pruned"],
            "pruned_bytes": prune["pruned_bytes"],
            "pruned_files": prune["pruned_files"],
            "failed": (1 if write_error else 0) + prune["failed"],
            "reason": "；".join(problems),
            "max_files": prune["max_files"],
            "max_bytes": prune["max_bytes"],
        }
        self.log("history: kept=%s pruned=%d pruned_bytes=%d failed=%d reason=%s"
                 % (receipt["kept"] if receipt["kept"] is not None else "unknown",
                    receipt["pruned"], receipt["pruned_bytes"], receipt["failed"],
                    receipt["reason"]))
        return receipt

    @staticmethod
    def node_fingerprint(node):
        """节点去重指纹：除 name 外的全部字段。

        同一个机场换条订阅地址，节点内容一模一样、名字可能带序号变化；
        按内容比对才能认出来是同一个节点，避免端口和列表里出现两份。
        """
        if not isinstance(node, dict):
            return ""
        payload = {k: v for k, v in node.items() if k != "name"}
        try:
            blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            blob = str(sorted((str(k), str(v)) for k, v in payload.items()))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    # ---------- 来源事务：失败不留半套状态（item 210 退回修复） ----------
    # 导入/刷新/启动自愈都会同时改四份东西：内存 sources、configs/sources/<id>.yaml、
    # configs/sources.json、configs/source.yaml + runtime/source_meta.json（以及
    # reload 会碰的 runtime/config.yaml）。任何一步失败都必须整体回到事务前——
    # 生产上出现过「来源索引里有一条、source.yaml/运行时里没有」的半套状态，
    # 跨重启保留下来，节点页报 298 个而实际只有 23 个。
    @staticmethod
    def _read_bytes_or_none(path):
        if not path:
            return None
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except FileNotFoundError:
            return None
        except OSError:
            return None

    def _source_txn_snapshot(self):
        """记录来源相关状态（内存 + 盘上文件）的快照，供失败时整体回滚。"""
        snap = {
            "sources": copy.deepcopy(list(getattr(self, "sources", []) or [])),
            "source_groups": copy.deepcopy(getattr(self, "source_groups", [])),
            "source_meta": copy.deepcopy(getattr(self, "source_meta", None)),
            "files": {},
            "sources_dir": None,
        }
        paths = [
            getattr(self, "sources_index_path", None),
            getattr(self, "source_path", None),
            getattr(self, "runtime_path", None),
        ]
        if getattr(self, "runtime_dir", ""):
            try:
                paths.append(self._source_meta_path())
            except Exception:  # noqa: BLE001 - 极简假池子没有这套路径
                pass
        for path in paths:
            if path and path not in snap["files"]:
                snap["files"][path] = self._read_bytes_or_none(path)
        source_dir = getattr(self, "sources_dir", None)
        if source_dir and os.path.isdir(source_dir):
            files = {}
            try:
                names = os.listdir(source_dir)
            except OSError:
                names = []
            for name in names:
                full = os.path.join(source_dir, name)
                if os.path.isfile(full):
                    files[name] = self._read_bytes_or_none(full)
            snap["sources_dir"] = source_dir
            snap["source_files"] = files
        return snap

    def _source_txn_restore(self, snap, reload_old=False):
        """把来源相关状态恢复成快照；需要时尽力用旧配置再 reload 一次。

        reload 旧配置失败不抛（回滚本身不能再把调用方打断），返回旧配置的
        reload 结果（失败或没跑时为 None）。
        """
        if not isinstance(snap, dict):
            return None
        for path, data in (snap.get("files") or {}).items():
            try:
                if data is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    self._write_state_bytes(path, data)
            except OSError as exc:
                logger = getattr(self, "log", None)
                if logger:
                    logger("source rollback file restore failed: %s (%s)" % (path, exc))
        source_dir = snap.get("sources_dir")
        if source_dir and os.path.isdir(source_dir):
            old_files = snap.get("source_files") or {}
            try:
                current = os.listdir(source_dir)
            except OSError:
                current = []
            for name in current:
                if name in old_files:
                    continue
                full = os.path.join(source_dir, name)
                try:
                    if os.path.isfile(full):
                        os.remove(full)
                except OSError:
                    pass
            for name, data in old_files.items():
                full = os.path.join(source_dir, name)
                try:
                    if data is None:
                        if os.path.exists(full):
                            os.remove(full)
                    else:
                        self._write_state_bytes(full, data)
                except OSError as exc:
                    logger = getattr(self, "log", None)
                    if logger:
                        logger("source rollback file restore failed: %s (%s)" % (full, exc))
        live = getattr(self, "sources", None)
        restored = copy.deepcopy(snap.get("sources") or [])
        if isinstance(live, list):
            live[:] = restored
        else:
            self.sources = restored
        self.source_meta = copy.deepcopy(snap.get("source_meta"))
        self.source_groups = copy.deepcopy(snap.get("source_groups") or [])
        if not reload_old:
            return None
        fn = getattr(self, "reload", None)
        if not callable(fn):
            return None
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - 回滚后旧配置也重载不了时只记日志
            logger = getattr(self, "log", None)
            if logger:
                logger("source rollback reload old config failed: %s" % exc)
            return None

    def add_source(self, data, name="upload.yaml", url="", source_id=None, merge=True,
                   cron=None):
        """导入一个配置文件/订阅作为一个来源。

        重复导入是「更新」而不是「新增」：先按 URL 命中，再按内容 sha256
        命中。每天刷新的订阅因此只占一条记录，不会越积越多。
        """
        cron_text = None
        cron_next = None
        if cron is not None:
            cron_text = normalize_cron(cron)
            if not isinstance(cron, str):
                raise ValueError("cron 需为字符串（5 段：分 时 日 月 周）")
            # 空串表示「本次不设置/保留已有」：清空走 set_source_cron。
            if not cron_text:
                cron_text = None
            else:
                # 导入/更新前就校验可调度性：永不匹配的表达式（如 0 0 31 2 *）
                # 不能落盘成 cron 有值而 next_run=null。
                cron_next = cron_next_run(cron_text, self._now_ts())
        text = data.decode("utf-8-sig", "replace")
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ConfigError("YAML 解析失败: %s" % str(exc).splitlines()[0]) from None
        if not isinstance(doc, dict):
            raise ConfigError("配置根节点必须是映射")
        proxies = doc.get("proxies")
        if proxies is not None and not isinstance(proxies, list):
            raise ConfigError("proxies 必须是列表")
        if not proxies and not doc.get("proxy-providers"):
            raise ConfigError("配置里没有 proxies 或 proxy-providers")
        for item in proxies or []:
            if not isinstance(item, dict) or not item.get("name") or not item.get("type"):
                raise ConfigError("proxies 里存在缺少 name/type 的条目")

        sha = hashlib.sha256(data).hexdigest()
        target = self._find_source(source_id) if source_id else None
        if target is None and url:
            target = next((s for s in self.sources if s.get("url") == url), None)
        if target is None:
            target = next((s for s in self.sources if s.get("sha256") == sha), None)
        # 同一份内容再导入是「更新同一条」，不是新增：把「这次和上次是不是同一份」
        # 作为回执的一部分交给面板，别让面板拿 nodes 数去猜。
        previous_sha = target.get("sha256") if isinstance(target, dict) else None
        previous_name = target.get("name") if target else None
        previous_url = target.get("url") if target else None
        same_content = bool(previous_sha and previous_sha == sha)
        action = "updated" if target is not None else "added"
        snap = self._source_txn_snapshot()
        try:
            if target is None:
                target = {
                    "id": self._new_source_id(name, url=url, sha=sha),
                    "name": name,
                    "url": url,
                    "enabled": True,
                    "order": len(self.sources),
                    "cron": "",
                    "next_run": None,
                    "last_attempt": None,
                    "last_run": None,
                    "last_status": "never",
                    "last_error": "",
                    "last_diff": None,
                }
                self.sources.append(target)
            else:
                if url and not target.get("url"):
                    target["url"] = url
                if name and name != "upload.yaml":
                    target["name"] = name
                for key, default in self.SOURCE_SCHEDULE_DEFAULTS.items():
                    target.setdefault(key, default)
            if cron_text:
                target["cron"] = cron_text
                target["next_run"] = cron_next
            # 这一条来源的 imported_at 是**导入这一刻**算的（存进 configs/sources.json，
            # 多来源那部分一直是对的）；与合并后的整体时刻是两件事，各自落各自的记录。
            ts, at = self._stamp_now()
            meta = self._source_meta(data, name,
                                     record={"name": name, "imported_ts": ts, "imported_at": at})
            target.update({
                "sha256": sha,
                "sha256_short": meta["sha256"],
                "size": len(data),
                "imported_at": meta["imported_at"],
                "nodes": len(proxies or []),
            })
            with open(self._source_file(target["id"]), "wb") as fh:
                fh.write(data)
            # 留档：来源文件每次导入都进 history，可回溯。写完按上限清理（item 98）；
            # 留档写失败不把这次导入判失败，但回执里要说出来。
            history = self._write_history(data, name)
            saved, write = self._save_sources()
            self.log("source %s: %s (%d bytes, %d nodes)" % (action, target["id"], len(data), len(proxies or [])))
            if merge:
                self.rebuild_source()
        except Exception:
            # 新增来源不残留记录/文件；更新来源恢复旧文件与旧字段；
            # source.yaml / source_meta / sources.json 一并回到事务前。
            self._source_txn_restore(snap)
            raise
        return {"source": self._source_public_dict(target), "action": action,
                "history": history,
                "name_changed": action == "updated" and previous_name != target.get("name"),
                "url_changed": action == "updated" and previous_url != target.get("url"),
                "same_content": same_content, "saved": saved, "write": write}

    def add_source_and_reload(self, data, name="upload.yaml", url="", source_id=None,
                              merge=True, cron=None):
        """导入一个来源并立即 reload；任何一步失败都整体回滚到导入前。"""
        snap = self._source_txn_snapshot()
        reload_attempted = False
        try:
            res = self.add_source(data, name=name, url=url, source_id=source_id,
                                  merge=merge, cron=cron)
            reload_attempted = True
            reload_res = self.reload()
        except Exception:
            self._source_txn_restore(snap, reload_old=reload_attempted)
            raise
        return res, reload_res

    def remove_source(self, source_id):
        target = self._find_source(source_id)
        if target is None:
            raise PoolError("来源不存在: %s" % source_id)
        self.sources.remove(target)
        file_removed, file_reason, file_consequence = True, None, None
        source_file = self._source_file(target["id"])
        try:
            os.remove(source_file)
        except FileNotFoundError:
            pass
        except OSError as exc:
            file_removed = False
            info = self._note_state_write_failure(
                source_file, exc,
                "盘上留下一个孤儿文件：来源已从索引里删掉，但 %s 还在"
                % os.path.relpath(source_file, getattr(self, "root", "") or os.path.dirname(source_file)))
            file_reason, file_consequence = info["reason"], info["consequence"]
        saved, write = self._save_sources()
        self.rebuild_source()
        return {"removed": source_id, "remaining": len(self.sources),
                "saved": saved, "write": write,
                "file_removed": file_removed,
                "file_reason": file_reason,
                "file_consequence": file_consequence}

    def set_source_enabled(self, source_id, enabled):
        target = self._find_source(source_id)
        if target is None:
            raise PoolError("来源不存在: %s" % source_id)
        # 用候选列表重建，失败时读者和 sources.json 都仍看到原状态。
        candidate = dict(target, enabled=bool(enabled))
        self.rebuild_source(candidate=candidate)
        target["enabled"] = candidate["enabled"]
        saved, write = self._save_sources()
        return {"source": self._source_public_dict(target), "saved": saved, "write": write}

    def sources_view(self):
        """面板用的来源列表（三个计数口径各不相同，别互相替代）。

        · ``node_count``：来源文件里的节点数；
        · ``measured_count``：**有测速结果**（拿到整数延迟）的节点数，测速超时的不算。
          ``alive_count`` 是这个数的老名字，只留兼容，**不能当「可用」读**；
        · ``usable_count``：其中**未停用且延迟 ≤ max_ms** 的节点数——与节点页「可用」
          列同一判据，这才是「现在能从来源里真用出去几个」。

        2026-12-12 线上快照是 ``node_count=307、alive_count=64``，同一时刻
        ``max_ms=500`` 下真可用只有 2：把 measured 叫「存活/可用」会放大 32 倍，
        运维据此判断该不该停用一个来源就会判断错。

        这两个数既然是**某一轮测速**的结果，就还得说清是哪一轮：来源页常和节点页
        对着看，同一份测速在两页各挑一份数据、各给一个时点，等于让两个数互相打脸。
        所以这里返回 ``{"sources", "delays_ts", "delays_age_s"}``——时刻与数据出自
        同一次读取；给不出时刻时两者都是 ``None``（不写 0，0 会被读成「刚测的」）。

        item 161 起每个来源还带三组证据，面板不再自己猜：

        · ``file_state`` / ``file_error``：来源文件 ``ok`` / ``missing`` /
          ``unreadable``；读不到时 ``node_count`` 等计数全是 ``None``（不是 0）；
        · ``merged_count`` / ``skipped_count`` 与分类计数、``skip_reason``：按
          ``rebuild_source()`` 的指纹去重、同名跳过规则算出「进了配置几个」；
        · 原有 ``measured_count`` / ``usable_count`` 口径不变：测出延迟 ≠ 可用。
        """
        loaded = set(getattr(self, "node_list", []))
        # 这批延迟是什么时候的，以及可见结果（last_delays 打底 + 本轮缓存覆盖同名）
        # 怎么合并，只由 `_visible_delays_with_ts` 判一次——节点表读的也是它。各页
        # 各挑一份，就会出现「节点页说这个节点未测、来源页把它算进测出延迟」；
        # 这份视图以前正是逐节点从内存缓存退回上次落盘的旧值。
        # 它同时给不出测量时刻时是 None，所以面板能说「不知道是哪次测的」，而不是
        # 拿此刻冒充（写 0 = 「刚测的」是最坏的一种假话）。
        delays_now, ts = self._visible_delays_with_ts()
        max_ms = int(self.settings.get("max_ms") or 500)
        disabled = set(getattr(self, "disabled_nodes", None) or ())
        audit = self._source_merge_audit()
        out = []
        for s in self.sources:
            item = dict(s)
            self._apply_schedule_fields(item, s)
            a = audit.get(str(s.get("id") or ""), {})
            state = a.get("file_state") or "unreadable"
            item["file_state"] = state
            item["file_error"] = a.get("file_error") or ""
            if state != "ok":
                # 读不到 ≠ 0：节点数、加载数、测出数、可用数、进配置数全部是 None，
                # 面板显示「—」并说清是文件没了/读不懂，而不是「文件里没有节点」。
                item["node_count"] = None
                item["loaded_count"] = None
                item["measured_count"] = None
                item["alive_count"] = None
                item["usable_count"] = None
                item["tested"] = None
                item["merged_count"] = None
                item["skipped_count"] = None
                item["duplicate_count"] = None
                item["other_source_duplicate_count"] = None
                item["name_conflict_count"] = None
                item["invalid_count"] = None
                item["skip_reason"] = item["file_error"]
                out.append(item)
                continue
            names = a.get("names") or []
            item["node_count"] = len(names)
            item["loaded_count"] = len([n for n in names if n in loaded])
            # last_delays 的约定：整数=测通延迟，'x'=测过但超时。
            # 只有整数才算「有测速结果」，否则超时节点也会被算进这个数。
            delays = {}
            for n in names:
                val = delays_now.get(n)
                if isinstance(val, int):
                    delays[n] = val
            item["measured_count"] = len(delays)
            item["alive_count"] = len(delays)  # 老字段名，语义同上，不当可用读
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
            out.append(item)
        # 来源页「进配置」合计与运行时实际节点数分开给：两者正常应一致；不一致
        # （例如合并结果没能生效）必须能被接口直接看出来，而不是拿来源合计冒充
        # 运行时节点数。缺字段/读不到时不编 0。
        raw_nodes = getattr(self, "node_list", None)
        runtime_node_count = len(raw_nodes) if isinstance(raw_nodes, list) else None
        merged_total = 0
        merged_known = True
        active = 0
        for item in out:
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
        return {
            "sources": out,
            "timezone": _server_timezone_label(),
            # 运行时实际可操作节点数（与 /api/v1/nodes?dedupe=0、status.node_count 同源）。
            "runtime_node_count": runtime_node_count,
            # 启用且可读来源的「进配置」合计；有启用来源读不到/缺字段时为 null。
            "merged_total": merged_total,
            # runtime_node_count - merged_total；任何一边不知道时为 null。
            "count_diff": count_diff,
            # 与两份视图同源同刻：时间跟着「正在用的那批数」走，不是跟着文件或此刻走。
            "delays_ts": ts if isinstance(ts, (int, float)) else None,
            "delays_age_s": self._age_since(ts),
        }

    # ---------- URL 订阅刷新事务、cron 调度（item 209） ----------
    def _default_source_fetch(self, url):
        """没有注入 fetcher 时的最小拉取：只认直出 Clash 配置的订阅。"""
        req = urllib.request.Request(
            url, headers={"User-Agent": "clash.meta/mihomo-pool"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read(10 * 1024 * 1024 + 1)
        if len(data) > 10 * 1024 * 1024:
            raise SourceFetchError("配置超过 10MB")
        if not self.looks_like_clash(data):
            raise SourceFetchError("这份内容不是 Clash 配置")
        return {"data": data, "convert": None}

    @staticmethod
    def _unpack_fetch_result(result):
        convert = None
        if isinstance(result, dict):
            data = result.get("data")
            convert = result.get("convert")
        elif isinstance(result, tuple) and len(result) == 2:
            data, convert = result
        else:
            data = result
        if not isinstance(data, (bytes, bytearray)):
            raise SourceFetchError("拉取没有返回配置内容")
        return bytes(data), convert

    @staticmethod
    def _node_names_from_bytes(data):
        try:
            doc = yaml.safe_load(bytes(data).decode("utf-8-sig", "replace"))
        except yaml.YAMLError:
            return []
        if not isinstance(doc, dict):
            return []
        return [str(p.get("name")) for p in (doc.get("proxies") or [])
                if isinstance(p, dict) and p.get("name")]

    @staticmethod
    def _compact_diff(diff):
        if not isinstance(diff, dict):
            return None
        return {
            "added_count": int(diff.get("added_count") or 0),
            "removed_count": int(diff.get("removed_count") or 0),
            "unchanged_count": int(diff.get("unchanged_count") or 0),
            "analysis": dict(diff.get("analysis") or {}),
        }

    def _source_refresh_guard_obj(self):
        guard = getattr(self, "_source_refresh_guard", None)
        if guard is not None:
            return guard
        with _POOL_ATTR_LOCK:
            guard = getattr(self, "_source_refresh_guard", None)
            if guard is None:
                guard = threading.Lock()
                self._source_refresh_guard = guard
        return guard

    def _ipq_run_guard_obj(self):
        guard = getattr(self, "_ipq_run_lock", None)
        if guard is not None:
            return guard
        with _POOL_ATTR_LOCK:
            guard = getattr(self, "_ipq_run_lock", None)
            if guard is None:
                guard = threading.Lock()
                self._ipq_run_lock = guard
        return guard

    def _purge_node_caches(self, names):
        """删除节点不再存在于任何来源/合并池时，清掉它的持久缓存并落盘。"""
        wanted = set(str(n) for n in (names or ()) if str(n))
        if not wanted:
            return {"removed": [], "ipq": False, "last_delays": False,
                    "disabled": False, "node_chains": False}
        out = {"removed": sorted(wanted), "ipq": False, "last_delays": False,
               "disabled": False, "node_chains": False}
        with self._lock:
            quality = getattr(self, "node_quality", None)
            cache = getattr(self, "_ipq_cache", None)
            ipq_changed = False
            if isinstance(quality, dict):
                for n in wanted:
                    if n in quality:
                        quality.pop(n, None)
                        ipq_changed = True
            if isinstance(cache, dict):
                node_ip = cache.get("node_ip")
                ips_cache = cache.get("ips")
                if isinstance(node_ip, dict):
                    removed_ips = set()
                    for n in wanted:
                        ent = node_ip.pop(n, None)
                        ipq_changed = True
                        if isinstance(ent, dict) and ent.get("ip"):
                            removed_ips.add(ent["ip"])
                    if isinstance(ips_cache, dict):
                        referenced = set()
                        for v in node_ip.values():
                            if isinstance(v, dict) and v.get("ip"):
                                referenced.add(v["ip"])
                        if isinstance(quality, dict):
                            for q in quality.values():
                                if isinstance(q, dict) and q.get("ip"):
                                    referenced.add(q["ip"])
                        for ip in removed_ips:
                            if ip not in referenced and ip in ips_cache:
                                ips_cache.pop(ip, None)
                                ipq_changed = True
                if isinstance(ips_cache, dict):
                    # 兜底：任何已没有任何节点引用的 IP 情报都不再保留。
                    referenced = set()
                    if isinstance(node_ip, dict):
                        referenced |= {v.get("ip") for v in node_ip.values()
                                       if isinstance(v, dict) and v.get("ip")}
                    if isinstance(quality, dict):
                        referenced |= {q.get("ip") for q in quality.values()
                                       if isinstance(q, dict) and q.get("ip")}
                    for ip in [k for k in list(ips_cache.keys()) if k not in referenced]:
                        ips_cache.pop(ip, None)
                        ipq_changed = True
            if ipq_changed and hasattr(self, "_ipq_path"):
                saver = getattr(self, "_save_ipq", None)
                if callable(saver):
                    saved, _write = saver()
                    out["ipq"] = bool(saved)
            if isinstance(getattr(self, "last_delays", None), dict):
                changed = False
                for n in wanted:
                    if n in self.last_delays:
                        self.last_delays.pop(n, None)
                        changed = True
                cache_obj = getattr(self, "cache", None)
                if cache_obj is not None and callable(getattr(cache_obj, "drop", None)):
                    cache_obj.drop(wanted)
                if changed:
                    saver = getattr(self, "_save_last_delays", None)
                    if callable(saver):
                        saved, _write = saver(dict(self.last_delays))
                        out["last_delays"] = bool(saved)
            disabled = getattr(self, "disabled_nodes", None)
            if isinstance(disabled, set):
                hit = {n for n in wanted if n in disabled}
                if hit:
                    disabled.difference_update(hit)
                    saver = getattr(self, "_save_disabled", None)
                    if callable(saver):
                        saved, _write = saver()
                        out["disabled"] = bool(saved)
            chains = getattr(self, "node_chains", None)
            if isinstance(chains, dict) and chains:
                drop = {t for t, rec in chains.items()
                        if t in wanted
                        or (isinstance(rec, dict) and rec.get("via") in wanted)}
                if drop:
                    new_chains = {t: dict(v) for t, v in chains.items()
                                  if t not in drop}
                    saver = getattr(self, "_save_node_chains", None)
                    saved, _write = (True, None)
                    if callable(saver):
                        saved, _write = saver(new_chains)
                    if saved:
                        self.node_chains = new_chains
                        self.node_chain_state = None
                        chain_delays = getattr(self, "chain_delays", None)
                        if isinstance(chain_delays, dict):
                            for t in drop:
                                chain_delays.pop(t, None)
                        out["node_chains"] = True
        return out

    def _refresh_source_batch(self, owners, trigger, now, fetcher):
        """处理本轮真正拿到所有权的来源：拉取→写来源→合并/reload 一次→清缓存→分析新增。"""
        results = {}
        # 先标「进行中」并落盘：拉取/转换可能持续几十秒，面板要看得到正在刷新；
        # 进程中途被杀时重启会把残留的 running 归一成 failed 并留原因。
        with self._lock:
            for src, _entry in owners:
                src["last_status"] = "running"
                src["last_error"] = ""
            saver = getattr(self, "_save_sources", None)
            if callable(saver):
                saver()
        prepared = []
        for src, entry in owners:
            sid = str(src.get("id"))
            try:
                raw = fetcher(src.get("url"))
                data, convert = self._unpack_fetch_result(raw)
            except SourceFetchError as exc:
                results[sid] = {"id": sid, "ok": False, "error": str(exc)[:200],
                                "convert": getattr(exc, "convert", None)}
                continue
            except Exception as exc:  # noqa: BLE001 - 网络/转换失败是结果，不打断整批
                results[sid] = {"id": sid, "ok": False,
                                "error": str(exc)[:200], "convert": None}
                continue
            with self._lock:
                old_doc, old_state, _old_err = self._source_doc_state(src)
                old_names = (self._source_node_names_from_doc(old_doc)
                             if old_state == "ok" else [])
            prepared.append({"src": src, "sid": sid, "data": data,
                             "convert": convert, "old_names": old_names})
        reload_res = None
        reload_error = ""
        added_all = []
        removed_candidates = set()
        success_sids = []
        old_files = {}
        old_records = {}
        old_source_yaml = None
        old_source_meta = None
        old_source_meta_bytes = None
        old_source_groups = None
        old_runtime_bytes = None
        try:
            with self._lock:
                source_path = getattr(self, "source_path", None)
                if source_path and os.path.exists(source_path):
                    with open(source_path, "rb") as fh:
                        old_source_yaml = fh.read()
                else:
                    source_path = None
                meta = getattr(self, "source_meta", None)
                old_source_meta = copy.deepcopy(meta) if isinstance(meta, dict) else None
                old_source_groups = copy.deepcopy(getattr(self, "source_groups", None))
                if getattr(self, "runtime_dir", ""):
                    try:
                        old_source_meta_bytes = self._read_bytes_or_none(self._source_meta_path())
                    except Exception:  # noqa: BLE001
                        old_source_meta_bytes = None
                old_runtime_bytes = self._read_bytes_or_none(getattr(self, "runtime_path", None))
                for p in prepared:
                    src, sid = p["src"], p["sid"]
                    try:
                        old_records[sid] = dict(src)
                        path = self._source_file(sid)
                        try:
                            with open(path, "rb") as fh:
                                old_files[sid] = fh.read()
                        except OSError:
                            old_files[sid] = None
                        add_res = self.add_source(
                            p["data"], src.get("name") or "subscription.yaml",
                            url=src.get("url") or "", source_id=sid, merge=False)
                        new_names = self._node_names_from_bytes(p["data"])
                        same_content = bool(add_res.get("same_content"))
                        if same_content:
                            added, removed = [], []
                            unchanged = list(new_names)
                        else:
                            old_set, new_set = set(p["old_names"]), set(new_names)
                            added = [n for n in new_names if n not in old_set]
                            removed = [n for n in p["old_names"] if n not in new_set]
                            unchanged = [n for n in new_names if n in old_set]
                        p["add_res"] = add_res
                        p["added"] = added
                        p["removed"] = removed
                        p["unchanged"] = unchanged
                        p["same_content"] = same_content
                        added_all.extend(added)
                        removed_candidates.update(removed)
                        success_sids.append(sid)
                    except Exception as exc:  # noqa: BLE001 - 单来源解析/写盘失败不拖垮其他来源
                        results[sid] = {"id": sid, "ok": False,
                                        "error": str(exc)[:200],
                                        "convert": p.get("convert")}
                if success_sids:
                    try:
                        self.rebuild_source()
                        reload_res = self.reload()
                        # 刷新走 scoped 分析新增节点；不让自动线程下一拍对未变节点全量补查。
                        self._geo_pending = False
                    except Exception as exc:  # noqa: BLE001
                        reload_error = str(exc)[:200]
                        # 失败保留上次成功的来源文件与合并内容。
                        for sid in success_sids:
                            path = self._source_file(sid)
                            data = old_files.get(sid)
                            try:
                                if data is None:
                                    if os.path.exists(path):
                                        os.remove(path)
                                else:
                                    with open(path, "wb") as fh:
                                        fh.write(data)
                            except OSError:
                                pass
                            old_rec = old_records.get(sid)
                            live = self._find_source(sid)
                            if isinstance(old_rec, dict) and isinstance(live, dict):
                                live.clear()
                                live.update(old_rec)
                        if old_source_yaml is not None and source_path:
                            try:
                                self._write_state_text(
                                    source_path,
                                    old_source_yaml.decode("utf-8-sig", "replace"))
                            except Exception:  # noqa: BLE001
                                pass
                        elif source_path:
                            try:
                                if os.path.exists(source_path):
                                    os.remove(source_path)
                            except OSError:
                                pass
                        self.source_meta = old_source_meta
                        if getattr(self, "runtime_dir", ""):
                            try:
                                meta_path = self._source_meta_path()
                                if old_source_meta_bytes is None:
                                    if os.path.exists(meta_path):
                                        os.remove(meta_path)
                                else:
                                    self._write_state_bytes(meta_path, old_source_meta_bytes)
                            except Exception:  # noqa: BLE001
                                pass
                        self.source_groups = copy.deepcopy(old_source_groups or [])
                        runtime_path = getattr(self, "runtime_path", None)
                        if runtime_path:
                            try:
                                if old_runtime_bytes is None:
                                    if os.path.exists(runtime_path):
                                        os.remove(runtime_path)
                                else:
                                    self._write_state_bytes(runtime_path, old_runtime_bytes)
                            except Exception:  # noqa: BLE001
                                pass
                        # 旧配置已经还原，尽力让内核/内存运行态也回到旧配置。
                        try:
                            self.reload()
                        except Exception:  # noqa: BLE001
                            pass
                        added_all = []
                        removed_candidates = set()
                # 清理已删节点缓存（仍存在于其他来源/合并池的不清）。
                if removed_candidates:
                    still_used = set()
                    for other in list(self.sources):
                        doc, state, _err = self._source_doc_state(other)
                        if state == "ok":
                            still_used.update(self._source_node_names_from_doc(doc))
                    still_used.update(getattr(self, "node_list", None) or [])
                    purge = sorted(n for n in removed_candidates
                                   if n not in still_used)
                    if purge:
                        self._purge_node_caches(purge)
        except Exception as exc:  # noqa: BLE001 - 最外层兜底，别让 inflight 事件永不置位
            if not reload_error:
                reload_error = str(exc)[:200]
        # 锁外：只分析本次新增且仍在合并池里的节点（暂无延迟也要能拿到 IP/geo）。
        added_live = []
        live_names = set(getattr(self, "node_list", None) or [])
        per_source_live = {}
        for p in prepared:
            names = []
            for n in p.get("added") or []:
                if n in live_names and n not in names:
                    names.append(n)
            per_source_live[p["sid"]] = names
        for n in added_all:
            if n not in added_live and n in live_names:
                added_live.append(n)
        analysis = {"requested": len(added_live), "analyzed": 0, "failed": 0,
                    "status": "none", "reason": "", "skipped_budget": 0,
                    "skipped_cap": 0}
        if added_live and not reload_error:
            try:
                ipq_res = self.check_ip_quality(scope=added_live) or {}
                analyzed = 0
                quality = getattr(self, "node_quality", {}) or {}
                for n in added_live:
                    q = quality.get(n) if isinstance(quality, dict) else None
                    if isinstance(q, dict) and (
                            q.get("ip") or q.get("country")
                            or _num_or_none(q.get("lat")) is not None):
                        analyzed += 1
                analysis.update({
                    "analyzed": analyzed,
                    "failed": max(0, len(added_live) - analyzed),
                    "status": str(ipq_res.get("status") or ""),
                    "reason": str(ipq_res.get("reason") or ""),
                    "skipped_budget": int(ipq_res.get("skipped_budget") or 0),
                    "skipped_cap": int(ipq_res.get("skipped_cap") or 0),
                    "saved": bool(ipq_res.get("ips_saved")),
                    "write": ipq_res.get("write"),
                })
            except Exception as exc:  # noqa: BLE001 - 分析失败不阻塞来源刷新
                analysis.update({"failed": len(added_live),
                                 "status": "error",
                                 "reason": str(exc)[:200]})
        # 每来源 diff.analysis 只统计该来源本次新增且仍在合并池的节点；
        # 顶层 analysis 仍是整批聚合。
        quality_now = getattr(self, "node_quality", {}) or {}

        def _source_analysis(nodes):
            requested = len(nodes)
            if requested <= 0:
                return {"requested": 0, "analyzed": 0, "failed": 0,
                        "status": "none", "reason": "",
                        "skipped_budget": 0, "skipped_cap": 0}
            analyzed = 0
            for n in nodes:
                q = quality_now.get(n) if isinstance(quality_now, dict) else None
                if isinstance(q, dict) and (
                        q.get("ip") or q.get("country")
                        or _num_or_none(q.get("lat")) is not None):
                    analyzed += 1
            failed = max(0, requested - analyzed)
            agg_status = str(analysis.get("status") or "")
            if agg_status == "error":
                status = "error"
            elif failed == 0:
                status = "ok"
            elif analyzed == 0:
                status = "fail"
            else:
                status = "partial"
            return {
                "requested": requested,
                "analyzed": analyzed,
                "failed": failed,
                "status": status,
                "reason": (str(analysis.get("reason") or "")
                           if failed else ""),
                "skipped_budget": 0,
                "skipped_cap": 0,
            }
        # 写入运行记录 / 下一次窗口；所有 owner 一次落盘。
        with self._lock:
            for p in prepared:
                src, sid = p["src"], p["sid"]
                entry_res = results.get(sid)
                if entry_res is not None:
                    # 解析/写来源失败：保留旧内容（add_source 校验前不写），记失败并推进。
                    src["last_attempt"] = now
                    src["last_status"] = "failed"
                    src["last_error"] = entry_res.get("error") or "刷新失败"
                    src["last_diff"] = None
                    self._advance_source_next_run(src, now)
                    continue
                if reload_error:
                    res = {"id": sid, "ok": True,
                           "nodes": p["add_res"]["source"].get("nodes"),
                           "action": p["add_res"]["action"],
                           "saved": p["add_res"].get("saved", True),
                           "write": p["add_res"].get("write"),
                           "convert": p.get("convert")}
                    # 合并/重载失败按失败记（内容已回滚到上一份）。
                    src["last_attempt"] = now
                    src["last_status"] = "failed"
                    src["last_error"] = "刷新后重载失败: %s" % reload_error
                    src["last_diff"] = None
                    self._advance_source_next_run(src, now)
                    results[sid] = res
                    continue
                diff = {
                    "added": list(p.get("added") or []),
                    "removed": list(p.get("removed") or []),
                    "unchanged": len(p.get("unchanged") or []),
                    "added_count": len(p.get("added") or []),
                    "removed_count": len(p.get("removed") or []),
                    "unchanged_count": len(p.get("unchanged") or []),
                    "analysis": _source_analysis(per_source_live.get(sid, [])),
                }
                res = {
                    "id": sid, "ok": True,
                    "nodes": p["add_res"]["source"].get("nodes"),
                    "action": p["add_res"]["action"],
                    "saved": p["add_res"].get("saved", True),
                    "write": p["add_res"].get("write"),
                    "convert": p.get("convert"),
                    "same_content": bool(p.get("same_content")),
                    "diff": diff,
                }
                src["last_attempt"] = now
                src["last_run"] = now
                src["last_status"] = "ok"
                src["last_error"] = ""
                src["last_diff"] = self._compact_diff(diff)
                self._advance_source_next_run(src, now)
                results[sid] = res
            saved, write = self._save_sources()
            # 失败结果也要把运行记录/调度视图带出去。
            for p in prepared:
                sid = p["sid"]
                src = self._find_source(sid)
                if src is None:
                    continue
                res = results.get(sid)
                if res is None:
                    continue
                res["saved"] = bool(res.get("saved", True) and saved)
                res["write"] = res.get("write") or write
                res.update(self._source_schedule_view(src))
        # 没走到 prepared 的失败（拉取失败）也要更新来源记录。
        failed_fetch = [r for sid, r in results.items()
                        if sid not in {p["sid"] for p in prepared}]
        if failed_fetch:
            with self._lock:
                for r in failed_fetch:
                    src = self._find_source(r["id"])
                    if src is None:
                        continue
                    src["last_attempt"] = now
                    src["last_status"] = "failed"
                    src["last_error"] = r.get("error") or "刷新失败"
                    src["last_diff"] = None
                    self._advance_source_next_run(src, now)
                saved2, write2 = self._save_sources()
                for r in failed_fetch:
                    src = self._find_source(r["id"])
                    r["saved"] = bool(saved2)
                    r["write"] = write2
                    if src is not None:
                        r.update(self._source_schedule_view(src))
        # 汇总（保持既有字段；新增 diff 聚合）。
        if failed_fetch:
            saved, write = saved2, write2
        else:
            saved = all(r.get("saved", True) for r in results.values()) if results else True
            write = next((r.get("write") for r in results.values()
                          if r.get("saved") is False), None)
        aggregate = {
            "added_count": sum(len(p.get("added") or []) for p in prepared
                               if p["sid"] in results and not reload_error),
            "removed_count": sum(len(p.get("removed") or []) for p in prepared
                                 if p["sid"] in results and not reload_error),
            "unchanged_count": sum(len(p.get("unchanged") or []) for p in prepared
                                   if p["sid"] in results and not reload_error),
            "analysis": dict(analysis),
        }
        if reload_error:
            return {"ok": False, "error": "刷新后重载失败: %s" % reload_error,
                    "results": list(results.values()), "reload": None,
                    "saved": saved, "write": write, "diff": aggregate,
                    "trigger": trigger}
        return {"ok": True, "results": list(results.values()), "reload": reload_res,
                "saved": saved, "write": write, "diff": aggregate,
                "trigger": trigger}

    def refresh_url_sources(self, source_id=None, trigger="manual", now=None,
                            fetcher=None, source_ids=None, wait=True):
        """手动/定时共用的 URL 来源刷新：单飞、每批一次 merge/reload、diff 增量分析。"""
        now = self._now_ts() if now is None else float(now)
        fetcher = fetcher or getattr(self, "source_fetcher", None) or self._default_source_fetch
        if source_ids is not None:
            wanted = {str(x) for x in source_ids}
            targets = [s for s in self.sources
                       if s.get("url") and str(s.get("id")) in wanted]
        else:
            targets = [s for s in self.sources if s.get("url")]
            if source_id:
                targets = [s for s in targets if s.get("id") == source_id]
                if not targets:
                    raise ValueError("该来源没有订阅地址，无法刷新")
        if not targets:
            raise ValueError("没有带订阅地址的来源")
        guard = self._source_refresh_guard_obj()
        inflight = getattr(self, "_source_refresh_inflight", None)
        if not isinstance(inflight, dict):
            with _POOL_ATTR_LOCK:
                inflight = getattr(self, "_source_refresh_inflight", None)
                if not isinstance(inflight, dict):
                    inflight = {}
                    self._source_refresh_inflight = inflight
        owners, waiters, skipped = [], [], []
        with guard:
            for src in targets:
                sid = str(src.get("id"))
                cur = inflight.get(sid)
                if cur is not None:
                    if wait:
                        waiters.append((src, cur))
                    else:
                        skipped.append(sid)
                    continue
                entry = {"event": threading.Event(), "result": None, "error": None,
                         "trigger": trigger, "started": now}
                inflight[sid] = entry
                owners.append((src, entry))
        owner_results = {}
        by_id = {}
        if owners:
            try:
                owner_results = self._refresh_source_batch(
                    owners, trigger, now, fetcher)
                batch_results = owner_results.get("results") or []
                by_id = {r.get("id"): r for r in batch_results
                         if isinstance(r, dict)}
            except Exception as exc:  # noqa: BLE001
                for src, _entry in owners:
                    sid = str(src.get("id"))
                    by_id[sid] = {"id": sid, "ok": False, "error": str(exc)[:200],
                                  "convert": None}
                owner_results = {"ok": False, "error": str(exc)[:200],
                                 "results": list(by_id.values()), "reload": None,
                                 "saved": False, "write": None, "trigger": trigger}
            finally:
                for src, entry in owners:
                    sid = str(src.get("id"))
                    entry["result"] = by_id.get(sid)
                    with guard:
                        if inflight.get(sid) is entry:
                            inflight.pop(sid, None)
                    entry["event"].set()
        waiter_results = {}
        for src, entry in waiters:
            entry["event"].wait()
            if entry.get("error") is not None:
                waiter_results[str(src.get("id"))] = {
                    "id": str(src.get("id")), "ok": False,
                    "error": str(entry["error"])[:200], "convert": None}
            else:
                waiter_results[str(src.get("id"))] = entry.get("result")
        ordered = []
        for src in targets:
            sid = str(src.get("id"))
            if sid in by_id:
                ordered.append(by_id[sid])
            elif sid in waiter_results:
                r = waiter_results[sid]
                if isinstance(r, dict):
                    ordered.append(dict(r))
        if owners:
            base = owner_results if isinstance(owner_results, dict) else {}
            payload = {
                "ok": bool(base.get("ok", True)),
                "results": ordered,
                "reload": base.get("reload"),
                "saved": bool(base.get("saved", True)),
                "write": base.get("write"),
                "diff": base.get("diff"),
                "trigger": trigger,
            }
            if base.get("error"):
                payload["error"] = base["error"]
            if skipped:
                payload["skipped_running"] = skipped
            return payload
        return {"ok": True, "results": ordered, "reload": None,
                "saved": True, "write": None,
                "diff": None, "trigger": trigger,
                "skipped_running": skipped}

    def scheduler_tick(self, now=None):
        """调度器一拍：到点来源刷新（失败也推进 next_run，不补跑错过的窗口）。"""
        now = self._now_ts() if now is None else float(now)
        due = []
        for src in list(self.sources):
            cron = src.get("cron") if isinstance(src.get("cron"), str) else ""
            cron = cron.strip()
            if not cron or not src.get("enabled", True):
                continue
            try:
                parse_cron(cron)
            except ValueError:
                continue
            nxt = self._num_or_none(src.get("next_run"))
            if nxt is None:
                try:
                    src["next_run"] = cron_next_run(cron, now)
                except ValueError:
                    src["next_run"] = None
                continue
            if nxt <= now:
                due.append(str(src.get("id")))
        if not due:
            return {"triggered": [], "results": [], "skipped_running": [], "now": now}
        try:
            res = self.refresh_url_sources(
                trigger="scheduler", now=now,
                fetcher=getattr(self, "source_fetcher", None) or self._default_source_fetch,
                source_ids=due, wait=False)
        except Exception as exc:  # noqa: BLE001 - 调度线程不许被一次失败打死
            self.log("source cron refresh error: %s" % exc)
            return {"triggered": due, "results": [], "error": str(exc),
                    "skipped_running": [], "now": now}
        return {"triggered": due,
                "results": res.get("results") or [],
                "skipped_running": res.get("skipped_running") or [],
                "diff": res.get("diff"), "now": now}

    def _cron_loop(self):
        stop = self._cron_stop
        while not stop.wait(1.0):
            try:
                self.scheduler_tick()
            except Exception as exc:  # noqa: BLE001
                self.log("source cron scheduler error: %s" % exc)

    def ensure_source_scheduler(self):
        thread = getattr(self, "_cron_thread", None)
        if thread is not None and thread.is_alive():
            return
        stop = getattr(self, "_cron_stop", None)
        if stop is None:
            stop = self._cron_stop = threading.Event()
        else:
            stop.clear()
        thread = threading.Thread(target=self._cron_loop,
                                  name="source-cron", daemon=True)
        self._cron_thread = thread
        thread.start()

    def stop_source_scheduler(self):
        stop = getattr(self, "_cron_stop", None)
        if stop is not None:
            stop.set()

    def _source_doc_and_reason(self, src):
        """读一条来源文件：返回 ``(doc, reason)``，读成功时 ``reason`` 是 ``None``。

        ``_source_doc`` 只需要文档，合并层却还要说清「这条来源为什么没进来」：
        文件被删、YAML 坏了都只回一个 ``None`` 的话，整条来源消失是静默的。
        这里把原因一并带出来，但**不抛**——坏一条来源只隔离它自己。
        """
        path = self._source_file(src.get("id"))
        try:
            with open(path, "rb") as fh:
                raw = fh.read().decode("utf-8-sig", "replace")
        except FileNotFoundError:
            return None, "文件不见了（%s）" % path
        except OSError as exc:
            return None, "文件读不出来（%s）" % exc
        try:
            return yaml.safe_load(raw), None
        except yaml.YAMLError as exc:
            lines = str(exc).strip().splitlines()
            detail = lines[0] if lines else type(exc).__name__
            return None, "YAML 解析失败（%s）" % detail

    @staticmethod
    def _source_label(src):
        """日志里的来源称呼：名字优先，没名字才退回 id。"""
        return str(src.get("name") or src.get("id") or "(未命名来源)")

    @staticmethod
    def _source_label_with_id(src):
        """排查用：名字 + id 一起给，两条来源重名时也分得清是哪条。"""
        label = Pool._source_label(src)
        sid = src.get("id")
        return "%s (id=%s)" % (label, sid) if sid else label

    def _source_doc_state(self, src):
        """读来源文件，返回 ``(doc, state, error)``。

        ``state`` 只允许 ``ok`` / ``missing`` / ``unreadable`` 三种；面板据此决定
        「节点数」能不能显示成数字。读不到时绝不返回 0——0 会被读成「文件里没有
        节点」，而实际是文件没了/读不懂，两件事的修法不同（item 161）。
        """
        path = self._source_file(src.get("id"))
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except FileNotFoundError:
            return None, "missing", "来源文件读不到（不存在；导入记录还在）"
        except OSError as exc:
            return None, "unreadable", "来源文件读不出来：%s" % exc
        try:
            doc = yaml.safe_load(raw.decode("utf-8-sig", "replace"))
        except yaml.YAMLError as exc:
            return None, "unreadable", "YAML 解析失败：%s" % str(exc).splitlines()[0]
        if not isinstance(doc, dict):
            return None, "unreadable", "配置根节点不是映射"
        if "proxies" in doc and not isinstance(doc.get("proxies"), list):
            return None, "unreadable", "proxies 不是列表"
        return doc, "ok", ""

    def _source_doc(self, src):
        doc, _state, _error = self._source_doc_state(src)
        return doc

    @staticmethod
    def _source_node_names_from_doc(doc):
        if not isinstance(doc, dict):
            return []
        return [str(p.get("name")) for p in (doc.get("proxies") or [])
                if isinstance(p, dict) and p.get("name")]

    def _source_node_names(self, src):
        return self._source_node_names_from_doc(self._source_doc(src))

    def _source_merge_audit(self):
        """按 ``rebuild_source()`` 的规则，给来源视图算「进了配置几个 / 为什么没进」。

        合并的两道门和 ``rebuild_source()`` 一致：内容指纹去重（``node_fingerprint``
        不看名字）与同名跳过；缺 ``type`` 的条目也会被跳过。顺序同样是
        ``(order, id)``。这里只读、不写 ``source.yaml``，差额原因只保留第一条，
        但各类计数分开给，面板不用自己再猜一遍。

        返回的 ``names`` 是文件里读到的节点名，仅供 ``sources_view`` 算测量/可用
        计数，不会原样发给面板（节点清单太大，也不是来源页要回答的问题）。
        """
        audit = {}
        seen_fp = {}
        seen_names = {}
        ordered = sorted(self.sources,
                         key=lambda s: (s.get("order", 0), str(s.get("id"))))
        for src in ordered:
            sid = str(src.get("id") or "")
            doc, state, error = self._source_doc_state(src)
            rec = {
                "names": None,
                "file_state": state,
                "file_error": error,
                "file_nodes": None,
                "merged_count": 0,
                "skipped_count": 0,
                "duplicate_count": 0,
                "other_source_duplicate_count": 0,
                "name_conflict_count": 0,
                "invalid_count": 0,
                "skip_reason": "",
            }
            if state != "ok":
                audit[sid] = rec
                continue
            names = self._source_node_names_from_doc(doc)
            rec["names"] = names
            rec["file_nodes"] = len(names)
            if not src.get("enabled", True):
                rec["skipped_count"] = len(names)
                rec["skip_reason"] = "来源已停用，不参与合并（启用后才会进配置）"
                audit[sid] = rec
                continue
            label = str(src.get("name") or src.get("id") or "未知来源")
            merged_names = []
            for p in doc.get("proxies") or []:
                if not isinstance(p, dict) or not p.get("name"):
                    continue
                if not p.get("type"):
                    rec["invalid_count"] += 1
                    if not rec["skip_reason"]:
                        rec["skip_reason"] = "节点缺少 type，未进配置"
                    continue
                name = str(p["name"])
                fp = self.node_fingerprint(p)
                if fp in seen_fp:
                    rec["duplicate_count"] += 1
                    owner_id, owner_label = seen_fp[fp]
                    if owner_id != sid:
                        rec["other_source_duplicate_count"] += 1
                    if not rec["skip_reason"]:
                        rec["skip_reason"] = (
                            "与来源 %s 的节点内容重复（同内容指纹）" % owner_label)
                    continue
                if name in seen_names:
                    rec["name_conflict_count"] += 1
                    if not rec["skip_reason"]:
                        rec["skip_reason"] = (
                            "与来源 %s 的%s同名（%s）"
                            % (seen_names[name][0], seen_names[name][1], name))
                    continue
                merged_names.append(name)
                seen_fp[fp] = (sid, label)
                seen_names[name] = (label, "节点")
                rec["merged_count"] += 1
            rec["skipped_count"] = rec["file_nodes"] - rec["merged_count"]
            # rebuild_source 会在每个有节点的来源后面登记「[来源] 名称」分组；
            # 后面的节点撞上这个组名同样会被同名跳过。照着登记，别只算节点名。
            if merged_names:
                group_name = "[来源] %s" % label
                base = group_name
                n = 2
                while group_name in seen_names:
                    group_name = "%s (%d)" % (base, n)
                    n += 1
                seen_names[group_name] = (label, "分组")
            audit[sid] = rec
        return audit

    def _compose_merged_source(self, candidate=None):
        """按现有合并规则生成 source.yaml 文本与统计，不写盘（供重建与启动核对共用）。"""
        sources = self.sources
        if candidate is not None:
            sources = [candidate if s["id"] == candidate["id"] else s for s in sources]
        enabled = [s for s in sources if s.get("enabled", True)]
        merged = {
            "allow-lan": True,
            "mode": "rule",
            "log-level": "info",
            "proxies": [],
            "proxy-groups": [],
            "rules": [],
        }
        seen_fp = {}
        seen_names = set()
        # 这一轮「进来几个、出去几个、按什么规则少掉的」必须对得上账：proxies_in
        # 只数通过 name/type 校验、真正进入去重判定的节点，因此
        # proxies_in == proxies_out + dedupe_fp + dedupe_name。
        # dropped_sources 是整条没进合并结果的来源（读不出来 / 没有可用节点 /
        # 节点全部被别的来源去重），收尾把名字一起给出来。
        name_source = {}
        per_source = []
        dropped_sources = []
        name_conflicts = []
        dedupe_fp = 0
        dedupe_name = 0
        proxies_in = 0
        valid_targets = set()
        carried_groups = []
        carried_rules = []
        carried_providers = {}
        for src in sorted(enabled, key=lambda s: (s.get("order", 0), str(s.get("id")))):
            label = self._source_label(src)
            doc, reason = self._source_doc_and_reason(src)
            expected = src.get("nodes")
            expected_text = ("%d 个节点" % expected) if isinstance(expected, int) else "节点数未知"
            if not isinstance(doc, dict):
                dropped_sources.append(label)
                self.log("source %s 未参与合并：%s；本应 %s"
                         % (self._source_label_with_id(src),
                            reason or "内容为空或根节点不是映射", expected_text))
                continue
            names = []
            valid_here = 0
            for p in doc.get("proxies") or []:
                if not isinstance(p, dict) or not p.get("name") or not p.get("type"):
                    continue
                valid_here += 1
                proxies_in += 1
                name = str(p["name"])
                fp = self.node_fingerprint(p)
                if fp in seen_fp:
                    dedupe_fp += 1
                    continue
                if name in seen_names:
                    dedupe_name += 1
                    name_conflicts.append(
                        (name, label, name_source.get(name) or "先出现的来源"))
                    continue
                merged["proxies"].append(p)
                seen_fp[fp] = name
                seen_names.add(name)
                name_source[name] = label
                names.append(name)
            if not names:
                dropped_sources.append(label)
                if valid_here:
                    why = "节点全部被去重（有效 %d 个，留下 0 个）" % valid_here
                else:
                    why = "没有可合并的节点（proxies 为空或条目缺 name/type）"
                self.log("source %s 未参与合并：%s；本应 %s"
                         % (self._source_label_with_id(src), why, expected_text))
                continue
            group_name = "[来源] %s" % (src.get("name") or src.get("id"))
            base = group_name
            n = 2
            while group_name in seen_names:
                group_name = "%s (%d)" % (base, n)
                n += 1
            merged["proxy-groups"].append({
                "name": group_name, "type": "select", "proxies": names + ["DIRECT"],
            })
            seen_names.add(group_name)
            valid_targets.add(group_name)
            per_source.append({"id": src.get("id"), "name": src.get("name"), "group": group_name, "nodes": names})
            for g in doc.get("proxy-groups") or []:
                if isinstance(g, dict) and g.get("name"):
                    carried_groups.append(g)
            # rule-providers 是 RULE-SET 规则的内容来源，不能只搬 rules 不搬它：
            # 否则合并出来的配置带着 `RULE-SET,x,DIRECT` 却没有 x 的定义，内核
            # 直接 `rule set [x] not found` fatal，整池起不来（2026-12-14 线上）。
            # 同名冲突保留先出现的：来源按 order 排序，先出现的是运维的原始定义；
            # 后一个来源用同名但不同 URL 的 provider 属于真冲突，换掉会让前面的
            # 规则内容悄悄变，所以宁可不换（不静默漂移）。
            providers = doc.get("rule-providers")
            if isinstance(providers, dict):
                for pname, pdef in providers.items():
                    if not pname or not isinstance(pdef, dict):
                        continue
                    carried_providers.setdefault(str(pname), pdef)
            carried_rules.extend(doc.get("rules") or [])
        if not merged["proxies"]:
            if candidate is not None and not candidate["enabled"]:
                raise ConfigError("未停用：其他来源没有可合并的节点，请先导入或启用有节点的来源，或修复缺失的来源文件")
            raise ConfigError("所有来源都没有可用节点（或都已停用）")
        if carried_providers:
            merged["rule-providers"] = carried_providers
        valid_targets.update(seen_names)
        valid_targets.update(SPECIAL_PROXIES)
        # 汇总出口：全部节点，运维从一个组里挑
        all_names = [str(p["name"]) for p in merged["proxies"]]
        merged["proxy-groups"].append({
            "name": "汇总出口", "type": "select", "proxies": all_names + ["DIRECT"],
        })
        valid_targets.add("汇总出口")
        # 来源自带的组：成员过滤到存活名字，空了就丢
        for g in carried_groups:
            gname = str(g.get("name"))
            if gname in seen_names:
                continue
            members = [m for m in (g.get("proxies") or []) if isinstance(m, str) and (m in valid_targets or m in seen_names)]
            if not members:
                continue
            item = dict(g)
            item["proxies"] = members
            merged["proxy-groups"].append(item)
            seen_names.add(gname)
            valid_targets.add(gname)
        # 规则：目标不存在的丢弃，末尾保证有 MATCH
        out_rules = []
        for r in carried_rules:
            if not isinstance(r, str) or not r.strip():
                continue
            target = r.rsplit(",", 1)[-1].strip()
            if "," not in r:
                continue
            if target not in valid_targets:
                continue
            if r not in out_rules:
                out_rules.append(r)
        # 第二道：目标合法不代表依赖齐全。RULE-SET 引用的 provider 不在合并后的
        # rule-providers 里就整条丢，宁可少一条规则也不能交一份必 fatal 的配置。
        out_rules, _ = self._drop_rule_set_without_provider(
            out_rules, carried_providers, "merge sources")
        if not any(r.upper().startswith("MATCH,") for r in out_rules):
            out_rules.append("MATCH,汇总出口")
        merged["rules"] = out_rules
        text = yaml.safe_dump(merged, allow_unicode=True, sort_keys=False, default_flow_style=False)
        info = {
            "sources": len(per_source),
            "nodes": len(all_names),
            "groups": per_source,
            "enabled_count": len(enabled),
            "dropped_sources": dropped_sources,
            "name_conflicts": name_conflicts,
            "proxies_in": proxies_in,
            "dedupe_fp": dedupe_fp,
            "dedupe_name": dedupe_name,
        }
        return text, info

    def _write_merged_source(self, text, info):
        """把合并结果写进 source.yaml、更新 source_meta/source_groups 并记日志。"""
        # 合并结果就是内核唯一读的那份源配置：写到一半被 kill，下次启动读到的是半截 yaml。
        self._write_state_text(self.source_path, text)
        # 「合并 N 个来源」与这次合并的时刻是导入那一刻的事实，必须落盘：不落盘的话
        # 重启后只剩 `os.path.basename(source_path)`，时间是启动时现编的。
        encoded = text.encode("utf-8")
        ts, at = self._stamp_now()
        merged_name = "合并 %d 个来源" % len(info.get("groups") or [])
        self.source_meta = self._source_meta(
            encoded, merged_name,
            record={"name": merged_name, "imported_ts": ts, "imported_at": at})
        self._save_source_meta(self.source_meta)
        self.source_groups = info.get("groups") or []
        dropped = info.get("dropped_sources") or []
        dropped_text = ("(%s)" % ", ".join(dropped)) if dropped else ""
        self.log("sources=%d dropped_sources=%d%s proxies_in=%d proxies_out=%d "
                 "dedupe_fp=%d dedupe_name=%d"
                 % (info.get("enabled_count", 0), len(dropped), dropped_text,
                    info.get("proxies_in", 0), info.get("nodes", 0),
                    info.get("dedupe_fp", 0), info.get("dedupe_name", 0)))
        conflicts = info.get("name_conflicts") or []
        for name, later, kept in conflicts[:5]:
            self.log("名字 %s 来自来源 %s 与 %s 冲突，保留 %s"
                     % (name, later, kept, kept))
        if len(conflicts) > 5:
            self.log("同名冲突其余 …共 %d 条" % len(conflicts))

    def rebuild_source(self, candidate=None):
        """把所有启用来源合并成 source.yaml。

        · 节点按内容指纹去重，同一节点只保留第一次出现的名字；
        · 每个来源生成一个 `[来源] 名称` 分组，便于快速切换与批量启停；
        · 再生成一个 `汇总出口` 分组，装全部存活节点；
        · 规则原样保留，但目标已不存在的规则会被剔除，避免整份配置加载失败。

        一条来源读不出来（文件被删 / YAML 坏了）只隔离它自己，**不抛异常**，别的
        来源照常合并；但「哪条来源没了、为什么、本应有多少节点」必须进日志，不能
        静默。收尾一行汇总 sources/dropped_sources/proxies_in/proxies_out/dedupe_*；
        同名不同内容的冲突单独再记一句（最多列 5 条）。
        """
        text, info = self._compose_merged_source(candidate=candidate)
        self._write_merged_source(text, info)
        return {"sources": info["sources"], "nodes": info["nodes"],
                "groups": info["groups"]}

    def set_nodes_disabled(self, names, disabled):
        """批量启用/停用节点，只写一次盘，由调用方统一 reload。"""
        names = [str(n).strip() for n in (names or []) if str(n).strip()]
        if not names:
            raise PoolError("至少选择一个节点")
        if disabled:
            self.disabled_nodes.update(names)
        else:
            self.disabled_nodes.difference_update(names)
        saved, write = self._save_disabled()
        return {"changed": len(names), "disabled": bool(disabled),
                "saved": saved, "write": write}

    def _probe_listener(self):
        return [
            {"name": "HUB-IN-PROBE", "type": "mixed", "port": self.ipq_port, "proxy": GROUP_PROBE, "listen": "127.0.0.1"},
        ]

    # `RULE-SET,<provider>,...`。逻辑规则里也内嵌同一个写法
    # （`AND,((RULE-SET,x),(DOMAIN,y)),DIRECT`），所以按整条规则扫，不按逗号切：
    # 切出来的第二段在逻辑规则里是 `((RULE-SET`，会把 provider 名看错。
    RULE_SET_REF = re.compile(r"RULE-SET,\s*([^,()\s]+)")

    def _drop_rule_set_without_provider(self, rules, providers, where):
        """丢掉引用了不存在的 rule-providers 的规则；返回（留下的规则, 缺的 provider 计数）。

        内核碰到这种规则是 fatal——`rules[0] [RULE-SET,x,DIRECT] error: rule set [x]
        not found`——整份配置加载不了，nodes/runtime 全没了。所以宁可丢一条规则，也
        不能把必定 fatal 的配置交给内核；丢了几条、缺哪几个 provider 必须进日志，
        不能静默（静默丢规则会让运维以为规则还在生效）。

        `providers` 不是映射（整份配置没有 rule-providers 段）就当作一个都没有。
        """
        known = providers if isinstance(providers, dict) else {}
        kept = []
        missing = {}
        for rule in rules or []:
            if not isinstance(rule, str):
                # 形状不对的规则不在这里替内核判：原样留着，让内核自己报。
                kept.append(rule)
                continue
            used = {m.group(1) for m in self.RULE_SET_REF.finditer(rule)}
            absent = sorted(p for p in used if p not in known)
            if not absent:
                kept.append(rule)
                continue
            for pname in absent:
                missing[pname] = missing.get(pname, 0) + 1
        if missing:
            self.log("%s: dropped %d rules referencing missing rule-providers: %s"
                     % (where, len(rules or []) - len(kept),
                        ", ".join("%s×%d" % (p, n) for p, n in sorted(missing.items()))))
        return kept, missing

    def _phase1_doc(self, doc):
        removed = {}
        for key in PORT_KEYS:
            if key in doc:
                removed[key] = doc.pop(key)
        user_listeners = doc.pop("listeners", None)
        doc["external-controller"] = self.controller_addr
        doc["secret"] = self.secret
        doc["log-level"] = "info"
        doc["listeners"] = self._probe_listener() + self._local_listeners()
        groups = doc.get("proxy-groups")
        if not isinstance(groups, list):
            groups = []
            doc["proxy-groups"] = groups
        # 端口条目的组在 _phase2_doc 里按条目生成；这里只补探测组。
        existing = {g.get("name") for g in groups if isinstance(g, dict)}
        if GROUP_PROBE not in existing:
            groups.append({"name": GROUP_PROBE, "type": "select", "proxies": ["DIRECT"]})
        # 交给内核之前的最后一道：升级前由旧版合并写下的 source.yaml 里只有 rules、
        # 没有 rule-providers，开机 reload 会照旧 fatal。这里先把引用缺失的 RULE-SET
        # 规则剔掉，让池子先起来；重建来源后这些规则会随 provider 一起回来。
        rules = doc.get("rules")
        if isinstance(rules, list):
            doc["rules"], _ = self._drop_rule_set_without_provider(
                rules, doc.get("rule-providers"), "load config")
        return removed, (len(user_listeners) if isinstance(user_listeners, list) else 0)

    def _drop_disabled(self, doc):
        """Remove disabled nodes from the config before mihomo loads it.

        Drops them from ``proxies`` and from every ``proxy-groups`` member
        list. A group that still referenced a node we removed would make the
        whole config fail to load, so the reference must go too. Nodes that
        come from ``proxy-providers`` are not in ``proxies`` here; those are
        filtered by name later (``names``), which keeps them out of the pool's
        groups and port entries even though mihomo still holds them.
        Returns the names actually removed from ``proxies``.
        """
        if not self.disabled_nodes:
            return set()
        dropped = set()
        proxies = doc.get("proxies")
        if isinstance(proxies, list):
            kept = []
            for p in proxies:
                if isinstance(p, dict) and str(p.get("name") or "") in self.disabled_nodes:
                    dropped.add(str(p.get("name")))
                else:
                    kept.append(p)
            doc["proxies"] = kept
        groups = doc.get("proxy-groups")
        if isinstance(groups, list):
            for g in groups:
                if not isinstance(g, dict):
                    continue
                members = g.get("proxies")
                if isinstance(members, list):
                    g["proxies"] = [m for m in members if str(m) not in self.disabled_nodes]
            # 成员被剔空的组必须删掉：mihomo 对「proxies 为空且没有 use」
            # 的组直接拒绝整份配置（proxy group[N]: `use` or `proxies`
            # missing），只剔成员不删组会让一次批量禁用把网关打挂。
            kept_groups = []
            for g in groups:
                if not isinstance(g, dict):
                    kept_groups.append(g)
                    continue
                if g.get("use"):
                    kept_groups.append(g)
                    continue
                members = g.get("proxies")
                if isinstance(members, list) and not members:
                    continue
                kept_groups.append(g)
            doc["proxy-groups"] = kept_groups
            # 组被删掉后，指向它的规则会变成「proxy [X] not found」，
            # mihomo 同样拒绝整份配置。这类规则只能一并剔除，流量落回
            # 末尾的 MATCH（走代理出口），而不是悄悄改走 DIRECT。
            valid = set()
            for p in doc.get("proxies") or []:
                if isinstance(p, dict) and p.get("name"):
                    valid.add(str(p["name"]))
            for g in kept_groups:
                if isinstance(g, dict) and g.get("name"):
                    valid.add(str(g["name"]))
            valid.update(SPECIAL_PROXIES)
            rules = doc.get("rules")
            if isinstance(rules, list):
                doc["rules"] = [
                    r for r in rules
                    if isinstance(r, str) and "," in r
                    and r.rsplit(",", 1)[-1].strip() in valid
                ]
        return dropped

    def _entry_password(self, port, username):
        """条目的账号密码：由安装密钥 + 端口 + 用户名派生，重载后不变。

        存进 port_entries.json 也可以，但那样密码会跟着条目到处复制；派生值
        只在本机算得出来，重载/重启后仍然一致，客户端不用重配。
        """
        salt = str(getattr(self, "secret", "") or "mihomo-pool")
        raw = "%s:%d:%s" % (salt, int(port), username)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]

    @staticmethod
    def _specify_users(port, members):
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

    # ── 每节点的最短路径（自动链式） ─────────────────────────────────────────
    def resolve_path(self, name, _seen=None, _depth=0):
        """给一个节点算「最短路径」，返回 [节点, 中转, …]（第一个是落点，后面是拨号链）。

        - 直连延迟 ≤ 门限 → 就是它自己，一条直连。
        - 否则在健康节点里找中转：估算 = 延迟(中转) + 大圆距离/100km/ms + 握手开销，
          取最小；中转自己若也是链式，就接着拼（深度上限 3，再多只会更慢）。
        - 成环、超深、没有可用中转 → 返回 [name]（直连），让上层按实际情况处理。
        """
        states = self._chain_states() if getattr(self, "node_chains", None) else {}
        st = states.get(name)
        if st:
            # 节点级链式优先于自动取路；配置无效时也不退回自动/直连。
            if st.get("effective") and len(st.get("path") or []) > 1:
                return list(st["path"])
            return [name]
        _seen = set() if _seen is None else _seen
        settings = getattr(self, "settings", None) or {}
        max_ms = int(settings.get("max_ms") or 500)
        delays = getattr(self, "last_delays", None) or {}
        delay = delays.get(name)
        if isinstance(delay, int) and delay <= max_ms:
            return [name]
        if name in _seen or _depth >= AUTO_PATH_MAX_HOPS - 1:
            return [name]
        _seen = _seen | {name}
        geo, _src = self.node_geo(name)
        if geo is None:
            return [name]
        best = None
        for cand in (getattr(self, "node_list", None) or []):
            if cand == name or cand in _seen:
                continue
            cd = delays.get(cand)
            if not isinstance(cd, int) or cd > max_ms:
                continue  # 中转本身必须是健康的
            cgeo, _ = self.node_geo(cand)
            if cgeo is None:
                continue
            est = cd + haversine_km(cgeo, geo) / KM_PER_MS + CHAIN_OVERHEAD_MS
            if best is None or est < best[0]:
                best = (est, cand)
        if best is None:
            return [name]
        sub = self.resolve_path(best[1], _seen, _depth + 1)
        return [name] + sub

    def node_paths(self):
        """所有节点的最短路径（节点页展示用）。"""
        out = {}
        for name in self.node_list:
            path = self.resolve_path(name)
            out[name] = path if len(path) > 1 else []
        return out

    def _path_key(self, path):
        return "AUTO-" + hashlib.sha1("|".join(path).encode("utf-8")).hexdigest()[:10]

    def _ensure_path_proxy(self, name, proxies, by_name, cache, depth=0):
        """把「节点 + 它的最短路径」变成配置里能用的代理名，必要时合成链式代理。

        拼装规则（mihomo：`dialer-proxy: X` 表示「我的连接经 X 拨出去」）：
        落点节点 N 经中转 T → 复制 N 的字段 + dialer-proxy: T。
        中转 T 自己若也是链式，就先把 T 的链式代理合成好，再让 N 指向它——
        这就是「链式拼链式」：两段各自的最短路径接在一起。
        """
        states = self._chain_states() if getattr(self, "node_chains", None) else {}
        if name in states:
            # 有效节点级链式已注入运行配置的节点定义；无效时也不走自动链式。
            return name if name in by_name else None
        path = self.resolve_path(name)
        if len(path) <= 1:
            return name if name in by_name else None
        key = self._path_key(path)
        if key in cache:
            return cache[key]
        target = path[0]
        src = by_name.get(target)
        if src is None:
            return None
        dialer = path[1]
        if depth < AUTO_PATH_MAX_HOPS:
            dialer_name = self._ensure_path_proxy(dialer, proxies, by_name, cache, depth + 1) or dialer
        else:
            dialer_name = dialer
        proxy = dict(src)
        proxy["name"] = key
        proxy["dialer-proxy"] = dialer_name
        proxies.append(proxy)
        cache[key] = key
        return key

    def _delay_state(self, name, batch=None):
        """测速口径的状态：``(measured_ok, 可读片段)``，片段空串表示测速达标。

        **这不是生死判据。** 线上反证（2026-12-12）：条目 20004 的落点与 via 在
        节点表里都是 ``delay_ms: null / availability: timeout``，实测 3.7s 仍然通，
        出口还是落点自己的 IP。测速一次打 301 个节点、超时 3s 就记 ``"x"``，慢节点
        很容易被记成超时——所以这里的结果只用来写「偏慢 / 未测速」的提示，不用来
        决定要不要把 via 从拨号链里摘掉。判据与 ``resolve_path`` 的选路口径一致。

        ``batch`` 是 ``(延迟, 时刻)``，由调用方一次读好传进来：文字里的
        「timeout / 偏慢」是一个**测量结论**，而同一个结论在换订阅、重启、几小时不测速
        之后完全可能是过期的。以前这里读 ``self.last_delays``、节点表读
        ``_visible_delays_with_ts()``，两处各挑一份：一个节点可以在节点页显示「未测」、
        在条目表里被判「测速 timeout」。现在同一个函数给同一批数，提示也带上这批数是
        哪一刻的（给不出时点就写「不知道是哪次测的」，不拿此刻冒充）。
        """
        delays, stamp = self._visible_delays_with_ts() if batch is None else batch
        delays = delays or {}
        when = self._delays_when_text(stamp)
        settings = getattr(self, "settings", None) or {}
        max_ms = int(settings.get("max_ms") or 500)
        delay = delays.get(name)
        disabled = name in (getattr(self, "disabled_nodes", None) or ())
        ok, reason = node_availability(delay, max_ms, disabled, name in delays)
        if ok:
            return True, ""
        if reason == "disabled":
            return False, "已停用：%s" % name
        if reason == "untested":
            # 「没测过」也是这批测速说的事：它是哪一刻的，就得说哪一刻。
            return False, "未测速：%s（这批测速里没有它的结果%s）" % (name, when)
        if isinstance(delay, int):
            return False, "偏慢：%s（%dms > 门限 %dms%s）" % (name, delay, max_ms, when)
        return False, "偏慢：%s（测速 timeout，门限 %dms%s）" % (name, max_ms, when)

    def _entry_reasons(self, made, skips, skip_kinds):
        """条目「不是纯绿」的原因清单，带 kind，面板与自动化不用猜文案。"""
        out = []
        for item in made:
            if self._probe_says_ok(item["port"]):
                continue
            for kind, text in item.get("hints") or ():
                out.append({"port": item["port"], "kind": kind, "reason": text})
        for port in sorted(skip_kinds):
            out.append({"port": port, "kind": skip_kinds[port], "reason": skips.get(port, "")})
        return out

    @staticmethod
    def _reasons_log(stats):
        """生成结果里的提示写进日志：不开面板也能看见原因，不静默。"""
        reasons = (stats or {}).get("entry_reasons") or []
        if not reasons:
            return ""
        return "，提示 " + " | ".join(
            "%d %s" % (r["port"], r["reason"]) for r in reasons)

    def _probe_of(self, port):
        """该端口上一次「测通」的结果（本次进程内，重启就没了）。"""
        probes = getattr(self, "_last_probes", None)
        if probes is None:
            probes = self._last_probes = {}
        return probes.get(int(port)) or {}

    def _record_probe(self, port, result):
        """记下「测通」的结果：这是判「实测不通」唯一凭据，不额外探活。

        只存最近一次、只在内存里（重启后要重新测一次）；条目状态按
        ``PROBE_STATE_TTL_S`` 判它新不新鲜，过期就退回测速口径，免得一条旧失败
        把条目永远钉死。
        """
        probes = getattr(self, "_last_probes", None)
        if probes is None:
            probes = self._last_probes = {}
        probes[int(port)] = {
            "ok": bool(result.get("ok")),
            "ms": int(result.get("ms") or 0),
            "ip": str(result.get("ip") or ""),
            "error": str(result.get("error") or ""),
            "ts": time.time(),
        }

    @staticmethod
    def _age_text(age_s):
        """N 秒/分钟/小时/天前：只回答「是刚才的还是昨天的」，不显示小数。

        「测通」的失败原因与「偏慢」的提示共用这一个函数：同一件事（某个测量距今多久）
        在两处算，就不能各写一份格式——面板那边也有同名的年龄文案，粒度要对得上。
        """
        age_s = int(max(0, age_s or 0))
        if age_s < 90:
            return "%d 秒前" % age_s
        if age_s < 3600:
            return "%d 分钟前" % (age_s // 60)
        if age_s < 86400:
            return "%d 小时前" % (age_s // 3600)
        return "%d 天前" % (age_s // 86400)

    @classmethod
    def _delays_when_text(cls, stamp):
        """这批延迟是哪一刻的，写成能嵌进原因短句的后缀。

        ``"；按 10 分钟前那次测速"``，或者——给不出时点时的 ``"；不知道是哪次测的"``。
        绝不能退回 ``"；按 0 秒前那次测速"``：那是把「不知道」写成「刚测的」，比不说更坏。
        """
        age = cls._age_since(stamp)
        if age is None:
            return "；不知道是哪次测的"
        return "；按 %s那次测速" % cls._age_text(age)

    def _probe_says_ok(self, port):
        """「测通」成功且还新鲜：比测速可信，条目算可用、也不必再喊「偏慢」。"""
        probe = self._probe_of(port)
        if not probe or not probe.get("ok"):
            return False
        return time.time() - float(probe.get("ts") or 0) <= PROBE_STATE_TTL_S

    def _chain_state(self, item, probe):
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
            age = int(max(0, time.time() - float(probe.get("ts") or 0)))
            if age <= PROBE_STATE_TTL_S:
                if probe.get("ok"):
                    return "ok", "", 1
                return "dead", "实测不通：%s（%s测的）" % (
                    probe.get("error") or "未知原因", self._age_text(age)), 0
        if item.get("reason"):
            return "degraded", item["reason"], 1
        return "ok", "", 1

    def _entry_members_state(self, entry):
        """条目成员相对「当前池」的状态：``(缺失名单, 判得了吗)``。

        判据只用 ``node_list``——reload 成功后由内核 ``/proxies`` 给出的那份，
        并要求 ``runtime_ok``。内核还没起来 / 节点名单还没建立时，条目里的名字看起来
        「全都不在池里」，那只是没加载，不是成员失效：这时必须答「判不了」，绝不给
        重挑开绿灯——否则一次启动失败就能把成员表洗成空池。
        """
        pool = set(getattr(self, "node_list", None) or [])
        if not getattr(self, "runtime_ok", False) or not pool:
            return [], False
        missing = [str(m) for m in (entry.get("members") or []) if str(m) not in pool]
        return missing, True

    @staticmethod
    def _entry_stale_users(entry):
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

    def _entry_plan(self, names=None, batch=None):
        """把 port_entries 解析成可生成的条目：``(plan, skips, skip_kinds)``。

        ``skip_kinds`` 给「没生成」的原因一个机器可读的类别（``via_dead`` /
        ``landing_dead``，其余不记），面板与自动化不用猜文案。

        chain 条目的生死判据只有一条：via 还在不在本次加载的节点名单里（不在就整条
        跳过，原因「via 节点不可用」）。测速不达标只记提示（``hints``：「via 偏慢：
        <节点>（测速 timeout，门限 500ms；按 10 分钟前那次测速）」），**不改出口路径**
        ——测速 timeout 不等于死，线上 20004 就是测速说死、实测 3.8s 通的。

        ``batch`` 是 ``(延迟, 时刻)``：调用方（``port_entries_view`` / ``_phase2_doc``）
        若已经为同一份回执读过一次，就传进来，别在这里再读一次——一次回执里的数字与
        时刻必须出自同一次读取。不传就自己读一次（一次计划只读一遍，301 个条目也是）。
        """
        if batch is None:
            batch = self._visible_delays_with_ts()
        names = set(self.node_list if names is None else names)
        chain_states = (self._chain_states()
                        if getattr(self, "node_chains", None) else {})
        chain_bad = {t: str(s.get("error") or "链式配置不可用")
                     for t, s in chain_states.items() if not s.get("effective")}
        first, last = self.port_range
        plan = []
        skips = {}
        skip_kinds = {}
        for entry in sorted(self.port_entries, key=lambda e: e["port"]):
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
                    # 规则用逗号分隔，节点名带逗号会把 IN-USER 拆坏。
                    dropped.append(name)
                    continue
                members.append(name)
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
                # 节点级链式对 chain 条目的落点让位（显式 via 优先）；但显式 via
                # 自己若配置了无效链式，作为尾链同样明确跳过，不静默退直连。
                if via in chain_bad:
                    skips[port] = "节点链式不可用: %s（%s）" % (via, chain_bad[via])
                    skip_kinds[port] = "node_chain_dead"
                    continue
                # 只要提示文本：测速口径**不用来**决定 via 的去留（见 _delay_state）。
                _, landing_hint = self._delay_state(members[0], batch)
                _, via_hint = self._delay_state(via, batch)
                if landing_hint:
                    hints.append(("landing_slow", "落点" + landing_hint))
                if via_hint:
                    hints.append(("via_slow", "via " + via_hint))
            else:
                bad = [(m, chain_bad[m]) for m in members if m in chain_bad]
                if bad:
                    skips[port] = "节点链式不可用: %s" % "；".join(
                        "%s（%s）" % (m, why) for m, why in bad)
                    skip_kinds[port] = "node_chain_dead"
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

    def _phase2_doc(self, doc, names):
        """按端口条目生成组、listener、规则与链式代理。

        约定（v1.19.33 实测）：
          · listener 写了 ``proxy`` 就走该代理，规则不生效——所以 random /
            sticky / chain 用 proxy 绑组，specify 不写 proxy、靠 IN-USER 选节点；
          · IN-USER 是全局规则，用户名要全局唯一（用端口做前缀）；
          · 同一个端口必须兜底到自己的池组，用 IN-PORT（全局只有一个 MATCH）。
        """
        # 提示文字里的「偏慢 / timeout」是按某一轮测速判的：这一份配置只读一次，
        # 那批数的时刻跟着进回执（重载 toast / 日志说的都是同一批数）。
        batch = self._visible_delays_with_ts()
        plan, skips, skip_kinds = self._entry_plan(names, batch)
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
        self._apply_node_chains(doc, names)
        chain_states = self._chain_states()
        chain_bad = {n for n, st in chain_states.items() if not st.get("effective")}
        for g in groups:
            if isinstance(g, dict) and g.get("name") == GROUP_PROBE:
                g["proxies"] = [n for n in names if n not in chain_bad] + ["DIRECT"]
        listeners = self._probe_listener() + self._local_listeners()
        # 每个成员节点按它的最短路径换成实际用的代理名（自动链式对使用者透明）。
        by_name = {p.get("name"): p for p in proxies if isinstance(p, dict) and p.get("name")}
        path_cache = {}
        def eff(n):
            return self._ensure_path_proxy(n, proxies, by_name, path_cache) or n

        top_rules = []
        made = []
        for item in plan:
            port = item["port"]
            mode = item["mode"]
            group = item["group"]
            members = item["members"]
            if mode == "chain":
                src = next(
                    (p for p in proxies if isinstance(p, dict) and p.get("name") == members[0]),
                    None)
                if src is None:
                    skips[port] = "落点节点不在配置的 proxies 里（proxy-providers 不支持 chain）"
                    continue
                chain_name = group + "-CHAIN"
                chained = dict(src)
                chained["name"] = chain_name
                # 落点节点自己也有最短路径时，把这条链接在它后面：
                # [落点, 自动中转…] + [手写 via] → 最多 AUTO_PATH_MAX_HOPS 跳。
                # 端口条目显式 via 优先于落点节点的节点级链式：落点配了节点级链式
                # 时也不把落点自己的 via 塞进这条条目的路径。
                if members[0] in chain_states:
                    path = [members[0]]
                else:
                    path = self.resolve_path(members[0])
                # 手写 via 一律照拼：测速不达标（超门限 / timeout / 没测过）**不摘它**。
                # 线上 20004 反证过——两个节点测速都 timeout，实测 3.7s 仍通，出口还是
                # 落点自己的 IP；摘掉 via 等于把一条能用的链静默换成别的出口路径。
                # 只有「via 不在本次节点名单」才是确凿死，那一步在 _entry_plan 里整条跳过。
                via_eff = eff(item["via"])
                if via_eff not in path:
                    path = path + [via_eff]
                chained["dialer-proxy"] = path[1] if len(path) > 1 else item["via"]
                proxies.append(chained)
                groups.append({"name": group, "type": "select", "proxies": [chain_name, "DIRECT"]})
                listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port, "proxy": group})
            elif mode == "random":
                groups.append({
                    "name": group, "type": "load-balance",
                    "strategy": "round-robin", "proxies": [eff(m) for m in members],
                })
                listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port, "proxy": group})
            elif mode == "sticky":
                groups.append({
                    "name": group, "type": "load-balance",
                    "strategy": "consistent-hashing", "hash-key": "in-user",
                    "proxies": [eff(m) for m in members],
                })
                users = [
                    {"username": acct, "password": self._entry_password(port, acct)}
                    for acct in item["users"]
                ]
                # 耦合点：listener 一旦写了 proxy，规则就不再生效（实测），
                # pick 报的节点会和实际出口不一致。所以 sticky 的 listener 不写
                # proxy，账号→节点用 IN-USER 钉住，组只做未映射账号的兜底；
                # IN-PORT 把该端口的其余流量兜回这个哈希组。
                listener = {"name": "PORT-%d" % port, "type": "mixed", "port": port}
                if users:
                    listener["users"] = users
                listeners.append(listener)
                for acct, node in item["users"].items():
                    if node in members and "," not in node:
                        top_rules.append("IN-USER,%s,%s" % (acct, eff(node)))
                top_rules.append("IN-PORT,%d,%s" % (port, group))
            elif mode == "specify":
                groups.append({
                    "name": group, "type": "load-balance",
                    "strategy": "round-robin", "proxies": [eff(m) for m in members],
                })
                users = []
                for pair in self._specify_users(port, members):
                    users.append({
                        "username": pair["username"],
                        "password": self._entry_password(port, pair["username"]),
                    })
                    top_rules.append("IN-USER,%s,%s" % (pair["username"], eff(pair["node"])))
                listeners.append({"name": "PORT-%d" % port, "type": "mixed", "port": port, "users": users})
                top_rules.append("IN-PORT,%d,%s" % (port, group))
            made.append(item)
        rules = doc.get("rules")
        if not isinstance(rules, list):
            rules = []
        doc["rules"] = top_rules + rules
        doc["listeners"] = listeners
        self.entry_skips = skips
        self.entry_groups = {item["port"]: item["group"] for item in made}
        return {
            "port_entries": len(made),
            "skipped_entries": [{"port": p, "reason": r} for p, r in sorted(skips.items())],
            # 「这条为什么不是纯绿」的机器可读清单（kind 区分是谁的问题）：
            #   via_slow / landing_slow —— 生成成功、出口不变，只是测速不达标；
            #   via_dead / landing_dead —— 确凿死，条目没生成（原因同时进 skipped_entries）。
            # 「测通」已经证明能用的条目不再喊「偏慢」：两处口径别打架。
            "entry_reasons": self._entry_reasons(made, skips, skip_kinds),
            # entry_reasons 里那些「偏慢 / timeout / 未测速」是测量结论：带上这批延迟
            # 是哪一刻的，程序读回执时才知道该不该信（给不出就是 null，不写 0）。
            "delays_ts": batch[1] if isinstance(batch[1], (int, float)) else None,
            "delays_age_s": self._age_since(batch[1]),
        }

    def apply_port_entries(self):
        """把条目重新生成进运行时配置并热重载；不动测速缓存。

        从 source.yaml 重建而不是在上一份 runtime 配置上叠加：IN-USER / IN-PORT
        规则没有可辨认的前缀（sticky 的用户名就是账号名），叠加会让旧规则越积
        越多，节点被禁用后旧规则还会指向不存在的代理、把整份配置拖挂。
        """
        if not getattr(self, "runtime_ok", False) or not os.path.exists(self.source_path):
            return {"applied": False, "reason": "运行时未就绪"}
        with self._lock:
            with open(self.source_path, "rb") as fh:
                doc = yaml.safe_load(fh.read().decode("utf-8-sig", "replace"))
            if not isinstance(doc, dict):
                raise ConfigError("配置根节点必须是映射")
            self._phase1_doc(doc)
            self._drop_disabled(doc)
            stats = self._phase2_doc(doc, list(self.node_list))
            tmp = self.runtime_path + ".portentries.tmp"
            self._dump(doc, tmp)
            try:
                self.ctrl.load_config(tmp)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            os.replace(tmp, self.runtime_path)
            self.log("port entries applied: %d listeners%s" % (
                stats["port_entries"], self._reasons_log(stats)))
            return {"applied": True, **stats}

    def port_entries_view(self):
        """条目列表 + 当前实际状态（组是否存在、这条端口能不能用、凭据）。

        ``alive`` 的口径分两种，别混着看：

        · chain：``state`` / ``state_label`` 给三态（可用 / 慢但可用 / 实测不通，依据见
          ``_chain_state``），``warn_reason`` 写「为什么不是纯绿」，``alive`` 只有
          「实测不通」才是 0——测速超门限 / timeout / 没测过一律不算死（线上 20004
          就是测速说死、实测 3.8s 通）。
        · 其余模式：``alive`` 是成员里当前有测速数值的个数（成员池的活跃度，不是可用性）。
          与节点表读同一批延迟，所以整份回执带 ``delays_ts``/``delays_age_s``：
          「有 2 个成员有测速数值」只有在说清是哪一轮测速时才是个事实。

        另外三个「这条端口到底存不存在」的字段别混：
        · ``skip_reason``：这一轮根本没生成（成员没了 / 端口越界）；
        · ``listener_ok``：内核**收下了**配置（组在 /proxies 里）——端口被别人占着时它
          也照样是 True，只代表配置层面成功；
        · ``listener_state``：那个口上**是谁在应答**（见 ``listener_answer``）——
          ``ok`` 本池内核、``foreign`` 别人的服务占着、``none`` 没人听（listener 没建成）、
          ``unknown`` 判不了、``None`` 没查（停用条目 / 没生成 / 内核没应答）。
          ``foreign`` 与 ``none`` 都是证据确凿的故障：面板不该说「运行中」。
        """
        # 「成员里有测速数值的个数」和节点表是同一份数据：可见延迟（last_delays 打底
        # + 本轮缓存覆盖同名）只由 `_visible_delays_with_ts` 判一次，时刻也由它给。
        # 以前这里只认内存缓存，于是重启后到首轮测速之间表里一律是 0，被读成
        # 「成员全死了」，而节点页同一时刻明明有数；这批数也没有任何时间说明。
        #
        # 这一份也传给 `_entry_plan`：chain 条目徽标里的「via 偏慢 / timeout」同样是
        # 按这批数判的，回执里的时刻与它必须出自同一次读取（否则刷新正好落在两次读
        # 之间，就会出现「徽标说刚测的、页头说十分钟前」）。
        batch = self._visible_delays_with_ts()
        fresh, delays_ts = batch
        plan, skips, _kinds = self._entry_plan(batch=batch)
        by_port = {item["port"]: item for item in plan}
        proxies = {}
        core_up = False
        if getattr(self, "runtime_ok", False):
            try:
                proxies = self.ctrl.proxies()
                core_up = True
            except ControllerError:
                proxies = {}
        first, last = self.port_range
        probe_budget = LISTEN_PROBE_BUDGET_S
        out = []
        # 自动分区条目的 listener 证据：分区表（下面 zones_view）与条目表画的是同一批
        # 口，把这一轮探到的结果传过去，别让它自己再探一遍（同一轮两次探测、两份预算、
        # 还可能一个说 foreign 一个说 ok）。
        zone_listener = {}
        for entry in sorted(self.port_entries, key=lambda e: e["port"]):
            item = by_port.get(entry["port"])
            view = dict(entry)
            view["group"] = item["group"] if item else ""
            view["members_active"] = list(item["members"]) if item else []
            view["dropped_members"] = list(item["dropped"]) if item else []
            # 条目没生成才叫 skip；生成成功但测速不达标走 state/warn_reason，
            # 两个概念别混——前者是「这条端口不存在」，后者是「存在但偏慢」。
            view["skip_reason"] = skips.get(entry["port"], "")
            # 成员轮换后的检测（item 152）：成员名单是固定名字，而订阅里的住宅节点会
            # 换名，换完这条条目就整条不生成。三态给面板一个明确依据：
            #   ok / partial（丢了一部分，仍生成）/ dead（一个都不在池里，不生成）；
            #   unknown = 内核没就绪或节点名单还没建立——**判不了**，不是失效结论。
            members_missing, members_known = self._entry_members_state(entry)
            present = [m for m in (entry.get("members") or []) if m not in members_missing]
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
            # 「内核没起来 / 名单没建立」时，这一轮的 skip_reason 是拿空池比出来的，
            # 不能说成「成员都被禁用或不可用」——那不是这一轮的事实。
            if not members_known:
                if view["skip_reason"] == "成员都被禁用或不可用":
                    view["skip_reason"] = "内核没就绪，判不了成员是否失效"
                elif view["skip_reason"].startswith("落点节点不可用:"):
                    view["skip_reason"] = "内核没就绪，判不了落点节点是否失效"
            view["users_stale"] = (self._entry_stale_users(entry) if members_known else [])
            # 手写条目才给这个动作：自动分区条目的成员由同步每轮重算，面板不该插手。
            view["repair_available"] = bool(
                members_known and not entry.get("auto_country")
                and (members_missing or view["users_stale"]))
            probe = self._probe_of(entry["port"])
            if probe:
                age = int(max(0, time.time() - float(probe.get("ts") or 0)))
                view["probe"] = dict(probe, age_s=age)
            else:
                view["probe"] = {}
            if item and item["mode"] == "chain":
                state, warn_reason, alive = self._chain_state(item, probe)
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
            # 但 listener_ok 只证明「配置被内核收下了」：端口被别人占着时内核照样回 204、
            # 只在日志里打一行 listen err（见 host_port_busy）。所以要真去那个口上问一句
            # ——应答的是本池内核、别人的服务，还是根本没人听。后两种都说明这条
            # listener 没建成（start/重启那一刻口被抢走），面板不许再说「运行中」。
            view["listener_state"] = None
            view["bind_note"] = ""
            if item and core_up and entry.get("enabled") and probe_budget > 0:
                started = time.time()
                state = listener_answer(entry["port"])
                if state in (LISTENER_FOREIGN, LISTENER_NONE):
                    # reload 是拆了重建的：那一瞬间 listener 确实不在。稍等再问一次，
                    # 别把重建窗口报成故障（只有「要报警」这条路才多花这 150ms）。
                    time.sleep(0.15)
                    state = listener_answer(entry["port"])
                view["listener_state"] = state
                view["bind_note"] = _listen_note(entry["port"], state)
                probe_budget -= time.time() - started
            if entry.get("auto_country"):
                zone_listener[entry["auto_country"]] = view["listener_state"]
            now = ""
            if item:
                info = proxies.get(item["group"]) or {}
                now = str(info.get("now") or "")
                if item["mode"] == "chain" and not now:
                    now = item["group"] + "-CHAIN"
            view["now"] = now
            creds = []
            if entry["mode"] == "sticky":
                for acct in entry["users"]:
                    creds.append({
                        "user": acct,
                        "node": entry["users"].get(acct, ""),
                        "password": self._entry_password(entry["port"], acct),
                    })
            elif entry["mode"] == "specify":
                members = item["members"] if item else entry["members"]
                for pair in self._specify_users(entry["port"], members):
                    creds.append({
                        "user": pair["username"],
                        "node": pair["node"],
                        "password": self._entry_password(entry["port"], pair["username"]),
                    })
            view["credentials"] = creds
            out.append(view)
        zone = self.zones_view(zone_listener)
        return {
            "range": {"first": first, "last": last, "source": self.port_range_source},
            "entries": out,
            "skipped": [{"port": p, "reason": r} for p, r in sorted(skips.items()) if r != "已停用"],
            # 这批「有测速数值」的个数是哪一轮测速的：与节点表同源同刻，给不出就是
            # null（绝不写 0 = 刚测的）。
            "delays_ts": delays_ts if isinstance(delays_ts, (int, float)) else None,
            "delays_age_s": self._age_since(delays_ts),
            # 国家分区与手写条目共用同一张表：auto_country 非空的那些是自动条目，
            # 面板按这个字段把两张表分开渲染。
            "zones": zone["zones"],
            "zone_enabled": zone["enabled"],
            "zone_threshold_ms": zone["threshold_ms"],
        }

    @staticmethod
    def _dump(doc, path):
        # 整段先序列化再一次性替换：runtime/config.yaml 是内核在读的那份，
        # 写到一半的 yaml 比没有更糟（重启后内核直接起不来）。
        m = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, default_flow_style=False)
        Pool._write_state_text(path, m)

    def _listeners_report(self, ports, budget=None):
        """重载之后逐条问「这个口上是谁在应答」，返回 ``listeners`` 证据列表。

        为什么放在 reload 里：reload 是**唯一会拆掉重建全部 listener 的操作**（内核重启、
        改条目、导订阅、恢复历史、分区同步都走它），而「配置被内核收下了」不等于「这个口
        由本池应答」——端口被占时内核照样回 204，只在日志里打一行 ``listen err``（见
        ``host_port_busy``）。以前 reload 的回执只报配置层面的数目，于是「重载成功」成了
        一句没人核对过的话；重载这一刻恰恰又是最可能 bind 失败的时刻（口就是在这几秒里
        被别人抢走的）。

        三个实现取舍：

        · **只在锁外调用**。握手是网络 I/O（最坏 0.5s/口），占着 ``_lock`` 会挡住
          reload / 测速 / 建条目——与 ``pick`` 里 ``_ensure_our_listener`` 同一条理由。
        · **失败不抛**。这是给「重载成功」加的证，不是重载的前置条件：探测出异常
          （内核刚好在重启、socket 出错）就当没查到（``state=None``），绝不让一条探测
          把整次重载判失败。
        · **不误报优先**。第一次问不准时隔 ``LISTEN_SETTLE_S`` 再问，最多
          ``LISTEN_SETTLE_TRIES`` 次：重载窗口里 listener 还没起来是正常现象，把它报成
          「端口没人听」会让人去查一个不存在的故障。``unknown``（连上不回话）本来就不
          报警，这里也照样留着，只是不当作故障。

        ``budget`` 超了以后剩下的端口给 ``state=None``（= 没查），**不要读成健康**。
        """
        budget = LISTEN_PROBE_BUDGET_S if budget is None else budget
        deadline = time.time() + budget
        out = []
        for port in ports:
            state = None
            tries = 0
            while time.time() < deadline:
                tries += 1
                try:
                    state = listener_answer(port)
                except Exception:  # 探测自己出错 ≠ 端口坏了：记「没查」，别让重载红
                    state = None
                    break
                if state == LISTENER_OK or tries >= LISTEN_SETTLE_TRIES:
                    break
                if time.time() + LISTEN_SETTLE_S >= deadline:
                    break
                time.sleep(LISTEN_SETTLE_S)
            out.append({
                "port": port,
                "state": state,
                "note": _listen_note(port, state) if state else "",
            })
            if time.time() >= deadline:
                # 剩下的端口没查：留 None，别让它们冒充「已核对」。
                done = {item["port"] for item in out}
                out.extend({"port": p, "state": None, "note": ""}
                           for p in ports if p not in done)
                break
        return out

    def listeners_view(self, budget=None):
        """问一遍每个端口「现在是谁在应答」——给**程序**的那个证据入口。

        为什么还要单开一条：证据已经接到了面板看得见的每一处（条目表、分区表、概览卡、
        「连接」对话框、重载 toast），也接到了程序会用的 ``pick`` 上。但一个**只看健康**
        的调用方（上线核对脚本、监控、自动化）没有地方问：``status`` 只报条目条数
        （``port_entries: 3``），``/health`` 只报进程活没活，两者都答不出「这三个口里
        有一个其实由别人的服务在应答」。它以前只能去 curl 那张给眼睛看的大表
        （要算组状态、成员、凭据、分区，还跟着面板轮询），或者干脆不知道。

        与 ``port_entries_view`` 的三点差别，都是「这是给程序的」决定的：

        · **只给这一件事**：每个口是谁在应答 + 没生成的条目为什么没生成。没有成员、
          没有凭据、没有分区——调用方要判的只是一句话，别让它从一堆字段里挑。
        · **预算归调用方**（``budget`` 秒，夹在 ``LISTEN_SWEEP_MIN_S``–``MAX_S``）：
          面板那份 2s 是不许被拖住的轮询预算，核对脚本要的是「全都查一遍」。查不完的
          端口进 ``unchecked``——**那是没查，不是健康**。
        · **只读**：不动 ``port_entries``、不落盘、不 reload、不写缓存。

        **现问现答，不做缓存也不定期探测**：缓存下来的证据只说明「上一轮有人查过」，
        拿它去报警就是用旧结论替此刻的状态背书——这正是这一族问题最初的样子。

        ``core_up`` 说明这一轮到底问了没有：内核不在（``runtime_ok`` 假 / 控制口不应答）
        时全部端口给 ``state=None`` 并进 ``unchecked``——那时每个口都会答「没人听」，
        照实报就是「每条 listener 都坏了」，而真正的故障是内核没起来。

        ``/health`` 故意不接：容器的健康检查要回答的是「进程还在不在」，一条口被别人的
        服务占着不该把整个容器翻成 unhealthy（Dockerfile 的 HEALTHCHECK 会据此重启）。
        那是运维要看的告警，不是「这个容器该重启」。
        """
        try:
            budget_s = float(budget) if budget not in (None, "") else LISTEN_PROBE_BUDGET_S
        except (TypeError, ValueError):
            raise ValueError("budget 要是秒数（%g-%g）"
                             % (LISTEN_SWEEP_MIN_S, LISTEN_SWEEP_MAX_S)) from None
        budget_s = max(LISTEN_SWEEP_MIN_S, min(LISTEN_SWEEP_MAX_S, budget_s))
        # 端口清单与「为什么没生成」都在锁内取一次：握手在锁外做（与 pick /
        # _listeners_report 同一条理由——网络 I/O 占着 _lock 会挡住 reload 与测速）。
        with self._lock:
            plan, skips, skip_kinds = self._entry_plan()
            ports = [item["port"] for item in plan]
            first, last = self.port_range
            source = self.port_range_source
            skipped = []
            for port, reason in sorted(skips.items()):
                entry = self._find_entry(port) or {}
                if not entry.get("enabled", True):
                    kind = "disabled"
                elif not (first <= port <= last):
                    kind = "out_of_range"
                else:
                    # via_dead / landing_dead 有机器可读类别；其余（成员全没了、
                    # chain 缺 via…）统一说「没生成」，原因看 reason。
                    kind = skip_kinds.get(port) or "not_generated"
                skipped.append({"port": port, "reason": reason, "kind": kind})
        # 内核不在的时候别探：那时每个口都会答「没人听」，读起来是「每条 listener 都
        # 坏了」，而真正的故障是内核没起来（status 的 runtime_ok / core_alive 与
        # /health 已经在说那件事，面板那条路也一样留 None 叫「没查」）。问了就报，
        # 只会把人送去查一堆没问题的端口。
        core_up = bool(getattr(self, "runtime_ok", False)) and self._controller_alive()
        if core_up:
            listeners = self._listeners_report(ports, budget_s)
        else:
            listeners = [{"port": port, "state": None, "note": ""} for port in ports]
        problems = [item for item in listeners
                    if item["state"] in (LISTENER_FOREIGN, LISTENER_NONE)]
        # 「确认」与「判不了」各自单独给一个数：以前只有 problems / unchecked 两个
        # 聚合，而 unknown（连上不回话 / 超时 / 应答字节不认识）两头都不在——调用方拿
        # count - problems - unchecked 去算「确认口数」，会把一个根本没判出来的口算成
        # 「本池在应答」。这两个字段就是那条算式的替代品：
        #   · listener_ok 只数 state == ok（内核不在时一个口都没问 → None，不是 0）；
        #   · listener_unknown 是判不了的口的端口号，没有就是 []。
        # problems / unchecked 的语义不动：老调用方照旧能读。
        listener_ok = None if not core_up else sum(
            1 for item in listeners if item["state"] == LISTENER_OK)
        listener_unknown = [item["port"] for item in listeners
                            if item["state"] == LISTENER_UNKNOWN]
        return {
            "checked_at": int(time.time()),
            "budget_s": budget_s,
            "range": {"first": first, "last": last, "source": source},
            "count": len(listeners),
            "listeners": listeners,
            "listener_ok": listener_ok,
            "listener_unknown": listener_unknown,
            "problems": problems,
            "unchecked": [item["port"] for item in listeners if item["state"] is None],
            "skipped": skipped,
            "core_up": core_up,
        }

    def reload(self):
        with self._lock:
            self.last_error = ""
            try:
                with open(self.source_path, "rb") as fh:
                    text = fh.read().decode("utf-8-sig", "replace")
                doc = yaml.safe_load(text)
                if not isinstance(doc, dict):
                    raise ConfigError("配置根节点必须是映射")
                removed, dropped_listeners = self._phase1_doc(doc)
                # 记下配置里每个 proxy 的类型（含即将被禁用的），否则被禁用的
                # 节点在面板上类型列会是空的——它的 type 只在 doc["proxies"] 里。
                doc_types = {
                    str(p.get("name")): str(p.get("type") or "")
                    for p in (doc.get("proxies") or [])
                    if isinstance(p, dict) and p.get("name")
                }
                # 先按禁用名单剔除，再交给 mihomo；否则被禁用的节点仍会出现在
                # /proxies 里，继续被选为出口。
                self._drop_disabled(doc)
                # 若剔除后一个 proxy 都不剩（且没有 proxy-providers 兜底），
                # 在写盘/加载之前就失败，避免把一份空配置推给 mihomo。
                proxies_now = doc.get("proxies")
                if isinstance(proxies_now, list) and not proxies_now and not doc.get("proxy-providers"):
                    raise ConfigError("所有节点都被禁用，至少启用一个")
                self._dump(doc, self.runtime_path)
                self.ensure_running()
                self.ctrl.load_config(self.runtime_path)
                infos = self.ctrl.nodes()
                if not infos:
                    raise ConfigError("配置里没有可用节点")
                all_names = sorted(infos)
                # proxy-providers 里的节点不在 doc["proxies"] 中，_drop_disabled
                # 删不到，这里按名字再滤一遍，保证它们也不进池、不占端口。
                names = [n for n in all_names if n not in self.disabled_nodes]
                if not names:
                    raise ConfigError("所有节点都被禁用，至少启用一个")
                # 节点级链式：删掉已从来源里消失的目标配置（禁用节点保留为显式无效），
                # 再交给 _phase2_doc 注入 dialer-proxy。
                self.node_chain_state = None
                self._prune_missing_node_chains(names)
                stats = self._phase2_doc(doc, names)
                # 第二次加载也走临时文件：条目生成有问题时 mihomo 拒绝的是临时
                # 文件，runtime/config.yaml 仍是上一份能跑的配置。
                tmp = self.runtime_path + ".reload.tmp"
                self._dump(doc, tmp)
                try:
                    self.ctrl.load_config(tmp)
                except Exception:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                    raise
                os.replace(tmp, self.runtime_path)
                self.node_list = names
                self.node_types = {n: (infos.get(n) or {}).get("type", "") for n in names}
                # 被禁用节点的类型从 doc 里补回，面板上类型列才不是空的。
                for n in self.disabled_nodes:
                    if n not in self.node_types and n in doc_types:
                        self.node_types[n] = doc_types[n]
                self.cache.clear()
                self.runtime_ok = True
                self._ever_ok = True
                self._ensure_autotest()
                # 启动/重载后不靠人工点：如果盘上已有延迟记录，自动测速线程下一拍
                # 先对这批有延迟节点跑一次出口 IP / 地理分析（item 206）。
                self._geo_pending = any(
                    isinstance(self.last_delays.get(n), int) for n in names)
                self.log(
                    "reload ok: %d nodes, %d port entries, skipped=%d, removed inbounds=%s dropped_listeners=%d%s"
                    % (len(names), stats["port_entries"], len(stats["skipped_entries"]),
                       sorted(removed), dropped_listeners, self._reasons_log(stats))
                )
                res = {
                    "nodes": len(names),
                    "port_entries": stats["port_entries"],
                    "skipped_entries": stats["skipped_entries"],
                    "entry_reasons": stats["entry_reasons"],
                    # 上面那些「偏慢 / timeout / 未测速」是按哪一轮测速判的：回执的消费方
                    # （面板 toast、自动化、日志）不该把这批数当成此刻的事实。
                    "delays_ts": stats.get("delays_ts"),
                    "delays_age_s": stats.get("delays_age_s"),
                    "node_chains": self.node_chains_view(),
                    "removed_inbounds": sorted(removed),
                    "dropped_listeners": dropped_listeners,
                }
                # 这一轮真会建成 listener 的口（停用 / 越界 / 成员没了的不算）：
                # 出锁之后逐个去问「谁在应答」。端口在这里取，是因为 _entry_plan
                # 要读 port_entries / node_list，和 reload 的其余状态一起在锁内取才一致。
                ports = [item["port"] for item in self._entry_plan(names)[0]]
            except PoolError as exc:
                self.runtime_ok = False
                self.last_error = str(exc)
                self.log("reload failed: %s" % exc)
                raise
            except Exception as exc:
                self.runtime_ok = False
                self.last_error = str(exc)
                self.log("reload failed: %s" % exc)
                raise ConfigError(str(exc)) from None
        # 锁外做握手（见 _listeners_report）：配置层面已经成功了，这一步只是去核
        # 「每个口上到底是不是本池在应答」。顺带把结果写进日志，事后能对时间线。
        res["listeners"] = self._listeners_report(ports)
        res["listener_problems"] = [
            item for item in res["listeners"]
            if item["state"] in (LISTENER_FOREIGN, LISTENER_NONE)
        ]
        if res["listener_problems"]:
            self.log("reload: 端口上不是本池在应答：%s" % ", ".join(
                "%s=%s" % (item["port"], item["state"])
                for item in res["listener_problems"]))
        return res

    def _startup_reconcile_source(self):
        """启动时核对启用来源的合并结果与现有 source.yaml，不一致才重建再 reload。

        生产上出现过「来源索引/来源文件都在、source.yaml 还是旧的子集」：导入时
        source.yaml 没重建成功，跨重启一直保留，节点页报 298 个而运行时只有 23 个。
        这里让旧状态升级后自动变成合并结果；一致时不重写、不改 imported_at；
        启用来源文件 missing/unreadable 时不拿残缺合并覆盖现有配置；重建或 reload
        失败回滚旧 source.yaml/source_meta/旧运行配置并继续服务。

        返回 None 表示没动盘（交给 startup 的常规 reload 路径）；返回 dict 表示
        已经处理完并记录了启动自检，startup 直接返回。
        """
        sources = list(getattr(self, "sources", []) or [])
        if not sources:
            return None
        enabled = [s for s in sources if s.get("enabled", True)]
        if not enabled:
            self.log("source reconcile skipped: 没有启用的来源，保留现有 source.yaml")
            return None
        bad = []
        for src in enabled:
            _doc, state, error = self._source_doc_state(src)
            if state != "ok":
                bad.append("%s=%s(%s)" % (self._source_label(src), state, error))
        if bad:
            self.log("source reconcile skipped: 启用来源文件读不到，保留现有 "
                     "source.yaml/运行时：%s" % "；".join(bad))
            return None
        try:
            text, info = self._compose_merged_source()
        except Exception as exc:  # noqa: BLE001 - 合并失败不能让启动路径崩掉
            self.log("source reconcile merge failed: %s；保留现有 source.yaml" % exc)
            return None
        encoded = text.encode("utf-8")
        old_bytes = self._read_bytes_or_none(getattr(self, "source_path", None))
        if old_bytes is not None:
            if old_bytes == encoded:
                return None
            try:
                old_doc = yaml.safe_load(old_bytes.decode("utf-8-sig", "replace"))
                new_doc = yaml.safe_load(text)
                if old_doc == new_doc:
                    return None
            except Exception:  # noqa: BLE001 - 旧文件解析不了就按不一致处理
                pass
        snap = self._source_txn_snapshot()
        try:
            self._write_merged_source(text, info)
        except Exception as exc:  # noqa: BLE001
            self._source_txn_restore(snap)
            self.log("source reconcile write failed: %s；已恢复旧 source.yaml/source_meta" % exc)
            return None
        try:
            return self.reload()
        except Exception as exc:  # noqa: BLE001 - 新合并 reload 失败要回滚旧配置保服务
            self.log("source reconcile reload failed: %s；回滚旧配置并继续服务" % exc)
            old_res = self._source_txn_restore(snap, reload_old=True)
            if isinstance(old_res, dict):
                self._record_startup_check(old_res)
            else:
                self._record_startup_check({"error": str(exc)})
            return {"__startup_reconciled__": True}

    def startup(self):
        # 老部署只有单个 source.yaml，先收编成一个来源，面板才能列出来。
        try:
            self._ensure_sources_migrated()
        except Exception as exc:  # 迁移失败不该拦住启动
            self.log("source migration skipped: %r" % (exc,))
        # item 209：重启按 cron 继续，忽略停机期间错过的窗口（只跑下一次未来窗口）。
        try:
            self.resume_cron_schedules()
        except Exception as exc:  # noqa: BLE001 - 调度恢复失败不拦住启动
            self.log("source cron resume skipped: %r" % (exc,))
        try:
            self.ensure_source_scheduler()
        except Exception as exc:  # noqa: BLE001
            self.log("source cron scheduler not started: %r" % (exc,))
        try:
            reconciled = self._startup_reconcile_source()
        except Exception as exc:  # noqa: BLE001 - 自愈失败不拦住启动
            self.log("source reconcile error: %r" % (exc,))
            reconciled = None
        if isinstance(reconciled, dict):
            if reconciled.get("__startup_reconciled__"):
                return
            self._record_startup_check(reconciled)
            return
        if self._controller_alive():
            self.log("adopt existing mihomo on %s" % self.controller_addr)
            try:
                self._record_startup_check(self.reload())
                return
            except PoolError as exc:
                self.log("adopt reload failed: %s" % exc)
                if os.path.exists(self.runtime_path):
                    raise
        if os.path.exists(self.source_path):
            self._record_startup_check(self.reload())
        else:
            self.log("no source config yet, waiting for import")

    def _record_startup_check(self, res):
        """开机那次 reload 已经逐口问过「谁在应答」，别把那份回执丢掉。

        ``reload()`` 从 item 53 起就在回执里带 ``listeners`` / ``listener_problems``，
        但开机这条路（``startup``）拿到就扔——而开机是**每次上线**都会发生的那次重建：
        容器里那个口如果此刻被别人占着，listener 根本没建起来，证据生成完就没了，
        只剩 service.log 里一行字。留进 ``core_health``，面板与 ``status`` 才答得出
        「这一版上去之后，那三个口都还是本池的吗」。
        """
        res = res if isinstance(res, dict) else {}
        listeners = res.get("listeners")
        if not isinstance(listeners, list):
            # 没走到探测那一步（reload 在写盘/加载阶段就抛了）：那是没核对，不是没故障。
            self._record_listener_check(None, "startup", res.get("error") or "")
            return
        self._record_listener_check(listeners, "startup")

    def _controller_alive(self):
        try:
            self.ctrl.version()
            return True
        except ControllerError:
            return False

    def ensure_running(self):
        if self._controller_alive():
            return
        if not os.path.exists(self.bin_path):
            raise PoolError("mihomo 不存在: %s" % self.bin_path)
        if self.controller_addr.split(":")[-1].isdigit():
            port = int(self.controller_addr.rsplit(":", 1)[-1])
        else:
            port = 9095
        # 真正开始写之前先看一眼日志：这一刻旧内核已经退出、新内核还没起来，
        # 没有写者——是这份文件唯一「没人正在往里写」的时点，copytruncate 在这里最安全。
        self.rotate_core_log()
        log_fh = open(self._core_log_path(), "ab")
        try:
            self.proc = subprocess.Popen(
                [self.bin_path, "-d", self.runtime_dir, "-f", self.runtime_path],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_fh.close()
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.proc.poll() is not None:
                tail = self._mihomo_log_tail()
                raise ControllerError("mihomo 启动即退出(code=%s): %s" % (self.proc.returncode, tail))
            if self._controller_alive():
                self.log("mihomo started pid=%d controller=%s" % (self.proc.pid, self.controller_addr))
                return
            time.sleep(0.25)
        raise ControllerError("mihomo controller %s 未在 20s 内就绪" % self.controller_addr)

    def core_alive(self, probe_timeout=1.5):
        """内核是否还在应答控制口。

        面板是「看起来绿」还是「其实能用」，就靠这一句话——status 每次都会
        探一次，所以超时给得很短，连不上就当死了，不做长时间等待。
        """
        try:
            self.ctrl.version(timeout=probe_timeout)
            return True
        except ControllerError:
            return False

    def runtime_healthy(self):
        """对外的一个判据：上次加载成功 **且** 内核现在还在应答。"""
        return bool(self.runtime_ok and self.core_alive())

    def _core_lost(self):
        """内核没了但运行态还挂着：把绿牌摘掉，别让人以为还能用。

        只在真加载成功过（_ever_ok）之后才动运行态——否则「没导入配置」会被
        误报成「内核挂了」。
        """
        if not self.runtime_ok:
            return
        self.runtime_ok = False
        self.last_error = "内核未运行（%s 连不上）" % self.controller_addr
        self.log("core lost: %s" % self.last_error)

    def _supervise(self):
        """内核死了就拉起来。自动测速线程每秒调一次，内部自己限频。

        面板是内核的父进程（start.sh 只起面板），内核退出后面板既不会重启它，
        也没人告诉用户——2026-12-11 实测：内核 22:48:33 退出，面板继续报
        runtime_ok=true，控制口到 23:00 还在刷 connection refused。

        拉起成功**不等于**端口都回来了：重启会把全部 listener 拆了重建，口在这几秒里
        被别人抢走时内核照样回 204、只在 ``runtime/mihomo.log`` 打一行 ``listen err``
        （见 :func:`host_port_busy`）。所以拉起来之后要跟 ``reload`` 一样逐口去问
        「这个口上是谁在应答」，结果记进 ``core_health``——这条路上没人按任何按钮，
        没人会看到回执，证据只能自己留下来。
        """
        now = time.monotonic()
        if now < self._next_supervise:
            return
        self._next_supervise = now + SUPERVISE_INTERVAL_S
        # 内核日志的定期检查（限频 60 秒，平时只 os.stat，超上限才动文件）。
        # **必须放在下面所有 early return 之前**：内核好好跑着、日志一直涨，正是最需要
        # 限流的那条路，而这时 core_alive() 为真会直接 return——放到后面就等于永远不查。
        # 时间戳用自己的一份：5 秒的探活限频会把「60 秒看一眼日志」整个吃掉。
        # 整段包 try/except：看护线程死掉比日志涨更难发现。
        next_log = getattr(self, "_next_log_check", 0.0)
        if now >= next_log:
            self._next_log_check = now + CORE_LOG_CHECK_S
            try:
                self.rotate_core_log()
            except Exception as exc:  # noqa: BLE001 - 看护线程不许因为日志检查而死
                self.log("core log check error: %r" % (exc,))
        if self.core_alive():
            if self._supervise_fail:
                self.log("core back: 内核恢复应答（此前连续失败 %d 次）" % self._supervise_fail)
            self._supervise_fail = 0
            self._core_retry_at = 0.0
            self.core_health["failures"] = 0
            return
        if not self._ever_ok or not os.path.exists(self.runtime_path):
            return
        self._core_lost()
        if now < self._core_retry_at:
            return
        try:
            self.ensure_running()
            self.ctrl.load_config(self.runtime_path)
            with self._lock:
                self.runtime_ok = True
                self.last_error = ""
                # 这一轮内核会建哪些 listener：与 reload 里的取法一致（停用 / 越界 /
                # 成员没了的条目不算）。条目表坏了不该把「重启成功」判成失败，
                # 所以单独兜一层，拿不到就当「没有要核的口」。
                try:
                    ports = [item["port"] for item in self._entry_plan()[0]]
                except Exception:  # noqa: BLE001 - 条目读不出来不是重启失败
                    ports = []
            self._supervise_fail = 0
            self._core_retry_at = 0.0
            self.core_health["restarts"] = int(
                self.core_health.get("restarts") or 0) + 1
            self.core_health["last_restart_ts"] = time.time()
            self.core_health["failures"] = 0
            self.log(
                "core restarted: mihomo pid=%s，已重新载入 %s"
                % (self.proc.pid if self.proc else "?", os.path.basename(self.runtime_path))
            )
            if ports:
                # 锁外握手（最坏 0.5s/口）：别让一次网络 I/O 占住 _lock 挡住重载与测速。
                try:
                    report = self._listeners_report(ports)
                except Exception as exc:  # noqa: BLE001 - 没核对成 ≠ 重启失败
                    self._record_listener_check(None, "core-restart", str(exc))
                else:
                    self._record_listener_check(report, "core-restart")
        except Exception as exc:
            self._supervise_fail += 1
            wait = backoff_delay(self._supervise_fail, SUPERVISE_RETRY_MIN_S, SUPERVISE_RETRY_MAX_S)
            self._core_retry_at = now + wait
            self.core_health["failures"] = self._supervise_fail
            self.core_health["last_fail"] = str(exc)
            self.core_health["last_fail_ts"] = time.time()
            self.log(
                "core restart failed (%d): %s；%ds 后重试" % (self._supervise_fail, exc, wait)
            )

    def _record_listener_check(self, listeners, kind, error=""):
        """记下「这一轮自动重建 listener 之后，每个口上是谁在应答」。

        ``listeners is None`` = **没核对成**（探测自己出错），不是「查过、没问题」：
        面板据此说「没能核对」（:func:`core_health_view` 里 ``checked`` 为假），
        ``listener_problems`` 给 ``None`` 而不是空数组——空数组读起来恰恰是
        「查了，全绿」，那是把一次失败的探测说成一次成功的核对。
        """
        h = self.core_health
        h["check_kind"] = kind
        h["check_error"] = error or ""
        if isinstance(listeners, list):
            h["listeners"] = [dict(item) for item in listeners]
            h["listeners_ts"] = time.time()
        else:
            h["listeners"] = None
            h["listeners_ts"] = None

    def process_view(self):
        """``status.process``：这次进程是什么时候起的——面板上所有「本进程」的唯一落点。

        ``started_ts`` 是 ``Pool.__init__`` 里取的一次 ``time.time()``；``started_age_s``
        用与 ``core_health`` / ``logs`` / ``state_write`` 同一把尺（:meth:`_age_since`）。
        用例里的 ``Pool.__new__`` 池子没有这个属性、或时刻给不出来时一律 ``None``——
        **不是 0**：0 会被面板读成「刚启动」，那是一句假话。
        """
        ts = getattr(self, "started_ts", None)
        return {
            "started_ts": ts if isinstance(ts, (int, float)) else None,
            "started_age_s": self._age_since(ts),
        }

    def core_health_view(self):
        """内核看护这条路的证据（``status`` 用）：次数、原因、以及上一次逐口核对的结果。

        三件事都带「什么时候」：``last_restart_age_s`` / ``last_fail_age_s`` 给不出
        时点是 ``None``（绝不写 0 =「刚刚」），``checked`` 为假表示那次核对没做成。
        """
        h = self.core_health if isinstance(getattr(self, "core_health", None), dict) else {}
        raw = h.get("listeners")
        items = [dict(item) for item in raw] if isinstance(raw, list) else None
        problems = None
        unchecked = None
        unknown = None
        ok = None
        if items is not None:
            problems = [item for item in items
                        if item.get("state") in (LISTENER_FOREIGN, LISTENER_NONE)]
            unchecked = [item["port"] for item in items if item.get("state") is None]
            # 「确认是本池在应答」只数**真核到**的口：没查（state=None）的不算，
            # 判不了（LISTENER_UNKNOWN = 连上不回话 / 超时 / 回的字节不认识）的也不算——
            # 那个 state 的语义就是「判不了，不据此报警」，把它数成「确认」是同一族的
            # 假结论（3 个口 ok+unknown+none，面板会说「2 个口确认」）。别人的服务 /
            # 没人听（problems）自然也不算。面板只照抄这个数，不许自己拿
            # listeners_count 去减 listener_unchecked——同一件事两处算，迟早互相打脸。
            ok = [item for item in items if item.get("state") == LISTENER_OK]
            # 「判不了」与「没查到」是两件事，两个字段分开给；判不了不进
            # listener_problems（服务端不据此报警），但面板必须说得出「另有 K 个口判不了」，
            # 否则用户会把它读成「都确认了」。
            unknown = [item["port"] for item in items
                       if item.get("state") == LISTENER_UNKNOWN]
        # 退避窗口还剩多久：_core_retry_at 是 monotonic，只有换算成「还剩几秒」才能对外。
        retry_in = None
        fail = int(h.get("failures") or 0)
        retry_at = getattr(self, "_core_retry_at", 0.0)
        if fail and retry_at:
            retry_in = int(max(0, round(retry_at - time.monotonic())))
        ts = h.get("last_restart_ts")
        fail_ts = h.get("last_fail_ts")
        return {
            "restarts": int(h.get("restarts") or 0),
            "last_restart_ts": ts if isinstance(ts, (int, float)) else None,
            "last_restart_age_s": self._age_since(ts),
            "failures": fail,
            "last_fail": str(h.get("last_fail") or ""),
            "last_fail_ts": fail_ts if isinstance(fail_ts, (int, float)) else None,
            "last_fail_age_s": self._age_since(fail_ts),
            "retry_in_s": retry_in,
            # checked=False 是「没核对」，与「核对过、都没问题」（checked=True,
            # listener_problems=[]）必须分得开。
            "checked": items is not None,
            "check_kind": str(h.get("check_kind") or ""),
            "check_error": str(h.get("check_error") or ""),
            "listeners_count": len(items) if items is not None else None,
            # 没核对成（items is None）时给 None 而不是 0：0 读起来是「一个口都没在应答」。
            "listeners_ok": len(ok) if ok is not None else None,
            "listener_problems": problems,
            "listener_unchecked": unchecked,
            # 判不了的口（连上不回话 / 超时）：没核对成时是 None，不是 []。
            "listener_unknown": unknown,
            "listeners_ts": h.get("listeners_ts") if items is not None else None,
            "listeners_age_s": self._age_since(h.get("listeners_ts")) if items is not None else None,
        }

    def auto_health_view(self):
        """自动测速这条路的证据（``status`` 用）——与 ``core_health_view`` 同一副骨架。

        面板以前在失败时把整张「上次测速」卡换成一句「上次出错: …」，于是同时丢了三件事：
        上一次**成功**是哪一刻、那时测出多少个数（页面上每一处「按 N 分钟前那次测速」
        用的正是那批数）、以及这是第几次失败、多久再试。

        两个约定：
        · ``failures`` 的计数只在 ``_auto_fail`` 一处数，``last_ok_ts`` 直接取
          ``last_auto_test["ts"]``——同一个数不在两处各算一遍；
        · 时点/时长给不出就是 ``None``，绝不写 0（0 读起来是「刚刚」「马上重试」）。
        """
        h = self._auto_health_state()
        last = getattr(self, "last_auto_test", None)
        ok_ts = last.get("ts") if isinstance(last, dict) else None
        fail_ts = h.get("last_fail_ts")
        failures = int(getattr(self, "_auto_fail", 0) or 0)
        # 「N 秒后重试」只在**正在失败**时才有意义：成功那一轮把下一次排在 period 之后，
        # 那不是重试。失败之后 _next_auto 是按退避算的，才可以说是「多久再试」。
        retry_in = None
        if failures > 0:
            next_at = getattr(self, "_next_auto", 0.0)
            if isinstance(next_at, (int, float)):
                retry_in = int(max(0, round(float(next_at) - time.time())))
        return {
            "failures": failures,
            "last_fail": str(h.get("last_fail") or ""),
            "last_fail_ts": fail_ts if isinstance(fail_ts, (int, float)) else None,
            "last_fail_age_s": self._age_since(fail_ts),
            "retry_in_s": retry_in,
            "last_ok_ts": ok_ts if isinstance(ok_ts, (int, float)) else None,
            "last_ok_age_s": self._age_since(ok_ts),
            # 设置里关掉自动测速时，这里的历史只是历史：面板照实说「已关闭」。
            "enabled": bool(int(self.settings.get("auto_test_s") or 0) > 0),
        }

    # ---------- 内核日志：有上限、只增不减的那份 stdout/stderr ----------
    # 现状（item 97 之前）：``ensure_running()`` 只 ``open(..., "ab")``，全仓库没有轮转/
    # 截断/上限，而 ``runtime/`` 是持久卷。没人会按按钮删它，盘写满之后**第一件坏的事
    # 是所有状态写盘**——端口条目、设置、订阅索引都存不进去，而面板只会说一句「保存失败」。
    def _core_log_path(self):
        return os.path.join(self.runtime_dir, "mihomo.log")

    def _core_log_prev_path(self):
        return self._core_log_path() + ".1"

    def _log_health_state(self):
        """内核日志那份证据的字典本体（缺了就补一个：``Pool.__new__`` 摆的用例池没有）。"""
        h = getattr(self, "log_health", None)
        if not isinstance(h, dict):
            h = {"rotations": 0, "truncated_bytes": 0, "last_rotate_ts": None,
                 "failures": 0, "last_error": "", "last_error_ts": None}
            self.log_health = h
        return h

    def _core_log_keep_tail(self, limit=CORE_LOG_KEEP_BYTES):
        """轮转要保留的那一段：只读尾部，并且只留**完整行**。

        截断点通常落在一行中间：那半行前面没有行首，复制进 ``.1`` 就是开头一行乱码
        （而且它和后面的内容错位）。所以从截断点往后找到第一个换行，从那里开始留。
        截断点**正好落在行首**时不丢那一行：先读它前面一个字节，是换行就说明整段
        都是完整的行。整份读是不行的——这个文件没有上限，出事时它正好是最大的时候，
        而这条路径本来就是异常路径，把内存吃光只会让真正的原因永远说不出来。
        """
        path = self._core_log_path()
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - int(limit))
            at_line_start = True
            if start > 0:
                fh.seek(start - 1)
                at_line_start = (fh.read(1) == b"\n")
            fh.seek(start)
            # 写上限：写者可能在「取 size」和「read」之间继续写，不封顶就会把窗口读大。
            data = fh.read(int(limit))
        if at_line_start:
            return data
        cut = data.find(b"\n")
        if cut < 0:
            # 一整个尾部窗口里连个换行都没有：没有一行是完整的，宁可不留。
            return b""
        return data[cut + 1:]

    def _record_log_error(self, reason):
        h = self._log_health_state()
        h["failures"] = int(h.get("failures") or 0) + 1
        h["last_error"] = str(reason)
        h["last_error_ts"] = time.time()
        self.log("core log: %s" % reason)
        return {"rotated": False, "truncated": None, "kept": None, "error": str(reason)}

    def rotate_core_log(self):
        """内核日志超上限就 copytruncate 一次；返回这次做了什么，**永不抛异常**。

        copytruncate 的诚实：先读尾部写到 ``mihomo.log.1``（``.tmp`` + fsync +
        ``os.replace``，与状态文件同一套规矩），**replace 成功之后**才把
        ``mihomo.log`` 截成 0。内核的写者一直握着 ``open(..., "ab")`` 的 fd，不重开
        也能继续写；代价是「读尾部」到「截断」之间新写进来的字节会被一起截掉。

        返回的 ``truncated`` 是**截断那一刻 mihomo.log 的真实大小**，也就是这一次从
        这个文件上截掉的字节数——它包含随后写进 ``.1`` 的那段尾部（最多 1 MiB），所以
        它**不是**「从盘上消失了多少」、也**不是**「还能查到多少」。``.1`` 每次轮转都
        被 ``os.replace`` 覆盖，更早那一轮的尾部同样不在了。

        失败时（权限 / 盘满 / 目录只读）**不动原文件**：原因记进 ``log_health``，
        ``status.logs`` 与面板照实说。调用方（``_supervise``）还会再包一层 try/except：
        看护线程死掉比日志涨更难发现。
        """
        try:
            return self._rotate_core_log()
        except Exception as exc:  # noqa: BLE001 - 看护线程不能因为一次日志操作而死
            return self._record_log_error("内核日志轮转异常：%r" % (exc,))

    def _rotate_core_log(self):
        path = self._core_log_path()
        prev = self._core_log_prev_path()
        try:
            size = os.path.getsize(path)
        except FileNotFoundError:
            # 内核还没起过：没有日志可轮转，这不是错误。
            return {"rotated": False, "truncated": None, "kept": None, "error": ""}
        except OSError as exc:
            return self._record_log_error("读不出内核日志大小（%s）：%s" % (path, exc))
        if size <= CORE_LOG_MAX_BYTES:
            # 没超上限就一个字节都不动（连 .1 都不碰）。
            return {"rotated": False, "truncated": None, "kept": None, "error": ""}
        # 先把 .1 落稳：这一步失败就什么都不动，原文件保持完整（宁可还超着，也不丢证据）。
        try:
            tail = self._core_log_keep_tail(CORE_LOG_KEEP_BYTES)
            self._write_state_bytes(prev, tail)
        except OSError as exc:
            self._drop_tmp(prev)
            return self._record_log_error(
                "内核日志轮转失败（%s 写不进去：%s）：原文件没动，%s 仍是 %s"
                % (os.path.basename(prev), exc, os.path.basename(path), size_text(size)))
        # os.replace 成功之后才截断：.1 已经是完整的证据。
        try:
            with open(path, "r+b") as fh:
                fh.seek(0, os.SEEK_END)
                # 截断那一刻的真实大小（含读尾部之后新写进来的字节）。这就是这一次
                # 「从 mihomo.log 上截掉」的字节数——不是「失去」的字节数。
                truncated = fh.tell()
                fh.truncate(0)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            # .1 已经留下来了，但原文件还超着：照实说，下一轮 60 秒检查再试。
            return self._record_log_error(
                "内核日志已另存为 %s，但截断 %s 失败：%s；原文件还在（%s）"
                % (os.path.basename(prev), os.path.basename(path), exc, size_text(truncated)))
        h = self._log_health_state()
        h["rotations"] = int(h.get("rotations") or 0) + 1
        h["truncated_bytes"] = int(h.get("truncated_bytes") or 0) + int(truncated)
        h["last_rotate_ts"] = time.time()
        self.log("core log rotated: %s %s -> %s（%s 留在 .1，从 mihomo.log 上截掉 %s）"
                 % (os.path.basename(path), size_text(size), os.path.basename(prev),
                    size_text(len(tail)), size_text(truncated)))
        return {"rotated": True, "truncated": int(truncated), "kept": len(tail), "error": ""}

    @staticmethod
    def _drop_tmp(path):
        """清掉写了一半的 ``<path>.tmp``；清不掉也不是错（它不会被当成证据读）。"""
        try:
            os.unlink(path + ".tmp")
        except OSError:
            pass

    def logs_view(self):
        """``status.logs``：内核日志多大、上限多少、轮转过没有——**只读**。

        ``status()`` 是 GET：这里绝对不许轮转、不许截断、不许改任何文件（只 stat）。
        真动手的只有两个地方：``ensure_running()`` 真 open 之前（那时没有写者，最安全），
        和 ``_supervise()`` 里 60 秒一次的定期检查（内核好好跑着、日志一直涨，才是常态）。

        三条「不因重启而说谎」的约定：
        · ``rotations`` / ``truncated_bytes`` 是**本进程**的数，重启归零是事实；
        · 本进程没轮转过、但盘上有 ``mihomo.log.1`` 时，``last_rotate_source`` 报
          ``file``、时点取 .1 的 mtime——那正是上一次进程（= 上一次上线）轮转过，
          这时面板不许说「还没轮转过」；
        · 给不出的时点一律 ``None``，绝不写 0（0 读起来是「刚刚」）。

        ``truncated_bytes`` / ``truncated_text`` 的语义写死在这里：**本进程累计从
        ``mihomo.log`` 上截掉的字节**（含随后写进 ``.1`` 的那段，最多 1 MiB），
        **不是**「丢了多少」、也**不是**「还能查到多少」。``.1`` 每次轮转都会被覆盖，
        更早那一轮的尾部同样不在了——想要「还能查到多少」只能看 ``rotated_file``，
        而且只有最近一次。
        """
        h = self._log_health_state()
        # `Pool.__new__` 摆的用例池子没有 runtime 目录：没有日志可看，也不许去 stat
        # 当前目录里的同名文件——照「还没有」答，绝不假装知道。
        root = getattr(self, "runtime_dir", "")
        path = os.path.join(root, "mihomo.log") if root else ""
        prev = (path + ".1") if path else ""
        exists = None
        size = None
        error = ""
        if not path:
            exists, size = False, 0
        else:
            try:
                st = os.stat(path)
            except FileNotFoundError:
                exists, size = False, 0
            except OSError as exc:
                # 读不出来 ≠ 是空的：大小给 null，原因照实说。
                error = "内核日志大小读不出来：%s" % exc
            else:
                exists, size = True, int(st.st_size)
        rotated = None
        prev_mtime = None
        if prev:
            try:
                pst = os.stat(prev)
            except FileNotFoundError:
                pass
            except OSError as exc:
                if not error:
                    error = "内核日志轮转档读不出来：%s" % exc
            else:
                prev_mtime = pst.st_mtime
                rotated = {"name": os.path.basename(prev), "bytes": int(pst.st_size),
                           "bytes_text": size_text(pst.st_size),
                           "age_s": self._age_since(pst.st_mtime)}
        proc_ts = h.get("last_rotate_ts")
        proc_ts = proc_ts if isinstance(proc_ts, (int, float)) else None
        err_ts = h.get("last_error_ts")
        err_ts = err_ts if isinstance(err_ts, (int, float)) else None
        # 只有「最近一次尝试是失败的」才算此刻的问题：失败之后又成功轮转过，
        # 那就是历史（rotate_failures 还留着，面板不必再标红）。
        if (not error and h.get("last_error") and err_ts is not None
                and (proc_ts is None or err_ts > proc_ts)):
            error = str(h["last_error"])
        source, stamp = "", None
        if proc_ts is not None:
            source, stamp = "process", proc_ts
        elif prev_mtime is not None:
            source, stamp = "file", prev_mtime
        return {
            "mihomo": {
                "path": path,
                # exists=False 是「还没有这份文件」（内核没起过），与「0 字节」分得开。
                "exists": exists,
                "size_bytes": size,
                "size_text": size_text(size) if size is not None else "",
                "cap_bytes": CORE_LOG_MAX_BYTES,
                "cap_text": size_text(CORE_LOG_MAX_BYTES),
                "keep_bytes": CORE_LOG_KEEP_BYTES,
                "keep_text": size_text(CORE_LOG_KEEP_BYTES),
                # 本进程的数：重启归零是事实，.1 与它的 mtime 是上一轮留下的证据。
                "rotations": int(h.get("rotations") or 0),
                # 「从 mihomo.log 上截掉」≠「丢了多少」≠「还能查到多少」：
                # 截掉的字节里最多 1 MiB 就在 rotated_file 里，而 .1 每轮被覆盖。
                "truncated_bytes": int(h.get("truncated_bytes") or 0),
                "truncated_text": size_text(h.get("truncated_bytes") or 0),
                "rotate_failures": int(h.get("failures") or 0),
                "last_rotate_ts": stamp,
                "last_rotate_age_s": self._age_since(stamp),
                "last_rotate_source": source,
                "rotated_file": rotated,
                "error": error,
            }
        }

    def _mihomo_log_tail(self):
        """内核日志最后 800 字节（给「启动即退出」那类异常信息用）。

        只从文件尾 seek 读 ``CORE_LOG_TAIL_BYTES``，不再把整份日志读进内存——这份文件
        以前没有上限，出事时它正好是最大的时候（几个 G 也读得进内存里，然后这条异常
        路径自己先挂掉，真正的原因反而永远说不出来）。

        三句话必须分开（以前都是同一个空串，读起来都像「日志是空的」）：
          · 文件不存在：内核这次根本没起来 / 还没起过，没有日志；
          · 读不出来（权限、目录）：为什么读不出来；
          · 文件是空的：起来了但一个字都没写。
        本函数**不抛异常**：它的调用方在拼异常信息，这里再抛会把真正的原因盖掉。
        """
        path = self._core_log_path()
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                if size <= 0:
                    return "（内核日志是空的）"
                fh.seek(max(0, size - CORE_LOG_TAIL_BYTES))
                data = fh.read(CORE_LOG_TAIL_BYTES)   # 写者还在写时也不许读超上限
        except FileNotFoundError:
            return "（内核日志不存在：%s）" % path
        except OSError as exc:
            return "（内核日志读不出来：%s）" % exc
        except Exception as exc:  # noqa: BLE001 - 拼异常信息的路径不许再抛
            return "（内核日志读不出来：%r）" % (exc,)
        if not data:
            return "（内核日志是空的）"
        return data[-CORE_LOG_TAIL_SHOW_BYTES:].decode("utf-8", "replace").replace("\n", " | ")

    def stop_mihomo(self):
        proc = self.proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.proc = None

    def refresh_delays(self, timeout_ms=None, nodes=None):
        """全量 / 指定名单 / 单节点测速（item 207 扩展）。

        测速是一次 group_delay 打完 294 个节点，可能要几十秒到几分钟。
        这段**不能**握着全局锁——握着它的时候，保存端口条目、改设置、启停节点
        这些写接口全在排队（2026-12-11 在干净实例上实测：保存条目 2 分钟不返回，
        期间连 /api/v1/status 都连不上）。所以只在读写共享状态时进锁。

        ``nodes`` 为 None = 全量（保持旧行为/旧回执）；给名单 = 只测这些节点（单节点
        或多节点），回执仍以 {节点: 延迟} 为体。同一范围并发走 single-flight 共享
        一轮结果；不同范围并发/配置变更遇到正在测速时明确报错，不互相覆盖。
        """
        if isinstance(nodes, str):
            nodes = [nodes]
        scope = None if nodes is None else [
            str(n).strip() for n in nodes if str(n).strip()]
        key = () if nodes is None else tuple(scope)
        guard = getattr(self, "_measure_guard", None)
        if guard is None:
            with _POOL_ATTR_LOCK:
                guard = getattr(self, "_measure_guard", None)
                if guard is None:
                    guard = threading.Lock()
                    self._measure_guard = guard
        # 受控并发（item 221）：同一范围 single-flight 共享；全量与任何 scoped 互斥；
        # 不同 scoped 范围最多同时 test_parallel 路，超出排队（超时不无限等）。
        # 到达上限后可在锁外等待空位，避免前端按并行数发单行请求时误 409。
        deadline = time.time() + 60.0
        while True:
            with guard:
                inflight = getattr(self, "_measure_inflight", None)
                if not isinstance(inflight, dict):
                    inflight = {}
                    self._measure_inflight = inflight
                cur = inflight.get(key)
                if cur is not None:
                    entry = cur
                    owner = False
                    break
                if (key == () and inflight) or (key != () and () in inflight):
                    raise PoolError("测速正在进行中（正在测另一批节点），等这一轮结束再试")
                raw_parallel = self.settings.get("test_parallel")
                try:
                    parallel = int(raw_parallel)
                except (TypeError, ValueError):
                    parallel = int(DEFAULT_SETTINGS["test_parallel"])
                if not 1 <= parallel <= 64:
                    parallel = int(DEFAULT_SETTINGS["test_parallel"])
                if len(inflight) < parallel:
                    entry = {"key": key, "scope": scope,
                             "event": threading.Event(), "result": None, "error": None}
                    inflight[key] = entry
                    owner = True
                    break
                parallel_full = parallel
            if time.time() >= deadline:
                raise PoolError(
                    "测速正在进行中（已有 %d 路并行测速在跑，达到上限 %d），等这一轮结束再试"
                    % (parallel_full, parallel_full))
            time.sleep(0.02)
        if not owner:
            entry["event"].wait()
            if entry.get("error") is not None:
                raise entry["error"]
            src = entry.get("result")
            out = DelayRefresh(src) if src is not None else DelayRefresh()
            out.ipq = getattr(src, "ipq", None)
            out.chains = getattr(src, "chains", None)
            return out
        try:
            out = self._refresh_delays_impl(timeout_ms, scope)
            entry["result"] = out
            return out
        except Exception as exc:
            entry["error"] = exc
            raise
        finally:
            with guard:
                inflight = getattr(self, "_measure_inflight", None)
                if isinstance(inflight, dict) and inflight.get(key) is entry:
                    inflight.pop(key, None)
            entry["event"].set()

    def analyze_delays(self, scope):
        """测速后按需分析指定节点的出口 IP / 地理（item 221 前端逐行测速后调用）。

        不重新测延迟、不触碰纯度账本（ipq_enabled=0 时只走地理子路径的既有语义由
        check_ip_quality 负责）；只分析仍在本池里的传入节点。
        """
        nodes = []
        for n in (scope or []):
            text = str(n).strip()
            if text and text not in nodes:
                nodes.append(text)
        if not nodes:
            raise ValueError("缺少要分析的节点名")
        with self._lock:
            if not getattr(self, "runtime_ok", False):
                raise PoolError("运行时未就绪，先导入配置")
            live = set(getattr(self, "node_list", None) or [])
            unknown = [n for n in nodes if n not in live]
            if unknown:
                raise PoolError("节点不在当前池里：%s" % "、".join(unknown))
        return self.check_ip_quality(scope=nodes)

    def _refresh_delays_impl(self, timeout_ms, scope):
        with self._lock:
            if not self.runtime_ok:
                raise PoolError("运行时未就绪，先导入配置")
            url = self.settings["test_url"]
            if timeout_ms is None:
                timeout_ms = min(3000, max(1000, int(self.settings["max_ms"]) * 3))
            all_names = list(self.node_list)
            if scope is None:
                full = True
                target_names = all_names
            else:
                full = False
                off = set(getattr(self, "disabled_nodes", None) or ())
                target_names, bad = [], []
                for n in scope:
                    if n in off:
                        bad.append("节点已停用：%s" % n)
                    elif n not in all_names:
                        bad.append("节点不在当前池里：%s" % n)
                    elif n not in target_names:
                        target_names.append(n)
                if bad:
                    raise PoolError("；".join(bad))
                if not target_names:
                    raise ValueError("缺少要测速的节点名")
            states = self._chain_states()
        # 测速在锁外做：不能握着全局锁等网络。全量走 HUB-PROBE 组；scoped 逐节点
        # 走 /proxies/<name>/delay（若配置了 dialer-proxy，内核会走链式路径）。
        raw = {}
        details = {}
        if full:
            res = self.ctrl.group_delay(GROUP_PROBE, url, timeout_ms)
            res = res if isinstance(res, dict) else {}
            for n in target_names:
                v = res.get(n)
                raw[n] = v if isinstance(v, int) else None
        else:
            for n in target_names:
                try:
                    detail = self.ctrl.proxy_delay_detail(n, url, timeout_ms) or {}
                except Exception as exc:  # noqa: BLE001 - 单节点失败写进回执
                    detail = {"delay": None, "error": str(exc)}
                val = detail.get("delay")
                raw[n] = val if isinstance(val, int) else None
                details[n] = str(detail.get("error") or "")
        # 链式节点必须从内核 /proxies 读回真实 dialer-proxy 并和配置比对；不拿请求
        # 参数/持久配置冒充。没有配置链式时不碰 /proxies（保持旧测试/旧行为）。
        kernel_paths = self._chain_kernel_paths(states) if states else {}
        with self._lock:
            now = time.time()
            snapshot = {}
            accepted = {}
            out = DelayRefresh()
            chain_delays = dict(getattr(self, "chain_delays", None) or {})
            cache_map = {}
            for n in target_names:
                st = states.get(n)
                delay = raw.get(n) if isinstance(raw.get(n), int) else None
                if st:
                    v = kernel_paths.get(n) or {}
                    if not st.get("effective"):
                        val, record = "x", {
                            "node": n, "via": st.get("via", ""), "delay_ms": None,
                            "status": "fail",
                            "error": str(st.get("error") or "链式配置不可用"),
                            "path": [], "path_source": "invalid", "measured_ts": None}
                    elif not v.get("ok"):
                        val, record = "x", {
                            "node": n, "via": st.get("via", ""), "delay_ms": None,
                            "status": "fail",
                            "error": str(v.get("error") or "内核路径校验失败"),
                            "path": list(v.get("path") or []),
                            "path_source": str(v.get("path_source") or "kernel-missing"),
                            "measured_ts": now}
                    elif delay is None:
                        why = details.get(n, "") if not full else ""
                        msg = "链式测速没有延迟（超时）" + ("：%s" % why if why else "")
                        val, record = "x", {
                            "node": n, "via": st.get("via", ""), "delay_ms": None,
                            "status": "fail", "error": msg,
                            "path": list(v.get("path") or []),
                            "path_source": "kernel", "measured_ts": now}
                    else:
                        val, record = delay, {
                            "node": n, "via": st.get("via", ""), "delay_ms": delay,
                            "status": "ok", "error": "",
                            "path": list(v.get("path") or []),
                            "path_source": "kernel", "measured_ts": now}
                    chain_delays[n] = record
                    snapshot[n] = val
                    accepted[n] = delay if val != "x" else None
                    out[n] = val
                    cache_map[n] = accepted[n]
                else:
                    val = delay if delay is not None else "x"
                    snapshot[n] = val
                    accepted[n] = delay
                    cache_map[n] = delay
                    if full:
                        if n in res:
                            out[n] = res.get(n)
                    else:
                        out[n] = val
            if full:
                # 全量测速是「换一批」：旧 cache 里不在本轮名单的键不能借着合并残留。
                self.cache.clear()
                self.cache.bulk_put({n: cache_map.get(n) for n in all_names})
            else:
                self.cache.bulk_put({n: cache_map.get(n) for n in target_names})
            if full:
                self.last_delays = snapshot
            else:
                merged = dict(getattr(self, "last_delays", None) or {})
                merged.update(snapshot)
                self.last_delays = merged
            # 时间跟着这份内存里的结果走（不是跟着文件走）：这一轮测完就是现在，
            # 写盘失败只是「重启后会退回上一份」，不影响这批数字的年龄。
            self.last_delays_ts = now
            self._save_last_delays(dict(self.last_delays))
            self.chain_delays = chain_delays
            # 这一轮 ipq 的回执（见 check_ip_quality）：以前它唯一的调用方把它整个丢掉，
            # 于是「这一轮出口 IP / 纯度有没有更新、哪个源挂了」只有 service.log 知道。
            # 挂在 DelayRefresh 的 .ipq 上，{节点: 延迟} 的形状不变（item 115）。
            ipq = None
            if full:
                self._geo_pending = False
                try:
                    # item 206：出口 IP / 地理分析始终随测速触发；ipq_enabled 只决定
                    # check_ip_quality() 里要不要跑四源纯度评分。
                    ipq = self.check_ip_quality()
                except Exception as exc:
                    # check_ip_quality() 自己已经兜底（源失败进回执、内部错误进
                    # ipq_health 并返回回执）。走到这里说明兜底也坏了：留一行，
                    # **不再把 traceback 折进日志行**（item 115 第 5 条）。
                    self.log("ipq 失败（兜底也出错）：%s: %s"
                             % (type(exc).__name__, str(exc)[:120]))
            out.ipq = ipq
            out.chains = {n: dict(rec) for n, rec in chain_delays.items()}
            return out

    def last_test_counts(self, names=None):
        """刚测完那一轮的两个口径：``measured``（拿到延迟数值）与 ``usable``（未停用且达标）。

        `/api/v1/nodes/test` 的回执一直是 ``count = len(delays)``——那是**有键**的节点数，
        测速超时也一样在里面（只是值记成字符串 "x"）。面板把它写成「测速完成，成功 301 个」，
        而 2026-12-12 的线上快照是 total=301 / measured=64 / usable=2：同一批数字在概览卡上
        已经拆开说清楚了（item 50/51），测速按钮这句却还在把「测过」说成「成功」。
        口径与概览卡共用 :func:`auto_test_counts`，面板照抄，不再自己数一遍。
        """
        with self._lock:
            delays = dict(self.last_delays or {})
            names = list(self.node_list) if names is None else list(names)
            max_ms = int(self.settings.get("max_ms") or 500)
            measured, usable = auto_test_counts(delays, max_ms, names=names,
                                               disabled=self.disabled_nodes)
            ts = getattr(self, "last_delays_ts", None)
        return {"total": len(names), "measured": measured, "usable": usable,
                "max_ms": max_ms,
                # 这批数字是哪一刻测的：给不出就是 None，绝不写 0（=「刚刚」）。
                "delays_ts": ts if isinstance(ts, (int, float)) else None,
                "delays_age_s": self._age_since(ts)}

    def _ensure_autotest(self):
        if self._auto_thread and self._auto_thread.is_alive():
            return
        self._auto_stop.clear()
        self._next_auto = 0.0
        self._auto_thread = threading.Thread(target=self._auto_loop, name="autotest", daemon=True)
        self._auto_thread.start()

    def _auto_health_state(self):
        """自动测速那份证据的字典本体（缺了就补一个：``Pool.__new__`` 摆的用例池没有）。"""
        h = getattr(self, "auto_health", None)
        if not isinstance(h, dict):
            h = {"last_fail": "", "last_fail_ts": None}
            self.auto_health = h
        return h

    def _auto_geo_missing_nodes(self):
        """有延迟但还没有实测出口 IP / 地理的节点名（按 node_list 顺序）。"""
        with self._lock:
            nodes = list(getattr(self, "node_list", None) or [])
            delays = getattr(self, "last_delays", None) or {}
            quality = getattr(self, "node_quality", None) or {}
            missing = []
            for name in nodes:
                if not isinstance(delays.get(name), int):
                    continue
                q = quality.get(name)
                if isinstance(q, dict):
                    ip = str(q.get("ip") or "").strip()
                    country = str(q.get("country") or "").strip()
                    city = str(q.get("city") or "").strip()
                    lat = _num_or_none(q.get("lat"))
                    lon = _num_or_none(q.get("lon"))
                    if (looks_like_ip(ip) and country and city
                            and lat is not None and lon is not None):
                        continue
                missing.append(name)
            return missing

    def _auto_geo_followup(self, res):
        """后台自动测速首轮 geo 被预算截断/缺 IP 时有界跟随补齐（item 226）。

        与前端 item 221 的 analyze_only 同一语义：只调用
        ``check_ip_quality(scope=刚测出的有延迟节点)``，不重测延迟；``ipq_enabled=0``
        时由 check_ip_quality 自身保证不动旧纯度 ``info_ts`` 与顶层纯度账本。最多
        ``AUTO_GEO_FOLLOWUP_MAX`` 次（总 3 遍）；补齐到 ok/无缺节点/无截断、或一轮
        无进展即停。真实探测失败/仍被截断如实保留 partial/fail 与原因，不伪造 ok。
        """
        ipq = getattr(res, "ipq", None)
        if not isinstance(ipq, dict):
            return ipq
        if not getattr(self, "runtime_ok", False):
            return ipq
        with self._lock:
            delayed = [n for n in (getattr(self, "node_list", None) or [])
                       if isinstance(
                           (getattr(self, "last_delays", None) or {}).get(n), int)]
        if not delayed:
            return ipq
        status = str(ipq.get("status") or "")
        skipped_budget = int(ipq.get("skipped_budget") or 0)
        skipped_cap = int(ipq.get("skipped_cap") or 0)
        missing = self._auto_geo_missing_nodes()
        if (status == "ok" and not missing
                and skipped_budget == 0 and skipped_cap == 0):
            return ipq
        last = ipq
        for round_no in range(1, AUTO_GEO_FOLLOWUP_MAX + 1):
            if not getattr(self, "runtime_ok", False):
                break
            before = (status, len(missing), skipped_budget, skipped_cap)
            try:
                rec = self.check_ip_quality(scope=delayed)
            except Exception as exc:  # noqa: BLE001 - 后台线程不许被它打死
                self.log("auto-geo follow-up %d/%d error: %s: %s"
                         % (round_no, AUTO_GEO_FOLLOWUP_MAX,
                            type(exc).__name__, str(exc)[:120]))
                break
            if isinstance(rec, dict):
                last = rec
                status = str(rec.get("status") or "")
                skipped_budget = int(rec.get("skipped_budget") or 0)
                skipped_cap = int(rec.get("skipped_cap") or 0)
            missing = self._auto_geo_missing_nodes()
            self.log(
                "auto-geo follow-up %d/%d: status=%s skipped_budget=%d "
                "skipped_cap=%d missing=%d -> status=%s skipped_budget=%d "
                "skipped_cap=%d missing=%d"
                % (round_no, AUTO_GEO_FOLLOWUP_MAX,
                   before[0], before[2], before[3], before[1],
                   status, skipped_budget, skipped_cap, len(missing)))
            if (status == "ok" and not missing
                    and skipped_budget == 0 and skipped_cap == 0):
                break
            if (status, len(missing), skipped_budget, skipped_cap) == before:
                break
        return last

    def _auto_loop(self):
        while not self._auto_stop.wait(1.0):
            # 看护先于测速：内核没了要先把它拉回来，测速才有意义。
            try:
                self._supervise()
            except Exception as exc:  # 看护自己出错不该把线程打死
                self.log("supervise error: %s" % exc)
            # 启动/重载首拍（item 206）：已有延迟节点先跑一次出口 IP / 地理分析，
            # 不依赖下一次定时测速或人工点按钮；auto_test_s=0 也覆盖。
            if getattr(self, "_geo_pending", False):
                self._geo_pending = False
                try:
                    if self.runtime_ok:
                        self.check_ip_quality()
                except Exception as exc:  # noqa: BLE001 - 后台线程不许被它打死
                    self.log("geo check error: %s" % exc)
            try:
                period = int(self.settings.get("auto_test_s") or 0)
                if period <= 0 or not self.runtime_ok:
                    continue
                now = time.time()
                if now < self._next_auto:
                    continue
                self._next_auto = now + period
                res = self.refresh_delays()
                max_ms = int(self.settings.get("max_ms") or 500)
                measured, usable = auto_test_counts(
                    res, max_ms, names=self.node_list,
                    disabled=getattr(self, "disabled_nodes", None))
                # 两个口径都写进 status：measured = 测出数值，usable = 未停用且 ≤ 门限。
                # ok 是 measured 的老名字，只为兼容老调用方保留，别当可用数读。
                self.last_auto_test = {"ts": time.time(), "total": len(self.node_list),
                                       "ok": measured, "measured": measured, "usable": usable}
                self._auto_fail = 0
                delays = [v for v in res.values() if isinstance(v, int)]
                self.log(
                    "auto-test: measured %d/%d usable %d/%d（门限 %dms）%s"
                    % (measured, len(self.node_list), usable, len(self.node_list), max_ms,
                       (" best=%dms" % min(delays)) if delays else "")
                )
                # item 226：首轮 geo 被 45s 预算截断/缺 IP 时，按 item 221 的
                # analyze_only 同一语义有界跟随补齐（只分析刚测出的节点，不重测延迟）。
                self._auto_geo_followup(res)
                # 国家分区只认「刚测出来的延迟」：放在测速之后，阈值才有意义。
                if int(self.settings.get("country_zones") or 0):
                    zones = self.sync_country_zones()
                    if zones.get("ok"):
                        self.log("auto-zones: %d 个国家分区" % zones.get("zones", 0))
            except Exception as exc:
                # 连不上内核时别每 30s 刷一行：指数退避，稳态最多 5 分钟一条。
                self._auto_fail += 1
                wait = backoff_delay(self._auto_fail, AUTO_RETRY_MIN_S, AUTO_RETRY_MAX_S)
                # 失败**不**写进 last_auto_test：那个位置放的是「上一次成功的那批数」，
                # 一失败就整份换成 {"error"} 等于把「上次成功在什么时候、多少个数」也删了，
                # 而页面上每一处「按 N 分钟前那次测速」用的还是那批数。失败进 auto_health。
                self._auto_health_state()["last_fail"] = str(exc)
                self._auto_health_state()["last_fail_ts"] = time.time()
                self._next_auto = time.time() + wait
                self.log("auto-test error（连续 %d 次，%ds 后重试）: %s" % (self._auto_fail, wait, exc))

    def stop_autotest(self):
        self._auto_stop.set()

    def _resolve_pick_entry(self, port):
        plan, skips, _kinds = self._entry_plan()
        if not plan:
            raise PoolError("没有可用的端口条目（先在「端口」页建一条）")
        if port in (None, ""):
            return plan[0]
        try:
            want = int(port)
        except (TypeError, ValueError):
            raise PoolError("端口需为整数") from None
        for item in plan:
            if item["port"] == want:
                return item
        reason = skips.get(want)
        if reason:
            raise PoolError("端口 %d 的条目不可用：%s" % (want, reason))
        raise PoolError("没有端口 %d 的条目" % want)

    def pick(self, key=None, port=None):
        """按端口条目选一个出口（v2 起**只认条目成员**，没有关键词/门限过滤）。

        - 指定 port 用该条目；不给用第一个可用条目。
        - 给了 key 就在条目成员里用 stable_index 稳定选；sticky 会记住
          账号→节点，新账号自动补进 listener。
        - user/password 是客户端要用的凭据：specify 每个节点一个用户名、
          sticky 是账号本身；random / chain 不需要认证，返回空。

        v1 的 ``keywords`` / ``max_ms`` 参数在 v2 里没有语义（成员由你在条目里选，
        门限只管「可用」判据与自动取路），已从签名里删掉：调用方传了就在
        ``/api/v1/pick`` 路由上报 400，不悄悄忽略。

        还有一道比「选哪个成员」更靠前的门：**这个口上是谁在应答**
        （``_ensure_our_listener``）。口被别人的服务占着（或根本没建成）时不许把地址
        递出去——那等于把流量交给对方，而调用方只会觉得「代理能用」。这道门只在
        内核已经把配置收下之后（``runtime_ok``）才问：还没加载过配置时根本没有
        listener 可言，那是「没查」（面板同样按「没查」渲染、不报警），此时的故障
        由 ``runtime_ok`` / ``last_error`` 说，不在这里冒充端口故障。
        """
        if not self.node_list:
            raise PoolError("运行时未就绪，先导入配置")
        with self._lock:
            target = self._resolve_pick_entry(port)["port"]
            core_has_config = bool(getattr(self, "runtime_ok", False))
        if core_has_config:
            # 握手最坏 0.5s（判到故障还要隔 150ms 复问一次），所以出锁做：别让一次
            # 网络 I/O 占住 _lock 挡住 reload / 测速 / 建条目。
            self._ensure_our_listener(target)
        with self._lock:
            # 中间可能被删了：重新解析一遍，拿到的还是同一条（端口就是身份）。
            item = self._resolve_pick_entry(target)
            members = item["members"]
            mode = item["mode"]
            if mode == "sticky" and not key:
                accounts = sorted(item["users"])
                if not accounts:
                    raise PoolError("sticky 条目 %d 还没有账号，先在面板加一个" % item["port"])
                key = random.choice(accounts)
            node = ""
            user = ""
            if key:
                key = str(key)
                if mode == "sticky" and ("," in key or any(ord(c) < 32 for c in key)):
                    raise PoolError("账号名不能含逗号或控制字符: %r" % key)
                if mode == "sticky" and item["users"].get(key) in members:
                    node = item["users"][key]
                else:
                    node = members[stable_index(key, len(members))]
                if mode == "sticky" and item["users"].get(key) != node:
                    # 新账号：记住这次分配并让 listener 接受它；只重生成条目，
                    # 不清测速缓存、不重读来源。
                    item["entry"]["users"][key] = node
                    self._save_port_entries()
                    try:
                        self.apply_port_entries()
                    except Exception as exc:
                        self.log("sticky account apply failed: %s" % exc)
                if mode == "specify":
                    user = next(
                        (u["username"] for u in self._specify_users(item["port"], members)
                         if u["node"] == node), "")
                elif mode == "sticky":
                    user = key
            else:
                node = members[0] if mode == "chain" else random.choice(members)
                if mode == "specify":
                    user = next(
                        (u["username"] for u in self._specify_users(item["port"], members)
                         if u["node"] == node), "")
            if mode == "chain":
                node = members[0]
            password = self._entry_password(item["port"], user) if user else ""
            self.log("pick port=%d mode=%s key=%r -> %s (user=%r)"
                     % (item["port"], mode, key, node, user))
            return {
                "port": item["port"],
                "node": node,
                "user": user,
                "password": password,
                "mode": mode,
                "sticky": bool(key),
            }

    def node_source_map(self):
        """节点名 → 来源名。面板按来源筛选用。"""
        out = {}
        for src in getattr(self, "sources", None) or []:
            for name in self._source_node_names(src):
                out.setdefault(name, src.get("name") or src.get("id") or "")
        return out

    def _visible_delays_with_ts(self):
        """面板该显示的延迟，以及这批数字是什么时候测的。

        来源是「上次落盘结果（last_delays）打底 + 本轮内存结果（cache）覆盖同名」：
        scoped 单节点补测只更新目标节点，不能把其它节点的旧结果丢掉（item 228：
        以前只要 ttl 内有 fresh 子集就只返回 fresh，其它节点会消失约 30s；重启后
        cache 为空时 scoped 同样只剩目标节点）。cache 里含 None 的条目是「这一轮
        测了但超时」，照样覆盖 last_delays 里的旧整数并保持 tested=true。

        少了 last_delays 兜底，重启后到第一次测速之间整页都是「未测」，概览那个
        「门限内可用」也会是 0，而旁边「上次测速」写着 73/301 —— 两个数字
        互相打脸，看的人不知道该信谁。

        但「有一批数字」不等于「知道它是哪一刻的」：last_delays 来自上一个进程
        写下的文件，可能是几分钟前，也可能是几天前，而 cache 是这个进程刚测的。
        两边对外长得一样（面板一律写「缓存」），所以必须把时间
        一起带出去，否则「2/301 可用」会被当成此刻的事实读——2026-12-13
        线上每次重启（= 每次上线）都有这段时间：那次进程里还没测过速，
        概览上「上次测速：等待首轮…」和「5/301 可用」并排出现。

        时刻口径：cache 非空时取 ``cache.newest_ts()``（scoped 补测后就是刚测
        那一刻；旧条目可能更早，但整页只报一声「按 N 前那次测速」，不逐行编造），
        cache 为空时退回 ``last_delays_ts``；两边都没有就是 None，绝不写 0。
        """
        merged = dict(getattr(self, "last_delays", {}) or {})
        cached = self.cache.all()
        if cached:
            merged.update(cached)
            return merged, self.cache.newest_ts()
        return merged, getattr(self, "last_delays_ts", None)

    def _visible_delays(self):
        return self._visible_delays_with_ts()[0]

    def delays_stamp(self):
        """节点表这批延迟是什么时候的：{"delays_ts", "delays_age_s"}，不知道就都是 None。

        必须与 `nodes_view` 同源（`_visible_delays_with_ts`），而不是 `_delays_stamp`：
        后者读的是 `last_delays_ts`，而表里显示的数可能来自 ttl 内的结果缓存。两个
        时间源混用，就会出现「表里是刚测的、页头说三天前」这种自相矛盾。
        """
        _, ts = self._visible_delays_with_ts()
        return {"delays_ts": ts if isinstance(ts, (int, float)) else None,
                "delays_age_s": self._age_since(ts)}

    def nodes_view(self, keywords="", dedupe=True):
        """节点列表：带上出口 IP 探测结果，默认按出口 IP 合并成一行。

        没有 IP 的节点（未探测/超时）各自保留一行——「都没 IP」不是同一个出口，
        把它们并成一行会凭空造出一个不存在的别名组。
        """
        fresh = self._visible_delays()
        kw = keywords if keywords else self.settings["keywords"]
        max_ms = int(self.settings.get("max_ms") or 500)
        src_map = self.node_source_map()
        disabled = set(getattr(self, "disabled_nodes", None) or ())
        # 被禁用的节点也要列出来，否则面板上再也找不到「重新启用」的入口。
        # 它们不在 node_list 里；并进同一份名单再统一去重，避免禁用行与启用行
        # 各走一套逻辑、同一个出口 IP 被拆成两行。
        names = list(self.node_list) + sorted(disabled - set(self.node_list))
        rows = []
        chain_states = (self._chain_states()
                        if getattr(self, "node_chains", None) else {})
        for name in names:
            q = self.node_quality.get(name)
            if not isinstance(q, dict):
                q = None
            ip_age_s, quality_age_s = self._quality_ages(q)
            delay = fresh.get(name)
            if delay == "x" or not isinstance(delay, (int, type(None))):
                # last_delays 的 "x" 与 cache 的 None 都表示「测过但超时」：
                # 对外 delay_ms 统一给 null，不能把内部标记字符串漏给接口/面板。
                delay = None
            geo, geo_source = self.node_geo(name)
            lat = _num_or_none(q.get("lat")) if isinstance(q, dict) else None
            lon = _num_or_none(q.get("lon")) if isinstance(q, dict) else None
            ip_ts = _num_or_none(q.get("ip_ts")) if isinstance(q, dict) else None
            info_ts = _num_or_none(q.get("info_ts")) if isinstance(q, dict) else None
            is_disabled = name in disabled
            tested = name in fresh
            source = src_map.get(name, "")
            chain_row = None
            if name in chain_states or name in (getattr(self, "node_chains", None) or {}):
                chain_row = self._node_chain_row_info(name)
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
                "type": self.node_types.get(name, ""),
                "delay_ms": delay,
                "tested": tested,
                "quality": q,
                # 出口 IP / 纯度各是什么时候量的：不知道就是 None，面板据此决定说不说。
                "ip_age_s": ip_age_s,
                "quality_age_s": quality_age_s,
                "disabled": is_disabled,
                "source": source,
                "sources": [source] if source else [],
                "match": keywords_match(name, kw),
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
                "tags": quality_tags(q),
                # 最短路径：空数组 = 直连；[节点, 中转, …] = 自动链式（端口默认就走它）
                "path": (lambda p: p if len(p) > 1 else [])(self.resolve_path(name)),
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
                delay, max_ms, is_disabled, tested)
            rows.append(row)
        if dedupe:
            rows = self._dedupe_rows(rows)
        # 默认顺序：可用优先 → 纯度降序 → 延迟升序。面板不再自己重排，
        # 免得同一份数据在 API 与界面上有两种顺序。
        rows.sort(key=self._node_row_key)
        return rows

    @staticmethod
    def _delay_rank(row):
        delay = row.get("delay_ms")
        return (0, delay) if isinstance(delay, int) else (1, 0)

    def _merge_rows(self, ip, group):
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
            key=lambda r: (bool(r["disabled"]), self._delay_rank(r), str(r.get("name") or "")),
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

    def _dedupe_rows(self, rows):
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
            out.append(group[0] if len(group) == 1 else self._merge_rows(ip, group))
        return out

    @staticmethod
    def _node_row_key(row):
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

    def export_config(self, names, filename="mihomo-pool-export"):
        """Build a standalone config containing only the selected nodes.

        The output is for *another* pool instance, not this one, so it must not
        carry this pool's inbound listeners or HUB-* groups: importing them
        elsewhere would collide on ports and re-point the other pool's groups
        at names that do not exist there. What goes out is the selected
        proxies, one select group and a MATCH rule.

        ``names`` is the selection as shown on the panel. Unknown names are an
        error rather than a silent skip: a typo would otherwise produce a
        config that quietly lacks a node the operator asked for.
        """
        wanted = [str(n).strip() for n in (names or []) if str(n).strip()]
        if not wanted:
            raise PoolError("至少选择一个节点")
        seen = []
        for n in wanted:
            if n not in seen:
                seen.append(n)
        try:
            with open(self.source_path, "rb") as fh:
                doc = yaml.safe_load(fh.read().decode("utf-8-sig", "replace"))
        except FileNotFoundError:
            raise PoolError("还没有导入配置") from None
        except yaml.YAMLError as exc:
            raise ConfigError("源配置不是有效的 yaml: %s" % str(exc).splitlines()[0]) from None
        if not isinstance(doc, dict):
            raise ConfigError("源配置根节点必须是映射")
        proxies = doc.get("proxies")
        if not isinstance(proxies, list):
            proxies = []
        by_name = {}
        for item in proxies:
            if isinstance(item, dict) and item.get("name"):
                by_name.setdefault(str(item["name"]), item)
        if not by_name and doc.get("proxy-providers"):
            raise ConfigError(
                "源配置的节点来自 proxy-providers，无法按节点拆分；"
                "请先导入一份带显式 proxies 的配置"
            )
        missing = [n for n in seen if n not in by_name]
        if missing:
            shown = "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")
            raise PoolError("源配置里没有这些节点: %s" % shown)
        picked = [by_name[n] for n in seen]
        out = {
            "mixed-port": 20000,
            "allow-lan": True,
            "mode": "rule",
            "log-level": "info",
            "proxies": picked,
            "proxy-groups": [
                {"name": "PROXY", "type": "select", "proxies": list(seen) + ["DIRECT"]}
            ],
            "rules": ["MATCH,PROXY"],
        }
        # 只剥路径分隔符与控制字符，中文名照原样保留：清洗成下划线的话
        # 「拆分测试」会变成「_.yaml」，运维根本认不出哪个文件是哪个。
        raw = str(filename or "").strip()
        raw = os.path.basename(raw.replace("\\", "/"))
        safe = re.sub(r'[\x00-\x1f/\\:*?"<>|]+', "_", raw).strip(" ._") or "mihomo-pool-export"
        if not safe.endswith((".yaml", ".yml")):
            safe += ".yaml"
        text = yaml.safe_dump(out, allow_unicode=True, sort_keys=False, default_flow_style=False)
        self.log("export config: %d nodes (%s)" % (len(picked), safe))
        return {"filename": safe, "content": text, "count": len(picked)}

    def status(self):
        first, last = self.port_range
        # 一次探测同时给出「内核在不在」和版本号：status 是判断能不能用的入口，
        # 不能只报上次 reload 的结果（2026-12-11：内核已退出，status 仍报
        # runtime_ok=true、last_error=""，只有 mihomo_pid=null 露出马脚）。
        version = ""
        try:
            version = (self.ctrl.version(timeout=1.5) or {}).get("version", "")
            core_alive = True
        except ControllerError:
            core_alive = False
        if not core_alive:
            self._core_lost()
        # 「有测速记录」不等于「可用」：cache_fresh 数的是缓存里有延迟记录的节点数
        # （测速超时记的 "x" / None 也算一条），线上 301 条记录里真正 ≤ 门限的只有 2。
        # 两个口径分开给，面板的「缓存」卡读 cache_usable。
        #
        # 三个数都只数**当前节点名单里**的名字（names=node_list），与 _auto_loop 同一个
        # 口径：缓存可能是换订阅之前那一轮写下的，里面留着已经不存在的节点名。以前这里
        # 不传 names，统计按缓存键走，于是「可用」数可以超过节点总数——2026-12-13 实测
        # 缓存里留 4 条旧名、名单剩 2 个 → 概览直接写「4/2 可用」。那些对不上名单的
        # 记录不丢掉也不许混进来，单独报 cache_stale（和端口条目的 dropped_members 同一
        # 个道理：不见了的东西要看得到，但不能算进现在的数）。
        cached, cached_ts = self._visible_delays_with_ts()
        names = list(self.node_list)
        known = set(names)
        cache_measured, cache_usable = auto_test_counts(
            cached, int(self.settings.get("max_ms") or 500),
            names=names, disabled=getattr(self, "disabled_nodes", None))
        cache_fresh = sum(1 for n in names if n in cached)
        cache_stale = sum(1 for n in cached if n not in known)
        cache_age = None
        if isinstance(cached_ts, (int, float)):
            cache_age = int(max(0, time.time() - cached_ts))
        st = {
            "runtime_ok": bool(self.runtime_ok and core_alive),
            "core_alive": core_alive,
            "last_error": self.last_error,
            "mihomo_pid": self.proc.pid if self.proc and self.proc.poll() is None else None,
            "controller": self.controller_addr,
            "port_range": {"first": first, "last": last, "source": self.port_range_source},
            "last_auto_test": self.last_auto_test,
            "node_count": len(self.node_list),
            "port_entries": len([e for e in self.port_entries if e.get("enabled", True)]),
            "settings": dict(self.settings),
            # 来源那行的时刻只来自落盘记录或文件 mtime：同一次启动内读几次 status，
            # imported_ts 都是同一个数（imported_age_s 随时间长，所以由它现算）。
            "source": self.source_meta_view(),
            "cache_fresh": cache_fresh,
            "cache_measured": cache_measured,
            "cache_usable": cache_usable,
            # 这批数字是什么时候的：cache_ts 为空 = 不知道（那时不许把 age 编成 0）。
            "cache_ts": cached_ts,
            "cache_age_s": cache_age,
            # 缓存里有、但已经不在节点名单里的记录数（换订阅/删节点之后会有一批）。
            "cache_stale": cache_stale,
            "mihomo_version": version,
        }
        # 这次启动有没有「读不出来的状态文件」，以及盘上留着的历次证据。
        # 面板顶部横幅读它：坏文件被按空状态启动，和「本来就没有」必须分得开。
        errors, history = self.state_reports()
        st["state_errors"] = errors
        st["state_history"] = history
        # configs/history 占了多少、上限多少、上次清理删了什么：每次从盘上重算，
        # 不靠内存计数（重启后内存是 0，盘上不是）。GET 只读，绝不在这里删文件。
        st["history_usage"] = self.history_usage()
        # 写侧：本进程写盘失败了几次、最后一次是哪份文件 / 为什么 / 多久前 / 后果。
        # 与上面读侧的 state_errors 是两件事（一个是启动时读不出来，一个是这次没写进去），
        # 面板也分两条横幅；age_s 由这里算，面板不再自己减时间。
        st["state_write"] = self.state_write_view()
        # 这次进程的起点：core_health.restarts、logs.rotations、state_write.failures、
        # state_errors 都是**进程内**计数，没有起点就只能读成「累计」。这里给一次
        # 构造时刻与同一把尺算出的年龄；面板四处「本进程 / 这一次启动」都指向它。
        st["process"] = self.process_view()
        # 内核看护这条路的证据：自动拉起过几次、起不来时失败了几次 / 为什么 / 多久再试，
        # 以及上一次自动重建 listener 之后逐口核对的结果（见 core_health_view）。
        # 以前这三件事只有 runtime/service.log 知道，面板上只有一句「自动重启中」。
        st["core_health"] = self.core_health_view()
        # 自动测速那条路的证据：连续失败几次 / 为什么 / 多久再试，以及上一次成功是哪一刻。
        # last_auto_test 永远是上一次**成功**的那轮（失败不再覆盖它），这张卡的两句话
        # 于是各说各的事：上面那批数是什么时候测的、此后有没有一直在失败。
        st["auto_health"] = self.auto_health_view()
        # 出口 IP / 纯度这条路：这一栏是哪一刻刷的、此后失败了几次 / 为什么 / 哪个源挂的、
        # 被预算与上限截掉多少。ipq_health 与 panel 同一份判据（不再靠面板自己减时间）。
        st["ipq_health"] = self.ipq_health_view()
        # 内核日志这条路：多大、上限多少、轮转过没有、轮转失败的原因。**只读**——
        # status 是 GET，这里绝不轮转（真动手的是 ensure_running 之前与 _supervise 的
        # 60 秒检查）；唯一事实源是 logs_view，面板不自己再算一遍。
        st["logs"] = self.logs_view()
        # 节点级链式（item 207）：配置了哪些、哪些生效/失效、最近一轮链式测速证据。
        st["node_chains"] = self.node_chains_view()
        return st
