"""M0-2：API 契约快照（35 路径 / 36 method+path，item 209 新增 sources/cron）与鉴权/静态边界。

本模块只用进程内 ``server.Handler`` + 复用/扩展 ``test_api.FakePool`` 的夹具，
不启动生产服务、不依赖本机 ``runtime/``、不访问外网/NAS。外部订阅拉取用
``unittest.mock`` 注入假响应，保证快照稳定可重复。

快照文件 ``tests/fixtures/api_contract_snapshot.json`` 冻结的是**字段存在性与类型**
（不锁时间戳/随机值/绝对路径/真实 token）：

- dict：快照里列出的键都必须在响应里出现且类型/子结构匹配；响应新增的键不算错
  （RFC v2.1「只允许加法」）；
- list：快照里非空则响应必须是非空列表且每个元素匹配首元素形状；空列表只要求是列表；
- 值为 ``"any"`` 表示只要求键存在（用于当前为 null 的字段）。

旧字段缺失或类型变化会红；临时改坏快照期望也证明能红（见 plan 反向验证）。
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import mihomo_mgr as m  # noqa: E402
from mihomo_pool.adapters.web.handler import make_handler  # noqa: E402
from test_api import FakePool  # noqa: E402
from tests.webfixture import make_app, make_config  # noqa: E402

SNAPSHOT_PATH = os.path.join(TESTS_DIR, "fixtures", "api_contract_snapshot.json")
CLASH_YAML = (
    b"proxies:\n"
    b"  - name: a\n"
    b"    type: ss\n"
    b"    server: 1.2.3.4\n"
    b"    port: 443\n"
    b"    cipher: aes-128-gcm\n"
    b"    password: pw\n"
)


def _shape(value):
    """把实际 JSON 值压成快照形状树。"""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "str"
    if value is None:
        return "any"
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return "any"


def assertion_shape(testcase, actual, expected, path="$"):
    """按形状树断言：旧字段必须在且类型匹配，额外新字段允许。"""
    if isinstance(expected, str):
        if expected == "any":
            return
        if expected == "bool":
            testcase.assertIsInstance(actual, bool, "%s 应为 bool，实际 %r" % (path, actual))
        elif expected == "number":
            testcase.assertIsInstance(actual, (int, float),
                                      "%s 应为 number，实际 %r" % (path, actual))
            testcase.assertNotIsInstance(actual, bool, "%s 不应是 bool" % path)
        elif expected == "str":
            testcase.assertIsInstance(actual, str, "%s 应为 str，实际 %r" % (path, actual))
        else:
            testcase.fail("未知快照类型 %r @ %s" % (expected, path))
        return
    if isinstance(expected, dict):
        testcase.assertIsInstance(actual, dict, "%s 应为 object，实际 %r" % (path, actual))
        for key, sub in expected.items():
            testcase.assertIn(key, actual, "%s 缺字段 %r（实际键：%s）"
                              % (path, key, ", ".join(sorted(actual.keys()))))
            assertion_shape(testcase, actual[key], sub, "%s.%s" % (path, key))
        return
    if isinstance(expected, list):
        testcase.assertIsInstance(actual, list, "%s 应为 list，实际 %r" % (path, actual))
        if expected:
            testcase.assertGreaterEqual(len(actual), 1, "%s 不该为空列表" % path)
            for i, item in enumerate(actual):
                assertion_shape(testcase, item, expected[0], "%s[%d]" % (path, i))
        return
    testcase.fail("坏快照形状 @ %s: %r" % (path, expected))


class _FakeResp:
    def __init__(self, body):
        self.body = body

    def read(self, n=-1):
        if n is None or n < 0:
            return self.body
        return self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _fake_urlopen_clash(req, timeout=None):
    return _FakeResp(CLASH_YAML)


def _fake_urlopen_html(req, timeout=None):
    return _FakeResp(b"<html><body>challenge</body></html>")


def _fake_urlopen_merged(req, timeout=None):
    return _FakeResp(b"proxies:\n  - name: remote\n    type: ss\n")


def _fake_urlopen_fail(req, timeout=None):
    raise urllib.error.URLError("connection refused")


NODE_ITEM = {
    "name": "a", "names": ["a"], "aliases": 1, "geo": None, "geo_source": "",
    "type": "ss", "delay_ms": 100, "tested": True, "quality": None,
    "lat": None, "lon": None, "ip_ts": None, "info_ts": None,
    "ip_age_s": None, "quality_age_s": None, "disabled": False, "source": "s1",
    "sources": ["s1"], "match": True, "ip": "", "score_parts": None,
    "quality_sources": [], "country": "", "city": "", "isp": "", "as": "",
    "tags": [], "path": [], "chain": None, "chain_delay_ms": None,
    "chain_path": [], "path_source": "", "chain_error": "",
    "available": True, "availability": "ok",
}

PORT_ENTRY_VIEW = {
    "port": 20001, "name": "香港池", "mode": "random",
    "members": ["a", "b"], "users": {"acct": "a"}, "via": "", "note": "",
    "enabled": True, "auto_country": "", "group": "POOL-20001",
    "members_active": ["a", "b"], "dropped_members": [], "skip_reason": "",
    "members_missing": [], "members_state": "ok", "users_stale": [],
    "repair_available": False, "probe": {"ts": 1700000000.0, "ip": "1.2.3.4",
                                         "ms": 12, "user": "acct"},
    "state": "", "state_label": "", "warn_reason": "", "alive": 2,
    "listener_ok": True, "listener_state": "ok", "bind_note": "",
    "now": "", "credentials": [{"user": "acct", "password": "pw"}],
}

ZONE_ROW = {
    "code": "JP", "label": "日本", "members": 2, "total": 3,
    "threshold_ms": 1000, "port": 20002, "active": True,
    "listener_state": None, "listen_note": "",
}

SOURCE_ITEM = {
    "id": "s1", "name": "sub", "url": "https://sub.example.test/sub.yaml",
    "enabled": True, "order": 0, "sha256": "a" * 64, "sha256_short": "a" * 16,
    "size": 128, "imported_at": "2023-11-14 22:13:20", "nodes": 2,
    "cron": "*/5 * * * *", "next_run": 1700000060.0,
    "next_run_at": "2023-11-14 22:14:20",
    "last_attempt": None, "last_attempt_at": None,
    "last_run": None, "last_run_at": None,
    "last_status": "never", "last_error": "", "last_diff": None,
    "file_state": "ok", "file_error": "", "node_count": 2, "loaded_count": 2,
    "measured_count": 2, "alive_count": 2, "usable_count": 2, "tested": True,
    "merged_count": 2, "skipped_count": 0, "duplicate_count": 0,
    "other_source_duplicate_count": 0, "name_conflict_count": 0,
    "invalid_count": 0, "skip_reason": "",
}


class ContractPool(FakePool):
    """在 FakePool 基础上补齐各视图/动作的当前实际字段形状。"""

    def __init__(self):
        self.node_list = ["a", "b"]
        self.local = {
            "uuid": "00000000-0000-4000-8000-000000000000",
            "path": "/ws-contract", "mixed_port": 7893,
            "vless_port": 17990, "cfws_port": 8443, "cf_base": "example.live",
        }
        self.settings = dict(m.DEFAULT_SETTINGS)
        self.source_meta = {
            "name": "merged.yaml", "size": 128, "sha256": "b" * 16,
            "ts_source": "record", "imported_ts": 1700000000.0,
            "imported_at": "2023-11-14 22:13:20", "imported_age_s": 30,
        }
        self.sources = [dict(SOURCE_ITEM)]
        self.report = {
            "settings": dict(m.DEFAULT_SETTINGS),
            "zone_sync": {"ok": True, "zones": 1, "removed": [],
                          "ports": {"JP": 20002},
                          "applied": {"applied": False, "port_entries": 1}},
        }
        self.counts = {"total": 2, "measured": 1, "usable": 1, "max_ms": 500,
                       "delays_ts": 1700000000.0, "delays_age_s": 30}

    # ---- 路由用视图 ----
    def status(self):
        return {
            "runtime_ok": True,
            "core_alive": True,
            "last_error": "",
            "mihomo_pid": 1234,
            "controller": "127.0.0.1:9095",
            "port_range": {"first": 20000, "last": 20999, "source": "default"},
            "last_auto_test": 1700000000.0,
            "node_count": 2,
            "port_entries": 1,
            "settings": dict(self.settings),
            "source": dict(self.source_meta),
            "cache_fresh": 2,
            "cache_measured": 1,
            "cache_usable": 1,
            "cache_ts": 1700000000.0,
            "cache_age_s": 30,
            "cache_stale": 0,
            "mihomo_version": "v1.19.33",
            "state_errors": [{"file": "settings.json", "reason": "ValueError: bad",
                              "kept": "settings.json.broken-1", "kept_moved": True,
                              "consequence": "设置按出厂值启动"}],
            "state_history": [{"file": "settings.json.broken-1", "dir": "runtime",
                               "age_s": 30, "age_text": "30 秒前"}],
            "history_usage": self.history_payload()["usage"],
            "state_write": {"failures": 0, "last": None},
            "process": {"started_ts": 1700000000.0, "started_age_s": 30},
            "core_health": {"failures": 0, "last_fail": "", "last_fail_ts": None,
                            "last_fail_age_s": None, "retry_in_s": None,
                            "restarts": 0, "last_restart_ts": None,
                            "last_restart_age_s": None, "checked": True,
                            "check_kind": "controller", "check_error": "",
                            "listeners_ts": 1700000000.0, "listeners_age_s": 30,
                            "listeners_count": 1, "listeners_ok": 1,
                            "listener_problems": 0, "listener_unknown": 0,
                            "listener_unchecked": 0},
            "auto_health": {"enabled": True, "failures": 0, "last_fail": "",
                            "last_fail_ts": None, "last_fail_age_s": None,
                            "last_ok_ts": 1700000000.0, "last_ok_age_s": 30,
                            "retry_in_s": None},
            "ipq_health": self.ipq_health_view(),
            "logs": {"mihomo": {
                "path": "runtime/mihomo.log", "exists": True,
                "size_bytes": 10, "size_text": "10 B",
                "cap_bytes": 8388608, "cap_text": "8.0 MB",
                "keep_bytes": 1048576, "keep_text": "1.0 MB",
                "rotations": 0, "rotate_failures": 0,
                "last_rotate_ts": None, "last_rotate_age_s": None,
                "last_rotate_source": "", "rotated_file": None,
                "truncated_bytes": 0, "truncated_text": "0 B",
                "error": "",
            }},
            "panel_version": {"commit": "0" * 12, "date": "", "source": "image",
                              "dirty": False},
            "auth": {"required": True, "weak": False, "reason": "已设置 MPOOL_TOKEN"},
            "node_chains": {"configured": 0, "effective": 0, "broken": 0,
                            "chains": []},
        }

    def nodes_view(self, keywords="", dedupe=True):
        FakePool.nodes_kwargs = {"keywords": keywords, "dedupe": dedupe}
        return [dict(NODE_ITEM), dict(NODE_ITEM, name="b")]

    def ipq_health_view(self):
        return {
            "enabled": True, "last_run_ts": 1700000000.0, "last_run_age_s": 30,
            "last_ok_ts": 1700000000.0, "last_ok_age_s": 30, "failures": 0,
            "last_fail": {"ts": None, "age_s": None, "reason": "", "source": ""},
            "last_status": "ok", "last_run": {"probed": 2, "quality_updated": True},
            "last_skip": None, "skipped_budget": 0, "skipped_cap": 0,
            "sources": {name: {"ok": True, "asked": 1, "answered": 1, "failed": 0,
                               "reason": ""} for name in m.IPQ_SOURCES},
            "has_data": True, "quality_records": 2, "auto_test_s": 300,
            "budget_s": m.IPQ_BUDGET_S, "max_ips": m.IPQ_MAX_IPS, "ttl_s": m.IPQ_TTL,
            "ip_ttl_s": m.NODE_IP_TTL, "geo_enabled": True,
            "geo": {
                "enabled": True,
                "last_run_ts": 1700000000.0, "last_run_age_s": 30,
                "last_ok_ts": 1700000000.0, "last_ok_age_s": 30,
                "failures": 0,
                "last_fail": {"ts": None, "age_s": None, "reason": "",
                              "source": ""},
                "last_status": "ok",
                "last_run": {"probed": 2, "quality_updated": True,
                             "geo_updated": 2},
                "last_skip": None,
                "skipped_budget": 0, "skipped_cap": 0,
                "has_data": True, "records": 2,
                "ttl_s": m.IPQ_TTL, "ip_ttl_s": m.NODE_IP_TTL,
                "node_failures": {
                    "a": {"ts": 1700000000.0, "age_s": 30,
                          "reason": "出口 IP 探测失败：http://api.ipify.org 超时",
                          "tried": [{"endpoint": "http://api.ipify.org",
                                     "error": "超时"}]},
                },
            },
        }

    def port_entries_view(self):
        return {
            "range": {"first": 20000, "last": 20999, "source": "default"},
            "entries": [dict(PORT_ENTRY_VIEW)],
            "skipped": [{"port": 20003, "reason": "成员都被禁用或不可用",
                         "kind": "not_generated"}],
            "delays_ts": 1700000000.0, "delays_age_s": 30,
            "zones": [dict(ZONE_ROW)],
            "zone_enabled": True, "zone_threshold_ms": 1000,
        }

    def zones_view(self):
        return {
            "enabled": True, "threshold_ms": 1000,
            "bindings": {"JP": 20002},
            "delays_ts": 1700000000.0, "delays_age_s": 30,
            "zones": [dict(ZONE_ROW)],
        }

    def listeners_view(self, budget=None):
        if budget not in (None, ""):
            try:
                float(budget)
            except (TypeError, ValueError):
                raise ValueError("budget 要是秒数（0.5-10）") from None
        listeners = [
            {"port": 20001, "state": "ok", "note": ""},
            {"port": 20002, "state": "foreign", "note": "端口被别的服务占用"},
        ]
        return {
            "checked_at": 1700000000, "budget_s": 2.0,
            "range": {"first": 20000, "last": 20999, "source": "default"},
            "count": 2, "listeners": listeners, "listener_ok": 1,
            "listener_unknown": [],
            "problems": [listeners[1]],
            "unchecked": [],
            "skipped": [{"port": 20003, "reason": "条目已停用", "kind": "disabled"}],
            "core_up": True,
        }

    def sources_view(self):
        return {"sources": [dict(SOURCE_ITEM)], "delays_ts": 1700000000.0,
                "delays_age_s": 30, "timezone": m._server_timezone_label(),
                "runtime_node_count": len(self.node_list),
                "merged_total": SOURCE_ITEM["merged_count"],
                "count_diff": len(self.node_list) - SOURCE_ITEM["merged_count"]}

    def local_node_plan(self, public_ip, domain=""):
        ip = str(public_ip or "").strip()
        domain = str(domain or "").strip()
        return [
            {"kind": "cf", "label": "CF", "available": bool(domain),
             "server": domain or None, "port": 443,
             "reason": "" if domain else "CF 域名还没学习到"},
            {"kind": "direct", "label": "直连IP", "available": bool(ip),
             "server": ip or None, "port": int(self.local["vless_port"]),
             "reason": "" if ip else "还没探到本机公网 IP"},
        ]

    def cf_domain(self):
        return "example.live"

    def display_name(self, public_ip=""):
        return "mihomo-pool"

    node_display_name = display_name

    def local_node_yaml(self, public_ip, domain=""):
        return "# local node\nproxies:\n  - name: local-direct\n    type: vmess\n"

    def merged_yaml(self, their_text, public_ip, domain=""):
        return "# local merged\nproxies:\n  - name: remote\n    type: ss\n"

    def suggest_chains(self, limit=10):
        return {
            "targets": [{"target": "a", "target_delay_ms": 300,
                         "target_state": "ok", "candidates": [{"transit": "b",
                                                               "transit_delay_ms": 80,
                                                               "est_ms": 120}],
                         "needing": True, "candidates_min": 1, "candidates_max": 1}],
            "alive": 2, "max_ms": 500, "transits_used": 1, "needing": 1,
            "shown": 1, "candidates_min": 100, "candidates_max": 200,
            "no_candidates": 0, "not_improved": 0, "skipped_no_geo": 0,
            "delays_ts": 1700000000.0, "delays_age_s": 30,
        }

    def create_chain_entries(self, pairs, name_prefix="链式"):
        created = [{"port": 20002, "target": "a", "transit": "b",
                    "entry": dict(PORT_ENTRY_VIEW, port=20002, mode="chain")}]
        return {"created": created, "failed": []}

    def apply_chain_plans(self, plans, name_prefix="链式", try_each=True):
        return {"results": [{"target": "a", "ok": True, "port": 20002,
                             "transit": "b", "ip": "1.2.3.4", "ms": 12}],
                "ok_count": 1, "fail_count": 0}

    def probe_port_entry(self, port, timeout_s=12, user=None, password=None):
        if int(port) == 20099:
            raise m.PoolError("没有端口 %d 的条目" % int(port))
        if int(port) == 20001:
            raise m.PoolError("端口 %d 的条目已停用" % int(port))
        return {"ok": True, "port": int(port), "ip": "1.2.3.4", "ms": 12,
                "mode": "random", "listener_state": "ok", "user": "acct",
                "password": "pw", "note": ""}

    def save_port_entry(self, patch):
        port = int(patch.get("port") or 0)
        if not 20000 <= port <= 20999:
            raise m.PoolError("端口 %d 不在允许范围 20000-20999 内" % port)
        return {"entry": {
            "port": port, "name": patch.get("name") or "",
            "mode": patch.get("mode") or "random",
            "members": list(patch.get("members") or []),
            "users": dict(patch.get("users") or {}),
            "via": patch.get("via") or "", "note": patch.get("note") or "",
            "enabled": bool(patch.get("enabled", True)),
            "auto_country": "",
        }, "applied": {"applied": True, "port_entries": 1, "skipped_entries": []},
            "saved": True, "write": None}

    def remove_port_entry(self, port):
        if int(port) != 20001:
            raise m.PoolError("没有端口 %s 的条目" % port)
        return {"removed": 20001,
                "applied": {"applied": True, "port_entries": 0,
                            "skipped_entries": []},
                "saved": True, "write": None}

    def toggle_port_entry(self, port, enabled):
        if int(port) != 20001:
            raise m.PoolError("没有端口 %s 的条目" % port)
        return {"port": 20001, "enabled": bool(enabled),
                "applied": {"applied": True, "port_entries": 1,
                            "skipped_entries": []},
                "saved": True, "write": None}

    def repair_port_entry(self, port):
        FakePool.repair_kwargs = {"port": port}
        if int(port or 0) != 20001:
            raise m.PoolError("端口 %s 没有条目" % port)
        return {
            "changed": True, "port": 20001,
            "members_before": ["a", "b"], "members_after": ["x", "y"],
            "replaced": [{"from": "a", "to": "x"}, {"from": "b", "to": "y"}],
            "unfilled": [],
            "users_changed": [{"user": "acct", "from": "a", "to": "x"}],
            "credentials_changed": [],
            "applied": {"applied": False, "reason": "用例只验路由"},
            "saved": True, "write": None,
        }

    def sync_country_zones(self):
        return {"enabled": True, "zones": 1, "threshold_ms": 1000,
                "removed": [], "ports": {"JP": 20002},
                "applied": {"applied": False}, "saved": True, "write": None}

    def update_settings_with_report(self, patch):
        if "max_ms" in patch:
            raise m.PoolError("max_ms 需在 50-10000 之间")
        return {"settings": dict(self.report["settings"]),
                "zone_sync": self.report.get("zone_sync"),
                "saved": True, "write": None}

    def last_test_counts(self, names=None):
        return dict(self.counts)

    refresh_nodes_kwargs = None

    def refresh_delays(self, nodes=None):
        ContractPool.refresh_nodes_kwargs = nodes
        if nodes:
            out = m.DelayRefresh({n: 123 for n in nodes})
            out.ipq = None
            out.chains = {n: {"node": n, "via": "b", "delay_ms": 123,
                              "status": "ok", "error": "",
                              "path": [n, "b"], "path_source": "kernel",
                              "measured_ts": 1700000000.0} for n in nodes}
            return out
        out = m.DelayRefresh({"a": 100})
        out.ipq = {"checked": 2, "enabled": True, "status": "ok", "probed": 2,
                   "updated": 2, "skipped_budget": 0, "sources": {
                       name: {"ok": True, "asked": 1, "answered": 1, "failed": 0}
                       for name in m.IPQ_SOURCES}}
        out.chains = {}
        return out

    chain_kwargs = None

    def set_node_chain(self, node, via):
        ContractPool.chain_kwargs = {"node": node, "via": via}
        if node not in self.node_list:
            raise m.PoolError("目标节点不在当前池里: %s" % node)
        if via and via not in self.node_list:
            raise m.PoolError("中转节点不在当前池里: %s" % via)
        if via and via == node:
            raise ValueError("目标和中转不能是同一个节点")
        info = {"node": node, "via": via,
                "path": ([node, via] if via else []),
                "configured_path": ([node, via] if via else []),
                "effective": bool(via), "status": "untested", "error": "",
                "delay_ms": None, "chain_delay_ms": None, "path_source": "",
                "measured_ts": None, "hops": 1 if via else 0}
        return {"node": node, "via": via, "cleared": not bool(via),
                "chain": info if via else None,
                "chains": {"configured": 1 if via else 0,
                           "effective": 1 if via else 0, "broken": 0,
                           "chains": [info] if via else []},
                "saved": True, "write": None, "reload": self.reload()}

    def reload(self):
        listeners = [{"port": 20001, "state": "ok", "note": ""}]
        return {
            "nodes": 2, "port_entries": 1,
            "skipped_entries": [{"port": 20003, "reason": "条目已停用"}],
            "entry_reasons": {"20001": ""},
            "delays_ts": 1700000000.0, "delays_age_s": 30,
            "removed_inbounds": [], "dropped_listeners": 0,
            "listeners": listeners, "listener_problems": [],
        }

    def add_source(self, data, name="upload.yaml", url="", source_id=None, merge=True,
                   cron=None):
        if b"broken" in data:
            raise m.ConfigError("YAML 解析失败")
        norm = m.normalize_cron(cron) if cron else ""
        source = dict(self.source_meta, name=name, nodes=2,
                      cron=norm, next_run=1700000060.0 if norm else None,
                      next_run_at="2023-11-14 22:14:20" if norm else None,
                      last_attempt=None, last_attempt_at=None,
                      last_run=None, last_run_at=None,
                      last_status="never", last_error="", last_diff=None)
        return {"source": source, "action": "added", "saved": True, "write": None}


class NoEntryPool(ContractPool):
    def pick(self, key=None, port=None):
        raise m.PoolError("没有可用的端口条目（先在「端口」页建一条）")


class ErrorPool(ContractPool):
    def status(self):
        raise RuntimeError("boom get")

    def reload(self):
        raise RuntimeError("boom post")


class ValueErrorPool(ContractPool):
    def update_settings_with_report(self, patch):
        raise ValueError("bad setting")


class NoSourcesPool(ContractPool):
    def __init__(self):
        super().__init__()
        self.sources = []


class UnavailablePool(ContractPool):
    def local_node_yaml(self, public_ip, domain=""):
        raise m.LocalNodeUnavailable("本机现在没有任何能连上的节点")


ROUTE_SPECS = {
    "GET /api/v1/status": ("GET", "/api/v1/status", None, None),
    "GET /api/v1/nodes": ("GET", "/api/v1/nodes", None, None),
    "GET /api/v1/portentries": ("GET", "/api/v1/portentries", None, None),
    "GET /api/v1/listeners": ("GET", "/api/v1/listeners", None, None),
    "GET /api/v1/zones": ("GET", "/api/v1/zones", None, None),
    "GET /api/v1/pick": ("GET", "/api/v1/pick?port=20001", None, None),
    "GET /api/v1/assign": ("GET", "/api/v1/assign?port=20001", None, None),
    "GET /api/v1/settings": ("GET", "/api/v1/settings", None, None),
    "GET /api/v1/local": ("GET", "/api/v1/local", None, None),
    "GET /api/v1/config": ("GET", "/api/v1/config", None, None),
    "GET /api/v1/sources": ("GET", "/api/v1/sources", None, None),
    "GET /api/v1/chains/suggest": ("GET", "/api/v1/chains/suggest?limit=5", None, None),
    "GET /api/v1/auth": ("GET", "/api/v1/auth", None, None),
    "POST /api/v1/nodes/test": ("POST", "/api/v1/nodes/test", {}, None),
    "POST /api/v1/nodes/chain": ("POST", "/api/v1/nodes/chain",
                                 {"node": "a", "via": "b"}, None),
    "POST /api/v1/nodes/disable": ("POST", "/api/v1/nodes/disable",
                                   {"node": "a", "disabled": True}, None),
    "POST /api/v1/settings": ("POST", "/api/v1/settings",
                              {"keywords": "香港"}, None),
    "POST /api/v1/portentries/save": ("POST", "/api/v1/portentries/save", {
        "port": 20001, "name": "香港池", "mode": "random",
        "members": ["a", "b"], "users": {"acct": "a"}, "via": "",
        "note": "", "enabled": True}, None),
    "POST /api/v1/chains/apply": ("POST", "/api/v1/chains/apply", {
        "pairs": [{"target": "a", "transit": "b"}], "name_prefix": "链式"}, None),
    "POST /api/v1/chains/probe": ("POST", "/api/v1/chains/probe", {
        "target": "a", "transit": "b"}, None),
    "POST /api/v1/portentries/probe": ("POST", "/api/v1/portentries/probe", {
        "port": 20002}, None),
    "POST /api/v1/portentries/remove": ("POST", "/api/v1/portentries/remove", {
        "port": 20001}, None),
    "POST /api/v1/portentries/toggle": ("POST", "/api/v1/portentries/toggle", {
        "port": 20001, "enabled": False}, None),
    "POST /api/v1/portentries/repair": ("POST", "/api/v1/portentries/repair", {
        "port": 20001}, None),
    "POST /api/v1/zones/sync": ("POST", "/api/v1/zones/sync", None, None),
    "POST /api/v1/zones/preview": ("POST", "/api/v1/zones/preview", {}, None),
    "POST /api/v1/reload": ("POST", "/api/v1/reload", None, None),
    "POST /api/v1/config/import_url": ("POST", "/api/v1/config/import_url", {
        "url": "https://sub.example.test/sub.yaml"}, "url_clash"),
    "POST /api/v1/config/import_path": ("POST", "/api/v1/config/import_path", {
        "path": "{IMPORT_OK}"}, None),
    "POST /api/v1/sources/remove": ("POST", "/api/v1/sources/remove", {
        "id": "s1"}, None),
    "POST /api/v1/sources/toggle": ("POST", "/api/v1/sources/toggle", {
        "id": "s1", "enabled": False}, None),
    "POST /api/v1/sources/refresh": ("POST", "/api/v1/sources/refresh", {},
                                     "url_clash"),
    "POST /api/v1/sources/cron": ("POST", "/api/v1/sources/cron",
                                  {"id": "s1", "cron": "*/5 * * * *"}, None),
    "POST /api/v1/nodes/bulk": ("POST", "/api/v1/nodes/bulk", {
        "nodes": ["a", "b"], "disabled": True}, None),
    "POST /api/v1/nodes/export": ("POST", "/api/v1/nodes/export", {
        "nodes": ["a", "b"], "filename": "sub"}, None),
    "POST /api/v1/history/restore": ("POST", "/api/v1/history/restore", {
        "file": "20260101-000000-sub.yaml"}, None),
}


def prepare_root(root):
    """在临时根目录准备 index/static/history/导入文件（不依赖真实仓库运行态）。"""
    with open(os.path.join(root, "index.html"), "w", encoding="utf-8") as fh:
        fh.write("<!doctype html><html><body>mihomo-pool</body></html>\n")
    static = os.path.join(root, "static")
    fonts = os.path.join(static, "fonts")
    history = os.path.join(root, "configs", "history")
    for d in (static, fonts, history):
        os.makedirs(d, exist_ok=True)
    files = {
        os.path.join(static, "app.css"): b"body{color:#000}\n",
        os.path.join(static, "app.js"): b"console.log('ok');\n",
        os.path.join(static, "icon.svg"): b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
        os.path.join(static, "logo.png"): b"\x89PNG\r\n\x1a\n" + b"\x00" * 8,
        os.path.join(fonts, "inter-latin.woff2"): b"wOF2" + b"\x00" * 16,
        os.path.join(fonts, "inter-latin.woff"): b"wOFF" + b"\x00" * 16,
        os.path.join(static, "secret.txt"): b"not allowed",
        os.path.join(root, "import-ok.yaml"): CLASH_YAML,
        os.path.join(root, "import-html.html"): b"<html><body>challenge</body></html>",
        os.path.join(history, "20260101-000000-sub.yaml"): CLASH_YAML,
    }
    for path, data in files.items():
        with open(path, "wb") as fh:
            fh.write(data)


class TestApiContract(unittest.TestCase):
    httpd = None
    port = None

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = cls._tmp.name
        prepare_root(cls.root)
        cls.config = make_config(cls.root, token="testtoken", subconverter="")
        cls.app = make_app(ContractPool(), cls.config, log=lambda s: None)
        cls.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(cls.app, cls.config))
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    def setUp(self):
        self.app.pool = ContractPool()
        self.config.token = "testtoken"
        self.config.subconverter = ""
        p1 = mock.patch.object(self.app, "public_ip", lambda: "1.2.3.4")
        p2 = mock.patch.object(self.app, "public_ip_info", lambda: {
            "ip": "1.2.3.4", "ts": 1700000000.0, "age_s": 120})
        p1.start()
        p2.start()
        self._local_patches = [p1, p2]

    def tearDown(self):
        for p in reversed(self._local_patches):
            p.stop()

    def _reset_pool(self):
        self.app.pool = ContractPool()

    def _http(self, method, path, body=None, token="testtoken", headers=None):
        header_map = {"Host": "127.0.0.1:%d" % self.port}
        if headers:
            header_map.update(headers)
        if token:
            header_map.setdefault("X-Token", token)
        if body is not None:
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
                header_map.setdefault("Content-Type", "application/json")
            elif isinstance(body, str):
                body = body.encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=header_map)
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, raw
        finally:
            conn.close()

    def _json(self, raw):
        return json.loads(raw.decode("utf-8"))

    def _route_body(self, key, body):
        if isinstance(body, dict) and body.get("path") == "{IMPORT_OK}":
            return {"path": os.path.join(self.root, "import-ok.yaml")}
        return body

    def _invoke_route(self, key):
        method, path, body, patch_kind = ROUTE_SPECS[key]
        body = self._route_body(key, body)
        if patch_kind == "url_clash":
            with mock.patch.object(urllib.request, "urlopen", _fake_urlopen_clash):
                return self._http(method, path, body)
        return self._http(method, path, body)

    def _invoke_failure(self, name):
        """每个失败场景返回 (status, parsed_json_or_None)。"""
        old_pool = self.app.pool
        try:
            return self._failure_call(name)
        finally:
            if self.app.pool is not old_pool:
                self.app.pool = old_pool

    def _failure_call(self, name):
        if name == "pick_rejects_keywords_400":
            return self._json_resp(self._http("GET", "/api/v1/pick?keywords=hk"))
        if name == "pick_rejects_max_ms_400":
            return self._json_resp(self._http("GET", "/api/v1/pick?max_ms=200"))
        if name == "assign_rejects_max_ms_400":
            return self._json_resp(self._http("GET", "/api/v1/assign?max_ms=200&port=20001"))
        if name == "pick_unknown_port_409":
            return self._json_resp(self._http("GET", "/api/v1/pick?port=20099"))
        if name == "assign_unknown_port_409":
            return self._json_resp(self._http("GET", "/api/v1/assign?port=20099"))
        if name == "pick_no_entry_409":
            self.app.pool = NoEntryPool()
            return self._json_resp(self._http("GET", "/api/v1/pick"))
        if name == "listeners_bad_budget_400":
            return self._json_resp(self._http("GET", "/api/v1/listeners?budget=abc"))
        if name == "nodes_disable_missing_node_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/disable", {}))
        if name == "nodes_chain_missing_node_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/chain",
                                              {"via": "b"}))
        if name == "nodes_chain_bad_via_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/chain",
                                              {"node": "a", "via": 1}))
        if name == "nodes_chain_unknown_node_409":
            return self._json_resp(self._http("POST", "/api/v1/nodes/chain",
                                              {"node": "nope", "via": "b"}))
        if name == "nodes_test_bad_node_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/test",
                                              {"node": ""}))
        if name == "nodes_test_bad_nodes_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/test",
                                              {"nodes": "a"}))
        if name == "nodes_disable_body_not_object_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/disable", []))
        if name == "nodes_disable_bad_json_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/disable", "{"))
        if name == "nodes_disable_unknown_node_409":
            return self._json_resp(self._http("POST", "/api/v1/nodes/disable",
                                              {"node": "nope"}))
        if name == "settings_pool_error_409":
            return self._json_resp(self._http("POST", "/api/v1/settings", {"max_ms": 1}))
        if name == "settings_value_error_400":
            self.app.pool = ValueErrorPool()
            return self._json_resp(self._http("POST", "/api/v1/settings", {"keywords": "x"}))
        if name == "status_runtime_error_500":
            self.app.pool = ErrorPool()
            return self._json_resp(self._http("GET", "/api/v1/status"))
        if name == "reload_runtime_error_500":
            self.app.pool = ErrorPool()
            return self._json_resp(self._http("POST", "/api/v1/reload"))
        if name == "portentries_save_out_of_range_409":
            return self._json_resp(self._http("POST", "/api/v1/portentries/save", {
                "port": 18999, "mode": "random", "members": ["a"]}))
        if name == "chains_apply_missing_plans_400":
            return self._json_resp(self._http("POST", "/api/v1/chains/apply", {}))
        if name == "chains_probe_missing_target_400":
            return self._json_resp(self._http("POST", "/api/v1/chains/probe",
                                              {"transit": "b"}))
        if name == "chains_probe_missing_transit_400":
            return self._json_resp(self._http("POST", "/api/v1/chains/probe",
                                              {"target": "a"}))
        if name == "chains_probe_pool_error_409":
            return self._json_resp(self._http("POST", "/api/v1/chains/probe",
                                              {"target": "缺", "transit": "b"}))
        if name == "portentries_probe_unknown_409":
            return self._json_resp(self._http("POST", "/api/v1/portentries/probe",
                                              {"port": 20099}))
        if name == "portentries_probe_disabled_409":
            return self._json_resp(self._http("POST", "/api/v1/portentries/probe",
                                              {"port": 20001}))
        if name == "portentries_remove_unknown_409":
            return self._json_resp(self._http("POST", "/api/v1/portentries/remove",
                                              {"port": 20099}))
        if name == "portentries_toggle_unknown_409":
            return self._json_resp(self._http("POST", "/api/v1/portentries/toggle",
                                              {"port": 20099}))
        if name == "portentries_repair_unknown_409":
            return self._json_resp(self._http("POST", "/api/v1/portentries/repair",
                                              {"port": 20099}))
        if name == "zones_preview_threshold_out_of_range_409":
            return self._json_resp(self._http("POST", "/api/v1/zones/preview",
                                              {"threshold_ms": 49}))
        if name == "zones_preview_threshold_not_int_409":
            return self._json_resp(self._http("POST", "/api/v1/zones/preview",
                                              {"threshold_ms": "abc"}))
        if name == "sources_remove_unknown_409":
            return self._json_resp(self._http("POST", "/api/v1/sources/remove",
                                              {"id": "nope"}))
        if name == "sources_toggle_unknown_409":
            return self._json_resp(self._http("POST", "/api/v1/sources/toggle",
                                              {"id": "nope"}))
        if name == "sources_refresh_no_url_400":
            return self._json_resp(self._http("POST", "/api/v1/sources/refresh",
                                              {"id": "nope"}))
        if name == "sources_refresh_no_sources_400":
            self.app.pool = NoSourcesPool()
            return self._json_resp(self._http("POST", "/api/v1/sources/refresh", {}))
        if name == "sources_cron_invalid_400":
            return self._json_resp(self._http(
                "POST", "/api/v1/sources/cron",
                {"id": "s1", "cron": "61 * * * *"}))
        if name == "sources_cron_unknown_409":
            return self._json_resp(self._http(
                "POST", "/api/v1/sources/cron",
                {"id": "nope", "cron": "* * * * *"}))
        if name == "nodes_bulk_bad_type_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/bulk",
                                              {"nodes": "x"}))
        if name == "nodes_bulk_falsy_non_array_409":
            return self._json_resp(self._http("POST", "/api/v1/nodes/bulk",
                                              {"nodes": ""}))
        if name == "nodes_bulk_empty_409":
            return self._json_resp(self._http("POST", "/api/v1/nodes/bulk",
                                              {"nodes": []}))
        if name == "nodes_export_bad_type_400":
            return self._json_resp(self._http("POST", "/api/v1/nodes/export",
                                              {"nodes": "a"}))
        if name == "nodes_export_empty_409":
            return self._json_resp(self._http("POST", "/api/v1/nodes/export",
                                              {"nodes": []}))
        if name == "nodes_export_unknown_node_409":
            return self._json_resp(self._http("POST", "/api/v1/nodes/export",
                                              {"nodes": ["nope"]}))
        if name == "config_import_url_bad_scheme_400":
            return self._json_resp(self._http("POST", "/api/v1/config/import_url",
                                              {"url": "ftp://x"}))
        if name == "config_import_url_convert_failed_400":
            with mock.patch.object(urllib.request, "urlopen", _fake_urlopen_html), \
                    mock.patch.object(self.config, "subconverter", ""):
                return self._json_resp(self._http("POST", "/api/v1/config/import_url",
                                                  {"url": "https://sub.example.test/bad"}))
        if name == "config_import_path_missing_400":
            return self._json_resp(self._http("POST", "/api/v1/config/import_path",
                                              {"path": "/no/such.yaml"}))
        if name == "config_import_path_not_clash_400":
            return self._json_resp(self._http("POST", "/api/v1/config/import_path",
                                              {"path": os.path.join(self.root,
                                                                    "import-html.html")}))
        if name == "history_restore_missing_400":
            return self._json_resp(self._http("POST", "/api/v1/history/restore",
                                              {"file": "nope.yaml"}))
        if name == "unknown_get_route_404":
            return self._json_resp(self._http("GET", "/api/v1/nope"))
        if name == "unknown_post_route_404":
            return self._json_resp(self._http("POST", "/api/v1/nope"))
        if name == "non_api_unknown_404":
            return self._json_resp(self._http("GET", "/whatever"))
        if name == "non_api_post_404":
            return self._json_resp(self._http("POST", "/whatever"))
        if name == "api_auth_missing_401":
            return self._json_resp(self._http("GET", "/api/v1/status", token=None))
        if name == "api_auth_wrong_401":
            return self._json_resp(self._http("GET", "/api/v1/status", token="wrong"))
        if name == "auth_endpoint_wrong_token_401":
            return self._json_resp(self._http("GET", "/api/v1/auth", token="wrong"))
        if name == "local_merged_missing_url_400":
            return self._json_resp(self._http("GET", "/local-merged.yaml", token=None))
        if name == "local_merged_fetch_fail_502":
            with mock.patch.object(urllib.request, "urlopen", _fake_urlopen_fail):
                return self._json_resp(self._http(
                    "GET", "/local-merged.yaml?url=https://x.test/sub", token=None))
        if name == "local_merged_too_big_400":
            with mock.patch.object(urllib.request, "urlopen", _fake_urlopen_merged), \
                    mock.patch.object(self.config, "max_import_bytes", 5):
                return self._json_resp(self._http(
                    "GET", "/local-merged.yaml?url=https://x.test/sub", token=None))
        if name == "local_node_unavailable_409":
            self.app.pool = UnavailablePool()
            return self._json_resp(self._http("GET", "/local-node.yaml", token=None))
        self.fail("未知失败场景 %s" % name)

    def _json_resp(self, triple):
        status, _headers, raw = triple
        return status, self._json(raw)

    FAILURES = (
        "assign_rejects_max_ms_400",
        "assign_unknown_port_409",
        "api_auth_missing_401",
        "api_auth_wrong_401",
        "auth_endpoint_wrong_token_401",
        "chains_apply_missing_plans_400",
        "chains_probe_missing_target_400",
        "chains_probe_missing_transit_400",
        "chains_probe_pool_error_409",
        "config_import_path_missing_400",
        "config_import_path_not_clash_400",
        "config_import_url_bad_scheme_400",
        "config_import_url_convert_failed_400",
        "history_restore_missing_400",
        "listeners_bad_budget_400",
        "local_merged_fetch_fail_502",
        "local_merged_missing_url_400",
        "local_merged_too_big_400",
        "local_node_unavailable_409",
        "nodes_bulk_bad_type_400",
        "nodes_bulk_falsy_non_array_409",
        "nodes_bulk_empty_409",
        "nodes_chain_bad_via_400",
        "nodes_chain_missing_node_400",
        "nodes_chain_unknown_node_409",
        "nodes_disable_bad_json_400",
        "nodes_disable_body_not_object_400",
        "nodes_disable_missing_node_400",
        "nodes_disable_unknown_node_409",
        "nodes_export_bad_type_400",
        "nodes_export_empty_409",
        "nodes_export_unknown_node_409",
        "nodes_test_bad_node_400",
        "nodes_test_bad_nodes_400",
        "non_api_post_404",
        "non_api_unknown_404",
        "pick_no_entry_409",
        "pick_rejects_keywords_400",
        "pick_rejects_max_ms_400",
        "pick_unknown_port_409",
        "portentries_probe_disabled_409",
        "portentries_probe_unknown_409",
        "portentries_remove_unknown_409",
        "portentries_repair_unknown_409",
        "portentries_save_out_of_range_409",
        "portentries_toggle_unknown_409",
        "reload_runtime_error_500",
        "settings_pool_error_409",
        "settings_value_error_400",
        "sources_refresh_no_sources_400",
        "sources_refresh_no_url_400",
        "sources_cron_invalid_400",
        "sources_cron_unknown_409",
        "sources_remove_unknown_409",
        "sources_toggle_unknown_409",
        "status_runtime_error_500",
        "unknown_get_route_404",
        "unknown_post_route_404",
        "zones_preview_threshold_not_int_409",
        "zones_preview_threshold_out_of_range_409",
    )

    # ---- 公共/静态响应 ----
    def _invoke_public(self, key):
        if key == "GET /health":
            return self._http("GET", "/health", token=None)
        if key == "GET /":
            return self._http("GET", "/", token=None)
        if key == "GET /index.html":
            return self._http("GET", "/index.html", token=None)
        if key == "GET /local-node.yaml":
            return self._http("GET", "/local-node.yaml", token=None)
        if key == "GET /local-merged.yaml":
            with mock.patch.object(urllib.request, "urlopen", _fake_urlopen_merged):
                return self._http("GET", "/local-merged.yaml?url=https://sub.example.test/x",
                                  token=None)
        self.fail("未知公共路径 %s" % key)

    STATIC_FILES = (
        "/static/app.css",
        "/static/app.js",
        "/static/fonts/inter-latin.woff2",
        "/static/fonts/inter-latin.woff",
        "/static/icon.svg",
        "/static/logo.png",
    )
    STATIC_404 = (
        "/static/../server.py",
        "/static/%2e%2e/server.py",
        "/static/secret.txt",
        "/static/missing.css",
    )

    def _capture_snapshot(self):
        """按实际响应生成快照（仅在显式更新快照时使用）。"""
        snap = {"routes": {}, "failures": {}, "public": {}, "static": {}}
        for key in sorted(ROUTE_SPECS):
            self._reset_pool()
            status, headers, raw = self._invoke_route(key)
            snap["routes"][key] = {
                "status": status,
                "body": _shape(self._json(raw)),
            }
        for name in self.FAILURES:
            self._reset_pool()
            status, data = self._invoke_failure(name)
            snap["failures"][name] = {"status": status, "body": _shape(data)}
        for key in ("GET /health", "GET /", "GET /index.html",
                    "GET /local-node.yaml", "GET /local-merged.yaml"):
            self._reset_pool()
            status, headers, raw = self._invoke_public(key)
            entry = {"status": status, "content_type": headers.get("content-type")}
            if key == "GET /health":
                entry["body"] = _shape(self._json(raw))
            else:
                if key in ("GET /", "GET /index.html"):
                    entry["body_contains"] = "mihomo-pool"
                if key in ("GET /local-node.yaml", "GET /local-merged.yaml"):
                    entry["content_disposition"] = headers.get("content-disposition")
            snap["public"][key] = entry
        for path in self.STATIC_FILES:
            self._reset_pool()
            status, headers, raw = self._http("GET", path, token=None)
            snap["static"][path] = {
                "status": status,
                "content_type": headers.get("content-type"),
                "cache_control": headers.get("cache-control"),
            }
        # 404 路径统一记录错误体形状
        static_404 = {}
        for path in self.STATIC_404:
            self._reset_pool()
            status, headers, raw = self._http("GET", path, token=None)
            static_404[path] = {"status": status, "body": _shape(self._json(raw))}
        snap["static_404"] = static_404
        return snap

    def _load_snapshot(self):
        self.assertTrue(os.path.isfile(SNAPSHOT_PATH),
                        "缺少契约快照：%s" % SNAPSHOT_PATH)
        with open(SNAPSHOT_PATH, encoding="utf-8") as fh:
            return json.load(fh)

    # ---- 测试 ----
    def test_route_success_shapes_match_snapshot(self):
        snap = self._load_snapshot()
        expected = snap["routes"]
        self.assertEqual(set(ROUTE_SPECS), set(expected),
                         "快照路由清单与 ROUTE_SPECS 不一致")
        for key in sorted(expected):
            self._reset_pool()
            status, headers, raw = self._invoke_route(key)
            entry = expected[key]
            self.assertEqual(status, entry["status"], "%s 状态码与快照不一致" % key)
            body = self._json(raw)
            self.assertEqual(body.get("ok"), True, "%s 成功响应应含 ok:true" % key)
            assertion_shape(self, body, entry["body"], key)

    def test_geo_node_failures_is_a_map_of_readonly_reasons(self):
        # item 206 追加修复：/api/v1/nodes 与 /status 的 ipq_health.geo.node_failures
        # 是逐节点的失败原因只读字典（节点名 → 时刻/原因/尝试端点），不是数组也不是字符串。
        self._reset_pool()
        code, _, raw = self._http("GET", "/api/v1/nodes")
        self.assertEqual(code, 200)
        body = self._json(raw)
        faults = body["ipq_health"]["geo"]["node_failures"]
        self.assertIsInstance(faults, dict)
        entry = faults["a"]
        self.assertIsInstance(entry["ts"], (int, float))
        self.assertIsInstance(entry["age_s"], (int, float))
        self.assertIn("出口 IP 探测失败", entry["reason"])
        self.assertEqual([{"endpoint": "http://api.ipify.org", "error": "超时"}],
                         entry["tried"])
        self._reset_pool()
        code, _, raw = self._http("GET", "/api/v1/status")
        self.assertEqual(code, 200)
        st_faults = self._json(raw)["status"]["ipq_health"]["geo"]["node_failures"]
        self.assertEqual(set(faults), set(st_faults),
                         "status 与 nodes 带的是同一份逐节点失败视图")

    def test_failure_shapes_match_snapshot(self):
        snap = self._load_snapshot()
        expected = snap["failures"]
        self.assertEqual(set(self.FAILURES), set(expected),
                         "快照失败场景清单与测试清单不一致")
        for name in sorted(expected):
            self._reset_pool()
            status, data = self._invoke_failure(name)
            entry = expected[name]
            self.assertEqual(status, entry["status"], "%s 状态码与快照不一致" % name)
            assertion_shape(self, data, entry["body"], "failure:%s" % name)

    def test_public_and_static_snapshot(self):
        snap = self._load_snapshot()
        for key, entry in sorted(snap["public"].items()):
            self._reset_pool()
            status, headers, raw = self._invoke_public(key)
            self.assertEqual(status, entry["status"], key)
            self.assertEqual(headers.get("content-type"), entry["content_type"], key)
            if "body" in entry:
                assertion_shape(self, self._json(raw), entry["body"], "public:%s" % key)
            if "body_contains" in entry:
                self.assertIn(entry["body_contains"], raw.decode("utf-8"), key)
            if "content_disposition" in entry:
                self.assertEqual(headers.get("content-disposition"),
                                 entry["content_disposition"], key)
        for path, entry in sorted(snap["static"].items()):
            self._reset_pool()
            status, headers, raw = self._http("GET", path, token=None)
            self.assertEqual(status, entry["status"], path)
            self.assertEqual(headers.get("content-type"), entry["content_type"], path)
            self.assertEqual(headers.get("cache-control"), entry["cache_control"], path)
        for path, entry in sorted(snap["static_404"].items()):
            self._reset_pool()
            status, headers, raw = self._http("GET", path, token=None)
            self.assertEqual(status, entry["status"], path)
            assertion_shape(self, self._json(raw), entry["body"], "static404:%s" % path)

    def test_auth_boundary_empty_token_allows_everything(self):
        with mock.patch.object(self.config, "token", ""):
            for key in ("GET /api/v1/auth", "POST /api/v1/settings"):
                self._reset_pool()
                status, _headers, _raw = self._invoke_route(key)
                self.assertEqual(status, 200, "%s 空 token 应放行" % key)
            status, headers, raw = self._http(
                "GET", "/api/v1/auth", token=None)
            self.assertEqual(status, 200)
            data = self._json(raw)
            self.assertFalse(data["auth_required"])
            self.assertFalse(data["required"])
            self.assertTrue(data["weak"])

    def test_auth_boundary_all_api_routes_require_token(self):
        # 设置 token 后：全部 /api/*（含 /api/v1/auth）缺 token / 错 token 都是 401。
        for key in sorted(ROUTE_SPECS):
            method, path, body, _patch = ROUTE_SPECS[key]
            method = method.upper()
            for token in (None, "wrong"):
                self._reset_pool()
                status, _headers, raw = self._http(
                    method, path, None,
                    token=token)
                self.assertEqual(status, 401, "%s 无/错 token 应 401" % key)
                body_json = self._json(raw)
                self.assertEqual(body_json.get("ok"), False)
                self.assertIsInstance(body_json.get("error"), str)

    def test_auth_boundary_token_variants_and_public_paths(self):
        self._reset_pool()
        status, _h, raw = self._http(
            "GET", "/api/v1/status", token=None,
            headers={"Authorization": "Bearer testtoken"})
        self.assertEqual(status, 200, raw[:200])
        status, _h, _raw = self._http(
            "GET", "/api/v1/status?token=testtoken", token=None)
        self.assertEqual(status, 200)
        status, _h, raw = self._http("GET", "/api/v1/auth")
        self.assertEqual(status, 200)
        auth = self._json(raw)
        self.assertTrue(auth["required"])
        self.assertFalse(auth["weak"])
        # 登录前公开边界：带 token 设置时无 token 也能取。
        for key in ("GET /health", "GET /", "GET /index.html",
                    "GET /local-node.yaml", "GET /local-merged.yaml"):
            self._reset_pool()
            status, _headers, _raw = self._invoke_public(key)
            self.assertEqual(status, 200, "%s 应公开" % key)
        self._reset_pool()
        status, _headers, _raw = self._http("GET", "/static/app.css", token=None)
        self.assertEqual(status, 200)

    def test_pick_conflict_never_hands_out_proxy_url(self):
        self._reset_pool()
        self.app.pool = NoEntryPool()
        status, headers, raw = self._http("GET", "/api/v1/pick")
        self.assertEqual(status, 409)
        data = self._json(raw)
        self.assertNotIn("proxy_url", data)
        self.assertEqual(data.get("ok"), False)

    def test_public_boundaries_are_served_before_auth(self):
        # /local-node.yaml 与 /local-merged.yaml 是既有客户端下载边界，不因 token 改变。
        with mock.patch.object(self.config, "token", "testtoken"):
            self._reset_pool()
            status, headers, raw = self._http("GET", "/local-node.yaml", token=None)
            self.assertEqual(status, 200)
            self.assertIn("attachment", headers.get("content-disposition", ""))
            status, headers, raw = self._http("GET", "/health", token=None)
            self.assertEqual(status, 200)
            self.assertTrue(self._json(raw)["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
