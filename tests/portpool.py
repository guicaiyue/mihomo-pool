#!/usr/bin/env python3
"""门禁用例的端口池：按进程认领一段口，段内挑真能 bind 的口，不再写死端口号。

背景
----
同一台机器上并行跑两套门禁时，写死的 20021 / 20023 / 20094-20099 会让后起的
进程拿到 ``OSError: [Errno 98] Address already in use``。红的是环境，但读起来像
「这次改动把测试弄坏了」——本地复跑门禁因此失去可信度，只能拿 CI 当唯一证据。

两种并发、两种保证
------------------
「同一台机器上并发」其实有两种，能给的保证不一样：

1. **同一棵 checkout 上并发**（另一套门禁从同一个目录起）：这一半是**确定**的。
   认领目录是 ``<checkout>/runtime/.portpool-claims/``，同一棵 checkout 的进程都看
   得见；非阻塞 ``flock`` 一段就钉住到进程结束，拿不到就试下一段。同一时刻不会有
   两个进程拿着同一段——不靠 pid、不靠时间、不靠运气。
2. **两棵不同 checkout 上并发**（两个 worker 各自的 worktree、或核 PR 时另拉的
   clean clone）：这一半**没有共享可写状态**（本轮实测 ``/tmp``、``/dev/shm``、
   ``$HOME/.cache``、``/run/user/*`` 与别的 checkout 都不可写），锁一个都放不进去。
   能做的是把「试哪一段、从段内哪个口起」都从**这一棵 checkout 的绝对路径**哈希
   派生：``sha1(ROOT)`` 前 8 字节取模得起始段号，接着 8 字节取模得段内偏移；路径
   不同，起点与段序就不同，两个进程几乎必然从不同的段、不同的口起扫。这不是协调，
   是错开——残余风险见「不保证」第 3 条。

为什么不用 pid / 随机数
-----------------------
pid 不行：两个 bwrap ``--unshare-pid`` 门禁的 ``os.getpid()`` 都是 2，按 pid 派生
的起点这时必然相同。纯随机起点只是把「必然」降成「有时」，门禁要的是「可复现、
可断言」。checkout 绝对路径在两棵 checkout 之间必然不同、在同一棵内必然相同——
正好对上，而且不用随机数、可断言。

保证
----
- 进程第一次要口时，在 checkout 的 ``runtime/.portpool-claims/`` 里**非阻塞
  flock 一段的锁文件**，拿不到就试下一段。试的顺序不再是「固定从第 0 段开始」，
  而是从路径哈希派生的那一段开始、环形绕一圈（见 ``_segment_plan()``）。段锁 fd
  活到进程结束，flock 随进程退出自动释放——崩掉的进程不会永久占段。同一 checkout
  上并发跑的门禁因此各拿各段，这一层是确定的。
- 候选口只在**自己认领的那一段**里（20200-20998 按 100 个一段切开，最后一段
  20900-20998）。段内从哈希派生的偏移处起扫、环形走完本段，不越到别人的段里去。
- 每个候选口都真 ``bind + listen`` 一次；撞了（``EADDRINUSE``）就换下一个。段里
  扫完都没有能 bind 的口就抛 ``PortPoolError``，说清是本段被宿主占用——**不**偷偷
  扫到别的段里去，那等于把协调取消掉。
- 要占口的用例拿到的是**已经 bind + listen 的 socket 和它的口**，不是「先探空、
  关掉、再用」，占和用之间没有窗口。
- 不 sleep、不靠超时；正常跑不打印任何东西。``MPOOL_PORTPOOL_DEBUG=1`` 时把认领
  的段和本次实际发出去的口打到 stderr（只读诊断，不改变行为）。

不保证
------
1. 段内端口可能被**宿主上不属于门禁的进程**占着：那时段内候选会跳过它，整段都被
   占时明确报错。这一轮消灭的是**自家门禁之间**的互抢，不是整个宿主。
2. 只用端口号、不自己占口的用例（例如「这个口上没人听」）仍然依赖 `free_port()`
   返回的那一刻口是空的；那几微秒里被别的进程抢走只能靠重跑。已经 bind 住的用例
   不受影响。
3. **两棵 checkout 之间没有锁，只有错开**：段序与段内偏移由路径哈希派生，两个
   checkout 仍有约 1/900 的概率派生出**同一段同一偏移**，那时两边候选序列相同；
   概率层面的事不只这一件——宿主上的无关进程也会拿走探空之后的口。同一个 checkout
   内的「不会撞」是锁给的确定性质，不随这条降级。
"""
import contextlib
import errno
import hashlib
import os
import socket
import sys
import threading

