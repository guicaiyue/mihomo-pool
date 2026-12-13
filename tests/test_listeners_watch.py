# -*- coding: utf-8 -*-
"""tools/listeners-watch.py 的门禁。

这个脚本是「上线核对 / 监控」用的：它说出口的每句话都会被当成判据，所以这里钉三件事——
  1. 它**自己**判（不照抄回执里的 problems/unchecked）：服务器算错的、老版本没算的，
     它都得自己看出来；
  2. 它**不许把「没查到」说成「好」**：unknown / 预算用完 / 内核不在各有各的出口；
  3. 状态变化只在**真的看到变化**时说一次，且只对它自己观察过的那段时间负责。
  4. 「条目还在、只是这一轮没生成 listener」≠「条目没了」：前者是 `skipped`（via 挂了、
     落点挂了、超出端口段、成员没了…），把它说成「不再是端口条目了」会让人去删一个还在的
     条目；而把它漏掉，长期监控就看不见「口根本没在」这种故障。

端到端那几条用真的 HTTP 服务器 + 真的子进程跑脚本（退出码就是这个工具的对外契约），
不在进程内 mock urllib——mock 掉的话「404 老版本」「非 JSON」「连不上」这些最容易写错的
分支就永远测不到。
"""

import contextlib
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "tools", "listeners-watch.py")

_spec = importlib.util.spec_from_file_location("listeners_watch", TOOL)
lw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lw)


# ---------------------------------------------------------------- 假的线上面板

class _PanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 别把每个请求都打到测试输出里
        pass

    def do_GET(self):
        full = self.path
        path = urllib.parse.urlsplit(full).path
        self.server.seen.append((full, dict(self.headers)))
        status, body = self.server.responder(path, full)
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            # 「超时」那条用例里工具会先挂断：假面板写到一半是预期，别把栈打进门禁输出。
            pass


class Panel:
    """一个只在 127.0.0.1 上、由测试决定回什么的假面板。"""

    def __init__(self, responder):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _PanelHandler)
        self.httpd.responder = responder
        self.httpd.seen = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self):
        host, port = self.httpd.server_address[:2]
        return "http://%s:%d" % (host, port)

    @property
    def seen(self):
        return self.httpd.seen

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def listeners_payload(states, core_up=True, skipped=(), budget_s=5.0):
    """一份 `/api/v1/listeners` 的回执。

    `problems` / `unchecked` 故意留空数组：fold 必须自己从 listeners 算出来，
    照抄回执的话下面「回执说没问题、其实有一个口是别人的服务」那条会红。
    """
    return {
        "ok": True,
        "checked_at": int(time.time()),
        "budget_s": budget_s,
        "range": {"first": 22000, "last": 22999, "source": "file"},
        "count": len(states),
        "listeners": [{"port": p, "state": s, "note": ""} for p, s in states],
        "problems": [],
        "unchecked": [],
        "skipped": list(skipped),
        "core_up": core_up,
    }


def status_payload(commit="", source="mtime", dirty=False):
    return {"ok": True, "status": {
        "runtime_ok": True, "core_alive": True, "node_count": 301,
        "port_entries": 3, "cache_usable": 5,
        "port_range": {"first": 22000, "last": 22999, "source": "file"},
        "panel_version": {"commit": commit, "source": source, "date": "t", "dirty": dirty},
    }}


def run_tool_with_env(env, args, timeout=60):
    """按给定的环境起一次工具（显式 env，不继承本进程的）。"""
    return subprocess.run([sys.executable, TOOL] + list(args),
                          capture_output=True, text=True, timeout=timeout, env=env)


def run_tool(args, timeout=60):
    return run_tool_with_env(hermetic_env(), args, timeout=timeout)


# ---------------------------------------------------------------- 环境里的代理
#
# 父进程可能导出着 http_proxy（这台机器上连 git fetch 都走 127.0.0.1:7897）。门禁里的
# 服务器全在本地，而 urllib 的默认 opener 会读代理变量：不把代理从子进程环境里删掉，
# 「连一个刚关掉的口」就会先发给代理、由它回一个 HTTP 502——`连不上` 这条真实契约被
# 开发者 shell 的环境改写，门禁多一条红（item 110）。
#
# 选「删掉变量」而不是「设 no_proxy=127.0.0.1,localhost」：删掉之后子进程里根本没有
# 代理配置，输出与开发者环境完全无关；no_proxy 只覆盖它列出的地址，漏一个（这里还有
# 绑定 0.0.0.0 的真实 HTTP 服务、以及以后可能加的本机集合）就重新会被骗。
_PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def hermetic_env(extra=None):
    """一份不带代理变量的环境；`extra` 用来给「必须走代理」的用例显式加回变量。"""
    env = {k: v for k, v in os.environ.items() if k.lower() not in _PROXY_VARS}
    if extra:
        env.update(extra)
    return env


@contextlib.contextmanager
def ambient_proxy_env(**variables):
    """把代理变量临时塞进本进程环境（子进程会继承它），退出时原样恢复。"""
    saved = {k: v for k, v in os.environ.items() if k.lower() in _PROXY_VARS}
    for key in [k for k in os.environ if k.lower() in _PROXY_VARS]:
        del os.environ[key]
    os.environ.update(variables)
    try:
        yield
    finally:
        for key in [k for k in os.environ if k.lower() in _PROXY_VARS]:
            del os.environ[key]
        os.environ.update(saved)


_STAMP_RE = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] ", re.MULTILINE)


def without_timestamps(text):
    """把每行开头的观察时刻换成固定标记：时间本身不是断言对象。"""
    return _STAMP_RE.sub("[TS] ", text)


