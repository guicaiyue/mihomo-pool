# -*- coding: utf-8 -*-
"""item 217：tools/prod_postcheck.py 的门禁。

脚本是上线后只读 postcheck：它说 PASS 的每一项都必须真的由接口数据算出来，
任何不一致、缺字段、未知值、超时、401、基线坏掉都要 FAIL 而不是静默通过。
这里用本地 stdlib HTTP 假面板 + 真子进程跑脚本，hermetic、不碰真实网络/生产/DB。
"""
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "tools", "prod_postcheck.py")

COMMIT40 = "abcdef1234567890abcdef1234567890abcdef12"
COMMIT12 = COMMIT40[:12]
TOKEN = "canary-token-9f3c2e7b-do-not-print"
RANGE = {"first": 22000, "last": 22999, "source": "file"}
FUTURE = time.time() + 3600


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, body):
        if isinstance(body, bytes):
            raw = body
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        full = self.path
        self.server.seen.append((self.command, full, dict(self.headers)))
        if self.server.auth_token:
            if self.headers.get("Authorization") != "Bearer " + self.server.auth_token:
                self._send(401, {"ok": False, "error": "token 无效"})
                return
        route = self.server.routes.get(full)
        if route is None:
            path = urllib.parse.urlsplit(full).path
            route = self.server.routes.get(path)
        if route is None:
            self._send(404, {"ok": False, "error": "not found"})
            return
        if callable(route):
            route = route(full, self.headers)
        if isinstance(route, tuple) and len(route) == 2 and isinstance(route[0], int):
            status, body = route
        else:
            status, body = 200, route
        self._send(status, body)


class FakePanel:
    def __init__(self, routes, auth_token=TOKEN):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.routes = routes
        self.httpd.auth_token = auth_token
        self.httpd.seen = []
        self.thread = threading.Thread(
            target=lambda: self.httpd.serve_forever(poll_interval=0.02),
            daemon=True)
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

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _quality():
    return {
        "ip": "1.2.3.4", "country": "Hong Kong", "city": "Hong Kong",
        "lat": 22.3, "lon": 114.1, "isp": "Test", "as": "AS0 Test",
        "proxy": False, "hosting": True, "mobile": False,
        "ts": 1005.0, "ip_ts": 1000.0, "info_ts": 1000.0,
        "score": None, "kind": "", "score_parts": 0, "sources": [],
    }


def _node(name, delayed=True, **over):
    if delayed:
        d = {
            "name": name, "delay_ms": 100, "availability": "ok",
            "ip": "1.2.3.4", "country": "Hong Kong", "city": "Hong Kong",
            "lat": 22.3, "lon": 114.1, "geo": [22.3, 114.1],
            "geo_source": "measured", "ip_ts": 1000.0, "info_ts": 1000.0,
            "quality": _quality(),
        }
    else:
        d = {
            "name": name, "delay_ms": None, "availability": "timeout",
            "ip": None, "country": None, "city": None,
            "lat": None, "lon": None, "geo": [39.0, -98.0],
            "geo_source": "region:US", "ip_ts": None, "info_ts": None,
            "quality": None,
        }
    d.update(over)
    return d


def payloads():
    nodes = [_node("n1", True), _node("n2", True), _node("n3", False)]
    status = {
        "ok": True,
        "status": {
            "runtime_ok": True, "core_alive": True, "state_errors": [],
            "node_count": 3, "port_entries": 2, "port_range": dict(RANGE),
            "settings": {"ipq_enabled": 0, "max_ms": 500},
            "panel_version": {"source": "image", "commit": COMMIT12,
                              "dirty": False, "date": ""},
            "ipq_health": {
                "enabled": False, "geo_enabled": True, "quality_records": 2,
                "last_run_ts": None, "last_ok_ts": None, "failures": 0,
                "last_status": "none", "last_fail": {"ts": None, "reason": "", "source": ""},
                "geo": {
                    "enabled": True, "last_status": "ok", "failures": 0,
                    "last_run_ts": 1000.0, "last_ok_ts": 1000.0,
                    "last_run": {"ts": 1000.0, "status": "ok", "reason": "",
                                 "quality_updated": False, "checked": 2, "updated": 2},
                    "records": 2, "node_failures": {},
                    "last_fail": {"ts": None, "reason": "", "source": ""},
                },
            },
        },
    }
    sources = {
        "ok": True, "timezone": "UTC",
        "sources": [
            {"id": "s1", "name": "s1", "enabled": True, "file_state": "ok",
             "file_error": "", "nodes": 3, "loaded_count": 2, "merged_count": 2,
             "cron": "0 3 * * *", "next_run": FUTURE, "last_status": "never",
             "last_diff": None},
            {"id": "s2", "name": "s2", "enabled": True, "file_state": "ok",
             "file_error": "", "nodes": 2, "loaded_count": 1, "merged_count": 1,
             "cron": "", "next_run": None, "last_status": "never",
             "last_diff": None},
        ],
        "runtime_node_count": 3, "merged_total": 3, "count_diff": 0,
    }
    nodes_resp = {
        "ok": True, "nodes": nodes, "node_count": 3,
        "delays_ts": 1000.0, "delays_age_s": 5,
        "ipq_health": status["status"]["ipq_health"],
        "ip_ttl_s": 21600, "ipq_ttl_s": 172800,
    }
    listeners = {
        "ok": True, "core_up": True, "listener_ok": 2,
        "listener_unknown": [], "problems": [], "unchecked": [], "skipped": [],
        "count": 2, "range": dict(RANGE), "budget_s": 5.0, "checked_at": 1000,
        "listeners": [
            {"port": 22001, "state": "ok", "note": ""},
            {"port": 22002, "state": "ok", "note": ""},
        ],
    }
    entries = {
        "ok": True, "range": dict(RANGE), "zones": [], "skipped": [],
        "entries": [
            {"port": 22001, "name": "random3", "mode": "random", "enabled": True,
             "members": ["n1", "n2"], "alive": 2, "listener_ok": True,
             "listener_state": "ok",
             "probe": {"ok": True, "ms": 100, "ip": "1.2.3.4", "error": "", "ts": 1000.0}},
            {"port": 22002, "name": "sticky", "mode": "sticky", "enabled": True,
             "members": ["n1", "n3"], "alive": 2, "listener_ok": True,
             "listener_state": "ok",
             "probe": {"ok": True, "ms": 200, "ip": "1.2.3.4", "error": "", "ts": 1000.0}},
        ],
    }
    return {"health": {"ok": True, "runtime_ok": True, "nodes": 3, "ts": 1000},
            "status": status, "sources": sources, "nodes": nodes_resp,
            "listeners": listeners, "portentries": entries}