FIRST = 20000          # 面板允许的端口段下界
LAST = 20999           # 面板允许的端口段上界
SCAN_FIRST = 20200     # 占口用例从这里起扫，避开当数据用的 20000-20099
SCAN_LAST = 20998      # 20999 留给「越界」用例当数据
SEGMENT_WIDTH = 100    # 每段宽 100：装得下 process_range(20)，一个进程整套够用

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLAIMS_DIR = os.path.join(ROOT, "runtime", ".portpool-claims")

try:
    import fcntl
except ImportError:     # 非 POSIX 环境没有 flock：退化成「拿哈希起段、不协调」（CI 是 Linux）。
    fcntl = None


class PortPoolError(RuntimeError):
    """端口池里找不到能 bind 的口。"""


# (index, first, last, fd)。fd 故意不关：段锁要活到进程结束，flock 才会随退出释放。
_claim = None
_claim_lock = threading.Lock()


def _segments():
    """把 20200-20998 切成 ``(index, first, last)``；最后一段可能短一点。"""
    segments = []
    first = SCAN_FIRST
    while first <= SCAN_LAST:
        last = min(first + SEGMENT_WIDTH - 1, SCAN_LAST)
        segments.append((len(segments), first, last))
        first = last + 1
    return segments


def _rotate(items, pivot):
    """把 ``items`` 从 ``pivot`` 那格起环形重排；空序列原样返回。"""
    count = len(items)
    if not count:
        return list(items)
    pivot = pivot % count
    return list(items[pivot:]) + list(items[:pivot])


def _derived(root=None):
    """本 checkout 的 ``(段序起点, 段内偏移)``，都由绝对路径哈希派生。

    同一棵 checkout 内必然相同（那一半靠段锁保证不撞）；两棵 checkout 的路径必然
    不同，于是起点与段序几乎必然不同（这一半只能靠错开）。不用随机数、不用 pid：
    pid 在 ``--unshare-pid`` 下两边都是 2，随机数只能「有时」错开。``root`` 只给
    用例断言用；运行期就是 ``ROOT``。
    """
    digest = hashlib.sha1((root or ROOT).encode("utf-8")).digest()
    return (int.from_bytes(digest[:8], "big"),
            int.from_bytes(digest[8:16], "big"))


def _segment_plan(root=None):
    """按派生的起点把段排成环形顺序：先试这一段，拿不到再往后绕一圈。

    段锁语义没变（非阻塞 flock、拿不到试下一段）；变的只是**先试哪一段**。
    ``root`` 只给用例断言用；运行期就是 ``ROOT``。
    """
    segments = _segments()
    pivot, _offset_bytes = _derived(root)
    return _rotate(segments, pivot)


def _offset(root=None):
    """段内从第几个口起扫（``_derived`` 的第二个值，取模留到知道段宽后做）。"""
    return _derived(root)[1]


def _lock_path(index):
    return os.path.join(CLAIMS_DIR, "seg-%02d.lock" % index)


def _debug(message):
    """只读诊断：默认完全静默，不影响任何判据。"""
    if os.environ.get("MPOOL_PORTPOOL_DEBUG") == "1":
        print("portpool[debug] pid=%d %s" % (os.getpid(), message),
              file=sys.stderr, flush=True)