def closed_port():
    """一个刚 bind 过、已经关掉的本地端口（此刻连上去会 ECONNREFUSED）。"""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _ProxyStubHandler(BaseHTTPRequestHandler):
    """一个假的 HTTP 代理：记下请求，然后回 502——本地代理接走请求时就是这样。"""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self.server.seen.append(self.path)
        raw = json.dumps({"ok": False, "error": "proxy says bad gateway"}).encode("utf-8")
        self.send_response(502)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class ProxyStub:
    """只在 127.0.0.1 上、记录每个请求并回 502 的假代理。"""

    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _ProxyStubHandler)
        self.httpd.seen = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.httpd.server_address[:2]
        return "http://%s:%d" % (host, port)

    @property
    def seen(self):
        return self.httpd.seen

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


# ---------------------------------------------------------------- 自己判

class TestFoldJudgesOnItsOwn(unittest.TestCase):
    def test_foreign_is_caught_even_when_receipt_says_no_problem(self):
        payload = listeners_payload([(22001, "ok"), (22002, "foreign")])
        self.assertEqual(payload["problems"], [])
        folded = lw.fold(payload)
        self.assertEqual([item["port"] for item in folded["problems"]], [22002])
        self.assertEqual(folded["problems"][0]["state"], "foreign")

    def test_nobody_listening_is_a_problem_too(self):
        folded = lw.fold(listeners_payload([(22001, "none")]))
        self.assertEqual([item["port"] for item in folded["problems"]], [22001])

    def test_unknown_is_not_a_problem_but_not_checked_either(self):
        folded = lw.fold(listeners_payload([(22001, "unknown"), (22002, "ok")]))
        self.assertEqual(folded["problems"], [])
        self.assertEqual(folded["unchecked"], [22001])

    def test_null_state_counts_as_not_checked(self):
        folded = lw.fold(listeners_payload([(22001, None)]))
        self.assertEqual(folded["unchecked"], [22001])
        self.assertEqual(folded["problems"], [])

    def test_disabled_entry_is_normal_but_dead_via_is_not(self):
        skipped = [{"port": 22005, "kind": "disabled", "reason": "已停用"},
                   {"port": 22006, "kind": "via_dead", "reason": "via 节点死了"}]
        folded = lw.fold(listeners_payload([(22001, "ok")], skipped=skipped))
        self.assertEqual([item["port"] for item in folded["skipped"]], [22006])
        self.assertEqual(folded["disabled"], 1)

    def test_a_state_this_script_does_not_know_is_never_green(self):
        # 服务端以后加第五种状态时，这个脚本不能把它默默算成「本池在应答」。
        folded = lw.fold(listeners_payload([(22001, "ok"), (22002, "self_loop")]))
        self.assertEqual(folded["unchecked"], [22002])
        self.assertEqual(folded["problems"], [])
        code, _ = lw.verdict(folded)
        self.assertEqual(code, lw.EXIT_UNCHECKED)

    def test_unknown_skip_kind_is_treated_as_not_generated(self):
        # 服务器以后新加一个 kind，这个脚本不认识时也不能把它当成正常。
        folded = lw.fold(listeners_payload([(22001, "ok")],
                                           skipped=[{"port": 22007, "kind": "brand_new"}]))
        self.assertEqual([item["port"] for item in folded["skipped"]], [22007])


# ---------------------------------------------------------------- 条目还在 vs 条目没了

class TestMergeView(unittest.TestCase):
    """服务端的 `listeners` 只有探过的口；没生成的条目只在 `skipped` 里。

    监控看的是「这一轮这台机器有哪些口、各是什么情况」，所以这两份要摆回同一张表——
    不然没生成的条目在跟踪器眼里等于「消失」，会被说成「条目没了」。
    """

    def test_entry_that_was_not_generated_is_in_the_table_with_its_reason(self):
        folded = lw.fold(listeners_payload(
            [(22001, "ok")],
            skipped=[{"port": 22002, "kind": "via_dead", "reason": "via 节点不可用"}]))
        merged, notes = lw.merge_view(folded["states"], folded["skipped"])
        self.assertEqual(merged[22001], lw.OK)
        self.assertEqual(merged[22002], lw.SKIPPED)
        # 原因要跟着走：只说「没生成」等于让人自己去翻日志。
        self.assertIn("via_dead", notes[22002])
        self.assertIn("via 节点不可用", notes[22002])

    def test_a_port_that_was_probed_is_never_also_called_not_generated(self):
        # 同一个口不可能既「本池在应答」又「没生成」；真探到了就以探到的为准。
        merged, _ = lw.merge_view({22002: lw.OK},
                                  [{"port": 22002, "kind": "via_dead", "reason": "x"}])
        self.assertEqual(merged[22002], lw.OK)

    def test_disabled_entry_is_not_part_of_the_table(self):
        # 「已停用」在 fold 里就被滤掉了：停用的口本来就不该在，不是故障也不是「没生成」。
        folded = lw.fold(listeners_payload(
            [(22001, "ok")],
            skipped=[{"port": 22003, "kind": "disabled", "reason": "已停用"}]))
        merged, _ = lw.merge_view(folded["states"], folded["skipped"])
        self.assertNotIn(22003, merged)


# ---------------------------------------------------------------- 判一次

