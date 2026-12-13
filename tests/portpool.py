#!/usr/bin/env python3
"""门禁用例的端口池：按进程挑一个真能 bind 的口，不再写死端口号。

背景
----
同一台机器上并行跑两套门禁时，写死的 20021 / 20023 / 20094-20099 会让后起的
进程拿到 ``OSError: [Errno 98] Address already in use``。红的是环境，但读起来像
「这次改动把测试弄坏了」——本地复跑门禁因此失去可信度，只能拿 CI 当唯一证据。

保证
----
- 候选口只在面板合法段 20000-20999 内，并且从 20200 起扫：20000-20099 在用例里
  大量作为「条目数据口」（20000 / 20001 / 20050 ...），占口用例不去抢。
- 起点按 pid 派生（``20200 + pid * 37 % 799``），向上扫，到尾回卷。每个候选口
  都真 ``bind + listen`` 一次；撞了（``EADDRINUSE``）就换下一个，最多 64 个。
- 要占口的用例拿到的是**已经 bind + listen 的 socket 和它的口**，不是「先探空、
  关掉、再用」，占和用之间没有窗口。
- 不 sleep、不靠超时；正常跑不打印任何东西；失败信息里列出试过的口。

不保证
------
只用端口号、不自己占口的用例（例如「这个口上没人听」）仍然依赖 `free_port()`
返回的那一刻口是空的；那几微秒里被别的进程抢走只能靠重跑。已经 bind 住的用例
不受影响。
"""
import contextlib
import errno
import os
import socket

FIRST = 20000          # 面板允许的端口段下界
LAST = 20999           # 面板允许的端口段上界
SCAN_FIRST = 20200     # 占口用例从这里起扫，避开当数据用的 20000-20099
SCAN_LAST = 20998      # 20999 留给「越界」用例当数据
MAX_TRIES = 64


class PortPoolError(RuntimeError):
    """端口池里找不到能 bind 的口。"""


def _scan_start():
    width = SCAN_LAST - SCAN_FIRST + 1
    return SCAN_FIRST + (os.getpid() * 37) % width


def _candidates():
    width = SCAN_LAST - SCAN_FIRST + 1
    start = _scan_start()
    for offset in range(width):
        yield SCAN_FIRST + (start - SCAN_FIRST + offset) % width


def process_range(width=20):
    """本进程优先使用的端口窗口；给「被测代码自己分配端口」的用例用。

    ``sync_country_zones`` 这类用例不自己 bind，而是让生产代码按 port_range
    从低往高找空闲口。两个门禁进程各给一段按 pid 派生的窗口，分配结果就不会
    在同一批口上互相踩。

    窗口**整段**都是此刻真空着的（见 ``free_block``）：生产分配器会跳过宿主上已
    被占的口，窗口里只要有一个口被别的进程占着，分配结果就往后挪一格——断言
    「按窗口依次分配」会红得像生产代码坏了。先挑一段干净的，把这种巧合压掉。
    用 ``0.0.0.0`` 验，与生产 ``host_port_busy()`` 的那次 bind 同一口径。
    """
    width = max(1, min(int(width), SCAN_LAST - SCAN_FIRST + 1))
    return free_block(width, host="0.0.0.0")


def _bind_one(host, port, listen):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # 与生产代码的 host_port_busy() 一致：SO_REUSEADDR 让 TIME_WAIT 不算占用，
    # 但不会让两个 LISTEN 在同一口上共存。
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        sock.listen(listen)
    except OSError:
        sock.close()
        raise
    return sock


