"""端口池的认领边界：并发门禁各拿一段，段内挑口、绝不越段。

item 104 / 106 那一族修的是「唯一文件名」，这里修的是**端口号**，根因相同：唯一性
的适用范围是「共享同一份网络命名空间的进程集合」，不是「同一个 pid 命名空间」。
两个 bwrap ``--unshare-pid`` 门禁的 ``os.getpid()`` 都是 2，按 pid 派生的起点必然
相同，于是两套门禁按同一条候选序列扫，``free_port()`` 探空之后互抢同一批口——红的
是窗口型用例，读起来却像改动坏了。

这里钉住 ``tests/portpool.py`` 的两半保证：

- **同一棵 checkout**：段锁让并发进程各拿一段（确定，不看 pid、不看运气）；
- **两棵不同 checkout**（item 119）：没有共享锁，只能靠「起始段 + 段内偏移」都由
  checkout 绝对路径哈希派生来错开——跨 checkout 的子进程断言这三样互不相同。

它们是**行为**断言，不 grep 代码。子进程用的 ``portpool.py`` 是从本文件旁边复制到
临时目录的同一个文件：模块的 ROOT 由文件位置推出来，复制一份就让认领目录是全新的，
测试不必跟正在跑这套用例的门禁抢段，也不用为了测试给生产路径加开关；跨 checkout
那组就靠「拷进两棵不同临时 checkout」把两条路径分开。
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)
RUNTIME = os.path.join(ROOT, "runtime")
PORTPOOL_SRC = os.path.join(TESTS_DIR, "portpool.py")
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

import portpool  # noqa: E402  （run_all 已经插好路径；单独跑这个文件时上面补一条）


def _runtime_dir():
    os.makedirs(RUNTIME, exist_ok=True)
    return RUNTIME


def _prepare_module_copy(base, script_text=None):
    """把同一个 portpool.py 放进临时目录，返回 (lib 目录, 子进程脚本)。

    模块的 ROOT = dirname(dirname(__file__))，所以拷到 <tmp>/lib/portpool.py 之后，
    子进程认领的是 <tmp>/runtime/.portpool-claims，与正在跑本测试的门禁互不相干。
    """
    lib = os.path.join(base, "lib")
    os.makedirs(lib, exist_ok=True)
    shutil.copyfile(PORTPOOL_SRC, os.path.join(lib, "portpool.py"))
    script = os.path.join(base, "child.py")
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(script_text if script_text is not None else _CHILD_SCRIPT)
    return lib, script


_CHILD_SCRIPT = r'''
import json
import os
import sys

sys.path.insert(0, sys.argv[1])
import portpool

index, first, last = portpool.claim()
port = portpool.free_port()
print(json.dumps({"pid": os.getpid(), "segment": index,
                  "first": first, "last": last, "port": port,
                  "start": portpool._scan_start()}), flush=True)
# 停在这里等父进程确认：两个子进程必须**同时**活着，才谈得上并发认领。
sys.stdin.readline()
'''


_SCAN_START_SCRIPT = r'''
import json
import os
import sys

sys.path.insert(0, sys.argv[1])
import portpool

print(json.dumps({"pid": os.getpid(), "start": portpool._scan_start(),
                  "first": next(iter(portpool._candidates()))}), flush=True)
sys.stdin.readline()
'''

# 跨 checkout 用：只用父提交上也有的接口（``claim`` / ``_scan_start`` /
# ``_candidates``），所以父提交上红的是**行为**——两棵 checkout 都从第 0 段、
# 20200 起扫——不是「新接口不存在」的 AttributeError。
_CROSS_SCRIPT = r'''
import json
import os
import sys

sys.path.insert(0, sys.argv[1])
import portpool

index, first, last = portpool.claim()
print(json.dumps({"pid": os.getpid(), "segment": index, "first": first,
                  "last": last, "start": portpool._scan_start(),
                  "first_candidate": next(iter(portpool._candidates()))}), flush=True)
sys.stdin.readline()
'''

# item 119 新增的派生接口：段序前 3 段、段内偏移（都只看路径，不看锁）。
_ORDER_SCRIPT = r'''
import json
import os
import sys

sys.path.insert(0, sys.argv[1])
import portpool

plan = portpool._segment_plan()
index, first, last = portpool.claim()
width = last - first + 1
print(json.dumps({"pid": os.getpid(), "segment": index,
                  "order3": [seg[0] for seg in plan[:3]],
                  "offset_mod": portpool._offset() % width}), flush=True)
sys.stdin.readline()
'''


def _pid_namespace_depth():
    """当前进程处在第几层 pid 命名空间（``/proc/self/status`` 的 NSpid 行）。"""
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("NSpid:"):
                    return len(line.split()[1:])
    except OSError:
        pass
    return 1


def _bwrap_prefix():
    """能造独立 pid 命名空间的命令前缀；没有 bwrap / 起不来时返回 None。

    CI 的 ubuntu-latest 不一定装 bubblewrap：那时两个子进程都按普通进程跑，
    「段不同」仍然必须成立（认领本来就不看 pid）。本机有 bwrap 时，这条路径就是
    「两个 pid 命名空间里进程号相同、段仍然不同」的原样复现。

    **本进程已经在 pid 命名空间里时直接用普通进程**：实测这条内核上 bwrap 里再
    并发起两个 bwrap 会卡住（单个可以），而门禁双跑时门禁进程本身已经在
    ``--unshare-pid`` 里（pid 都是 2），pid 相同这件事由它们演示，不必再套一层。
    """
    if _pid_namespace_depth() >= 2:
        return None
    if shutil.which("bwrap") is None:
        return None
    cmd = ["bwrap", "--dev-bind", "/", "/", "--unshare-pid",
           "--chdir", ROOT, sys.executable, "-c", "import os; print(os.getpid())"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # 前缀里要含 --chdir ROOT，否则子进程会落在 bwrap 的默认工作目录。
    return cmd[:7] if proc.returncode == 0 else None


_BWRAP = None
_BWRAP_CHECKED = False


def _bwrap():
    global _BWRAP, _BWRAP_CHECKED
    if not _BWRAP_CHECKED:
        _BWRAP = _bwrap_prefix()
        _BWRAP_CHECKED = True
    return _BWRAP


def _spawn(script, lib, use_bwrap):
    cmd = [sys.executable, script, lib]
    if use_bwrap and _bwrap() is not None:
        # _bwrap() 是探测时那条命令的前 6 个参数（bwrap ... --unshare-pid）。
        cmd = _bwrap() + cmd
    return subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)


def _read_claim(proc):
    line = proc.stdout.readline()
    if not line:
        raise AssertionError(
            "子进程没有打印认领结果（exit=%r）：%s" % (proc.poll(), proc.stderr.read()))
    return json.loads(line)


def _release(procs):
    for proc in procs:
        try:
            if proc.poll() is None:
                proc.stdin.write("\n")
                proc.stdin.flush()
        except (BrokenPipeError, ValueError, OSError):
            pass
    for proc in procs:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                stream.close()
            except (AttributeError, OSError):
                pass


def _one_shot(base, script_text, use_bwrap):
    """在 ``base`` 这棵临时 checkout 里起一个子进程，读回它打印的那行 JSON。

    ``base`` 同时是模块的 ROOT（``<base>/lib/portpool.py``），所以两棵不同的 ``base``
    就是两棵不同的 checkout：哈希不同、认领目录也不同。
    """
    lib, script = _prepare_module_copy(base, script_text)
    proc = _spawn(script, lib, use_bwrap=use_bwrap)
    try:
        return _read_claim(proc)
    finally:
        _release([proc])


_CROSS_ATTEMPTS = 16


def _cross_pair(tmp, script_text, use_bwrap, want):
    """在两棵临时 checkout 里各起一个子进程，直到它们的派生结果满足 ``want``。

    不对临时目录名做任何假设：名字随机，哈希也就随机；「两棵刚好派到同一段/同一
    偏移」是概率事件（约 1/9 / 1/900），用有界重试把它排除掉，免得用例偶发。反过来，
    对「固定从第 0 段开始」「按 pid 派生」这两种坏法，重试只会一直拿到相同结果，
    循环走完就断言红——这正是变异要的红，不会挂住。
    """
    last = None
    for attempt in range(_CROSS_ATTEMPTS):
        a = _one_shot(os.path.join(tmp, "ck-%02d-a" % attempt), script_text, use_bwrap)
        b = _one_shot(os.path.join(tmp, "ck-%02d-b" % attempt), script_text, use_bwrap)
        last = (a, b)
        if want(a, b):
            return last
    return last


class TestClaimCoordination(unittest.TestCase):
    """两个独立进程（一个套 bwrap、一个不套）各认领一段，段与段互不相交。"""

    def _concurrent_pair(self, tmp, first_bwrap, second_bwrap):
        lib, script = _prepare_module_copy(tmp)
        procs = []
        try:
            procs.append(_spawn(script, lib, use_bwrap=first_bwrap))
            procs.append(_spawn(script, lib, use_bwrap=second_bwrap))
            first = _read_claim(procs[0])
            second = _read_claim(procs[1])
        finally:
            _release(procs)
        return first, second

    def test_one_bwrap_and_one_plain_child_claim_different_segments(self):
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            bwrap, plain = self._concurrent_pair(
                tmp, first_bwrap=True, second_bwrap=False)
        self.assertNotEqual(bwrap["segment"], plain["segment"],
                            "两个并发子进程认领了同一段：段锁没有起作用")
        self.assertEqual(set(range(bwrap["first"], bwrap["last"] + 1))
                         & set(range(plain["first"], plain["last"] + 1)), set(),
                         "两段有重叠")
        self.assertNotEqual(bwrap["port"], plain["port"],
                            "两个子进程发到了同一个口：这正是要消灭的撞车")

    def test_two_pid_namespaces_with_the_same_pid_claim_different_segments(self):
        """两个 bwrap 子进程在自己的 pid 命名空间里进程号相同，段仍然不同。

        这就是 item 108 的现场：pid 相同不该推出端口相同。
        """
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            first, second = self._concurrent_pair(
                tmp, first_bwrap=True, second_bwrap=True)
        if _bwrap() is not None:
            self.assertEqual(first["pid"], second["pid"],
                             "两个独立 pid 命名空间里的进程号应当相同（本机实测都是 2）")
        self.assertNotEqual(first["segment"], second["segment"],
                            "pid 相同的两个进程认领了同一段")
        self.assertNotEqual(first["port"], second["port"])

    def test_two_processes_do_not_start_scanning_at_the_same_port(self):
        """修前两个 bwrap 门禁都从 20274 起扫；修后各段起点不同。

        这条只用 ``_scan_start()`` / ``_candidates()``（父提交上也有的接口），所以
        在父提交上红的原因是**起点相同**这个行为本身，不是「新接口不存在」。两个
        子进程都套 bwrap：父提交上它们的 pid 都是 2、起点都是 20274，这条会红。
        """
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            lib, script = _prepare_module_copy(tmp, _SCAN_START_SCRIPT)
            procs = []
            try:
                procs.append(_spawn(script, lib, use_bwrap=True))
                procs.append(_spawn(script, lib, use_bwrap=True))
                first = _read_claim(procs[0])
                second = _read_claim(procs[1])
            finally:
                _release(procs)
        self.assertNotEqual(first["start"], second["start"],
                            "两个并发进程从同一个口起扫：候选序列会完全相同")
        self.assertNotEqual(first["first"], second["first"])


class TestCrossCheckoutDerivation(unittest.TestCase):
    """两棵不同 checkout 没有共享锁：起点与段序必须按路径派生而错开（item 119）。

    跨 checkout 的「不会撞」只是概率：这里不让用例去撞那个概率；``_cross_pair``
    用有界重试换一对临时目录，把「两棵刚好派到同一段/同一偏移」排除掉。反过来，
    固定从第 0 段起、或按 pid 派生这两种坏法重试也只会一直拿到相同结果，循环走完
    就断言红——变异要的红是这条路径给的，不是偶发。
    """

    def _pair(self, tmp, script_text, want):
        return _cross_pair(tmp, script_text, _bwrap() is not None, want)

    def test_two_checkouts_claim_different_segments_and_scan_from_different_ports(self):
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            a, b = self._pair(tmp, _CROSS_SCRIPT,
                              lambda x, y: x["segment"] != y["segment"])
        self.assertNotEqual(a["segment"], b["segment"],
                            "两棵 checkout 都认领了第 %d 段：跨 checkout 完全没错开"
                            % a["segment"])
        self.assertNotEqual(a["first"], b["first"],
                            "两棵 checkout 的段起点相同：%d-%d"
                            % (a["first"], a["last"]))
        self.assertNotEqual(a["start"], b["start"],
                            "两棵 checkout 从同一个口起扫：候选序列会完全相同")
        self.assertNotEqual(a["first_candidate"], b["first_candidate"])
        self.assertEqual(set(range(a["first"], a["last"] + 1))
                         & set(range(b["first"], b["last"] + 1)), set(),
                         "两棵 checkout 认领的段有重叠")
        if _bwrap() is not None:
            self.assertEqual(a["pid"], b["pid"],
                             "两个独立 pid 命名空间的进程号应当相同（本机实测都是 2）："
                             "这条要证明派生不看 pid")

    def test_two_checkouts_have_different_segment_order_and_offset(self):
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            a, b = self._pair(tmp, _ORDER_SCRIPT,
                              lambda x, y: (x["order3"] != y["order3"]
                                            and x["offset_mod"] != y["offset_mod"]))
        self.assertNotEqual(a["order3"], b["order3"],
                            "段序前 3 段相同（%r）：两棵 checkout 会从同一段起扫"
                            % (a["order3"],))
        self.assertNotEqual(a["offset_mod"], b["offset_mod"],
                            "段内偏移相同（%d）：段首往上的扫描口径一模一样"
                            % a["offset_mod"])
        self.assertEqual(a["segment"], a["order3"][0],
                         "实际认领段必须是段序的第一段")
        self.assertEqual(b["segment"], b["order3"][0])

    def test_derivation_depends_only_on_the_checkout_path(self):
        self.assertEqual(portpool._derived(portpool.ROOT),
                         portpool._derived(portpool.ROOT),
                         "同一棵 checkout 必须派生出同一个结果（可复现）")
        self.assertEqual(portpool._derived(), portpool._derived(portpool.ROOT),
                         "不传 root 时默认就是本 checkout 的 ROOT")
        self.assertNotEqual(portpool._derived("/tmp/checkout-left"),
                            portpool._derived("/tmp/checkout-right"),
                            "两棵 checkout 派生出了同一个 (段序起点, 段内偏移)："
                            "按 pid / 常量派生就会这样")
        self.assertNotEqual(portpool._segment_plan("/tmp/checkout-left")[0][0],
                            portpool._segment_plan("/tmp/checkout-right")[0][0],
                            "两棵 checkout 从同一段起扫：段序没有按路径派生")
        self.assertNotEqual(portpool._offset("/tmp/checkout-left"),
                            portpool._offset("/tmp/checkout-right"),
                            "两棵 checkout 的段内偏移没有按路径派生")

    def test_segment_plan_is_a_ring_from_the_derived_segment(self):
        segments = portpool._segments()
        root = "/tmp/checkout-ring"
        pivot = portpool._derived(root)[0] % len(segments)
        self.assertEqual(portpool._segment_plan(root),
                         segments[pivot:] + segments[:pivot],
                         "段序必须从路径派生的那一段起、环形绕一圈，不能跳段或重段")


class TestClaimScope(unittest.TestCase):
    """认领段把候选口、窗口、相邻口都关在段内，不越到别人的段去。"""

    def test_segments_partition_the_scan_range(self):
        segments = portpool._segments()
        self.assertGreaterEqual(len(segments), 2, "只有一段时并发门禁没法各拿一段")
        self.assertEqual(segments[0][1], portpool.SCAN_FIRST)
        self.assertEqual(segments[-1][2], portpool.SCAN_LAST)
        self.assertNotIn(portpool.LAST, {last for _i, _f, last in segments},
                         "20999 是越界用例的数据口，不能被认领")
        for (prev, _pf, prev_last), (index, first, last) in zip(segments, segments[1:]):
            self.assertEqual(first, prev_last + 1, "段之间必须首尾相接、不重叠")
            self.assertGreaterEqual(last - first + 1, 32,
                                    "段宽至少 32，要装得下 process_range(20)")
            self.assertEqual(index, prev + 1)

    def test_candidates_window_and_adjacent_ports_stay_inside_claim(self):
        _index, first, last = portpool.claim()
        inside = lambda port: first <= port <= last  # noqa: E731
        self.assertGreaterEqual(last - first + 1, 32)
        width = last - first + 1
        pivot = portpool._offset() % width
        self.assertEqual(list(portpool._candidates()),
                         [first + (pivot + step) % width for step in range(width)],
                         "候选序列必须正好是本段（从派生偏移起、环形一圈），"
                         "不越界也不漏")
        self.assertEqual(sorted(portpool._candidates()), list(range(first, last + 1)))
        self.assertEqual(portpool._scan_start(), first + pivot,
                         "段内起点必须落在派生的偏移上")
        block = portpool.process_range(20)
        self.assertTrue(inside(block[0]) and inside(block[1]), block)
        self.assertEqual(block[1] - block[0] + 1, 20)
        ports = portpool.free_ports(3)
        self.assertEqual(len(set(ports)), 3)
        for port in ports:
            self.assertTrue(inside(port), "free_ports 发出了段外的口 %d" % port)
        with portpool.hold_pair("127.0.0.1", listen=1) as (_s1, p1, _s2, p2):
            self.assertEqual(p2, p1 + 1)
            self.assertTrue(inside(p1) and inside(p2),
                            "相邻两个口越出了本段：%d-%d" % (p1, p2))

    def test_exhausted_segment_fails_clearly_instead_of_crossing(self):
        """段里 100 个口全被占住时明确报错，并且不偷偷扫到下一段。

        占用落在 ``127.0.0.2`` 上：只借本进程**已经认领**的那一段（别的门禁拿不到
        这一段，真实用例也不会和这段并发），且不挡 ``127.0.0.1`` 上的探口——两套
        门禁同时跑本文件时，各自的占用不会互相干扰（第一版真的用 127.0.0.1 占满
        一段，结果把另一套门禁的探口也饿死了，红得与判据无关）。
        """
        _index, first, last = portpool.claim()
        held = []
        try:
            for port in range(first, last + 1):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.bind(("127.0.0.2", port))
                    sock.listen(1)
                except OSError:
                    sock.close()        # 宿主本来就占着的口：一样算「不空」
                    continue
                held.append(sock)
            with self.assertRaises(portpool.PortPoolError) as ctx:
                portpool.free_port("127.0.0.2")
        finally:
            for sock in held:
                sock.close()
        message = str(ctx.exception)
        self.assertIn("本段 %d-%d" % (first, last), message,
                      "报错要说清是哪一段：%s" % message)
        self.assertIn("可能是宿主占用", message)
        self.assertIn("不会越到别的段", message)
        mentioned = {int(p) for p in re.findall(r"\b(20\d{3})\b", message)}
        self.assertTrue(mentioned, "报错里要列试过的口：%s" % message)
        self.assertTrue(mentioned.issubset(set(range(first, last + 1))),
                        "报错列出的口越出了本段：%s" % sorted(mentioned))


class TestSingleProcess(unittest.TestCase):
    """单进程（CI）拿路径派生的那一段；进程退出后段锁自动释放。"""

    def _claim_once(self, tmp):
        lib, script = _prepare_module_copy(tmp)
        proc = subprocess.run([sys.executable, script, lib], cwd=ROOT,
                              input="\n", capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_single_process_claims_the_derived_segment(self):
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            claim = self._claim_once(tmp)
        segments = portpool._segments()
        start, offset = portpool._derived(tmp)
        expected = segments[start % len(segments)]
        self.assertEqual((claim["segment"], claim["first"], claim["last"]), expected,
                         "单进程应当拿本 checkout 路径派生的那一段")
        width = expected[2] - expected[1] + 1
        self.assertEqual(claim["start"], expected[1] + offset % width,
                         "单进程的段内起点必须落在派生的偏移上")
        self.assertGreaterEqual(claim["port"], claim["first"])
        self.assertLessEqual(claim["port"], claim["last"],
                             "单进程发的口跑出自己的段了")

    def test_segment_is_released_when_the_claimer_exits(self):
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            first = self._claim_once(tmp)      # 子进程认领第一段后正常退出
            second = self._claim_once(tmp)     # 下一个进程应当还能拿第一段
        self.assertEqual(first["segment"], second["segment"],
                         "上一进程退出后段锁没释放，段被永久占住了")


class TestDebugSwitch(unittest.TestCase):
    """MPOOL_PORTPOOL_DEBUG=1 才打印认领段与发出去的口；默认静默。"""

    def _run(self, tmp, debug):
        lib, script = _prepare_module_copy(tmp)
        env = dict(os.environ)
        if debug:
            env["MPOOL_PORTPOOL_DEBUG"] = "1"
        else:
            env.pop("MPOOL_PORTPOOL_DEBUG", None)
        return subprocess.run([sys.executable, script, lib], cwd=ROOT, input="\n",
                              capture_output=True, text=True, timeout=120, env=env)

    def test_debug_reports_claim_and_used_ports(self):
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            proc = self._run(tmp, debug=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        claim = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertIn("claim segment=%d range=%d-%d"
                      % (claim["segment"], claim["first"], claim["last"]), proc.stderr)
        used = {int(p) for p in re.findall(r"use port=(\d+)", proc.stderr)}
        self.assertIn(claim["port"], used)
        self.assertTrue(used.issubset(set(range(claim["first"], claim["last"] + 1))),
                        "诊断里出现了段外的口：%s" % sorted(used))

    def test_debug_is_silent_by_default(self):
        with tempfile.TemporaryDirectory(prefix="mpool-portpool-",
                                         dir=_runtime_dir()) as tmp:
            proc = self._run(tmp, debug=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "", "默认必须完全静默：%r" % proc.stderr)


if __name__ == "__main__":
    unittest.main()