class TestVerdict(unittest.TestCase):
    def judge(self, payload, **kwargs):
        return lw.verdict(lw.fold(payload), **kwargs)

    def test_all_ok_is_zero(self):
        code, text = self.judge(listeners_payload([(22001, "ok"), (22002, "ok")]))
        self.assertEqual(code, lw.EXIT_OK)
        self.assertIn("2/2", text)

    def test_problem_is_one(self):
        code, text = self.judge(listeners_payload([(22001, "ok"), (22002, "foreign")]))
        self.assertEqual(code, lw.EXIT_PROBLEM)
        self.assertIn("不是本池在应答", text)

    def test_entry_not_generated_is_one(self):
        code, text = self.judge(listeners_payload(
            [(22001, "ok")], skipped=[{"port": 22006, "kind": "landing_dead"}]))
        self.assertEqual(code, lw.EXIT_PROBLEM)
        self.assertIn("没生成", text)

    def test_no_port_entries_at_all_is_not_a_green_receipt(self):
        # 「0/0 个端口都由本池在应答」是句废话：一个口都没有，既没证据也没故障。
        # 退出码仍是 0（这确实不是故障），但结论不许冒充「每个口都在」那份证据。
        code, text = self.judge(listeners_payload([]))
        self.assertEqual(code, lw.EXIT_OK)
        self.assertNotIn("0/0", text)
        self.assertIn("没有端口条目", text)

    def test_unchecked_is_two_not_zero(self):
        code, text = self.judge(listeners_payload([(22001, "unknown")]))
        self.assertEqual(code, lw.EXIT_UNCHECKED)
        self.assertIn("不知道", text)

    def test_confirmed_problem_beats_unchecked(self):
        # 确凿的坏比「没查到」重要：两个都在时报故障，别让人以为只是没查完。
        code, _ = self.judge(listeners_payload([(22001, "foreign"), (22002, "unknown")]))
        self.assertEqual(code, lw.EXIT_PROBLEM)

    def test_core_down_is_four_and_blames_nothing(self):
        code, text = self.judge(listeners_payload([(22001, None), (22002, None)],
                                                  core_up=False))
        self.assertEqual(code, lw.EXIT_CORE_DOWN)
        self.assertIn("内核不在", text)

    def test_core_down_wins_over_port_problems(self):
        # 内核不在时那些端口状态不代表任何东西，不能说「这 2 个口坏了」。
        code, _ = self.judge(listeners_payload([(22001, "none")], core_up=False))
        self.assertEqual(code, lw.EXIT_CORE_DOWN)

    def test_expected_version_matches(self):
        code, _ = self.judge(listeners_payload([(22001, "ok")]),
                             expect_commit="d4dff7a8e8f9",
                             version={"commit": "d4dff7a8e8f9", "source": "image"})
        self.assertEqual(code, lw.EXIT_OK)

    def test_expected_version_accepts_short_against_long(self):
        code, _ = self.judge(listeners_payload([(22001, "ok")]),
                             expect_commit="d4dff7a8e8f993deed8edbf03065491425502567",
                             version={"commit": "d4dff7a8e8f9", "source": "image"})
        self.assertEqual(code, lw.EXIT_OK)

    def test_expected_version_mismatch_is_five(self):
        code, text = self.judge(listeners_payload([(22001, "ok")]),
                                expect_commit="d4dff7a8e8f9",
                                version={"commit": "04647dba90fd", "source": "image"})
        self.assertEqual(code, lw.EXIT_VERSION)
        self.assertIn("线上不是这一版", text)

    def test_empty_commit_is_not_a_pass(self):
        # 线上没有 MPOOL_BUILD_COMMIT（PR #50 之前的镜像）时是「问不出版本」，
        # 绝不能让空字符串和空期望互相抵消成绿灯。
        code, text = self.judge(listeners_payload([(22001, "ok")]),
                                expect_commit="d4dff7a8e8f9",
                                version={"commit": "", "source": "mtime"})
        self.assertEqual(code, lw.EXIT_VERSION)
        self.assertIn("问不出版本", text)

    def test_mtime_source_is_not_a_version(self):
        code, text = self.judge(listeners_payload([(22001, "ok")]),
                                expect_commit="d4dff7a8e8f9",
                                version={"commit": "d4dff7a8e8f9", "source": "mtime"})
        self.assertEqual(code, lw.EXIT_VERSION)
        self.assertIn("image", text)

    def test_version_check_runs_before_port_checks(self):
        code, _ = self.judge(listeners_payload([(22001, "foreign")], core_up=False),
                             expect_commit="d4dff7a8e8f9",
                             version={"commit": "", "source": "mtime"})
        self.assertEqual(code, lw.EXIT_VERSION)

    def test_commit_matches_needs_enough_digits(self):
        self.assertFalse(lw._commit_matches("d4d", "d4dff7a8e8f9"))
        self.assertFalse(lw._commit_matches("", ""))
        self.assertTrue(lw._commit_matches("D4DFF7A8E8F9", "d4dff7a8e8f9"))


# ---------------------------------------------------------------- 一直看着