def _debug_port(port):
    _debug("use port=%d" % port)


def _try_lock(index):
    """非阻塞地锁一段；拿到返回 fd，被别人拿着返回 None。"""
    fd = os.open(_lock_path(index), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            return None
        raise
    return fd


def claim():
    """认领本进程的端口段，返回 ``(index, first, last)``；只认领一次。

    第一次要口时按 ``_segment_plan()``（从路径哈希派生的那一段起、环形一圈）非阻塞
    flock：拿不到就试下一段，拿到就钉住到进程结束。所有段都被别的进程占着时抛
    ``PortPoolError``——并发门禁太多是环境问题，别退回「大家挤同一段」，那正是这一
    轮要消灭的撞车。
    """
    global _claim
    if _claim is not None:
        return _claim[:3]
    with _claim_lock:
        if _claim is not None:
            return _claim[:3]
        plan = _segment_plan()
        if fcntl is None:   # 没有 flock 的平台没法跨进程协调，退化成单进程行为。
            index, first, last = plan[0]
            _claim = (index, first, last, None)
            _debug("claim segment=%d range=%d-%d offset=%d (fcntl 不可用，未加锁)"
                   % (index, first, last, _offset() % (last - first + 1)))
            return _claim[:3]
        os.makedirs(CLAIMS_DIR, exist_ok=True)
        for index, first, last in plan:
            fd = _try_lock(index)
            if fd is None:
                continue
            _claim = (index, first, last, fd)
            _debug("claim segment=%d range=%d-%d offset=%d lock=%s"
                   % (index, first, last, _offset() % (last - first + 1),
                      _lock_path(index)))
            return _claim[:3]
        raise PortPoolError(
            "端口池 %d-%d 切成的 %d 段全被别的进程认领了（%s）：同一 checkout 上"
            "并发跑的门禁太多，或旧进程还占着段锁"
            % (SCAN_FIRST, SCAN_LAST, len(plan), CLAIMS_DIR))


def _scan_start():
    """本进程认领段的第一个候选口；候选序列从这里起、环形扫完本段。"""
    return next(iter(_candidates()))


def _candidates():
    """本进程认领段内的全部候选口，从派生偏移处起、环形走一圈；不越段。"""
    _index, first, last = claim()
    width = last - first + 1
    pivot = _offset() % width
    for step in range(width):
        yield first + (pivot + step) % width


def process_range(width=20):
    """本进程优先使用的端口窗口；给「被测代码自己分配端口」的用例用。

    ``sync_country_zones`` 这类用例不自己 bind，而是让生产代码按 port_range
    从低往高找空闲口。两个门禁进程各认领一段，各自注入本段的窗口，分配结果就不会
    在同一批口上互相踩。

    窗口**整段**都是此刻真空着的（见 ``free_block``）：生产分配器会跳过宿主上已
    被占的口，窗口里只要有一个口被别的进程占着，分配结果就往后挪一格——断言
    「按窗口依次分配」会红得像生产代码坏了。先挑一段干净的，把这种巧合压掉。
    用 ``0.0.0.0`` 验，与生产 ``host_port_busy()`` 的那次 bind 同一口径。
    """
    _index, first, last = claim()
    width = max(1, min(int(width), last - first + 1))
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


def _exhausted(host, tried, want):
    """段内扫空时的统一失败：说清段、试了几个、可能是宿主占用，绝不提别的段。"""
    index, first, last = claim()
    raise PortPoolError(
        "本段 %d-%d（第 %d 段，锁 %s）里扫了 %d 个候选口都不空（%s）：%s；"
        "可能是宿主占用。不会越到别的段——段是并发门禁之间的认领边界。"
        "试过：%s"
        % (first, last, index, _lock_path(index), len(tried), host, want,
           ", ".join(str(p) for p in tried)))


def bind(host="0.0.0.0", port=None, listen=8):
    """返回 ``(已 bind+listen 的 socket, 实际端口)``；调用方负责 close。

    ``port`` 给了就只试这一个（给「生产代码刚分配出来的口」用）；没给就扫本进程
    认领的段，从派生偏移处起、环形一圈，撞口换下一个。失败抛 ``PortPoolError``，
    信息里带段和试过的口。
    """
    if port is not None:
        port = int(port)
        try:
            sock = _bind_one(host, port, listen)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            raise PortPoolError(
                "指定的端口 %d 在 %s 上被占着（这一路只试这一个口，不换口）"
                % (port, host))
        _debug_port(port)
        return sock, port
    tried = []
    for candidate in _candidates():
        try:
            sock = _bind_one(host, candidate, listen)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            tried.append(candidate)
            continue
        _debug_port(candidate)
        return sock, candidate
    _exhausted(host, tried, "找不到能 bind 的口")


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
    _index, first, last = claim()
    # 起口的候选是本段 [first, last-1]：last 后面那个口已经越段，不能当「相邻」的起点。
    starts = _rotate(list(range(first, last)), _offset())
    tried = []
    for candidate in starts:
        tried.append(candidate)
        first_sock = None
        try:
            first_sock = _bind_one(host, candidate, listen)
            second_sock = _bind_one(host, candidate + 1, listen)
        except OSError as exc:
            if first_sock is not None:
                first_sock.close()
            if exc.errno != errno.EADDRINUSE:
                raise
            continue
        try:
            _debug_port(candidate)
            _debug_port(candidate + 1)
            yield first_sock, candidate, second_sock, candidate + 1
        finally:
            first_sock.close()
            second_sock.close()
        return
    _exhausted(host, tried, "找不到相邻两个空闲口")


def free_port(host="127.0.0.1"):
    """返回一个此刻能 bind 的端口号（探完立刻放掉）。

    **只保证探的那一刻空着**：同一 checkout 的两个进程各认领一段，候选口不相交
    （锁给的确定性质）；两棵 checkout 靠路径哈希从不同的段/偏移起扫，但那一半是
    错开不是锁——宿主上不属于门禁的进程、或另一棵 checkout 偶然落到同一段同一
    偏移时，仍可能在这里返回到真去连之间把口抢走，那时只能重跑（失败信息见
    ``test_mgr._port_was_stolen_note``）。
    """
    with hold(host) as (_sock, port):
        return port


def free_ports(count, host="127.0.0.1"):
    """返回 ``count`` 个互不相同、此刻都能 bind 的端口号。

    同时 bind 住再一起放掉，保证返回的号不重复；全部落在本进程认领的段里。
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

    别新写一套扫描：仍然在本进程认领的段里找，从派生偏移处起、环形一圈，只是要求
    整段连号都空。扫描时把整段一起 bind 住（扫完才一起放掉），这样「连续」不是逐个
    探完再拼出来的结论。找不到时抛 ``PortPoolError``，只报本段，不越段。

    给「让生产代码自己按 port_range 从低往高分配」的用例用（见 ``process_range``）：
    段里任何一个口被别的进程占着，分配结果就会跳格，断言红得与改动无关。
    """
    count = int(count)
    if count < 1:
        raise ValueError("free_block 的 count 至少为 1")
    _index, first, last = claim()
    if count > last - first + 1:
        raise ValueError("free_block 的 count 超过本段端口数 %d" % (last - first + 1))
    starts = _rotate(list(range(first, last - count + 2)), _offset())
    tried = []
    for candidate in starts:
        held = []
        try:
            for port in range(candidate, candidate + count):
                held.append(_bind_one(host, port, 1))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            tried.append(candidate)
        finally:
            for sock in held:
                sock.close()
        if len(held) == count:
            for port in range(candidate, candidate + count):
                _debug_port(port)
            return candidate, candidate + count - 1
    _exhausted(host, tried, "找不到连续 %d 个空闲口" % count)