def bind(host="0.0.0.0", port=None, listen=8):
    """返回 ``(已 bind+listen 的 socket, 实际端口)``；调用方负责 close。

    ``port`` 给了就只试这一个（给「生产代码刚分配出来的口」用）；没给就按
    pid 派生的起点向上扫，撞口换下一个。失败抛 ``PortPoolError``，信息里带
    试过的口。
    """
    tried = []
    candidates = [int(port)] if port is not None else _candidates()
    for candidate in candidates:
        try:
            return _bind_one(host, candidate, listen), candidate
        except OSError as exc:
            tried.append(candidate)
            if exc.errno != errno.EADDRINUSE:
                raise
            if len(tried) >= MAX_TRIES:
                break
    raise PortPoolError(
        "端口池 %d-%d 里找不到能 bind 的口（%s 上试了 %d 个）：%s"
        % (FIRST, LAST, host, len(tried), ", ".join(str(p) for p in tried)))


@contextlib.contextmanager
def hold(host="0.0.0.0", port=None, listen=8):
    """占住一个口：yield ``(socket, port)``，退出时 close。"""
    sock, bound = bind(host, port, listen)
    try:
        yield sock, bound
    finally:
        sock.close()


@contextlib.contextmanager
def hold_pair(host="0.0.0.0", listen=8):
    """占住两个相邻的口：yield ``(sock1, port1, sock2, port2)``。

    两个口在 yield 时都已经 listen；要让给被测代码分配的那个口，由调用方自己
    ``sock2.close()``。用于「port1 被占、port2 应该被选中」的用例。
    """
    tried = []
    for candidate in _candidates():
        if candidate + 1 > SCAN_LAST:
            continue
        tried.append(candidate)
        first = None
        try:
            first = _bind_one(host, candidate, listen)
            second = _bind_one(host, candidate + 1, listen)
        except OSError as exc:
            if first is not None:
                first.close()
            if exc.errno != errno.EADDRINUSE:
                raise
            if len(tried) >= MAX_TRIES:
                break
            continue
        try:
            yield first, candidate, second, candidate + 1
        finally:
            first.close()
            second.close()
        return
    raise PortPoolError(
        "端口池 %d-%d 里找不到相邻两个空闲口（%s 上试了 %d 个）：%s"
        % (FIRST, LAST, host, len(tried), ", ".join(str(p) for p in tried)))


def free_port(host="127.0.0.1"):
    """返回一个此刻能 bind 的端口号（探完立刻放掉）。"""
    with hold(host) as (_sock, port):
        return port


def free_ports(count, host="127.0.0.1"):
    """返回 ``count`` 个互不相同、此刻都能 bind 的端口号。

    同时 bind 住再一起放掉，保证返回的号不重复。
    """
    held = []
    try:
        for _ in range(int(count)):
            sock, port = bind(host)
            held.append((sock, port))
        return [port for _sock, port in held]
    finally:
        for sock, _port in held:
            sock.close()


def free_block(count, host="127.0.0.1"):
    """返回 ``count`` 个**连续**、此刻都能 bind 的端口段 ``(first, last)``。

    别新写一套扫描：仍然从 ``_candidates()`` 的 pid 派生起点向上找，只是要求
    整段连号都空。扫描时把整段一起 bind 住（扫完才一起放掉），这样「连续」
    不是逐个探完再拼出来的结论。

    给「让生产代码自己按 port_range 从低往高分配」的用例用（见 ``process_range``）：
    段里任何一个口被别的进程占着，分配结果就会跳格，断言红得与改动无关。
    """
    count = int(count)
    if count < 1:
        raise ValueError("free_block 的 count 至少为 1")
    if count > SCAN_LAST - SCAN_FIRST + 1:
        raise ValueError("free_block 的 count 超过可扫端口数")
    tried = []
    for candidate in _candidates():
        if candidate + count - 1 > SCAN_LAST:
            continue
        held = []
        try:
            for port in range(candidate, candidate + count):
                held.append(_bind_one(host, port, 1))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            tried.append(candidate)
            if len(tried) >= MAX_TRIES:
                break
        finally:
            for sock in held:
                sock.close()
        if len(held) == count:
            return candidate, candidate + count - 1
    raise PortPoolError(
        "端口池 %d-%d 里找不到连续 %d 个空闲口（%s 上试了 %d 段）：%s"
        % (FIRST, LAST, count, host, len(tried), ", ".join(str(p) for p in tried)))