class TestTracker(unittest.TestCase):
    def test_first_round_only_builds_a_baseline(self):
        tracker = lw.Tracker()
        self.assertEqual(tracker.observe({22001: "ok", 22002: "foreign"}, 1000.0), [])

    def test_one_line_per_change_and_never_twice(self):
        tracker = lw.Tracker()
        tracker.observe({22001: "ok"}, 1000.0)
        # 第一段基线是 ok，这一轮第一次坏：要说话，且一句话里说清从什么变成什么。
        lines = tracker.observe({22001: "foreign"}, 1060.0)
        self.assertEqual(len(lines), 1)
        self.assertIn("本池在应答 → 别人的服务在应答", lines[0])
        # 还是 foreign：不出声（同一个状态不是一次变化）。
        self.assertEqual(tracker.observe({22001: "foreign"}, 1120.0), [])
        self.assertEqual(tracker.observe({22001: "foreign"}, 1180.0), [])

    def test_recovery_says_how_long_it_lasted(self):
        tracker = lw.Tracker()
        tracker.observe({22001: "ok"}, 1000.0)
        tracker.observe({22001: "foreign"}, 1060.0)
        lines = tracker.observe({22001: "ok"}, 1660.0)
        self.assertEqual(len(lines), 1)
        self.assertIn("故障是从", lines[0])
        self.assertIn("10 分", lines[0])

    def test_unknown_neither_breaks_nor_fixes(self):
        tracker = lw.Tracker()
        tracker.observe({22001: "ok"}, 1000.0)
        # 内核重建 listener 那几秒：判不了，不能算一次变化。
        self.assertEqual(tracker.observe({22001: "unknown"}, 1060.0), [])
        self.assertEqual(tracker.observe({22001: None}, 1120.0), [])
        lines = tracker.observe({22001: "foreign"}, 1180.0)
        self.assertEqual(len(lines), 1)
        self.assertIn("本池在应答 → 别人的服务在应答", lines[0])

    def test_first_sighting_after_baseline_does_not_invent_a_start(self):
        tracker = lw.Tracker()
        tracker.observe({22001: "ok"}, 1000.0)
        lines = tracker.observe({22001: "ok", 22002: "none"}, 1060.0)
        self.assertEqual(len(lines), 1)
        self.assertIn("第一次看到就是", lines[0])
        self.assertNotIn("从 1970", lines[0])

    def test_removed_port_is_announced_once(self):
        tracker = lw.Tracker()
        tracker.observe({22001: "ok", 22002: "ok"}, 1000.0)
        lines = tracker.gone({22001: "ok"})
        self.assertEqual(len(lines), 1)
        self.assertIn("22002", lines[0])
        self.assertEqual(tracker.gone({22001: "ok"}), [])

    def test_entry_that_was_not_generated_is_not_a_deleted_entry(self):
        # 线上真事：chain 条目的 via 死了，条目还在，内核只是不再为它生成 listener。
        # 以前这一跳被说成「不再是端口条目了」——看的人会去删一个其实还在的条目。
        tracker = lw.Tracker()
        tracker.observe({22001: "ok", 22002: "ok"}, 1000.0)
        lines = tracker.observe({22001: "ok"}, 1060.0,
                                skipped=[{"port": 22002, "kind": "via_dead",
                                          "reason": "via 节点 TH-Bangkok 不可用（timeout）"}])
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("条目还在", lines[0])
        self.assertIn("没生成", lines[0])
        self.assertIn("via_dead", lines[0])           # 原因要跟着走
        self.assertIn("TH-Bangkok", lines[0])
        self.assertIn("上一段「本池在应答」", lines[0])  # 前面那段是什么，说清
        self.assertNotIn("不再是端口条目", lines[0])
        self.assertNotIn("条目没了", lines[0])
        # 同一个状态不是一次变化：还坏着就不出声。
        self.assertEqual(tracker.observe({22001: "ok"}, 1120.0,
                                         skipped=[{"port": 22002, "kind": "via_dead"}]), [])

    def test_a_not_generated_entry_is_never_reported_as_gone(self):
        # gone() 只负责「连条目都没了」；没生成的口不能从它那儿溜出去。
        tracker = lw.Tracker()
        tracker.observe({22001: "ok", 22002: "ok"}, 1000.0)
        tracker.observe({22001: "ok"}, 1060.0,
                        skipped=[{"port": 22002, "kind": "via_dead", "reason": "x"}])
        self.assertEqual(tracker.gone(), [])

    def test_a_deleted_entry_is_still_said_to_be_gone(self):
        # 反过来也要留住：条目真的被删了，那句话还得说（只是措辞不含「没生成」）。
        tracker = lw.Tracker()
        tracker.observe({22001: "ok", 22002: "ok"}, 1000.0)
        tracker.observe({22001: "ok"}, 1060.0,
                        skipped=[{"port": 22002, "kind": "via_dead", "reason": "x"}])
        lines = tracker.gone({22001: "ok"})
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("条目没了", lines[0])
        self.assertNotIn("没生成", lines[0])

    def test_entry_comes_back_after_it_was_not_generated(self):
        tracker = lw.Tracker()
        tracker.observe({22001: "ok"}, 1000.0)
        tracker.observe({22001: "ok"}, 1060.0,
                        skipped=[{"port": 22002, "kind": "via_dead", "reason": "x"}])
        lines = tracker.observe({22001: "ok", 22002: "ok"}, 1120.0)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("条目回来了", lines[0])
        self.assertIn("1 分", lines[0])
        self.assertNotIn("故障是从", lines[0])  # 没生成不是「端口故障」，别混着说

    def test_baseline_with_a_not_generated_entry_stays_silent(self):
        # 第一轮就是「条目还在、没生成」：那是这次观察的起点，不是一次变化。
        tracker = lw.Tracker()
        self.assertEqual(tracker.observe({22001: "ok"}, 1000.0,
                                         skipped=[{"port": 22002, "kind": "via_dead"}]),
                         [])

    def test_first_sighting_of_a_not_generated_entry_names_the_reason(self):
        tracker = lw.Tracker()
        tracker.observe({22001: "ok"}, 1000.0)
        lines = tracker.observe({22001: "ok", 22002: "ok"}, 1060.0,
                                skipped=[{"port": 22003, "kind": "out_of_range",
                                          "reason": "端口 21999 不在 22000-22999 里"}])
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("第一次看到就是", lines[0])
        self.assertIn("out_of_range", lines[0])

    def test_duration_formatting(self):
        self.assertEqual(lw._dur(8), "8 秒")
        self.assertEqual(lw._dur(97), "1 分 37 秒")
        self.assertEqual(lw._dur(3 * 3600 + 4 * 60), "3 小时 4 分")


# ---------------------------------------------------------------- 端到端