def routes_from(p):
    return {
        "/health": p["health"],
        "/api/v1/status": p["status"],
        "/api/v1/sources": p["sources"],
        "/api/v1/nodes": p["nodes"],
        "/api/v1/listeners": p["listeners"],
        "/api/v1/portentries": p["portentries"],
    }


def baseline_payload():
    return {
        "schema": 1,
        "description": "test baseline",
        "port_range": dict(RANGE),
        "listeners": [{"port": 22001, "state": "ok"},
                      {"port": 22002, "state": "ok"}],
        "port_entries": [
            {"port": 22001, "name": "random3", "mode": "random", "enabled": True,
             "member_count": 2, "listener_ok": True,
             "listener_state": "ok", "probe_ok": True},
            {"port": 22002, "name": "sticky", "mode": "sticky", "enabled": True,
             "member_count": 2, "listener_ok": True,
             "listener_state": "ok", "probe_ok": True},
        ],
    }


def clean_env(token=TOKEN):
    env = {}
    for key in ("PATH", "LANG", "LC_ALL", "TMPDIR", "HOME"):
        if key in os.environ:
            env[key] = os.environ[key]
    env["PYTHONIOENCODING"] = "utf-8"
    if token is not None:
        env["MPOOL_TOKEN"] = token
    return env


def run_tool(tmp, base_url, baseline_path, expect_commit=COMMIT40, token=TOKEN,
             auth_token=TOKEN, extra_args=(), timeout=5.0, env_extra=None,
             include_commit=True, include_baseline=True):
    args = [sys.executable, TOOL, "--base-url", base_url,
            "--timeout", str(timeout)]
    if include_commit and expect_commit is not None:
        args += ["--expect-commit", expect_commit]
    if include_baseline and baseline_path is not None:
        args += ["--baseline", baseline_path]
    args += list(extra_args)
    env = clean_env(token)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(args, cwd=tmp, env=env, capture_output=True,
                          text=True, timeout=15)


def write_json(tmp, name, data):
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    return path


CHECKS = ("health", "version", "status_runtime", "sources_counts",
          "source_integrity", "cron_schedule", "source_diff", "nodes_counts",
          "geo_delayed", "geo_health", "ipq_decoupled",
          "listeners_baseline", "portentries_baseline")


class TestProdPostcheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = write_json(self.tmp.name, "baseline.json", baseline_payload())

    def assert_fail(self, proc, check_id):
        out = proc.stdout + "\n" + proc.stderr
        self.assertNotEqual(0, proc.returncode, out)
        self.assertIn("FAIL %s" % check_id, out)
        self.assertNotIn(TOKEN, out)

    def assert_pass(self, proc):
        out = proc.stdout + "\n" + proc.stderr
        self.assertEqual(0, proc.returncode, out)
        self.assertIn("0 failed", proc.stdout)
        self.assertNotIn("FAIL ", out)

    # ---------- 正例与只读/脱敏 ----------

    def test_positive_fixture_passes_and_read_only(self):
        p = payloads()
        with FakePanel(routes_from(p), auth_token=TOKEN) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("13 passed, 0 failed", proc.stdout)
            for cid in CHECKS:
                self.assertRegex(proc.stdout, r"(?m)^PASS %s \S" % re.escape(cid))
            self.assertTrue(panel.seen)
            self.assertTrue(all(m == "GET" for m, _, _ in panel.seen),
                            "只读脚本只能发 GET")
            paths = [urllib.parse.urlsplit(full).path for _, full, _ in panel.seen]
            self.assertEqual(sorted(routes_from(p).keys()), sorted(set(paths)))
            self.assertTrue(any("dedupe=0" in full for _, full, _ in panel.seen))
            self.assertTrue(any(h.get("Authorization") == "Bearer " + TOKEN
                                for _, _, h in panel.seen))
            self.assertNotIn(TOKEN, proc.stdout + proc.stderr)
            # 除测试自己写的 baseline.json 外不产生任何文件（不写状态/不落盘）
            self.assertEqual({"baseline.json"}, set(os.listdir(self.tmp.name)))

    def test_env_var_cli_and_tag_map(self):
        p = payloads()
        tag_map = write_json(self.tmp.name, "tags.json", {"v1.0.0": COMMIT40})
        extra_env = {"MPOOL_BASE_URL": "http://127.0.0.1:1",
                     "MPOOL_EXPECT_COMMIT": COMMIT12}
        with FakePanel(routes_from(p), auth_token=TOKEN) as panel:
            env = clean_env(TOKEN)
            env.update(extra_env)
            env["MPOOL_BASE_URL"] = panel.base_url
            proc = subprocess.run(
                [sys.executable, TOOL, "--baseline", self.base,
                 "--expect-tag", "v1.0.0", "--tag-commit-map", tag_map],
                cwd=self.tmp.name, env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("PASS version", proc.stdout)
            self.assertIn("v1.0.0", proc.stdout)
            # tag 映射不匹配 -> FAIL version
            env["MPOOL_EXPECT_COMMIT"] = "0" * 12
            proc2 = subprocess.run(
                [sys.executable, TOOL, "--baseline", self.base,
                 "--expect-tag", "v1.0.0", "--tag-commit-map", tag_map],
                cwd=self.tmp.name, env=env, capture_output=True, text=True, timeout=15)
            self.assert_fail(proc2, "version")

    def test_missing_or_invalid_commit_is_config_error(self):
        p = payloads()
        with FakePanel(routes_from(p)) as panel:
            for commit in (None, "abc", "z" * 40, "a" * 13):
                proc = run_tool(self.tmp.name, panel.base_url, self.base,
                                expect_commit=commit, include_commit=commit is not None)
                self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
                self.assertIn("FAIL config", proc.stdout)

    # ---------- ② 298-vs-23 类计数 ----------

    def test_298_vs_23_count_mismatch_fails(self):
        p = payloads()
        p["sources"]["runtime_node_count"] = 298
        p["sources"]["merged_total"] = 275
        p["sources"]["count_diff"] = 23
        p["sources"]["sources"] = [
            {"id": "s1", "name": "s1", "enabled": True, "file_state": "ok",
             "file_error": "", "nodes": 283, "loaded_count": 23, "merged_count": 275,
             "cron": "", "next_run": None, "last_status": "never", "last_diff": None},
            {"id": "s2", "name": "s2", "enabled": True, "file_state": "ok",
             "file_error": "", "nodes": 29, "loaded_count": 23, "merged_count": 23,
             "cron": "", "next_run": None, "last_status": "never", "last_diff": None},
        ]
        p["status"]["status"]["node_count"] = 23
        p["health"]["nodes"] = 23
        p["nodes"]["node_count"] = 23
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assert_fail(proc, "sources_counts")
            self.assertIn("298", proc.stdout)
            self.assertIn("23", proc.stdout)

    def test_nodes_counts_and_source_integrity_fail_closed(self):
        cases = [
            ("status_node_count", lambda p: p["status"]["status"].__setitem__("node_count", 4),
             "nodes_counts"),
            ("nodes_node_count", lambda p: p["nodes"].__setitem__("node_count", 4),
             "nodes_counts"),
            ("health_nodes", lambda p: p["health"].__setitem__("nodes", 4),
             "nodes_counts"),
            ("dup_names", lambda p: p["nodes"]["nodes"][1].__setitem__("name", "n1"),
             "nodes_counts"),
            ("loaded_zero", lambda p: p["sources"]["sources"][1].__setitem__("loaded_count", 0),
             "source_integrity"),
            ("missing_file", lambda p: p["sources"]["sources"][0].__setitem__("file_state", "missing"),
             "source_integrity"),
            ("file_error_left", lambda p: p["sources"]["sources"][0].__setitem__("file_error", "读不到"),
             "source_integrity"),
            ("merged_gt_loaded", lambda p: p["sources"]["sources"][0].__setitem__("merged_count", 3),
             "source_integrity"),
            ("missing_loaded_field",
             lambda p: p["sources"]["sources"][0].pop("loaded_count"), "source_integrity"),
            ("source_status_unknown",
             lambda p: p["sources"]["sources"][0].__setitem__("last_status", "weird"),
             "source_integrity"),
            ("sources_missing_diff",
             lambda p: p["sources"].pop("count_diff"), "sources_counts"),
        ]
        for name, mutate, cid in cases:
            with self.subTest(case=name):
                p = payloads()
                mutate(p)
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, cid)

    # ---------- 四类边界①：历史恢复同步 ----------

    def test_history_restore_sync_positive_and_half_state_negative(self):
        # 正例：恢复后 file_state=ok、loaded/merged 与 runtime/status/nodes 全一致
        p = payloads()
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        # 反例 1：来源文件缺失（半套状态）
        p = payloads()
        p["sources"]["sources"][1]["file_state"] = "missing"
        p["sources"]["sources"][1]["loaded_count"] = None
        p["sources"]["sources"][1]["merged_count"] = None
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assert_fail(proc, "source_integrity")
        # 反例 2：恢复后运行时节点数仍与合并合计不一致
        p = payloads()
        p["sources"]["runtime_node_count"] = 4
        p["sources"]["count_diff"] = 1
        p["status"]["status"]["node_count"] = 4
        p["nodes"]["node_count"] = 4
        p["health"]["nodes"] = 4
        p["nodes"]["nodes"].append(_node("n4", False))
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assert_fail(proc, "sources_counts")

    # ---------- 四类边界④：cron 可调度性 ----------

    def test_cron_schedulability_fail_closed(self):
        bad = [
            ("feb31", "0 0 31 2 *", None),
            ("at_daily", "@daily", None),
            ("six_fields", "0 0 1 * * *", None),
            ("bad_range", "61 * * * *", None),
            ("valid_but_no_next", "0 3 * * *", None),
            ("empty_with_next", "", FUTURE),
        ]
        for name, cron, next_run in bad:
            with self.subTest(case=name):
                p = payloads()
                p["sources"]["sources"][0]["cron"] = cron
                p["sources"]["sources"][0]["next_run"] = next_run
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, "cron_schedule")

    def test_cron_valid_expression_passes(self):
        for cron in ("0 3 * * *", "*/15 * * * *", "0 0 1 1 0"):
            with self.subTest(cron=cron):
                p = payloads()
                p["sources"]["sources"][0]["cron"] = cron
                p["sources"]["sources"][0]["next_run"] = FUTURE
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    # ---------- 四类边界③：多来源 diff.analysis ----------

    def _with_diff(self, p):
        a1 = {"requested": 1, "analyzed": 1, "failed": 0, "status": "ok",
              "reason": "", "skipped_budget": 0, "skipped_cap": 0}
        a2 = {"requested": 1, "analyzed": 0, "failed": 1, "status": "fail",
              "reason": "探测失败", "skipped_budget": 0, "skipped_cap": 0}
        p["sources"]["sources"][0]["last_diff"] = {
            "added_count": 2, "removed_count": 0, "unchanged_count": 1,
            "analysis": a1}
        p["sources"]["sources"][1]["last_diff"] = {
            "added_count": 1, "removed_count": 1, "unchanged_count": 0,
            "analysis": a2}
        p["sources"]["diff"] = {
            "added_count": 3, "removed_count": 1, "unchanged_count": 1,
            "analysis": {"requested": 2, "analyzed": 1, "failed": 1,
                         "status": "partial", "reason": "探测失败",
                         "skipped_budget": 0, "skipped_cap": 0},
        }
        return p

    def test_per_source_diff_analysis_attribution_passes(self):
        p = self._with_diff(payloads())
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("PASS source_diff", proc.stdout)

    def test_per_source_diff_analysis_wrong_attribution_fails(self):
        cases = []
        p = self._with_diff(payloads())
        p["sources"]["sources"][1]["last_diff"]["added_count"] = 0
        p["sources"]["sources"][1]["last_diff"]["analysis"]["requested"] = 2
        p["sources"]["sources"][1]["last_diff"]["analysis"]["analyzed"] = 2
        p["sources"]["sources"][1]["last_diff"]["analysis"]["failed"] = 0
        p["sources"]["sources"][1]["last_diff"]["analysis"]["status"] = "ok"
        cases.append(("copied_aggregate", p))
        p = self._with_diff(payloads())
        del p["sources"]["sources"][0]["last_diff"]["analysis"]["requested"]
        cases.append(("missing_analysis_field", p))
        p = self._with_diff(payloads())
        p["sources"]["diff"]["analysis"]["requested"] = 5
        p["sources"]["diff"]["analysis"]["failed"] = 4
        cases.append(("top_not_sum", p))
        p = self._with_diff(payloads())
        p["sources"]["sources"][0]["last_diff"]["analysis"]["requested"] = 1
        p["sources"]["sources"][0]["last_diff"]["analysis"]["analyzed"] = 0
        p["sources"]["sources"][0]["last_diff"]["analysis"]["failed"] = 1
        p["sources"]["sources"][0]["last_diff"]["analysis"]["status"] = "none"
        cases.append(("status_none_with_requested", p))
        for name, p in cases:
            with self.subTest(case=name):
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, "source_diff")

    # ---------- ③ 有延迟节点 geo/IP ----------

    def test_delayed_node_missing_geo_fails_and_timeout_not_skipped(self):
        mutations = [
            ("missing_ip", {"ip": None}),
            ("missing_city", {"city": ""}),
            ("missing_lat", {"lat": None}),
            ("missing_info_ts", {"info_ts": None}),
            ("region_estimated", {"geo_source": "region:HK", "geo": [22.0, 114.0]}),
            ("geo_not_measured_pair", {"geo": "region:HK"}),
            ("timeout_slow_missing_geo",
             {"availability": "timeout", "delay_ms": 1469, "ip": None,
              "country": None, "city": None, "lat": None, "lon": None,
              "geo_source": "region:US", "geo": None, "ip_ts": None,
              "info_ts": None, "quality": None}),
        ]
        for name, over in mutations:
            with self.subTest(case=name):
                p = payloads()
                # 让一个延迟节点变成反例；保持 quality/records 计数同步以免只靠计数红
                p["nodes"]["nodes"][0].update(over)
                if over.get("quality") is None and "quality" in over:
                    p["status"]["status"]["ipq_health"]["quality_records"] = 1
                    p["status"]["status"]["ipq_health"]["geo"]["records"] = 1
                    p["nodes"]["nodes"][1]["quality"] = None
                    p["nodes"]["nodes"][1]["geo_source"] = "region:HK"
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, "geo_delayed")

    def test_ipq_health_partial_or_failed_geo_fails(self):
        cases = [
            ("partial", {"last_status": "partial", "failures": 1,
                         "last_fail": {"ts": 1, "reason": "有 1 个节点没探到出口 IP", "source": "探测"}}),
            ("failed", {"last_status": "fail", "failures": 3,
                        "last_fail": {"ts": 1, "reason": "全部超时", "source": "探测"}}),
            ("failures_nonzero", {"failures": 1}),
            ("node_failures", {"node_failures": {"n1": {"ts": 1, "reason": "超时", "tried": []}}}),
            ("run_not_ok", {"last_run": {"ts": 1000, "status": "partial", "reason": "部分失败",
                                         "quality_updated": False}}),
        ]
        for name, over in cases:
            with self.subTest(case=name):
                p = payloads()
                p["status"]["status"]["ipq_health"]["geo"].update(over)
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, "geo_health")

    # ---------- 四类边界②：ipq_enabled=0 纯度账本解耦 ----------

    def test_ipq_disabled_decoupled_positive_keeps_old_purity_ledger(self):
        p = payloads()
        s = p["status"]["status"]
        s["settings"]["ipq_enabled"] = 0
        ipq = s["ipq_health"]
        ipq["enabled"] = False
        # 旧纯度账本保留旧值（不是本轮地理刷新改写的）——不该被判失败
        ipq.update({"last_status": "fail", "failures": 3,
                    "last_run_ts": 500.0, "last_ok_ts": 400.0,
                    "last_fail": {"ts": 500.0, "reason": "旧纯度源失败", "source": "ip-api"}})
        # 旧纯度记录缺 info_ts，但按 ts 语义保留；非延迟节点不要求 info_ts
        old = p["nodes"]["nodes"][2]
        old["geo_source"] = "measured"
        old["ip"] = "5.6.7.8"
        old["country"] = "US"
        old["city"] = "X"
        old["lat"] = 39.0
        old["lon"] = -98.0
        old["geo"] = [39.0, -98.0]
        old["ip_ts"] = 600.0
        old["info_ts"] = None
        old["quality"] = {"ip": "5.6.7.8", "country": "US", "city": "X",
                          "lat": 39.0, "lon": -98.0, "ts": 600.0,
                          "score": 60, "kind": "dirty", "score_parts": 2,
                          "sources": ["ip-api"]}
        s["ipq_health"]["quality_records"] = 3
        ipq["geo"]["records"] = 3
        ipq["geo"]["last_run"]["quality_updated"] = False
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("PASS ipq_decoupled", proc.stdout)
            self.assertIn("PASS geo_delayed", proc.stdout)

    def test_ipq_disabled_negative_missing_geo_and_ledger_rewrite(self):
        cases = []
        p = payloads()
        p["nodes"]["nodes"][0].update(
            {"availability": "timeout", "delay_ms": 1469, "ip": None,
             "country": None, "city": None, "lat": None, "lon": None,
             "geo_source": "region:US", "geo": None, "ip_ts": None,
             "info_ts": None, "quality": None})
        p["status"]["status"]["ipq_health"]["quality_records"] = 1
        p["status"]["status"]["ipq_health"]["geo"]["records"] = 1
        p["nodes"]["nodes"][1]["quality"] = None
        p["nodes"]["nodes"][1]["geo_source"] = "region:HK"
        cases.append(("missing_geo_while_disabled", p, "geo_delayed"))
        p = payloads()
        p["status"]["status"]["ipq_health"]["enabled"] = True
        cases.append(("enabled_flag_mismatch", p, "ipq_decoupled"))
        p = payloads()
        p["status"]["status"]["ipq_health"]["geo"]["last_run"]["quality_updated"] = True
        cases.append(("geo_run_rewrote_purity", p, "ipq_decoupled"))
        for name, p, cid in cases:
            with self.subTest(case=name):
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, cid)

    # ---------- ① 健康与版本 ----------

    def test_version_panel_version_fail_closed(self):
        cases = [
            ("commit_mismatch", lambda p: p["status"]["status"]["panel_version"].__setitem__("commit", "0" * 12)),
            ("source_git", lambda p: p["status"]["status"]["panel_version"].__setitem__("source", "git")),
            ("source_mtime", lambda p: p["status"]["status"]["panel_version"].__setitem__("source", "mtime")),
            ("dirty_true", lambda p: p["status"]["status"]["panel_version"].__setitem__("dirty", True)),
            ("missing_panel_version", lambda p: p["status"]["status"].pop("panel_version")),
            ("missing_dirty", lambda p: p["status"]["status"]["panel_version"].pop("dirty")),
        ]
        for name, mutate in cases:
            with self.subTest(case=name):
                p = payloads()
                mutate(p)
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, "version")

    def test_status_runtime_failures(self):
        cases = [
            ("runtime_false", lambda p: p["status"]["status"].__setitem__("runtime_ok", False)),
            ("core_false", lambda p: p["status"]["status"].__setitem__("core_alive", False)),
            ("state_errors_nonempty", lambda p: p["status"]["status"].__setitem__("state_errors", [{"file": "x"}])),
            ("state_errors_missing", lambda p: p["status"]["status"].pop("state_errors")),
            ("status_ok_false", lambda p: p["status"].__setitem__("ok", False)),
        ]
        for name, mutate in cases:
            with self.subTest(case=name):
                p = payloads()
                mutate(p)
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, "status_runtime")

    def test_health_failures(self):
        # 500
        p = payloads()
        p["health"] = (500, {"ok": False, "error": "boom"})
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assert_fail(proc, "health")
        # 坏 JSON
        p = payloads()
        p["health"] = "{not json"
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assert_fail(proc, "health")
        # 超时
        p = payloads()
        p["health"] = lambda full, headers: (time.sleep(1.0) or payloads()["health"])
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base, timeout=0.25)
            self.assert_fail(proc, "health")
        # 无 token -> 401
        p = payloads()
        with FakePanel(routes_from(p), auth_token=TOKEN) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base, token=None)
            self.assert_fail(proc, "health")
            self.assertIn("401", proc.stdout)

    # ---------- ④ listener / probe / 端口条目基线 ----------

    def test_listeners_portentries_baseline_mismatch_fails(self):
        cases = []
        p = payloads()
        p["listeners"]["listeners"][0]["state"] = "foreign"
        cases.append(("listener_foreign", p, "listeners_baseline"))
        p = payloads()
        p["listeners"]["listeners"][0]["state"] = "unknown"
        cases.append(("listener_unknown", p, "listeners_baseline"))
        p = payloads()
        p["listeners"]["unchecked"] = [22001]
        cases.append(("listener_unchecked", p, "listeners_baseline"))
        p = payloads()
        p["listeners"]["core_up"] = False
        cases.append(("listener_core_down", p, "listeners_baseline"))
        p = payloads()
        p["listeners"]["listeners"] = p["listeners"]["listeners"][:1]
        p["listeners"]["count"] = 1
        p["listeners"]["listener_ok"] = 1
        cases.append(("listener_missing_port", p, "listeners_baseline"))
        p = payloads()
        p["portentries"]["entries"][0]["name"] = "other"
        cases.append(("entry_name_mismatch", p, "portentries_baseline"))
        p = payloads()
        p["portentries"]["entries"][0]["probe"]["ok"] = False
        cases.append(("probe_not_ok", p, "portentries_baseline"))
        p = payloads()
        p["portentries"]["entries"] = p["portentries"]["entries"][:1]
        p["status"]["status"]["port_entries"] = 1
        cases.append(("entry_missing", p, "portentries_baseline"))
        p = payloads()
        p["portentries"]["entries"][0]["listener_state"] = "unknown"
        cases.append(("entry_listener_unknown", p, "portentries_baseline"))
        p = payloads()
        p["portentries"]["ok"] = False
        cases.append(("entry_ok_false", p, "portentries_baseline"))
        for name, p, cid in cases:
            with self.subTest(case=name):
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, cid)

    # ---------- item 225：端口条目 probe 基线（进程内缓存，不是持久不变量） ----------

    def _baseline_without_probe_ok(self, ports=(22002,)):
        b = baseline_payload()
        for row in b["port_entries"]:
            if row["port"] in ports:
                row.pop("probe_ok", None)
        path = write_json(
            self.tmp.name,
            "baseline_no_probe_%s.json" % "_".join(str(x) for x in ports),
            b)
        return path

    def test_new_deploy_unprobed_entries_pass_without_baseline_probe_ok(self):
        # 新部署后：22001（deploy 会探）probe.ok=true，22002 probe={} 且基线未要求 probe_ok
        base2 = self._baseline_without_probe_ok()
        p = payloads()
        p["portentries"]["entries"][1]["probe"] = {}
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, base2)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("PASS portentries_baseline", proc.stdout)
            self.assertIn("13 passed, 0 failed", proc.stdout)
            self.assertNotIn("FAIL ", proc.stdout + proc.stderr)
        # 基线未要求 probe_ok 时，实际 probe.ok=true 也合法并计入摘要
        p = payloads()
        p["portentries"]["entries"][1]["probe"] = {"ok": True, "ms": 50}
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, base2)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("PASS portentries_baseline", proc.stdout)
            self.assertIn("probe_ok=2", proc.stdout)

    def test_baseline_required_probe_missing_fails(self):
        # 默认 test baseline 两条都要求 probe_ok:true；实际 probe={} 或 probe 无 ok 都 FAIL
        for name, probe in (("empty_probe", {}),
                            ("probe_without_ok", {"ms": 100})):
            with self.subTest(case=name):
                p = payloads()
                p["portentries"]["entries"][1]["probe"] = probe
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, self.base)
                    self.assert_fail(proc, "portentries_baseline")
                    self.assertIn("probe.ok", proc.stdout)

    def test_probe_ok_false_always_fails_even_baseline_optional(self):
        base2 = self._baseline_without_probe_ok()
        cases = [
            ("baseline_optional_probe_false", base2, 1),
            ("baseline_required_probe_false", self.base, 0),
        ]
        for name, base, idx in cases:
            with self.subTest(case=name):
                p = payloads()
                p["portentries"]["entries"][idx]["probe"] = {
                    "ok": False, "ms": 0, "error": "dial failed", "ts": 1000.0}
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, base)
                    self.assert_fail(proc, "portentries_baseline")
                    self.assertIn("probe.ok=False", proc.stdout)

    def test_probe_ok_non_bool_and_probe_non_dict_fail(self):
        base2 = self._baseline_without_probe_ok()
        cases = [
            ("probe_ok_str", {"ok": "true"}, None),
            ("probe_ok_int", {"ok": 1}, None),
            ("probe_ok_none", {"ok": None}, None),
            ("probe_none", None, None),
            ("probe_str", "ok", None),
            ("probe_list", [], None),
            ("probe_missing", None, "__MISSING__"),
        ]
        for name, probe, sentinel in cases:
            with self.subTest(case=name):
                p = payloads()
                if sentinel == "__MISSING__":
                    p["portentries"]["entries"][1].pop("probe")
                else:
                    p["portentries"]["entries"][1]["probe"] = probe
                with FakePanel(routes_from(p)) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, base2)
                    self.assert_fail(proc, "portentries_baseline")

    def test_baseline_probe_ok_schema_optional_but_typed(self):
        # 条目缺 probe_ok 的基线合法（不报 FAIL baseline）
        base2 = self._baseline_without_probe_ok()
        with FakePanel(routes_from(payloads())) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, base2)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertNotIn("FAIL baseline", proc.stdout)
        # probe_ok 若存在必须是 bool；未知字段仍拒
        for name, value in (("str", "true"), ("int", 1), ("none", None)):
            with self.subTest(case=name):
                b = baseline_payload()
                b["port_entries"][0]["probe_ok"] = value
                path = write_json(self.tmp.name, "bad_probe_%s.json" % name, b)
                with FakePanel(routes_from(payloads())) as panel:
                    proc = run_tool(self.tmp.name, panel.base_url, path)
                    self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
                    self.assertIn("FAIL baseline", proc.stdout)
        b = baseline_payload()
        b["port_entries"][0]["extra"] = True
        path = write_json(self.tmp.name, "bad_extra.json", b)
        with FakePanel(routes_from(payloads())) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, path)
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("FAIL baseline", proc.stdout)

    def test_default_baseline_only_requires_probe_ok_for_deploy_probed_entry(self):
        default_baseline = os.path.join(
            ROOT, "tools", "prod_postcheck_baseline.json")
        with open(default_baseline, encoding="utf-8") as fh:
            b = json.load(fh)
        by_port = {row["port"]: row for row in b["port_entries"]}
        self.assertIs(by_port[22001].get("probe_ok"), True)
        self.assertNotIn("probe_ok", by_port[22002])
        self.assertNotIn("probe_ok", by_port[22003])
        self.assertIn("probe", b["description"])
        self.assertTrue(
            "缓存" in b["description"] or "cache" in b["description"].lower())
        self.assertIn("listeners-watch", b["description"])

        def three_entry_payload():
            p = payloads()
            p["listeners"]["listeners"] = [
                {"port": 22001, "state": "ok", "note": ""},
                {"port": 22002, "state": "ok", "note": ""},
                {"port": 22003, "state": "ok", "note": ""},
            ]
            p["listeners"]["count"] = 3
            p["listeners"]["listener_ok"] = 3
            p["portentries"]["entries"] = [
                {"port": 22001, "name": "random3", "mode": "random",
                 "enabled": True, "members": ["n1", "n2", "n3"], "alive": 2,
                 "listener_ok": True, "listener_state": "ok",
                 "probe": {"ok": True, "ms": 100, "ip": "1.2.3.4",
                           "error": "", "ts": 1000.0}},
                {"port": 22002, "name": "sticky", "mode": "sticky",
                 "enabled": True, "members": ["n1", "n2", "n3"], "alive": 2,
                 "listener_ok": True, "listener_state": "ok", "probe": {}},
                {"port": 22003, "name": "specify", "mode": "specify",
                 "enabled": True, "members": ["n1", "n2", "n3"], "alive": 2,
                 "listener_ok": True, "listener_state": "ok", "probe": {}},
            ]
            p["status"]["status"]["port_entries"] = 3
            return p

        p = three_entry_payload()
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, default_baseline)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("PASS portentries_baseline", proc.stdout)
            self.assertIn("13 passed, 0 failed", proc.stdout)
        p = three_entry_payload()
        p["portentries"]["entries"][1]["probe"] = {
            "ok": False, "ms": 0, "error": "dial failed", "ts": 1000.0}
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, default_baseline)
            self.assert_fail(proc, "portentries_baseline")

    def test_missing_route_fails_closed(self):
        p = payloads()
        routes = routes_from(p)
        routes.pop("/api/v1/listeners")
        routes.pop("/api/v1/sources")
        with FakePanel(routes) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assert_fail(proc, "listeners_baseline")
            self.assert_fail(proc, "sources_counts")

    # ---------- 基线与参数/profile ----------

    def test_baseline_missing_invalid_unknown_fields(self):
        p = payloads()
        with FakePanel(routes_from(p)) as panel:
            # 缺失
            proc = run_tool(self.tmp.name, panel.base_url,
                            os.path.join(self.tmp.name, "nope.json"))
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("FAIL baseline", proc.stdout)
            # 非法 JSON
            bad = os.path.join(self.tmp.name, "bad.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("{oops")
            proc = run_tool(self.tmp.name, panel.base_url, bad)
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("FAIL baseline", proc.stdout)
            # 未知字段
            b = baseline_payload()
            b["extra_field"] = 1
            unk = write_json(self.tmp.name, "unk.json", b)
            proc = run_tool(self.tmp.name, panel.base_url, unk)
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("FAIL baseline", proc.stdout)
            # 嵌套未知字段/非法条目
            b = baseline_payload()
            b["port_entries"][0]["unknown"] = True
            unk2 = write_json(self.tmp.name, "unk2.json", b)
            proc = run_tool(self.tmp.name, panel.base_url, unk2)
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("FAIL baseline", proc.stdout)

    def test_token_not_in_output_or_error(self):
        # 1) 服务端 500 响应体里出现 canary token：脚本不能回显响应体
        p = payloads()
        p["health"] = (500, {"ok": False, "error": "boom " + TOKEN})
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assertNotEqual(0, proc.returncode)
            self.assertNotIn(TOKEN, proc.stdout + proc.stderr)
        # 2) base URL 里塞 token：配置错误，且不得回显 token
        with FakePanel(routes_from(payloads())) as panel:
            bad_url = panel.base_url + "/?token=" + TOKEN
            proc = run_tool(self.tmp.name, bad_url, self.base)
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("FAIL config", proc.stdout)
            self.assertNotIn(TOKEN, proc.stdout + proc.stderr)
        # 3) 正常请求输出不含 token
        with FakePanel(routes_from(payloads())) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            self.assertNotIn(TOKEN, proc.stdout + proc.stderr)

    def test_profile_and_field_map_override(self):
        p = payloads()
        # 改端点名与字段路径（模拟跨项目 profile / field-map 覆盖）
        alt = {
            "health": p["health"],
            "status": {"ok": True, "payload": p["status"]["status"]},
            "sources": {"ok": True, "rows": p["sources"]["sources"],
                        "runtime_node_count": p["sources"]["runtime_node_count"],
                        "merged_total": p["sources"]["merged_total"],
                        "count_diff": p["sources"]["count_diff"]},
            "nodes": p["nodes"],
            "listeners": p["listeners"],
            "portentries": p["portentries"],
        }
        routes = {
            "/x/health": alt["health"],
            "/x/status": alt["status"],
            "/x/sources": alt["sources"],
            "/x/nodes": alt["nodes"],
            "/x/listeners": alt["listeners"],
            "/x/portentries": alt["portentries"],
        }
        profile = {
            "name": "alt-project",
            "endpoints": {
                "health": "/x/health", "status": "/x/status",
                "sources": "/x/sources", "nodes": "/x/nodes",
                "listeners": "/x/listeners", "portentries": "/x/portentries",
            },
            "fields": {
                "status": {
                    "ok": "ok", "object": "payload",
                    "runtime_ok": "payload.runtime_ok",
                    "core_alive": "payload.core_alive",
                    "state_errors": "payload.state_errors",
                    "node_count": "payload.node_count",
                    "port_entries": "payload.port_entries",
                    "port_range": "payload.port_range",
                    "panel_version": "payload.panel_version",
                    "panel_source": "payload.panel_version.source",
                    "panel_commit": "payload.panel_version.commit",
                    "panel_dirty": "payload.panel_version.dirty",
                    "settings": "payload.settings",
                    "ipq_enabled": "payload.settings.ipq_enabled",
                    "ipq_health": "payload.ipq_health",
                    "ipq_enabled_flag": "payload.ipq_health.enabled",
                    "ipq_geo_enabled": "payload.ipq_health.geo_enabled",
                    "ipq_quality_records": "payload.ipq_health.quality_records",
                    "geo": "payload.ipq_health.geo",
                    "geo_last_status": "payload.ipq_health.geo.last_status",
                    "geo_last_run": "payload.ipq_health.geo.last_run",
                    "geo_run_status": "payload.ipq_health.geo.last_run.status",
                    "geo_run_reason": "payload.ipq_health.geo.last_run.reason",
                    "geo_run_quality_updated": "payload.ipq_health.geo.last_run.quality_updated",
                    "geo_records": "payload.ipq_health.geo.records",
                    "geo_failures": "payload.ipq_health.geo.failures",
                    "geo_last_fail": "payload.ipq_health.geo.last_fail",
                    "geo_node_failures": "payload.ipq_health.geo.node_failures",
                },
                "sources": {"list": "rows"},
            },
        }
        prof = write_json(self.tmp.name, "profile.json", profile)
        with FakePanel(routes) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base,
                            extra_args=["--profile-json", prof])
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        # --field-map 别名同样可用（inline JSON）
        with FakePanel(routes) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base,
                            extra_args=["--field-map", json.dumps({"name": "alt-project"})])
            # 只覆盖 name 不会改 endpoints，所以默认端点 404 -> 失败（证明是深合并不是忽略）
            self.assertNotEqual(0, proc.returncode)
        # 未知 profile 字段 -> 配置错误 2
        bad_prof = write_json(self.tmp.name, "bad_profile.json",
                              {"endpoints": {"/nope": 1}})
        with FakePanel(routes_from(p)) as panel:
            proc = run_tool(self.tmp.name, panel.base_url, self.base,
                            extra_args=["--profile-json", bad_prof])
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("FAIL config", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
