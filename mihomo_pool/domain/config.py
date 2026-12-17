"""配置/常量与纯派生（M1-2）。

只放「给什么算什么的」纯函数与只读常量：不读文件、不读环境、不取时钟、不建目录。
文件读取（`configs/ports.conf`、`runtime/settings.json`）留在 `mihomo_mgr.Pool`，
读完把文本/数据交给这里。
"""
import re
from types import MappingProxyType

from mihomo_pool.domain.errors import ConfigError, PoolError
from mihomo_pool.domain.geo import COUNTRY_CENTROID

DEFAULT_PORT_RANGE = (20000, 20999)
# 端口必须是 5 位数（10000-65535）；范围本身也在这里面校验。
PORT_RANGE_MIN = 10000
PORT_RANGE_MAX = 65535
DEFAULT_TEST_URL = "http://www.gstatic.com/generate_204"
ENTRY_MODES = ("random", "sticky", "specify", "chain")


# 状态文件读不出来时，**丢了什么**、代价是什么。以前这些文件一律 `except ...: pass`，
# 坏掉的表现是「第一次跑的样子」：没有端口条目、默认设置、没有订阅、一套新身份。
# 这几句是这个对话框里唯一能让人立刻明白「不是我没配，是盘上那份读不出来」的东西。
STATE_FILE_CONSEQUENCE = MappingProxyType({
    "port_entries.json": "所有端口条目都按没有处理，下一次重载会把 listener 全拆掉",
    "settings.json": "设置按出厂值启动（分区开关、门限、测速间隔都回到默认）",
    "sources.json": "订阅来源列表按空处理；sources/ 下的文件还在，但要人工找回",
    "local.json": "本地节点身份重新生成，之前复制到客户端里的地址会连不上",
    "disabled_nodes.json": "禁用的节点按「都没禁用」处理，会重新参与选路",
    "ipq.json": "出口 IP / 纯度缓存丢失，下一轮会全部重探",
    "last_delays.json": "上一批测速结果丢失，重启后要等首轮测速才有数",
    "secret": "控制口密钥重新生成（内核要跟着重建，面板 Token 不受影响）",
    "source_meta.json": "合并来源的名称与导入时间丢失：重启后按文件 mtime 说时间、名字退回文件名",
})


def default_settings():
    """出厂设置（12 键，顺序即面板/接口的既有顺序）。

    每次返回**新 dict**：`country_bindings` 是可变对象，`dict(DEFAULT_SETTINGS)`
    只复制引用，所以任何写入都必须整体替换成新 dict，绝不原地改——否则会污染
    模块默认值。`mihomo_mgr.DEFAULT_SETTINGS` 就是这里返回的一份。
    """
    return {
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
        "country_zones": 0,
        "country_threshold_ms": 1000,
        "country_bindings": {},
    }


def state_file_consequence(name):
    """状态文件名（只要 basename）→ 读不出来时的后果一句话。"""
    return STATE_FILE_CONSEQUENCE.get(name, "这份状态按空的处理")


def clean_country_bindings(raw, port_range, strict=False):
    """国家→端口绑定：只收两位国家码 + 落在端口范围里的整数端口。

    返回**新 dict**。两个调用点都要它：读 settings（宽容，坏行丢掉）与写 settings
    （严格，坏行报错）。默认设置里的 {} 是可变默认值，`dict(...)` 只复制引用——
    所以任何地方都不许原地改，一律换成这里造的新 dict。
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


def parse_port_range(text, default=DEFAULT_PORT_RANGE):
    """解析 ports.conf 文本，返回 ((first, last), 是否来自文件)。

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


def keywords_split(raw):
    return [k.strip().lower() for k in re.split(r"[,，]", str(raw or "")) if k.strip()]


def keywords_match(name, keywords):
    kws = keywords_split(keywords)
    if not kws:
        return True
    low = str(name).lower()
    return any(k in low for k in kws)