class TestOneShotAgainstRealHTTP(unittest.TestCase):
    def panel(self, responder):
        panel = Panel(responder)
        self.addCleanup(panel.close)
        return panel

    def test_all_ok_exits_zero_and_prints_every_port(self):
        panel = self.panel(lambda path, full: (200, listeners_payload(
            [(22001, "ok"), (22002, "ok"), (22003, "ok")])))
        res = run_tool(["--base-url", panel.base_url, "--token", "t0ken"])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)
        self.assertIn("全绿", res.stdout)
        for port in ("22001", "22002", "22003"):
            self.assertIn("端口 %s" % port, res.stdout)
        self.assertNotIn("Traceback", res.stderr)
        # token 以 Bearer 送出去；budget 也带上（默认 5s）。
        full, headers = panel.seen[-1]
        self.assertEqual(headers.get("Authorization"), "Bearer t0ken")
        self.assertIn("budget=5", full)

    def test_no_token_means_no_authorization_header(self):
        panel = self.panel(lambda path, full: (200, listeners_payload([(22001, "ok")])))
        res = run_tool(["--base-url", panel.base_url])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)
        self.assertNotIn("Authorization", panel.seen[-1][1])

    def test_foreign_port_exits_one_and_names_it(self):
        panel = self.panel(lambda path, full: (200, listeners_payload(
            [(22001, "ok"), (22002, "foreign")])))
        res = run_tool(["--base-url", panel.base_url])
        self.assertEqual(res.returncode, lw.EXIT_PROBLEM, res.stdout + res.stderr)
        self.assertIn("22002", res.stdout)
        self.assertIn("别人的服务在应答", res.stdout)

    def test_old_version_without_the_route_exits_three(self):
        # 线上还是 PR #55 之前的镜像时就是这个样子：404 → 「问不到」，不是「全绿」。
        panel = self.panel(lambda path, full: (404, {"ok": False, "error": "not found"}))
        res = run_tool(["--base-url", panel.base_url])
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertIn("PR #55", res.stdout)

    def test_auth_failure_exits_three(self):
        panel = self.panel(lambda path, full: (401, "unauthorized"))
        res = run_tool(["--base-url", panel.base_url, "--token", "wrong"])
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertIn("鉴权失败", res.stdout)

    def test_html_answer_is_not_mistaken_for_healthy(self):
        panel = self.panel(lambda path, full: (200, "<html>登录页</html>"))
        res = run_tool(["--base-url", panel.base_url])
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertIn("不是 JSON", res.stdout)

    def test_connection_refused_exits_three(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        res = run_tool(["--base-url", "http://127.0.0.1:%d" % port, "--timeout", "2"])
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertIn("连不上", res.stdout)

    def test_base_url_without_scheme_works(self):
        panel = self.panel(lambda path, full: (200, listeners_payload([(22001, "ok")])))
        res = run_tool(["--base-url", panel.base_url[len("http://"):]])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)

    def test_version_is_read_before_listeners(self):
        def responder(path, full):
            if path == "/api/v1/status":
                return 200, status_payload(commit="d4dff7a8e8f9", source="image")
            return 200, listeners_payload([(22001, "ok")])

        panel = self.panel(responder)
        res = run_tool(["--base-url", panel.base_url,
                        "--expect-commit", "d4dff7a8e8f9"])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)
        self.assertIn("d4dff7a8e8f9", res.stdout)
        self.assertEqual([urllib.parse.urlsplit(f).path for f, _ in panel.seen][:2],
                         ["/api/v1/status", "/api/v1/listeners"])

    def test_version_mismatch_exits_five(self):
        def responder(path, full):
            if path == "/api/v1/status":
                return 200, status_payload(commit="04647dba90fd", source="image")
            return 200, listeners_payload([(22001, "ok")])

        panel = self.panel(responder)
        res = run_tool(["--base-url", panel.base_url,
                        "--expect-commit", "d4dff7a8e8f9"])
        self.assertEqual(res.returncode, lw.EXIT_VERSION, res.stdout + res.stderr)
        self.assertIn("线上不是这一版", res.stdout)

    def test_old_image_says_both_facts(self):
        # 今天线上就是这样：/listeners 还没有（PR #55 之前），panel_version 也问不出来。
        # 两句话都要出现在输出里——只说「问不到」，看的人会以为地址写错了。
        def responder(path, full):
            if path == "/api/v1/status":
                return 200, status_payload(commit="", source="mtime")
            return 404, {"ok": False, "error": "not found"}

        panel = self.panel(responder)
        res = run_tool(["--base-url", panel.base_url,
                        "--expect-commit", "d4dff7a8e8f9"])
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertIn("版本：问不出来", res.stdout)
        self.assertIn("问不到", res.stdout)
        self.assertIn("PR #55", res.stdout)

    def test_live_prod_like_old_image_exits_five(self):
        # 线上现在的样子（还没上线 PR #50/#55）：panel_version 是 mtime、没有 commit，
        # 而且没有 /listeners。核对脚本必须两个都说出来，不许当「已上线」。
        def responder(path, full):
            if path == "/api/v1/status":
                return 200, status_payload(commit="", source="mtime")
            return 200, listeners_payload([(22001, "ok")])

        panel = self.panel(responder)
        res = run_tool(["--base-url", panel.base_url,
                        "--expect-commit", "d4dff7a8e8f9"])
        self.assertEqual(res.returncode, lw.EXIT_VERSION, res.stdout + res.stderr)
        self.assertIn("问不出版本", res.stdout)


