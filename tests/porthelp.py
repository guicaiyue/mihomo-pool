"""门禁用的动态端口：用例不再自己挑一个写死的 20xxx 去 bind。

**为什么要它**：端口条目的行为回归必须用真 socket（``_FakePeer`` / ``_socks_listener``
/ ``_occupied`` 这些脚手架的价值就在「真 bind、真应答」）。但这些口以前是写死的
20021 / 20095 / 20096 / 20097 / 20811 …，同一台机器上并行跑两套 ``tests/run_all.py``
时两边抢同一个口，traceback 是 ``OSError: [Errno 98] Address already in use``——红的
分不清是改动坏了还是跟别人撞了。这里只换了「口从哪来」，判据一条没动。

**做法**：

1. 每个门禁进程先认领一段端口（``_BAND_RANGES`` 里挑一段没被占的）：在这段的第一个
   口上 bind + listen 并**一直拿着**，别的进程认领时会撞上它、自动换下一段。于是同一
   台机器上并发的两套门禁各用各的段，不会互相抢口。段从 20100 起，避开用例里当
   **数据**用的 20000-20010 / 20050 / 20094-20099 / 20811-20820 / 20999。
2. ``free_port()`` 在段内按顺序逐个试：``bind + listen`` 成功就关掉并把号码交出去；
   撞了（``EADDRINUSE``）就换下一个候选，最多试 ``MAX_TRIES`` 个，全撞了抛
   ``PortUnavailable`` 并列出**试过哪些口**。
3. ``free_range(n)`` 给「这一段的第一口必须空着、第二口要能分出去」这类用例找一段
   连续的号（例如「占住范围内的第一口 → 分配必须落到第二口」）。

**没做什么**：没有把它们变成 ``port=0`` 之类的「随便绑」——用例要的仍然是「这个
具体的号上有没有人应答」，只是这个号现在由运行时挑；也没有 mock 掉
``host_port_busy`` / ``listener_answer`` 这些被测行为。
"""
import atexit
import errno
import socket

# 可认领的段。每段第一个口当「守门口」被本进程占住直到退出；分配只用后面的。
# 这些段故意避开用例里作为**数据**出现的端口（见模块 docstring）。
_BAND_RANGES = (
    (20100, 20199),
    (20200, 20299),
    (20300, 20399),
    (20400, 20499),
    (20500, 20599),
    (20600, 20699),
    (20700, 20799),
    (20821, 20920),
    (20921, 20998),
)
MAX_TRIES = 200


class PortUnavailable(RuntimeError):
    """找不到空闲端口：把试过的候选一起报出来，别只留一句 Errno 98。"""

    def __init__(self, lo, hi, tried, last_error=None):
        self.lo = lo
        self.hi = hi
        self.tried = list(tried)
        self.last_error = last_error
        extra = "" if last_error is None else "；最后一次错误：%s" % (last_error,)
        super().__init__(
            "找不到空闲端口（范围 %d-%d，试过 %d 个：%r%s）"
            % (lo, hi, len(self.tried), self.tried, extra))


_band = None
_band_guard = None
_used = set()


def _probe_free(port):
    """现在能 bind 上就算空闲：同时试 0.0.0.0 与 [::]（没有 IPv6 就跳过）。

    必须真 listen 一下：光 bind 的话，SO_REUSEADDR 能让两个进程都 bind 成功，
    「有人已经在听」就判不出来（与 ``mihomo_mgr.host_port_busy`` 同一个理由）。
    只认 ``EADDRINUSE``：其他 errno（权限、协议不支持）说明「判断不了」，按空闲
    处理——查不清就把人挡在门外比漏查更糟，与产品代码同一个取舍。
    """
    last = None
    for family, addr in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError as exc:     # 没有 IPv6 协议栈
            last = exc
            continue
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((addr, port))
            sock.listen(1)
        except OSError as exc:
            last = exc
            if exc.errno == errno.EADDRINUSE:
                return False, exc
        finally:
            sock.close()
    return True, last


def _claim_band():
    """认领一段端口；守门口 bind+listen 后一直拿着。返回 (lo, hi)，lo 是留给守卫的口。"""
    global _band, _band_guard
    if _band is not None:
        return _band
    errors = []
    for lo, hi in _BAND_RANGES:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", lo))
            sock.listen(1)
        except OSError as exc:
            sock.close()
            errors.append((lo, exc))
            continue
        _band_guard = sock      # 进程活着就一直占着：别的门禁进程认领会撞上它
        atexit.register(sock.close)
        _band = (lo + 1, hi)
        return _band
    raise PortUnavailable(
        _BAND_RANGES[0][0], _BAND_RANGES[-1][1], [lo for lo, _ in errors],
        errors[-1][1] if errors else None)


def band():
    """本进程认领到的段 (first, last)，只用于断言与报错。"""
    return _claim_band()


def free_port(lo=None, hi=None, exclude=(), tries=MAX_TRIES):
    """找一个此刻 bind 得上的端口；撞了就换下一个候选，全撞了报出试过的口。

    ``lo`` / ``hi`` 省略时用本进程认领的段；给了就按给定范围找（调用方要自己保证
    这个范围不会在并行门禁之间共享）。``exclude`` 是逻辑上不能用的号（例如用例里
    当数据用的口）。
    """
    if lo is None or hi is None:
        lo, hi = _claim_band()
    exclude = set(exclude)
    candidates = [p for p in range(lo, hi + 1) if p not in _used and p not in exclude]
    tried = []
    last = None
    for port in candidates[:tries]:
        ok, exc = _probe_free(port)
        if ok:
            _used.add(port)
            return port
        tried.append(port)
        last = exc
    raise PortUnavailable(lo, hi, tried or candidates, last)


def free_range(n, lo=None, hi=None, exclude=()):
    """找一段连续的 ``n`` 个空闲口，返回 ``(first, last)``。

    只把这一段的**第一口**记为本进程已用：用例通常只需要「范围内的第一口是空的」，
    后面的号归被测代码按它自己的规则去分。
    """
    if n < 1:
        raise ValueError("free_range(n) 需要 n >= 1")
    if lo is None or hi is None:
        lo, hi = _claim_band()
    exclude = set(exclude)
    tried = []
    last = None
    for first in range(lo, hi - n + 2):
        if any(p in _used or p in exclude for p in range(first, first + n)):
            continue
        blocked = None
        for port in range(first, first + n):
            ok, exc = _probe_free(port)
            if not ok:
                blocked = port
                last = exc
                break
        if blocked is None:
            _used.add(first)
            return first, first + n - 1
        tried.append(blocked)
    raise PortUnavailable(lo, hi, tried, last)