class TestGateDoesNotReadAmbientProxy(unittest.TestCase):
    """门禁起工具时不继承父 shell 的代理配置（item 110）。

    真实故障：开发者 shell 里导出着 `http_proxy=http://127.0.0.1:7897`，`run_tool()`
    起子进程时不传 env；工具用 `urllib` 的默认 opener，连 `127.0.0.1:刚关掉的口` 也被
    本地代理接走、回 HTTP 502，于是 `test_connection_refused_exits_three` 在环境里红，
    读起来却像工具坏了。这里用「记请求、回 502」的假代理证明两件事：子进程根本没走代理，
    并且带不带代理两跑的 stdout 一字不差。
    """

    def test_same_result_with_and_without_proxy_in_parent(self):
        stub = ProxyStub()
        self.addCleanup(stub.close)
        panel = Panel(lambda path, full: (200, listeners_payload([(22001, "ok")])))
        self.addCleanup(panel.close)
        args = ["--base-url", panel.base_url]

        clean = run_tool(args)
        self.assertEqual(clean.returncode, lw.EXIT_OK, clean.stdout + clean.stderr)
        self.assertEqual(stub.seen, [], "没带代理的那一跑不该经过代理桩")

        with ambient_proxy_env(http_proxy=stub.url,
                               https_proxy=stub.url,
                               ALL_PROXY=stub.url):
            proxied = run_tool(args)
        self.assertEqual(proxied.returncode, lw.EXIT_OK, proxied.stdout + proxied.stderr)
        self.assertEqual(stub.seen, [],
                         "子进程继承了父进程的代理：门禁结果会随开发者 shell 环境变")
        self.assertEqual(without_timestamps(proxied.stdout),
                         without_timestamps(clean.stdout),
                         "http_proxy 导出与否，工具的 stdout 必须一字不差")

    def test_tool_says_proxy_may_be_the_one_answering(self):
        # 用真代理（不是 mock urllib）：工具带着 http_proxy 去问一个刚关掉的口，
        # 代理回 502。输出必须点名是哪个变量、指向哪，并给出 no_proxy 的绕法。
        stub = ProxyStub()
        self.addCleanup(stub.close)
        port = closed_port()
        for name in ("http_proxy", "HTTP_PROXY"):
            with self.subTest(variable=name):
                stub.seen.clear()
                env = hermetic_env({name: stub.url})
                res = run_tool_with_env(
                    env, ["--base-url", "http://127.0.0.1:%d" % port, "--timeout", "2"])
                # 退出码语义不变：问不到还是 3，代理提示只是多一句话。
                self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE,
                                 res.stdout + res.stderr)
                self.assertIn("回 HTTP 502", res.stdout)
                self.assertEqual(len(stub.seen), 1,
                                 "工具没走代理，这条用例就没测到代理那条路径")
                self.assertIn("127.0.0.1:%d" % port, stub.seen[0],
                              "代理收到的不是目标地址：%r" % (stub.seen,))
                self.assertIn(name, res.stdout,
                              "输出没点名是哪个代理变量：%r" % (res.stdout,))
                self.assertIn(stub.url, res.stdout,
                              "输出没说代理指向哪：%r" % (res.stdout,))
                self.assertIn("no_proxy", res.stdout,
                              "输出没给本地/内网地址的绕法：%r" % (res.stdout,))

    def test_output_without_proxy_is_verbatim_unchanged(self):
        # 没有代理变量时这句话一个字都不许变：这是改动前的真实输出（只把时间戳换成标记）。
        port = closed_port()
        res = run_tool(["--base-url", "http://127.0.0.1:%d" % port, "--timeout", "2"])
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertEqual(
            without_timestamps(res.stdout),
            "[TS] 问不到：连不上 http://127.0.0.1:%d/api/v1/listeners?budget=5："
            "[Errno 111] Connection refused\n" % port,
            "没有代理环境时输出必须与改动前逐字一致")
        self.assertNotIn("代理", res.stdout)
        self.assertNotIn("no_proxy", res.stdout)

    def test_a_plain_502_without_proxy_env_says_nothing_about_proxies(self):
        # 非 2xx 也要按「环境里有没有代理变量」分开说：真面板回 502 时别把锅甩给代理。
        panel = Panel(lambda path, full: (502, "bad gateway"))
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url])
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertIn("回 HTTP 502", res.stdout)
        self.assertNotIn("代理", res.stdout)
        self.assertNotIn("no_proxy", res.stdout)


class TestWatchModeAgainstRealHTTP(unittest.TestCase):
    def test_changes_are_said_once_each(self):
        seen = {"n": 0}
        lock = threading.Lock()

        def responder(path, full):
            with lock:
                seen["n"] += 1
                n = seen["n"]
            # 第 1 轮好，第 2 轮起被别人的服务占走，第 4 轮恢复。
            state = "ok" if n in (1, 4, 5) else "foreign"
            return 200, listeners_payload([(22001, state)])

        panel = Panel(responder)
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url, "--interval", "0.05", "--polls", "5"])
        self.assertEqual(res.returncode, lw.EXIT_PROBLEM, res.stdout + res.stderr)
        out = res.stdout
        self.assertEqual(out.count("→ 别人的服务在应答"), 1, out)
        self.assertEqual(out.count("→ 本池在应答"), 1, out)
        # 基线那一行必须有（每轮一次摘要，变化单独成行）。
        self.assertIn("端口 1 个", out)
        self.assertNotIn("Traceback", res.stderr)

    def test_watcher_keeps_going_when_the_panel_is_unreachable(self):
        seen = {"n": 0}
        lock = threading.Lock()

        def responder(path, full):
            with lock:
                seen["n"] += 1
                n = seen["n"]
            if n == 2:
                return 503, "暂不可用"
            return 200, listeners_payload([(22001, "ok")])

        panel = Panel(responder)
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url, "--interval", "0.05", "--polls", "3"])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)
        self.assertIn("问不到", res.stdout)
        self.assertIn("HTTP 503", res.stdout)

    def test_verbose_prints_a_summary_every_round(self):
        panel = Panel(lambda path, full: (200, listeners_payload([(22001, "ok")])))
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url, "--interval", "0.05",
                        "--polls", "2", "--verbose"])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)
        self.assertEqual(res.stdout.count("端口 1 个"), 2, res.stdout)

    def test_a_dead_via_mid_watch_says_the_entry_is_still_there(self):
        """线上 20004 那种事：chain 条目的 via 死了，条目还在，listener 不再生成。

        以前这会在日志里写成「端口 22002：不再是端口条目了（这一轮没它）」——看的人会去
        删一个其实还在的条目，而真正的原因（via 挂了）一个字都没有。
        """
        seen = {"n": 0}
        lock = threading.Lock()

        def responder(path, full):
            with lock:
                seen["n"] += 1
                n = seen["n"]
            if n == 1:
                return 200, listeners_payload([(22001, "ok"), (22002, "ok")])
            return 200, listeners_payload(
                [(22001, "ok")],
                skipped=[{"port": 22002, "kind": "via_dead",
                          "reason": "via 节点 TH-Bangkok 不可用（timeout）"}])

        panel = Panel(responder)
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url, "--interval", "0.05", "--polls", "3"])
        out = res.stdout
        self.assertEqual(res.returncode, lw.EXIT_PROBLEM, out + res.stderr)
        self.assertIn("条目还在", out)
        self.assertIn("via_dead", out)
        self.assertIn("TH-Bangkok", out)
        self.assertNotIn("不再是端口条目", out)
        self.assertNotIn("条目没了", out)
        # 说一次就够：第 3 轮还是没生成，不该再打一行。
        self.assertEqual(out.count("22002"), 2, out)  # 基线摘要里一次 + 变化那一行

    def test_an_entry_that_is_really_deleted_mid_watch_still_says_so(self):
        seen = {"n": 0}
        lock = threading.Lock()

        def responder(path, full):
            with lock:
                seen["n"] += 1
                n = seen["n"]
            if n == 1:
                return 200, listeners_payload([(22001, "ok"), (22002, "ok")])
            return 200, listeners_payload([(22001, "ok")])

        panel = Panel(responder)
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url, "--interval", "0.05", "--polls", "3"])
        out = res.stdout
        self.assertIn("条目没了", out)
        self.assertNotIn("没生成", out)


class TestServerContract(unittest.TestCase):
    """拿**真的** `/api/v1/listeners` 回执喂这个脚本。

    上面那些用例用的是手写的 payload，形状是我以为的样子；这条用真服务器算出来的那份，
    两边一对，谁改了字段名都会红——脚本读错一个键最坏的结果是「静默说全绿」。

    item 138 之后回执多了两个聚合字段（`listener_ok` / `listener_unknown`）：判不了的口
    既不在 `problems` 也不在 `unchecked` 里，只看那两个数会把 unknown 算成确认。这里钉住
    三件事：带 unknown 的真回执退 2（不是退 0）；服务端自报的确认口数与脚本重算的不一致
    时脚本要说话（不照抄、也不沉默）；老服务端没这两个字段时照旧不报警。
    """

    def _real_route(self, states, runtime_ok=True, core_alive=True):
        import mihomo_mgr as m
        import server as srv

        pool = m.Pool.__new__(m.Pool)
        pool._lock = threading.RLock()
        pool.port_entries = [{"port": 22001, "enabled": True},
                             {"port": 22002, "enabled": True},
                             {"port": 22009, "enabled": False}]
        pool.port_range = (22000, 22999)
        pool.port_range_source = "file"
        pool.runtime_ok = runtime_ok
        pool.log = lambda s: None
        pool._entry_plan = lambda: ([{"port": 22001}, {"port": 22002}],
                                    {"22009": "已停用"}, {})
        pool._controller_alive = lambda: core_alive
        pool._listeners_report = lambda ports, budget: [
            {"port": p, "state": states.get(p, "ok"), "note": ""} for p in ports]
        return pool, m, srv

    def _serve(self, pool, srv):
        """把真的 server.Handler 起在 127.0.0.1 上，返回 base_url（用例结束自动收）。"""
        old_pool, old_token = srv.POOL, srv.TOKEN
        srv.POOL, srv.TOKEN = pool, ""
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            srv.POOL, srv.TOKEN = old_pool, old_token
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

        self.addCleanup(cleanup)
        return "http://%s:%d" % httpd.server_address[:2]

    def test_the_real_payload_is_read_the_same_way(self):
        pool, _m, _srv = self._real_route({22002: "foreign"})
        payload = pool.listeners_view("5")
        self.assertEqual(sorted(payload.keys()),
                         ["budget_s", "checked_at", "core_up", "count", "listener_ok",
                          "listener_unknown", "listeners", "problems", "range", "skipped",
                          "unchecked"])
        # 一个 ok、一个 foreign：确认口数只数 ok，判不了的列表是空的。
        self.assertEqual(payload["listener_ok"], 1)
        self.assertEqual(payload["listener_unknown"], [])
        folded = lw.fold(payload)
        self.assertEqual([item["port"] for item in folded["problems"]], [22002])
        self.assertEqual(folded["skipped"], [])
        self.assertEqual(folded["disabled"], 1)
        self.assertEqual(folded["server_ok"], 1, "服务端自报的确认口数要能对账")
        self.assertIsNone(folded["ok_mismatch"], "两边一致时不许报警")
        code, _ = lw.verdict(folded)
        self.assertEqual(code, lw.EXIT_PROBLEM)

    def test_core_down_from_the_real_route_is_four(self):
        pool, _m, _srv = self._real_route({}, runtime_ok=False, core_alive=False)
        folded = lw.fold(pool.listeners_view("5"))
        self.assertFalse(folded["core_up"])
        self.assertIsNone(folded["server_ok"], "内核不在时服务端给 null：没有可对账的数")
        code, _ = lw.verdict(folded)
        self.assertEqual(code, lw.EXIT_CORE_DOWN)

    def test_a_real_receipt_with_unknown_is_not_green(self):
        # 真回执里一条 ok + 一条 unknown：unknown 不在 problems、也不在 unchecked，
        # 只读那两个聚合数会算出「2 个口都由本池应答」。脚本必须退 2 并说「没查完」。
        pool, _m, srv = self._real_route({22002: "unknown"})
        payload = pool.listeners_view("5")
        self.assertEqual(payload["listener_ok"], 1, "unknown 不许算进确认口数")
        self.assertEqual(payload["listener_unknown"], [22002])
        self.assertEqual([row["port"] for row in payload["problems"]], [],
                         "problems 语义不动：unknown 仍不在里面")
        self.assertEqual(payload["unchecked"], [],
                         "unchecked 语义不动：unknown 仍不在里面")
        folded = lw.fold(payload)
        self.assertEqual(folded["unchecked"], [22002], "脚本自己把 unknown 折进「没查完」")
        self.assertIsNone(folded["ok_mismatch"], "两边一致时不许报警")
        code, conclusion = lw.verdict(folded)
        self.assertEqual(code, lw.EXIT_UNCHECKED)
        self.assertIn("没查完", conclusion)

        res = run_tool(["--base-url", self._serve(pool, srv)])
        self.assertEqual(res.returncode, lw.EXIT_UNCHECKED, res.stdout + res.stderr)
        self.assertIn("没查完", res.stdout)
        self.assertIn("端口 22002：没问清", res.stdout)
        self.assertNotIn("全绿", res.stdout)

    def test_a_server_that_counts_unknown_as_confirmed_is_called_out(self):
        # 变异②的靶子：服务端自报 listener_ok=2——把那条 unknown 也算进了「确认」。
        # 按 listeners 逐口重算只有 1 个 ok。脚本不许照抄那个 2（照抄就会说「全绿」、退 0），
        # 也不许沉默：要说清是哪个口、两边各是多少。
        payload = listeners_payload([(22001, "ok"), (22002, "unknown")])
        payload["listener_ok"] = 2
        payload["listener_unknown"] = []
        panel = Panel(lambda path, full: (200, payload))
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url])
        out = res.stdout
        self.assertEqual(res.returncode, lw.EXIT_UNCHECKED, out + res.stderr)
        self.assertIn("本池在应答 1", out, "摘要要按脚本自己重算的数写")
        self.assertIn("没查完", out)
        self.assertIn("核对不一致", out)
        self.assertIn("服务端自报确认口数 2", out)
        self.assertIn("重算是 1", out)
        self.assertIn("22002", out, "要指出来是哪个口对不上")
        self.assertNotIn("全绿", out)

    def test_an_old_server_without_the_new_fields_does_not_alarm(self):
        # 老服务端没有 listener_ok / listener_unknown：那是正常情况，不许据此报警。
        payload = listeners_payload([(22001, "ok"), (22002, "ok")])
        self.assertNotIn("listener_ok", payload)
        folded = lw.fold(payload)
        self.assertIsNone(folded["server_ok"], "缺字段是「没有可对账的数」，不是 0")
        self.assertIsNone(folded["ok_mismatch"])
        panel = Panel(lambda path, full: (200, payload))
        self.addCleanup(panel.close)
        res = run_tool(["--base-url", panel.base_url])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)
        self.assertNotIn("核对不一致", res.stdout)

    def test_end_to_end_through_the_real_http_server(self):
        pool, _m, srv = self._real_route({22002: "foreign"})
        old_pool, old_token = srv.POOL, srv.TOKEN
        srv.POOL, srv.TOKEN = pool, ""
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            srv.POOL, srv.TOKEN = old_pool, old_token
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

        self.addCleanup(cleanup)
        base = "http://%s:%d" % httpd.server_address[:2]
        res = run_tool(["--base-url", base])
        self.assertEqual(res.returncode, lw.EXIT_PROBLEM, res.stdout + res.stderr)
        self.assertIn("端口 22002：别人的服务在应答", res.stdout)
        self.assertIn("另有 1 条条目已停用", res.stdout)


class TestSweepOutlivesTheBudget(unittest.TestCase):
    """服务器要扫满 `budget` 秒才回话，请求超时不许比它短。

    `GET /api/v1/listeners` 是**现问现答**的：它把每个口握手一遍，扫到预算用完才回话。
    所以 `--budget 10`（服务端允许的上限）配默认 10 秒请求超时，会在服务器正扫的时候被
    自己掐断，打印「问不到：连不上 … timed out」——机器和网络全好，报出来却是一个故障。
    这类假故障比没有监控更坏：它会让人去查一个没坏的东西。
    """

    def test_a_sweep_that_really_uses_its_budget_is_not_reported_as_unreachable(self):
        def responder(path, full):
            time.sleep(1.2)  # 服务器把这个口的预算用满了才回话
            return 200, listeners_payload([(22001, "ok")])

        panel = Panel(responder)
        self.addCleanup(panel.close)
        # 用户给的超时比预算还短：要按「budget + 余量」算，而不是照着 1 秒把自己掐断。
        res = run_tool(["--base-url", panel.base_url, "--budget", "1", "--timeout", "1"])
        self.assertEqual(res.returncode, lw.EXIT_OK, res.stdout + res.stderr)
        self.assertIn("本池在应答", res.stdout)
        self.assertNotIn("问不到", res.stdout)

    def test_a_panel_that_never_answers_still_times_out_after_its_budget(self):
        # 反过来：放宽不能变成「等一辈子」。「问不到」这条出口必须还在，而且有上限。
        def responder(path, full):
            time.sleep(6.0)
            return 200, listeners_payload([(22001, "ok")])

        panel = Panel(responder)
        self.addCleanup(panel.close)
        started = time.time()
        res = run_tool(["--base-url", panel.base_url, "--budget", "0.1", "--timeout", "0.5"])
        elapsed = time.time() - started
        self.assertEqual(res.returncode, lw.EXIT_UNREACHABLE, res.stdout + res.stderr)
        self.assertIn("问不到", res.stdout)
        # budget 0.1 + 3 秒余量：远早于那 6 秒，也绝不该等到测试自己的 60 秒。
        self.assertLess(elapsed, 5.0, "超时上限没生效：等了 %.1f 秒" % elapsed)


class TestUrlHandling(unittest.TestCase):
    def test_empty_base_url_is_a_clear_error(self):
        with self.assertRaises(lw.WatchError):
            lw._url("", "/api/v1/listeners")

    def test_scheme_is_added_but_trailing_slash_removed(self):
        self.assertEqual(lw._url("192.168.1.4:8006/", "/api/v1/x"),
                         "http://192.168.1.4:8006/api/v1/x")

    def test_garbage_base_url_is_rejected(self):
        with self.assertRaises(lw.WatchError):
            lw._url("ftp://host:8006", "/api/v1/x")


if __name__ == "__main__":
    unittest.main()
