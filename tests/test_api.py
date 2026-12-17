import contextlib
import http.client
import inspect
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import quote

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import mihomo_mgr as m
import portpool
from mihomo_pool.adapters.probe.public_ip import PublicIpProbe
from mihomo_pool.adapters.web import views
from mihomo_pool.adapters.web.handler import make_handler
from mihomo_pool.runtime import version as version_mod
from tests.webfixture import make_app, make_config


class FakePool:
    runtime_ok = True
    last_error = ""
    node_list = ["a", "b"]
    source_meta = {"name": "s.yaml", "size": 3, "sha256": "x", "imported_at": "t"}
    port_range = (20000, 20999)
    # 写盘回执：默认成功；用例按动作改成「只在内存」来钉路由有没有把字段带出去。
    port_entry_saved = True
    port_entry_write = None
    source_saved = True
    source_write = None
    source_file_removed = True

    def status(self):
        return {"runtime_ok": True, "node_count": 2,
                "settings": dict(m.DEFAULT_SETTINGS), "mihomo_version": "1.0",
                "cache_fresh": 2, "port_entries": 1,
                "port_range": {"first": 20000, "last": 20999, "source": "default"},
                "state_write": {"failures": 0, "last": None},
                # 这次进程的起点（item 140）：路由必须原样带出去，不许吞掉。
                "process": {"started_ts": 1700000000.0, "started_age_s": 30}}

    nodes_kwargs = {}

    # /api/v1/config 的历史版本列表与目录用量：路由必须整份交给 Pool，
    # 不许在 server.py 里再 listdir 算一遍（两个地方算就会各说各的）。
    history_limit_seen = None

    def history_payload(self, limit=50):
        FakePool.history_limit_seen = limit
        return {
            "files": [{"file": "20240101-000000-sub.yaml", "size": 12}],
            "usage": {"path": "configs/history", "count": 1, "bytes": 12,
                      "bytes_text": "12 B", "oldest_ts": None, "oldest_age_s": None,
                      "oldest_age_text": "", "oldest_file": None,
                      "max_files": 50, "max_bytes": 0, "max_bytes_text": "",
                      "list_limit": limit, "last_prune": None, "error": ""},
        }

    def nodes_view(self, keywords="", dedupe=True):
        FakePool.nodes_kwargs = {"keywords": keywords, "dedupe": dedupe}
        return [{"name": n, "type": "ss", "delay_ms": 100, "match": True} for n in self.node_list]

    # 出口 IP / 纯度这条路的健康证据（item 115）：假池子照真实现的字段给，
    # 路由把它转没转出去才验得出来（面板节点页那句话与行里的覆盖度就靠它）。
    def ipq_health_view(self):
        return {
            "enabled": True,
            "last_run_ts": 1700000000.0, "last_run_age_s": 30,
            "last_ok_ts": None, "last_ok_age_s": None,
            "failures": 1,
            "last_fail": {"ts": 1700000000.0, "age_s": 30,
                          "reason": "ip-api 批量失败：超时", "source": "ip-api"},
            "last_status": "fail", "last_run": {"probed": 2, "quality_updated": False},
            "last_skip": None, "skipped_budget": 1, "skipped_cap": 0,
            "sources": {name: {"ok": None, "asked": 0, "answered": 0,
                               "failed": 0, "reason": ""}
                        for name in m.IPQ_SOURCES},
            "has_data": False, "quality_records": 0, "auto_test_s": 300,
            "budget_s": m.IPQ_BUDGET_S, "max_ips": m.IPQ_MAX_IPS, "ttl_s": m.IPQ_TTL,
            "ip_ttl_s": m.NODE_IP_TTL, "geo_enabled": True,
            "geo": {
                "enabled": True,
                "last_run_ts": 1700000000.0, "last_run_age_s": 30,
                "last_ok_ts": None, "last_ok_age_s": None,
                "failures": 1,
                "last_fail": {"ts": 1700000000.0, "age_s": 30,
                              "reason": "ip-api 批量失败：超时",
                              "source": "ip-api"},
                "last_status": "fail",
                "last_run": {"probed": 2, "quality_updated": False},
                "last_skip": None, "skipped_budget": 1, "skipped_cap": 0,
                "has_data": False, "records": 0,
                "ttl_s": m.IPQ_TTL, "ip_ttl_s": m.NODE_IP_TTL,
                "node_failures": {},
            },
        }

    # 节点表这批延迟是什么时候的：新接口字段，假池子也要如实给（用不到就给不知道）。
    delays_ts = None
    delays_age_s = None

    def delays_stamp(self):
        return {"delays_ts": FakePool.delays_ts, "delays_age_s": FakePool.delays_age_s}

    def port_entries_view(self):
        return {
            "range": {"first": 20000, "last": 20999, "source": "default"},
            "entries": [{
                "port": 20001, "name": "香港池", "mode": "random",
                "members": ["a", "b"], "users": {}, "via": "", "note": "",
                "enabled": True, "group": "POOL-20001", "members_active": ["a", "b"],
                "dropped_members": [], "skip_reason": "", "alive": 2,
                "listener_ok": True, "now": "", "credentials": [],
            }],
            "skipped": [],
            "zones": [{"code": "JP", "label": "日本", "members": 2, "total": 3,
                       "threshold_ms": 1000, "port": 20002, "active": True}],
            "zone_enabled": True,
            "zone_threshold_ms": 1000,
        }

    def zones_view(self):
        return {
            "enabled": True,
            "threshold_ms": 1000,
            "bindings": {"JP": 20002},
            "zones": [{"code": "JP", "label": "日本", "members": 2, "total": 3,
                       "threshold_ms": 1000, "port": 20002, "active": True}],
        }

    listeners_kwargs = {}

    def listeners_view(self, budget=None):
        # 只记下路由到底传了什么：预算的解析/夹紧是 Pool 的事（越界夹紧要能被
        # 单独钉住），路由这里只该「空就是 None，给了就原样往下传」。
        FakePool.listeners_kwargs = {"budget": budget}
        return {
            "checked_at": 1765000000,
            "budget_s": 2.0,
            "range": {"first": 20000, "last": 20999, "source": "default"},
            "count": 1,
            "listeners": [{"port": 20001, "state": "ok", "note": ""}],
            "problems": [],
            "unchecked": [],
            "skipped": [],
        }

    zones_synced = 0
    preview_calls = []

    def preview_country_zones(self, threshold_ms=None):
        # 阈值校验走真实实现：路由用例要钉的是「越界就 409、文案跟设置页同一族」，
        # 在 FakePool 里另写一套校验等于把要验的东西换掉了。
        threshold = (1000 if threshold_ms in (None, "")
                     else m.Pool._parse_zone_threshold(threshold_ms))
        codes = ["HK", "JP"] if threshold < 1000 else ["JP"]
        FakePool.preview_calls.append(threshold)
        return {"enabled": True, "threshold_ms": threshold,
                "zones": [{"code": c, "label": c, "members": 1, "total": 2,
                           "port": 20000 + i} for i, c in enumerate(codes)],
                "entries": len(codes),
                "ports": {c: 20000 + i for i, c in enumerate(codes)}}

    def sync_country_zones(self):
        FakePool.zones_synced += 1
        return {"ok": True, "enabled": True, "zones": 1, "threshold_ms": 1000,
                "removed": [], "ports": {"JP": 20002},
                "applied": {"applied": False}}

    def save_port_entry(self, patch):
        port = int(patch.get("port") or 0)
        if not 20000 <= port <= 20999:
            raise m.PoolError("端口 %d 不在允许范围 20000-20999 内" % port)
        return {"entry": {"port": port, "mode": patch.get("mode") or "random"},
                "applied": {"applied": False},
                "saved": FakePool.port_entry_saved,
                "write": FakePool.port_entry_write}

    def remove_port_entry(self, port):
        if int(port) != 20001:
            raise m.PoolError("没有端口 %s 的条目" % port)
        return {"removed": 20001, "applied": {"applied": False}}

    def toggle_port_entry(self, port, enabled):
        if int(port) != 20001:
            raise m.PoolError("没有端口 %s 的条目" % port)
        return {"port": 20001, "enabled": bool(enabled), "applied": {"applied": False}}

    repair_kwargs = {}

    def repair_port_entry(self, port):
        # 显式重挑（item 152）：路由只负责把端口交给 Pool、把回执原样带出去。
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

    probe_kwargs = {}

    def probe_chain(self, target, transit):
        # item 162：路由用例只验「目标/中转原样交给 Pool、回执原样带出去」；
        # 临时配置、路径来源、清理这些行为在 test_mgr.TestChainProbe 里验。
        FakePool.probe_kwargs = {"target": target, "transit": transit}
        if str(target or "") == "缺":
            raise m.PoolError("目标没有测速值：缺 还没有任何测速结果")
        return {
            "reachable": True, "status": "ok",
            "target": target, "transit": transit,
            "latency_ms": 123, "target_delay_ms": 200, "target_state": "ok",
            "transit_delay_ms": 80, "transit_slow": False,
            "path": [target, transit], "path_source": "kernel", "path_note": "",
            "kernel_dialer": transit, "reason": "", "detail": "",
            "test_url": "https://probe.test/204", "timeout_ms": 3000, "max_s": 25,
            "started_ts": 1765000000.0, "probed_at": 1765000001.0, "elapsed_ms": 1000,
            "temp": {"name": "POOL-PROBE-test", "written": True, "loaded": True,
                     "removed": True, "restore_ok": True, "restore_error": "",
                     "note": "临时建了 POOL-PROBE-test；已删除临时配置；已重载回原配置"},
        }

    pick_kwargs = {}

    def pick(self, key=None, port=None):
        # 记下路由真正传了什么：v2 起 pick 只接受 key/port，keywords/max_ms 连
        # 转发都不该发生（路由层就 400 了），这条断言把「悄悄透传」钉住。
        FakePool.pick_kwargs = {"key": key, "port": port}
        port = int(port) if port not in (None, "") else None
        if port not in (None, 20001):
            raise m.PoolError("没有端口 %s 的条目" % port)
        if key == "acc":
            return {"node": "b", "port": 20001, "user": "acc", "password": "pw-1",
                    "mode": "sticky", "sticky": True}
        return {"node": "a", "port": 20001, "user": "", "password": "",
                "mode": "random", "sticky": False}

    refresh_nodes_kwargs = None

    def refresh_delays(self, nodes=None):
        FakePool.refresh_nodes_kwargs = nodes
        if nodes:
            out = m.DelayRefresh({n: 123 for n in nodes})
            out.ipq = None
            out.chains = {n: {"node": n, "via": "b", "delay_ms": 123,
                              "status": "ok", "error": "",
                              "path": [n, "b"], "path_source": "kernel",
                              "measured_ts": 1700000000.0} for n in nodes}
            return out
        return {"a": 100}

    # 测速回执的两个口径由服务端给：count 是「有键的节点数」（含超时），measured/usable
    # 才是面板能拿来说话的两个数。假池子照真实现的样子给，路由把哪些字段转出去才验得出来。
    counts = {"total": 2, "measured": 1, "usable": 1, "max_ms": 500,
              "delays_ts": None, "delays_age_s": None}

    def last_test_counts(self, names=None):
        if names is not None:
            return dict(FakePool.counts, total=len(list(names)))
        return dict(FakePool.counts)

    def update_settings(self, patch):
        raise m.PoolError("max_ms 需在 50-10000 之间")

    report = {"settings": dict(m.DEFAULT_SETTINGS), "zone_sync": None}

    settings_saved = True
    settings_write = None

    def update_settings_with_report(self, patch):
        if "max_ms" in patch:
            raise m.PoolError("max_ms 需在 50-10000 之间")
        return {"settings": dict(FakePool.report["settings"]),
                "zone_sync": FakePool.report.get("zone_sync"),
                "saved": FakePool.settings_saved,
                "write": FakePool.settings_write}

    def reload(self):
        return {"nodes": 2, "port_entries": 1, "skipped_entries": []}

    def set_node_disabled(self, name, disabled):
        if name not in self.node_list:
            raise m.PoolError("未知节点: %s" % name)
        self.disabled = (name, disabled)
        return bool(disabled)

    disable_report = {"saved": True, "write": None}

    def set_node_disabled_with_report(self, name, disabled):
        self.set_node_disabled(name, disabled)
        return {"disabled": bool(disabled), **FakePool.disable_report}

    chain_kwargs = None

    def set_node_chain(self, node, via):
        FakePool.chain_kwargs = {"node": node, "via": via}
        if node not in self.node_list:
            raise m.PoolError("目标节点不在当前池里: %s" % node)
        if via and via not in self.node_list:
            raise m.PoolError("中转节点不在当前池里: %s" % via)
        if via and via == node:
            raise ValueError("目标和中转不能是同一个节点")
        info = {"node": node, "via": via,
                "path": ([node, via] if via else []),
                "configured_path": ([node, via] if via else []),
                "effective": bool(via),
                "status": "untested" if via else "untested",
                "error": "", "delay_ms": None, "chain_delay_ms": None,
                "path_source": "", "measured_ts": None,
                "hops": 1 if via else 0}
        return {"node": node, "via": via, "cleared": not bool(via),
                "chain": info if via else None,
                "chains": {"configured": 1 if via else 0,
                           "effective": 1 if via else 0,
                           "broken": 0,
                           "chains": [info] if via else []},
                "saved": True, "write": None, "reload": self.reload()}

    def import_source(self, data, name="upload.yaml"):
        if b"broken" in data:
            raise m.ConfigError("YAML 解析失败")
        return self.source_meta

    # /api/v1/config 与 status.source 读同一份视图（item 117）：同一个数不在两处各算。
    def source_meta_view(self):
        return self.source_meta

    sources = []

    def add_source(self, data, name="upload.yaml", url="", source_id=None, merge=True,
                   cron=None):
        if b"broken" in data:
            raise m.ConfigError("YAML 解析失败")
        source = dict(self.source_meta)
        if cron:
            source["cron"] = m.normalize_cron(cron)
            source["next_run"] = m.cron_next_run(source["cron"], m.time.time())
        return {"source": source, "action": "added"}

    def set_source_cron(self, source_id, cron):
        targets = [s for s in self.sources if s.get("id") == source_id]
        if not targets:
            raise m.PoolError("来源不存在: %s" % source_id)
        src = targets[0]
        if not src.get("url"):
            raise m.PoolError("只有 URL 订阅来源支持定时刷新（本地文件/粘贴来源请手动导入）")
        norm = m.normalize_cron(cron)
        next_run = m.cron_next_run(norm, m.time.time()) if norm else None
        src["cron"] = norm
        src["next_run"] = next_run
        view = {
            "cron": norm, "next_run": src["next_run"],
            "next_run_at": m._epoch_text(src["next_run"]),
            "last_attempt": None, "last_attempt_at": None,
            "last_run": None, "last_run_at": None,
            "last_status": "never", "last_error": "", "last_diff": None,
        }
        return {"source": dict(src, **view), "cron": view["cron"],
                "next_run": view["next_run"],
                "next_run_at": view["next_run_at"],
                "saved": True, "write": None}

    def refresh_url_sources(self, source_id=None, trigger="manual", fetcher=None,
                            **kwargs):
        targets = [s for s in self.sources if s.get("url")]
        if source_id:
            targets = [s for s in targets if s.get("id") == source_id]
            if not targets:
                raise ValueError("该来源没有订阅地址，无法刷新")
        if not targets:
            raise ValueError("没有带订阅地址的来源")
        src = targets[0]
        raw = fetcher(src["url"])
        data = raw.get("data") if isinstance(raw, dict) else raw
        res = self.add_source(data, src.get("name") or "subscription.yaml",
                              url=src["url"], source_id=src.get("id"))
        source = res["source"]
        schedule = {
            "cron": source.get("cron", ""),
            "next_run": source.get("next_run"),
            "next_run_at": m._epoch_text(source.get("next_run")),
            "last_attempt": 1700000000.0,
            "last_attempt_at": "2023-11-14 22:13:20",
            "last_run": 1700000000.0,
            "last_run_at": "2023-11-14 22:13:20",
            "last_status": "ok",
            "last_error": "",
            "last_diff": {"added_count": 0, "removed_count": 0,
                          "unchanged_count": 2,
                          "analysis": {"requested": 0, "analyzed": 0,
                                       "failed": 0, "status": "none",
                                       "reason": "", "skipped_budget": 0,
                                       "skipped_cap": 0}},
        }
        diff = {
            "added": [], "removed": [], "unchanged": 2,
            "added_count": 0, "removed_count": 0, "unchanged_count": 2,
            "analysis": {"requested": 0, "analyzed": 0, "failed": 0,
                         "status": "none", "reason": "",
                         "skipped_budget": 0, "skipped_cap": 0},
        }
        one = dict(schedule, id=str(src.get("id")), ok=True,
                   nodes=source.get("nodes", 2),
                   action=res.get("action", "added"),
                   saved=res.get("saved", True), write=res.get("write"),
                   convert=None, same_content=False, diff=diff)
        return {"ok": True, "results": [one], "reload": self.reload(),
                "saved": True, "write": None, "diff": diff,
                "trigger": trigger}

    def probe_port_entry(self, port, timeout_s=12, user=None, password=None):
        if int(port) == 20099:
            raise m.PoolError("没有端口 %d 的条目" % int(port))
        if int(port) == 20001:
            raise m.PoolError("端口 %d 的条目已停用" % int(port))
        res = {"ok": True, "port": int(port), "ip": "1.2.3.4", "ms": 12, "mode": "random"}
        if user is not None:
            res["user"] = str(user)
        return res

    # 来源页两个数也是某一轮测速的结果：视图连同「这批数字是哪一刻的」一起给。
    delays_stamp_for_sources = {"ts": None, "age_s": None}

    def sources_view(self):
        return {"sources": list(self.sources),
                "delays_ts": FakePool.delays_stamp_for_sources["ts"],
                "delays_age_s": FakePool.delays_stamp_for_sources["age_s"]}

    def remove_source(self, source_id):
        if source_id != "s1":
            raise m.PoolError("来源不存在: %s" % source_id)
        return {"removed": source_id, "remaining": 0,
                "saved": FakePool.source_saved, "write": FakePool.source_write,
                "file_removed": FakePool.source_file_removed,
                "file_reason": None, "file_consequence": None}

    def set_source_enabled(self, source_id, enabled):
        if source_id != "s1":
            raise m.PoolError("来源不存在: %s" % source_id)
        return {"source": {"id": source_id, "enabled": enabled}}

    def set_nodes_disabled(self, names, disabled):
        if not names:
            raise m.PoolError("至少选择一个节点")
        return {"changed": len(names), "disabled": bool(disabled)}

    def export_config(self, names, filename=""):
        if not names:
            raise m.PoolError("至少选择一个节点")
        if "nope" in names:
            raise m.PoolError("源配置里没有这些节点: nope")
        safe = (filename or "mihomo-pool-export").strip() or "mihomo-pool-export"
        if not safe.endswith((".yaml", ".yml")):
            safe += ".yaml"
        return {"filename": safe, "content": "proxies: []\n", "count": len(names)}


class _AnsweringPort:
    """在端口池挑的口上冒充应答者（真 socket，真的回话）。

    「端口被占」只 bind 不 accept 是判不出「是谁在应答」的（``listener_answer``
    会超时判成 ``unknown``），要分得清 foreign 就必须真回一句。
    """

    def __init__(self, reply, port=None, sock=None):
        # sock 给了就用调用方已经 bind+listen 的那个（占口和用口之间没有窗口）；
        # 没给就自己从端口池拿一个。
        if sock is None:
            self.sock, self.port = portpool.bind("127.0.0.1", port)
        else:
            self.sock, self.port = sock, sock.getsockname()[1]
        self.reply = reply
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(1.0)
                conn.recv(64)
                conn.sendall(self.reply)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class TestApi(unittest.TestCase):
    httpd = None
    port = None
    token_backup = None

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        shutil.copy2(os.path.join(ROOT_DIR, "index.html"), cls._tmp.name)
        shutil.copytree(os.path.join(ROOT_DIR, "static"),
                        os.path.join(cls._tmp.name, "static"))
        cls.config = make_config(cls._tmp.name, token="testtoken")
        cls.app = make_app(FakePool(), cls.config, log=lambda s: None)
        cls.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(cls.app, cls.config))
        cls.port = cls.httpd.server_address[1]
        cls._thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._thread.join(timeout=5)
        cls._tmp.cleanup()

    def req(self, path, method="GET", body=None, headers=None, token="testtoken"):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        data = body.encode() if isinstance(body, str) else body
        req = urllib.request.Request(url, data=data, method=method)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        if token:
            req.add_header("X-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_health_open_without_token(self):
        code, data = self.req("/health", token=None)
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])

    def test_health_reports_core_death(self):
        # /health 是监控的判断依据：内核退出后必须回 runtime_ok=false，
        # 不能只重复上次 reload 的结果。
        class DeadPool(FakePool):
            def runtime_healthy(self):
                return False

        old_pool, self.app.pool = self.app.pool, DeadPool()
        try:
            code, data = self.req("/health", token=None)
        finally:
            self.app.pool = old_pool
        self.assertEqual(code, 200)
        self.assertFalse(data["runtime_ok"])

    def test_auth_accepts_correct_token(self):
        # 面板登录门禁靠这个端点：对了才放行，错了要明确 401。
        code, data = self.req("/api/v1/auth")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["auth_required"])

    def test_auth_rejects_wrong_token(self):
        code, data = self.req("/api/v1/auth", token="wrong")
        self.assertEqual(code, 401)
        self.assertFalse(data["ok"])

    def test_auth_rejects_missing_token(self):
        code, data = self.req("/api/v1/auth", token=None)
        self.assertEqual(code, 401)

    def test_nodes_dedupe_defaults_on_and_can_be_turned_off(self):
        # 默认视图按出口 IP 合并；面板关掉开关时走 dedupe=0 拿逐节点视图。
        code, data = self.req("/api/v1/nodes")
        self.assertEqual(code, 200)
        self.assertEqual(FakePool.nodes_kwargs, {"keywords": "", "dedupe": True})
        self.assertEqual(len(data["nodes"]), 2)

        code, _ = self.req("/api/v1/nodes?dedupe=0")
        self.assertEqual(code, 200)
        self.assertEqual(FakePool.nodes_kwargs, {"keywords": "", "dedupe": False})

    def test_nodes_payload_says_what_time_its_numbers_are_from(self):
        # 节点页每个数都属于某一刻：延迟来自某一轮测速（envelope 里的时间），出口 IP 与
        # 纯度各自探测（行里的两个年龄）。两套缓存的复用窗口由服务端给，别让面板猜。
        FakePool.delays_age_s = 180
        try:
            code, data = self.req("/api/v1/nodes")
        finally:
            FakePool.delays_age_s = None
        self.assertEqual(code, 200)
        self.assertEqual(data["delays_age_s"], 180)
        self.assertIsNone(data["delays_ts"], "假池子没给时点：界面上就只剩年龄，不能编时刻")
        self.assertIsInstance(data["ip_ttl_s"], int)
        self.assertIsInstance(data["ipq_ttl_s"], int)
        self.assertGreaterEqual(data["ip_ttl_s"], 1, "复用窗口要是个真窗口")
        self.assertGreaterEqual(data["ipq_ttl_s"], data["ip_ttl_s"],
                                "IP 情报的复用窗口比出口 IP 更长（48h vs 6h），别写反")
        # 纯度这一栏的健康证据跟着这张表一起走（item 115）：节点页那句话与行里的
        # 「几个源算的」必须出自同一份回执，不许面板另外去猜。
        health = data["ipq_health"]
        self.assertEqual(["ip-api", "ipapi.is", "proxycheck", "stopforumspam"],
                         list(health["sources"]))
        self.assertEqual(1, health["failures"])
        self.assertEqual("ip-api", health["last_fail"]["source"])
        self.assertEqual(1, health["skipped_budget"])
        self.assertIsNone(health["last_ok_ts"], "没全绿过就是 null，不是 0")

        code, _ = self.req("/api/v1/nodes?keywords=hk&dedupe=1")
        self.assertEqual(code, 200)
        self.assertEqual(FakePool.nodes_kwargs, {"keywords": "hk", "dedupe": True})

    def test_sources_payload_says_what_time_its_numbers_are_from(self):
        # 来源页的「测出延迟 / 门限内可用」与节点页同一份测速：两页对着看时，时刻必须
        # 由服务端连数字一起给，面板不许按下发时刻现算。
        FakePool.delays_stamp_for_sources = {"ts": 1_700_000_000, "age_s": 7200}
        try:
            code, data = self.req("/api/v1/sources")
        finally:
            FakePool.delays_stamp_for_sources = {"ts": None, "age_s": None}
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertIsInstance(data["sources"], list, "envelope 里 sources 仍是列表")
        self.assertEqual(data["delays_age_s"], 7200)
        self.assertEqual(data["delays_ts"], 1_700_000_000)

        # 给不出时刻时是 null，不是 0（0 会被面板读成「刚测的」）。
        code, data = self.req("/api/v1/sources")
        self.assertEqual(code, 200)
        self.assertIsNone(data["delays_age_s"])
        self.assertIsNone(data["delays_ts"])

    def test_sources_refresh_route_and_view_keep_per_source_diff_analysis(self):
        # 用真实 Pool 走 /api/v1/sources/refresh + /api/v1/sources：
        # 两个来源同批各新增 1 个节点，每来源 last_diff.analysis 只统计自身新增，
        # 顶层聚合为各来源之和，来源视图与回执一致。
        p = self._restore_test_pool()
        p.settings["ipq_enabled"] = 0
        p.add_source(self._restore_test_cfg("a-keep", prefix="a"), "a.yaml",
                     url="https://sub.example/a")
        p.rebuild_source()
        p.reload()
        p.add_source(self._restore_test_cfg("b-keep", prefix="b"), "b.yaml",
                     url="https://sub.example/b")
        p.rebuild_source()
        p.reload()
        src_a, src_b = p.sources[0], p.sources[1]
        p._exit_ip_via_probe = lambda node: {
            "a-new": "1.1.1.1", "b-new": "2.2.2.2"}.get(node)

        def fake_batch(ips):
            return ({ip: {"query": ip, "country": "US", "city": "LA",
                          "lat": 34.0, "lon": -118.0, "isp": "x",
                          "as": "AS1"} for ip in ips}, None)

        p._ipq_query = fake_batch
        updates = {
            "https://sub.example/a":
                self._restore_test_cfg("a-keep", "a-new", prefix="a"),
            "https://sub.example/b":
                self._restore_test_cfg("b-keep", "b-new", prefix="b"),
        }
        with mock.patch.object(self.app, "pool", p), \
                mock.patch.object(self.config, "root", p.root), \
                mock.patch.object(self.app, "fetch_source",
                                  side_effect=lambda url: {
                                      "data": updates[url], "convert": None}):
            code, data = self.req("/api/v1/sources/refresh", "POST",
                                  json.dumps({}))
            self.assertEqual(200, code, data)
            self.assertTrue(data["ok"], data)
            self.assertEqual(2, data["diff"]["analysis"]["requested"])
            self.assertEqual(2, data["diff"]["analysis"]["analyzed"])
            by_id = {r["id"]: r for r in data["results"]}
            self.assertEqual(
                1, by_id[src_a["id"]]["diff"]["analysis"]["requested"])
            self.assertEqual(
                1, by_id[src_a["id"]]["diff"]["analysis"]["analyzed"])
            self.assertEqual(
                1, by_id[src_b["id"]]["diff"]["analysis"]["requested"])
            self.assertEqual(
                1, by_id[src_b["id"]]["diff"]["analysis"]["analyzed"])
            code, view = self.req("/api/v1/sources")
        self.assertEqual(200, code, view)
        rows = {r["id"]: r for r in view["sources"]}
        self.assertEqual(
            1, rows[src_a["id"]]["last_diff"]["analysis"]["requested"])
        self.assertEqual(
            1, rows[src_b["id"]]["last_diff"]["analysis"]["requested"])
        self.assertEqual(4, view["runtime_node_count"])
        self.assertEqual(4, view["merged_total"])
        self.assertEqual(0, view["count_diff"])

    def test_api_requires_token(self):
        code, _ = self.req("/api/v1/status", token=None)
        self.assertEqual(code, 401)
        code, _ = self.req("/api/v1/status", token="wrong")
        self.assertEqual(code, 401)

    def test_auth_variants(self):
        code, _ = self.req("/api/v1/status")
        self.assertEqual(code, 200)
        code, _ = self.req("/api/v1/status", headers={"Authorization": "Bearer testtoken"}, token=None)
        self.assertEqual(code, 200)
        code, _ = self.req("/api/v1/status?token=testtoken", token=None)
        self.assertEqual(code, 200)

    def test_status_reports_panel_version(self):
        # The header shows the mihomo *core* version, which is the same across
        # different panel builds; panel_version identifies the panel itself.
        code, data = self.req("/api/v1/status")
        self.assertEqual(code, 200)
        pv = data["status"]["panel_version"]
        self.assertIn("commit", pv)
        self.assertIn("date", pv)
        self.assertIn("source", pv)
        # image = 仓库 Dockerfile 建的镜像（容器里没有 .git，只能靠构建期塞进来的 sha）
        self.assertIn(pv["source"], ("git", "mtime", "image"))
        # Either a git sha or an mtime date must be present, never both empty.
        self.assertTrue(pv["commit"] or pv["date"])

    def test_pick_returns_proxy_url(self):
        code, data = self.req("/api/v1/pick")
        self.assertEqual(code, 200)
        self.assertEqual(data["node"], "a")
        self.assertFalse(data["sticky"])
        self.assertEqual(data["port"], 20001)
        self.assertTrue(data["proxy_url"].endswith(":20001"))
        # 路由不再把 keywords/max_ms 往 pick() 里塞（v2 起按条目成员选）。
        self.assertEqual(FakePool.pick_kwargs, {"key": None, "port": None})

    def test_pick_rejects_legacy_keywords(self):
        # v1 的 keywords 参数在 v2 没有语义。静默忽略会让调用方以为筛选生效了，
        # 所以路由层明确 400，并在错误里指路 /api/v1/nodes。
        FakePool.pick_kwargs = {}
        code, data = self.req("/api/v1/pick?keywords=" + quote("香港"))
        self.assertEqual(code, 400)
        self.assertIn("keywords", data["error"])
        self.assertIn("/api/v1/nodes", data["error"])
        self.assertEqual(FakePool.pick_kwargs, {}, "拒绝后不该调用 pick()")

    def test_pick_rejects_legacy_max_ms(self):
        code, data = self.req("/api/v1/pick?max_ms=200")
        self.assertEqual(code, 400)
        self.assertIn("max_ms", data["error"])

    def test_assign_alias_rejects_legacy_params_too(self):
        # /api/v1/assign 是 pick 的兼容旧名，参数口径必须完全一样。
        code, data = self.req("/api/v1/assign?max_ms=200&port=20001")
        self.assertEqual(code, 400)
        self.assertIn("max_ms", data["error"])
        code, data = self.req("/api/v1/assign?port=20001")
        self.assertEqual(code, 200)

    def test_pick_without_any_entry_maps_409(self):
        class NoEntryPool(FakePool):
            def pick(self, key=None, port=None):
                raise m.PoolError("没有可用的端口条目（先在「端口」页建一条）")

        old_pool, self.app.pool = self.app.pool, NoEntryPool()
        try:
            code, data = self.req("/api/v1/pick")
        finally:
            self.app.pool = old_pool
        self.assertEqual(code, 409)
        self.assertIn("没有可用的端口条目", data["error"])

    def test_pick_with_port_and_key_is_sticky_with_credentials(self):
        code, data = self.req("/api/v1/pick?port=20001&key=acc")
        self.assertEqual(code, 200)
        self.assertTrue(data["sticky"])
        self.assertEqual(data["port"], 20001)
        self.assertEqual(data["user"], "acc")
        self.assertEqual(data["password"], "pw-1")
        # 凭据要能直接喂给 curl -x：user:pass@host:port
        self.assertIn("acc:pw-1@", data["proxy_url"])

    def test_pick_unknown_port_maps_409(self):
        code, data = self.req("/api/v1/pick?port=20099")
        self.assertEqual(code, 409)
        self.assertIn("20099", data["error"])

    def test_pick_on_a_port_someone_else_answers_is_409(self):
        # 端到端（真 Pool + 真回话的 socket）：pick 递出去的是程序真会拿去用的
        # proxy_url。口上是别人的服务时不能递——不然流量、sticky/specify 连凭据
        # 一起交给对方，而调用方（只看 200 和地址）以为什么都正常。
        with tempfile.TemporaryDirectory() as d:
            pool = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
            pool.log = lambda msg: None
            pool.node_list = ["a"]
            old = self.app.pool
            self.app.pool = pool
            with portpool.hold("0.0.0.0") as (sock, port):
                # 条目直接落内存：这条验的是 pick 遇到「别人的服务」时的判断，
                # 不是 save 的占用检查（那条在下面单独验）。先占住口再写条目，
                # 避免「探空—关掉—再 bind」的窗口。
                pool.port_entries = [m.Pool._normalize_entry(
                    {"port": port, "name": "被别人占着", "mode": "random",
                     "members": ["a"]})]
                # 内核启动那一刻没建成 listener（配置照样收下），所以「该问这个口」。
                pool.runtime_ok = True
                peer = _AnsweringPort(b"HTTP/1.1 400 Bad Request\r\n\r\n", sock=sock)
                try:
                    code, data = self.req("/api/v1/pick?port=%d" % port)
                    self.assertEqual(code, 409, "口上是别人的服务，pick 不该把地址给出去")
                    self.assertIn(str(port), data.get("error", ""))
                    self.assertIn("别人的服务", data.get("error", ""))
                    self.assertNotIn("proxy_url", data, "拒绝之后不该还带着能用的地址")
                finally:
                    peer.close()
                    self.app.pool = old

    def test_pick_on_our_own_listener_still_hands_out_the_url(self):
        # 反证：同一个口上是本池内核（回 05 00）时 pick 照旧 200 且带 proxy_url，
        # 这道门不能把正常取路拦死。
        with tempfile.TemporaryDirectory() as d:
            pool = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
            pool.log = lambda msg: None
            pool.node_list = ["a"]
            old = self.app.pool
            self.app.pool = pool
            with portpool.hold("0.0.0.0") as (sock, port):
                pool.port_entries = [m.Pool._normalize_entry(
                    {"port": port, "name": "自己的口", "mode": "random",
                     "members": ["a"]})]
                pool.runtime_ok = True
                peer = _AnsweringPort(b"\x05\x00", sock=sock)
                try:
                    code, data = self.req("/api/v1/pick?port=%d" % port)
                    self.assertEqual(code, 200, data)
                    self.assertTrue(data["proxy_url"].endswith(":%d" % port))
                    self.assertEqual(data["port"], port)
                finally:
                    peer.close()
                    self.app.pool = old

    def test_pick_signature_has_no_legacy_params(self):
        # 把 keywords/max_ms 加回 pick() 就是重新开一条「传了但不生效」的路：
        # 直接钉住签名，别只在路由层拦。
        self.assertEqual(list(inspect.signature(m.Pool.pick).parameters)[1:],
                         ["key", "port"])

    def test_v1_gate_helper_is_gone(self):
        # v1「按关键词+门限筛节点」的 gate() 没有调用方也没有路由，留着只会让
        # 文案继续暗示「pick 认门限」。删掉这条，加回来就红。
        self.assertFalse(hasattr(m.Pool, "gate"), "gate() 已删，别再加回死代码")

    def test_portentries_list_includes_range_and_status(self):
        code, data = self.req("/api/v1/portentries")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual((data["range"]["first"], data["range"]["last"]), (20000, 20999))
        self.assertEqual(data["entries"][0]["port"], 20001)
        self.assertEqual(data["entries"][0]["group"], "POOL-20001")
        self.assertTrue(data["entries"][0]["listener_ok"])

    def test_portentries_list_carries_the_zone_block(self):
        # 面板的「国家分区」表从同一个响应里拿，少一块就画不出来。
        code, data = self.req("/api/v1/portentries")
        self.assertEqual(code, 200)
        self.assertTrue(data["zone_enabled"])
        self.assertEqual(data["zone_threshold_ms"], 1000)
        self.assertEqual(data["zones"][0]["code"], "JP")

    def test_zones_endpoint_lists_zones_and_bindings(self):
        code, data = self.req("/api/v1/zones")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["enabled"])
        self.assertEqual(data["bindings"], {"JP": 20002})

    def test_listeners_endpoint_answers_who_is_on_each_port(self):
        # 给程序的那扇门：只关心「这个口上是谁在应答」的调用方（监控、上线核对）
        # 以前只能去 curl 那张给眼睛看的大表。这条钉住路由存在且字段够判。
        code, data = self.req("/api/v1/listeners")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"], "请求成功与「端口有没有故障」是两件事")
        self.assertIn("listeners", data)
        self.assertIn("problems", data)
        self.assertIn("unchecked", data)
        self.assertEqual(data["listeners"][0]["port"], 20001)
        self.assertEqual(data["listeners"][0]["state"], "ok")

    def test_listeners_endpoint_passes_budget_only_when_given(self):
        # 不给 budget 就不该往下传一个 ""（Pool 里 "" 当缺省，但路由层先归一
        # 更干净：调用方传没传这件事不该靠 Pool 猜）。
        FakePool.listeners_kwargs = {}
        self.req("/api/v1/listeners")
        self.assertEqual(FakePool.listeners_kwargs["budget"], None)
        self.req("/api/v1/listeners?budget=3")
        self.assertEqual(FakePool.listeners_kwargs["budget"], "3")
        self.req("/api/v1/listeners?budget=%20")
        self.assertEqual(FakePool.listeners_kwargs["budget"], None,
                         "只有空格等于没传")

    def test_zones_sync_endpoint_runs_sync(self):
        before = FakePool.zones_synced
        code, data = self.req("/api/v1/zones/sync", "POST", "{}")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["ports"], {"JP": 20002})
        self.assertEqual(FakePool.zones_synced, before + 1)

    def test_zones_preview_endpoint_uses_settings_threshold_when_omitted(self):
        # 空 body 也要能用：面板「预览」留空阈值 = 用设置里的当前阈值。
        before_sync = FakePool.zones_synced
        FakePool.preview_calls = []
        code, data = self.req("/api/v1/zones/preview", "POST", "{}")
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["threshold_ms"], 1000)
        self.assertEqual(FakePool.preview_calls, [1000])
        self.assertEqual(data["entries"], 1)
        self.assertEqual(data["ports"], {"JP": 20000})
        self.assertEqual(data["zones"][0]["code"], "JP")
        self.assertEqual(FakePool.zones_synced, before_sync,
                         "预览不许顺手跑一次同步（关闭状态下那会清条目）")

    def test_zones_preview_endpoint_accepts_explicit_threshold(self):
        code, data = self.req("/api/v1/zones/preview", "POST",
                              json.dumps({"threshold_ms": 300}))
        self.assertEqual(code, 200)
        self.assertEqual(data["threshold_ms"], 300)
        self.assertEqual(data["entries"], 2)
        self.assertEqual(data["ports"], {"HK": 20000, "JP": 20001})

    def test_zones_preview_endpoint_rejects_bad_threshold_409(self):
        # 与设置页同一套 50-10000 校验：预览报的预算不该来自一个存不下的阈值。
        for bad in (0, 49, 10001, "abc"):
            code, data = self.req("/api/v1/zones/preview", "POST",
                                  json.dumps({"threshold_ms": bad}))
            self.assertEqual(code, 409, "threshold_ms=%r 该被拒绝" % (bad,))
        code, data = self.req("/api/v1/zones/preview", "POST", json.dumps({"threshold_ms": 49}))
        self.assertIn("50-10000", data["error"])
        code, data = self.req("/api/v1/zones/preview", "POST",
                              json.dumps({"threshold_ms": "abc"}))
        self.assertIn("整数", data["error"])
    def test_portentries_save_rejects_out_of_range_409(self):
        code, data = self.req("/api/v1/portentries/save", "POST",
                              json.dumps({"port": 18999, "mode": "random",
                                          "members": ["a"]}))
        self.assertEqual(code, 409)
        self.assertIn("20000-20999", data["error"])
        code, data = self.req("/api/v1/portentries/save", "POST",
                              json.dumps({"port": 20001, "mode": "random",
                                          "members": ["a"]}))
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])

    def test_portentries_save_on_an_occupied_port_is_409_and_writes_nothing(self):
        # 端到端：真 Pool + 真 socket 占着一个口。内核那边不会报错（PUT /configs 回 204），
        # 所以面板这层必须自己拦住，而且走既有的 PoolError → 409 那条路（不是 500）。
        with tempfile.TemporaryDirectory() as d:
            pool = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
            pool.log = lambda msg: None
            old = self.app.pool
            self.app.pool = pool
            with portpool.hold("0.0.0.0", listen=1) as (_holder, busy):
                try:
                    code, data = self.req("/api/v1/portentries/save", "POST",
                                          json.dumps({"port": busy, "name": "抢口",
                                                      "mode": "random", "members": ["a"]}))
                    self.assertEqual(code, 409)
                    self.assertIn("端口 %d 已被别的进程占用" % busy, data.get("error", ""))
                    self.assertEqual(pool.port_entries, [])
                    self.assertFalse(os.path.exists(pool._entries_path), "被占的端口不该落盘")
                    free = portpool.free_port()
                    code, data = self.req("/api/v1/portentries/save", "POST",
                                          json.dumps({"port": free, "name": "空口",
                                                      "mode": "random", "members": ["a"]}))
                    self.assertEqual(code, 200)
                    self.assertTrue(data["ok"])
                finally:
                    self.app.pool = old

    def test_portentries_toggle_on_an_occupied_port_is_409(self):
        # 停用期间那个口不在内核里，宿主上别的进程可以占走：再启用时必须自己查到、
        # 拦在改表之前。否则内核回 204（见 host_port_busy），面板说「已启用」而
        # 应答的是别人的服务。
        with tempfile.TemporaryDirectory() as d:
            pool = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
            pool.log = lambda msg: None
            old = self.app.pool
            self.app.pool = pool
            try:
                with portpool.hold("0.0.0.0", listen=1) as (_holder, port):
                    # 停用条目直接落盘：这条验的是 toggle 的占用门，不是 save 的门。
                    pool.port_entries = [m.Pool._normalize_entry(
                        {"port": port, "name": "抢口", "mode": "random",
                         "members": ["a"], "enabled": False})]
                    pool._save_port_entries()
                    code, data = self.req("/api/v1/portentries/toggle", "POST",
                                          json.dumps({"port": port, "enabled": True}))
                    self.assertEqual(code, 409, "被占的端口不该「启用成功」")
                    self.assertIn("端口 %d 已被别的进程占用" % port, data.get("error", ""))
                    self.assertEqual(pool.port_entries[0]["enabled"], False,
                                     "被拦下时条目要留在停用态，别只报错却把状态改了")
                    with open(pool._entries_path, encoding="utf-8") as fh:
                        held = json.load(fh)
                    self.assertEqual([e["enabled"] for e in held["entries"]], [False],
                                     "被拦下的启用不该落盘")
                code, data = self.req("/api/v1/portentries/toggle", "POST",
                                      json.dumps({"port": port, "enabled": True}))
                self.assertEqual(code, 200, "口空出来之后就该能启用")
                self.assertTrue(data["enabled"])
            finally:
                self.app.pool = old

    def test_portentries_save_reenable_on_an_occupied_port_is_409(self):
        # 第二扇门：对已停用的条目再 save 一次、带 enabled=true，效果和 toggle 一样，
        # 所以也得查占用，不能只拦 toggle 那条路。
        with tempfile.TemporaryDirectory() as d:
            pool = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
            pool.log = lambda msg: None
            old = self.app.pool
            self.app.pool = pool
            try:
                with portpool.hold("0.0.0.0", listen=1) as (_holder, port):
                    pool.port_entries = [m.Pool._normalize_entry(
                        {"port": port, "name": "抢口", "mode": "random",
                         "members": ["a"], "enabled": False})]
                    pool._save_port_entries()
                    body = {"port": port, "name": "抢口", "mode": "random",
                            "members": ["a"], "enabled": True}
                    code, data = self.req("/api/v1/portentries/save", "POST", json.dumps(body))
                    self.assertEqual(code, 409, "停用条目 save 成启用也要查占用")
                    self.assertIn("端口 %d 已被别的进程占用" % port, data.get("error", ""))
                    self.assertEqual(pool.port_entries[0]["enabled"], False)
                    # 不带 enabled 的 save（保持停用）不该被拦：它没让端口开始监听。
                    body.pop("enabled")
                    code, data = self.req("/api/v1/portentries/save", "POST", json.dumps(body))
                    self.assertEqual(code, 200, "保持停用的 save 与占用无关，不该被拦")
            finally:
                self.app.pool = old

    def test_portentries_toggle_stays_ok_when_the_port_is_our_own_listener(self):
        # 反证：已启用的条目那个口正是自己 mihomo 的 listener（同样 bind 不上）。
        # 真实顺序是「建条目 → 内核在口上听 → 用户再点一次启用」，这时幂等成功，
        # 不能因为「端口被占」就把请求打回去。
        with tempfile.TemporaryDirectory() as d:
            pool = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
            pool.log = lambda msg: None
            old = self.app.pool
            self.app.pool = pool
            try:
                with portpool.hold("0.0.0.0", listen=1) as (_holder, port):
                    pool.port_entries = [m.Pool._normalize_entry(
                        {"port": port, "name": "自己的口", "mode": "random",
                         "members": ["a"], "enabled": True})]
                    pool._save_port_entries()
                    code, data = self.req("/api/v1/portentries/toggle", "POST",
                                          json.dumps({"port": port, "enabled": True}))
                    self.assertEqual(code, 200, "已启用条目重复启用要幂等成功")
                    self.assertTrue(data["enabled"])
            finally:
                self.app.pool = old

    def test_portentries_probe_unknown_port_is_409(self):
        # 测通只对真实条目有意义：不存在的端口要说清楚，而不是去连一个随机端口。
        code, data = self.req("/api/v1/portentries/probe", "POST", json.dumps({"port": 20099}))
        self.assertEqual(code, 409)
        self.assertIn("没有端口", data.get("error", ""))

    def test_portentries_repair_route_returns_the_receipt(self):
        # 显式重挑（item 152）：路由要把端口交给 Pool，并把「谁换成了谁 / 账号映射怎么变」
        # 原样带回面板——面板的确认与回执就靠这几个字段，路由吞掉任何一个都等于静默改。
        code, data = self.req("/api/v1/portentries/repair", "POST",
                              json.dumps({"port": 20001}))
        self.assertEqual(code, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual({"port": 20001}, FakePool.repair_kwargs)
        self.assertEqual(["a", "b"], data["members_before"])
        self.assertEqual(["x", "y"], data["members_after"])
        self.assertEqual([{"from": "a", "to": "x"}, {"from": "b", "to": "y"}],
                         data["replaced"])
        self.assertEqual([{"user": "acct", "from": "a", "to": "x"}],
                         data["users_changed"])
        # Pool 判「内核没就绪 / 没有条目」时抛 PoolError，路由不许吞成 200。
        code, data = self.req("/api/v1/portentries/repair", "POST",
                              json.dumps({"port": 20099}))
        self.assertEqual(code, 409)
        self.assertIn("没有条目", data.get("error", ""))

    def test_portentries_probe_disabled_entry_is_409(self):
        code, data = self.req("/api/v1/portentries/probe", "POST", json.dumps({"port": 20001}))
        self.assertEqual(code, 409)
        self.assertIn("停用", data.get("error", ""))

    def test_portentries_probe_passes_explicit_credentials_through(self):
        # 不传账号时后端按条目自己挑（sticky/specify 要认证）；传了就照用。
        code, data = self.req("/api/v1/portentries/probe", "POST",
                              json.dumps({"port": 20002, "user": "acct-9",
                                          "password": "pw-9"}))
        self.assertEqual(code, 200)
        self.assertEqual(data["user"], "acct-9")

    def test_chain_probe_route_passes_both_nodes_and_the_receipt(self):
        # item 162：一次性链路实测。路由只做两件事——把目标/中转原样交给 Pool，
        # 把回执（含「内核没给路径」「临时配置已删除」）原样带回面板。
        code, data = self.req("/api/v1/chains/probe", "POST",
                              json.dumps({"target": "a", "transit": "b"}))
        self.assertEqual(code, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual({"target": "a", "transit": "b"}, FakePool.probe_kwargs)
        self.assertTrue(data["reachable"])
        self.assertEqual(["a", "b"], data["path"])
        self.assertEqual("kernel", data["path_source"])
        self.assertEqual(123, data["latency_ms"])
        self.assertTrue(data["temp"]["removed"])
        self.assertTrue(data["temp"]["restore_ok"])

    def test_chain_probe_route_requires_both_nodes(self):
        code, data = self.req("/api/v1/chains/probe", "POST",
                              json.dumps({"transit": "b"}))
        self.assertEqual(code, 400)
        self.assertIn("target", data.get("error", ""))
        code, data = self.req("/api/v1/chains/probe", "POST",
                              json.dumps({"target": "a"}))
        self.assertEqual(code, 400)
        self.assertIn("transit", data.get("error", ""))
        code, data = self.req("/api/v1/chains/probe", "POST", json.dumps({}))
        self.assertEqual(code, 400)
        self.assertIn("target", data.get("error", ""))

    def test_chain_probe_route_does_not_swallow_refusals(self):
        # 「目标没有测速值」这类可受理但测不了的状态走 409，原因原样到面板。
        code, data = self.req("/api/v1/chains/probe", "POST",
                              json.dumps({"target": "缺", "transit": "b"}))
        self.assertEqual(code, 409)
        self.assertIn("目标没有测速值", data.get("error", ""))

    def test_node_chain_route_saves_and_clears_with_readable_errors(self):
        FakePool.chain_kwargs = None
        code, data = self.req("/api/v1/nodes/chain", "POST",
                              json.dumps({"node": "a", "via": "b"}))
        self.assertEqual(code, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual({"node": "a", "via": "b"}, FakePool.chain_kwargs)
        self.assertFalse(data["cleared"])
        self.assertEqual("b", data["chain"]["via"])
        self.assertTrue(data["saved"])
        self.assertIn("reload", data)
        code, data = self.req("/api/v1/nodes/chain", "POST",
                              json.dumps({"node": "a", "via": "", "clear": True}))
        self.assertEqual(code, 200, data)
        self.assertTrue(data["cleared"])
        self.assertIsNone(data["chain"])
        code, data = self.req("/api/v1/nodes/chain", "POST", json.dumps({"via": "b"}))
        self.assertEqual(code, 400)
        self.assertIn("node", data.get("error", ""))
        code, data = self.req("/api/v1/nodes/chain", "POST",
                              json.dumps({"node": "a", "via": 1}))
        self.assertEqual(code, 400)
        code, data = self.req("/api/v1/nodes/chain", "POST",
                              json.dumps({"node": "缺", "via": "b"}))
        self.assertEqual(code, 409)
        self.assertIn("不在当前池里", data.get("error", ""))
        code, data = self.req("/api/v1/nodes/chain", "POST",
                              json.dumps({"node": "a", "via": "a"}))
        self.assertEqual(code, 400)
        self.assertIn("同一个", data.get("error", ""))

    def test_nodes_test_accepts_node_and_nodes_filters(self):
        FakePool.refresh_nodes_kwargs = None
        code, data = self.req("/api/v1/nodes/test", "POST",
                              json.dumps({"node": "a"}))
        self.assertEqual(code, 200, data)
        self.assertEqual(["a"], FakePool.refresh_nodes_kwargs)
        self.assertEqual(["a"], data["scope"])
        self.assertEqual(123, data["delays"]["a"])
        self.assertEqual("kernel", data["chains"]["a"]["path_source"])
        code, data = self.req("/api/v1/nodes/test", "POST",
                              json.dumps({"nodes": ["a", "b"]}))
        self.assertEqual(code, 200, data)
        self.assertEqual(["a", "b"], FakePool.refresh_nodes_kwargs)
        self.assertEqual(["a", "b"], data["scope"])
        self.assertEqual(2, data["count"])
        for bad in ({"node": ""}, {"node": 3}, {"nodes": "a"},
                    {"nodes": ["a", ""]}, {"nodes": []}):
            code, data = self.req("/api/v1/nodes/test", "POST", json.dumps(bad))
            self.assertEqual(code, 400, bad)

    def test_portentries_toggle_and_remove(self):
        code, data = self.req("/api/v1/portentries/toggle", "POST",
                              json.dumps({"port": 20001, "enabled": False}))
        self.assertEqual(code, 200)
        self.assertFalse(data["enabled"])
        code, data = self.req("/api/v1/portentries/remove", "POST",
                              json.dumps({"port": 20001}))
        self.assertEqual(code, 200)
        self.assertEqual(data["removed"], 20001)
        code, _ = self.req("/api/v1/portentries/remove", "POST",
                           json.dumps({"port": 20099}))
        self.assertEqual(code, 409)

    def test_retired_endpoints_are_gone(self):
        # 共享出口与逐节点端口已退场：这些入口必须是 404，而不是还能改运行态。
        for path in ("/api/v1/hub-exits", "/api/v1/hub-node", "/api/v1/fixed",
                     "/api/v1/rotate", "/api/v1/ports/bind"):
            method = "GET" if path.endswith("hub-exits") else "POST"
            code, _ = self.req(path, method, json.dumps({"node": "a", "port": 20001}))
            self.assertEqual(code, 404, path)

    def test_node_disable_toggles_and_reloads(self):
        code, data = self.req("/api/v1/nodes/disable", "POST",
                              json.dumps({"node": "a", "disabled": True}))
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["disabled"])
        self.assertEqual(data["node"], "a")
        self.assertIn("reload", data)

    def test_node_disable_defaults_to_true(self):
        code, data = self.req("/api/v1/nodes/disable", "POST",
                              json.dumps({"node": "b"}))
        self.assertEqual(code, 200)
        self.assertTrue(data["disabled"])

    def test_node_disable_requires_node(self):
        code, data = self.req("/api/v1/nodes/disable", "POST", json.dumps({}))
        self.assertEqual(code, 400)

    def test_node_disable_unknown_node_conflict(self):
        code, data = self.req("/api/v1/nodes/disable", "POST",
                              json.dumps({"node": "nope", "disabled": True}))
        self.assertEqual(code, 409)

    def test_node_disable_receipt_carries_memory_only_write(self):
        # 写盘失败不再被吞成成功：路由要把 set_node_disabled_with_report 的 saved/write
        # 原样带给面板，否则 toast 只能说「已停用」。
        self.addCleanup(setattr, FakePool, "disable_report", FakePool.disable_report)
        write = {"file": "disabled_nodes.json",
                 "reason": "OSError: [Errno 28] No space left on device",
                 "consequence": "重启后会退回上一份：停用/启用只在内存里生效",
                 "age_s": 0}
        FakePool.disable_report = {"saved": False, "write": write}
        code, data = self.req("/api/v1/nodes/disable", "POST",
                              json.dumps({"node": "a", "disabled": True}))
        self.assertEqual(code, 200)
        self.assertFalse(data["saved"])
        self.assertEqual(data["write"]["file"], "disabled_nodes.json")
        self.assertIn("No space left", data["write"]["reason"])
        self.assertTrue(data["write"]["consequence"])

    def test_settings_receipt_carries_memory_only_write(self):
        self.addCleanup(setattr, FakePool, "settings_saved", FakePool.settings_saved)
        self.addCleanup(setattr, FakePool, "settings_write", FakePool.settings_write)
        FakePool.settings_saved = False
        FakePool.settings_write = {
            "file": "settings.json", "reason": "OSError: 只读",
            "consequence": "只在内存里生效：重启后会退回上一份", "age_s": 3}
        code, data = self.req("/api/v1/settings", "POST",
                              json.dumps({"keywords": "香港"}))
        self.assertEqual(code, 200)
        self.assertFalse(data["saved"])
        self.assertEqual(data["write"]["file"], "settings.json")

    def test_portentries_save_receipt_carries_memory_only_write(self):
        self.addCleanup(setattr, FakePool, "port_entry_saved", FakePool.port_entry_saved)
        self.addCleanup(setattr, FakePool, "port_entry_write", FakePool.port_entry_write)
        FakePool.port_entry_saved = False
        FakePool.port_entry_write = {
            "file": "port_entries.json", "reason": "OSError: 只读",
            "consequence": "只在内存里生效：重启后会退回上一份", "age_s": None}
        port = portpool.free_port()
        code, data = self.req("/api/v1/portentries/save", "POST",
                              json.dumps({"port": port, "members": ["a"]}))
        self.assertEqual(code, 200)
        self.assertFalse(data["saved"])
        self.assertIsNone(data["write"]["age_s"], "给不出时刻是 null，不是 0")

    def test_source_remove_receipt_says_what_stayed_on_disk(self):
        self.addCleanup(setattr, FakePool, "source_saved", FakePool.source_saved)
        self.addCleanup(setattr, FakePool, "source_write", FakePool.source_write)
        self.addCleanup(setattr, FakePool, "source_file_removed",
                        FakePool.source_file_removed)
        FakePool.source_saved = False
        FakePool.source_write = {
            "file": "sources.json", "reason": "OSError: 只读",
            "consequence": "只在内存里生效：重启后会退回上一份", "age_s": 1}
        FakePool.source_file_removed = False
        code, data = self.req("/api/v1/sources/remove", "POST",
                              json.dumps({"id": "s1"}))
        self.assertEqual(code, 200)
        self.assertFalse(data["saved"])
        self.assertFalse(data["file_removed"])

    def test_status_carries_the_write_side_slot(self):
        code, data = self.req("/api/v1/status")
        self.assertEqual(code, 200)
        self.assertEqual(data["status"]["state_write"], {"failures": 0, "last": None})

    def test_status_carries_the_process_origin(self):
        # 面板上所有「本进程 / 这一次启动」的计数都要有同一个落点：路由把
        # Pool.status() 的 process 段原样发出去，别自己另算一份。
        code, data = self.req("/api/v1/status")
        self.assertEqual(code, 200)
        self.assertEqual(data["status"]["process"],
                         {"started_ts": 1700000000.0, "started_age_s": 30})


    def test_settings_error_maps_409(self):
        code, _ = self.req("/api/v1/settings", "POST", json.dumps({"max_ms": 1}))
        self.assertEqual(code, 409)

    def test_settings_save_carries_the_zone_sync_receipt(self):
        # 改分区设置会当场重算自动条目（建/删 listener）。它的结果以前被 update_settings
        # 直接丢掉，于是面板只能说一句「已保存」——打开了 country_zones 却一个分区都没
        # 建起来，长得和成功一模一样。回执必须带上它，没动分区设置时是 null 而不是 0。
        self.addCleanup(setattr, FakePool, "report", FakePool.report)
        FakePool.report = {"settings": dict(m.DEFAULT_SETTINGS), "zone_sync": None}
        code, data = self.req("/api/v1/settings", "POST", json.dumps({"keywords": "香港"}))
        self.assertEqual(code, 200)
        self.assertIn("zone_sync", data)
        self.assertIsNone(data["zone_sync"])

        FakePool.report = {"settings": dict(m.DEFAULT_SETTINGS),
                           "zone_sync": {"ok": True, "zones": 2, "removed": [],
                                         "applied": {"applied": True, "port_entries": 2,
                                                     "skipped_entries": []}}}
        code, data = self.req("/api/v1/settings", "POST",
                              json.dumps({"country_zones": 1}))
        self.assertEqual(code, 200)
        self.assertEqual(data["zone_sync"]["zones"], 2)
        self.assertTrue(data["zone_sync"]["applied"]["applied"])

    def test_nodes_test_receipt_splits_measured_and_usable(self):
        # 「测速完成，成功 N 个」以前读的是 count = len(delays)：测速超时也算在里面。
        # 线上 301 个节点只有 64 个测出数值时，它也照样说「成功 301 个」。
        FakePool.counts = {"total": 301, "measured": 64, "usable": 2, "max_ms": 500,
                           "delays_ts": None, "delays_age_s": None}
        code, data = self.req("/api/v1/nodes/test", "POST", json.dumps({}))
        self.assertEqual(code, 200)
        self.assertEqual(data["count"], 1, "count 仍是有键的节点数（这里假池子只给了一个）")
        self.assertEqual(data["total"], 301)
        self.assertEqual(data["measured"], 64)
        self.assertEqual(data["usable"], 2)
        self.assertEqual(data["max_ms"], 500)

    def test_paste_endpoint_is_gone(self):
        # 来源只留 URL 与文件路径；粘贴/上传两条入口已删，请求应是 404 而不是还能写进来。
        code, _ = self.req("/api/v1/config/paste", "POST", json.dumps({"content": "x: 1"}))
        self.assertEqual(code, 404)

    def test_upload_endpoint_is_gone(self):
        code, _ = self.req("/api/v1/config/upload?name=x.yaml", "POST", b"proxies: []")
        self.assertEqual(code, 404)

    def test_import_path_rejects_html_page(self):
        # 订阅站挂 WAF 时拿到的是 HTML 挑战页；路径导入要把原因说清楚，不能当 YAML 解析炸掉。
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
            fh.write("<!DOCTYPE html><html><body>challenge</body></html>")
            tmp = fh.name
        try:
            code, data = self.req("/api/v1/config/import_path",
                                  "POST", json.dumps({"path": tmp}))
            self.assertEqual(code, 400)
            self.assertIn("不是 Clash 配置", data.get("error", ""))
        finally:
            os.unlink(tmp)

    def test_import_url_requires_http(self):
        code, _ = self.req("/api/v1/config/import_url", "POST", json.dumps({"url": "ftp://x"}))
        self.assertEqual(code, 400)

    @staticmethod
    def _import_cfg(name="a-01"):
        return (
            "proxies:\n"
            "  - {name: %s, type: ss, server: %s.example.com, port: 443,"
            " cipher: aes-128-gcm, password: p}\n"
            "rules:\n  - MATCH,DIRECT\n" % (name, name)
        ).encode()

    def _import_rollback_pool(self):
        d = tempfile.mkdtemp(prefix="mpool-api-import-")
        self.addCleanup(shutil.rmtree, d, True)
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9095",
                   log=lambda s: None)
        p.add_source(self._import_cfg("a-01"), "a.yaml",
                     url="https://sub.example/a")
        return p

    @staticmethod
    def _import_snapshot(p):
        def read(path):
            with open(path, "rb") as fh:
                return fh.read()
        return {
            "sources_json": read(p.sources_index_path),
            "source_yaml": read(p.source_path),
            "source_meta": read(p._source_meta_path()),
            "files": sorted(os.listdir(p.sources_dir)),
        }

    def _assert_import_rolls_back(self, p, snap, call):
        p.reload = mock.Mock(side_effect=m.ConfigError("reload boom"))
        old_pool, self.app.pool = self.app.pool, p
        try:
            code, data = call()
            self.assertEqual(409, code, data)
            self.assertEqual(1, len(p.sources), "导入失败不得残留来源记录")
            self.assertEqual(snap["sources_json"],
                             self._import_snapshot(p)["sources_json"])
            self.assertEqual(snap["source_yaml"],
                             self._import_snapshot(p)["source_yaml"])
            self.assertEqual(snap["source_meta"],
                             self._import_snapshot(p)["source_meta"])
            self.assertEqual(snap["files"], self._import_snapshot(p)["files"],
                             "导入失败不得残留来源文件")
            # 成功后正常路径仍工作
            p.reload = mock.Mock(return_value={
                "nodes": 2, "port_entries": 0, "skipped_entries": [],
                "entry_reasons": {}, "listeners": [], "listener_problems": []})
            code, data = call()
            self.assertEqual(200, code, data)
            self.assertTrue(data["ok"])
            self.assertEqual(2, len(p.sources))
        finally:
            self.app.pool = old_pool

    def test_import_url_reload_failure_rolls_back_whole_import(self):
        p = self._import_rollback_pool()
        snap = self._import_snapshot(p)
        new_cfg = self._import_cfg("b-01")
        with mock.patch.object(self.app, "fetch_source",
                               return_value={"data": new_cfg, "convert": None}):
            self._assert_import_rolls_back(
                p, snap,
                lambda: self.req("/api/v1/config/import_url", "POST",
                                 json.dumps({"url": "https://sub.example/new"})))

    def test_import_path_reload_failure_rolls_back_whole_import(self):
        p = self._import_rollback_pool()
        snap = self._import_snapshot(p)
        with tempfile.NamedTemporaryFile("wb", suffix=".yaml", delete=False) as fh:
            fh.write(self._import_cfg("b-01"))
            fp = fh.name
        try:
            self._assert_import_rolls_back(
                p, snap,
                lambda: self.req("/api/v1/config/import_path", "POST",
                                 json.dumps({"path": fp})))
        finally:
            os.unlink(fp)

    def test_import_path_missing(self):
        code, _ = self.req("/api/v1/config/import_path", "POST", json.dumps({"path": "/no/such.yaml"}))
        self.assertEqual(code, 400)

    def test_history_restore_missing(self):
        code, _ = self.req("/api/v1/history/restore", "POST", json.dumps({"file": "../evil.yaml"}))
        self.assertEqual(code, 400)

    @staticmethod
    def _restore_test_cfg(*names, prefix="n"):
        return ("proxies:\n" + "".join(
            "  - {name: %s, type: ss, server: %s%d.example.com, port: 443,"
            " cipher: aes-128-gcm, password: p}\n" % (n, prefix, i)
            for i, n in enumerate(names)
        ) + "rules:\n  - MATCH,DIRECT\n").encode()

    def _restore_test_pool(self):
        d = tempfile.mkdtemp(prefix="mpool-api-restore-")
        self.addCleanup(shutil.rmtree, d, True)
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9095",
                   log=lambda s: None)
        p.settings["auto_test_s"] = 0
        p._ensure_autotest = lambda: None
        p._listeners_report = lambda ports: []

        class _Ctrl:
            def __init__(self):
                self.proxies = {}
                self.loaded = []

            def load_config(self, path, *a, **k):
                with open(path, encoding="utf-8") as fh:
                    doc = yaml.safe_load(fh)
                self.proxies = {
                    n["name"]: n for n in (doc.get("proxies") or [])}
                self.loaded.append(path)

            def nodes(self):
                return dict(self.proxies)

        p.ctrl = _Ctrl()
        p.ensure_running = lambda: None
        return p

    @staticmethod
    def _source_state_snapshot(p):
        def read(path):
            try:
                with open(path, "rb") as fh:
                    return fh.read()
            except FileNotFoundError:
                return None

        files = {}
        if os.path.isdir(p.sources_dir):
            for name in sorted(os.listdir(p.sources_dir)):
                files[name] = read(os.path.join(p.sources_dir, name))
        return {
            "sources": json.loads(json.dumps(p.sources)),
            "source_meta": json.loads(json.dumps(p.source_meta)),
            "sources_json": read(p.sources_index_path),
            "source_yaml": read(p.source_path),
            "source_meta_file": read(p._source_meta_path()),
            "runtime": read(p.runtime_path),
            "files": files,
        }

    def _seed_restore_history(self, p):
        p.add_source(self._restore_test_cfg("a-01", prefix="a"), "a.yaml",
                     url="https://sub.example/a")
        p.rebuild_source()
        p.reload()
        res_b = p.add_source(self._restore_test_cfg("b-01", prefix="b"), "b.yaml",
                             url="https://sub.example/b")
        p.rebuild_source()
        p.reload()
        p.remove_source(res_b["source"]["id"])
        p.reload()
        self.assertEqual(["a-01"], p.node_list)
        files = [f["file"] for f in p.history_payload()["files"]]
        return next(f for f in files if f.endswith("-b.yaml"))

    def test_history_restore_success_keeps_sources_files_runtime_and_view_in_sync(self):
        p = self._restore_test_pool()
        hist_b = self._seed_restore_history(p)
        expected_b = self._restore_test_cfg("b-01", prefix="b")
        before_loads = len(p.ctrl.loaded)
        with mock.patch.object(self.app, "pool", p), \
                mock.patch.object(self.config, "root", p.root):
            code, data = self.req("/api/v1/history/restore", "POST",
                                  json.dumps({"file": hist_b}))
        self.assertEqual(200, code, data)
        self.assertTrue(data["ok"])
        self.assertEqual(2, data["reload"]["nodes"])
        # 不只是 refresh：reload 真跑了并把运行配置写成恢复后的合并结果。
        self.assertGreater(len(p.ctrl.loaded), before_loads)
        self.assertIn(p.ctrl.loaded[-1],
                      (p.runtime_path, p.runtime_path + ".reload.tmp"))
        with open(p.runtime_path, encoding="utf-8") as fh:
            runtime_doc = yaml.safe_load(fh)
        self.assertEqual({"a-01", "b-01"},
                         {n["name"] for n in runtime_doc["proxies"]})
        restored = next(s for s in p.sources if s["name"] == hist_b)
        with open(p._source_file(restored["id"]), "rb") as fh:
            self.assertEqual(expected_b, fh.read(),
                             "恢复出的来源文件应与 history 文件一致")
        with open(p.source_path, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        names = {n["name"] for n in doc["proxies"]}
        self.assertEqual({"a-01", "b-01"}, names)
        self.assertEqual(sorted(names), sorted(p.node_list))
        view = p.sources_view()
        rows = {r["id"]: r for r in view["sources"]}
        self.assertEqual(2, len(rows))
        self.assertEqual(2, view["runtime_node_count"])
        self.assertEqual(2, view["merged_total"])
        self.assertEqual(0, view["count_diff"])
        for row in rows.values():
            self.assertEqual(1, row["node_count"])
            self.assertEqual(1, row["loaded_count"])
            self.assertEqual(1, row["merged_count"])
        with mock.patch.object(self.app, "pool", p), \
                mock.patch.object(self.config, "root", p.root):
            code, vdata = self.req("/api/v1/sources")
        self.assertEqual(200, code, vdata)
        self.assertEqual(2, vdata["runtime_node_count"])
        self.assertEqual(2, vdata["merged_total"])
        self.assertEqual(0, vdata["count_diff"])

    def test_history_restore_invalid_and_reload_failure_roll_back(self):
        p = self._restore_test_pool()
        hist_b = self._seed_restore_history(p)
        before = self._source_state_snapshot(p)
        real_reload = p.reload
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise m.ConfigError("reload boom")
            return real_reload()

        p.reload = flaky
        with mock.patch.object(self.app, "pool", p), \
                mock.patch.object(self.config, "root", p.root):
            code, data = self.req("/api/v1/history/restore", "POST",
                                  json.dumps({"file": hist_b}))
        self.assertEqual(409, code, data)
        self.assertIn("reload boom", data.get("error", ""))
        self.assertEqual(before, self._source_state_snapshot(p),
                         "reload 失败必须整体回滚来源/来源文件/source.yaml/runtime")
        self.assertEqual(["a-01"], p.node_list)
        # 无效历史文件：拒绝且不改任何来源/磁盘状态。
        p.reload = real_reload
        bad_name = "bad-history.yaml"
        with open(os.path.join(p.hist_dir, bad_name), "wb") as fh:
            fh.write(b"proxies: [broken\n")
        before2 = self._source_state_snapshot(p)
        with mock.patch.object(self.app, "pool", p), \
                mock.patch.object(self.config, "root", p.root):
            code, data = self.req("/api/v1/history/restore", "POST",
                                  json.dumps({"file": bad_name}))
        self.assertEqual(409, code, data)
        self.assertEqual(before2, self._source_state_snapshot(p),
                         "无效历史文件不得改动来源/磁盘状态")
        # 恢复后正常恢复仍可成功。
        with mock.patch.object(self.app, "pool", p), \
                mock.patch.object(self.config, "root", p.root):
            code, data = self.req("/api/v1/history/restore", "POST",
                                  json.dumps({"file": hist_b}))
        self.assertEqual(200, code, data)
        self.assertEqual(2, data["reload"]["nodes"])

    def test_config_endpoint_reports_history_usage(self):
        # 这个目录占多少、上限多少、上次清理删了什么：/api/v1/config 与 /status
        # 必须给同一份服务端视图；这里钉住路由确实把它带出来了。
        FakePool.history_limit_seen = None
        code, data = self.req("/api/v1/config")
        self.assertEqual(code, 200)
        usage = data["history_usage"]
        self.assertEqual(1, usage["count"])
        self.assertEqual(50, usage["max_files"])
        self.assertIsNone(usage["last_prune"], "没有清理记录时是 null，不是 0")
        self.assertEqual([{"file": "20240101-000000-sub.yaml", "size": 12}], data["history"])
        self.assertEqual(50, FakePool.history_limit_seen)

    def test_export_returns_config_and_filename(self):
        code, data = self.req("/api/v1/nodes/export", "POST",
                              json.dumps({"nodes": ["a", "b"], "filename": "sub"}))
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["filename"], "sub.yaml")
        self.assertIn("proxies", data["content"])

    def test_export_requires_nodes_array(self):
        code, _ = self.req("/api/v1/nodes/export", "POST", json.dumps({"nodes": "a"}))
        self.assertEqual(code, 400)

    def test_export_empty_selection_maps_409(self):
        code, _ = self.req("/api/v1/nodes/export", "POST", json.dumps({"nodes": []}))
        self.assertEqual(code, 409)

    def test_export_unknown_node_maps_409(self):
        code, data = self.req("/api/v1/nodes/export", "POST", json.dumps({"nodes": ["nope"]}))
        self.assertEqual(code, 409)
        self.assertIn("nope", data["error"])

    def test_unknown_route_404(self):
        code, _ = self.req("/api/v1/nope")
        self.assertEqual(code, 404)
        code, _ = self.req("/whatever")
        self.assertEqual(code, 404)

    def test_panel_served(self):
        req = urllib.request.Request("http://127.0.0.1:%d/" % self.port)
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode()
        self.assertIn("mihomo-pool", body)
        self.assertIn('<div id="app"></div>', body)
        self.assertIn('<script type="module" src="/static/js/main.js"></script>', body)
        # 面板自身版本号在模板模块里（M4-1 后页面骨架由模板模块注入 #app）。
        req = urllib.request.Request(
            "http://127.0.0.1:%d/static/js/templates.js" % self.port)
        with urllib.request.urlopen(req, timeout=5) as resp:
            tpl = resp.read().decode()
        self.assertIn('id="pver"', tpl)
        self.assertIn('id="p-home"', tpl)

    def test_panel_has_no_inline_colours(self):
        """颜色只有 :root / [data-scheme=dark] / @media 三块一个来源。

        页面 HTML 或模板渲染串里出现内联色值，等于切主题时那块停在旧色。
        """
        req = urllib.request.Request("http://127.0.0.1:%d/" % self.port)
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode()
        req = urllib.request.Request(
            "http://127.0.0.1:%d/static/js/templates.js" % self.port)
        with urllib.request.urlopen(req, timeout=5) as resp:
            tpl = resp.read().decode()
        inline = re.findall(r'style="[^"]*(?:#[0-9a-fA-F]{3,6}|rgba?\()', body + tpl)
        self.assertEqual(inline, [], "内联颜色：%r" % inline[:3])
        self.assertIn("/static/app.css", body)
        # 值不许拼进 onclick 的 JS 字符串：HTML 转义管不到 JS 的引号规则。
        # M4-1 后所有模板/渲染串都在 static/js/**/*.js（index.html 只剩主题 bootstrap）。
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src_parts = [body]
        js_root = os.path.join(root, "static", "js")
        for base, _dirs, files in os.walk(js_root):
            for name in sorted(files):
                if name.endswith(".js"):
                    with open(os.path.join(base, name), encoding="utf-8") as fh:
                        src_parts.append(fh.read())
        src = "\n".join(src_parts)
        interpolated = [m for m in re.findall(r'onclick="[^"]*"', src) if "${" in m]
        self.assertEqual(interpolated, [], "onclick 里拼了插值：%r" % interpolated[:3])
        self.assertNotRegex(src, r"\son(?:click|change|input|keydown)\s*=",
                            "页面源码里仍有内联事件属性")

    def test_static_css_and_fonts_served(self):
        """自托管字体与样式表真的能取到；字体长缓存、样式表必须回源。"""
        cases = [("/static/app.css", "text/css"), ("/static/fonts/inter-latin.woff2", "font/woff2")]
        for path, ctype in cases:
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path))
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200, path)
                self.assertIn(ctype, resp.headers.get("Content-Type", ""), path)
                body = resp.read()
                self.assertGreater(len(body), 1000, path)
                cache = resp.headers.get("Cache-Control", "")
                if path.endswith(".woff2"):
                    self.assertIn("max-age", cache, path)
                else:
                    self.assertIn("no-cache", cache, path)

    def test_static_rejects_traversal_and_unknown_type(self):
        """static/ 只认白名单扩展名，且不能跳出目录（含 M4-1 的 static/js 子目录）。"""
        for path in ["/static/../server.py", "/static/nope.txt", "/static/%2e%2e/server.py",
                     "/static/js/../server.py", "/static/js/%2e%2e/server.py",
                     "/static/js/missing.js", "/static/js/package.json"]:
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path))
            with self.assertRaises(urllib.error.HTTPError, msg=path) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 404, path)

    def test_static_esm_modules_served_publicly_with_js_mime(self):
        """ESM 模块登录前就能取（页面先加载 main.js 再问 /auth），MIME 必须是 JS 且回源。"""
        for path, needle in (("/static/js/main.js", "import"),
                             ("/static/js/templates.js", "SHELL_HTML"),
                             ("/static/js/format.js", "export")):
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path))
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200, path)
                ctype = resp.headers.get("Content-Type", "")
                self.assertRegex(ctype, r"(application|text)/javascript", path)
                self.assertIn("no-cache", resp.headers.get("Cache-Control", ""), path)
                body = resp.read().decode()
                self.assertIn(needle, body, path)
        # 模块脚本不能绕过鉴权边界：未知 /api 路径仍要 token。
        code, data = self.req("/api/v1/status", token=None)
        self.assertEqual(code, 401)
        self.assertFalse(data["ok"])

    def test_static_rejects_symlink_escape(self):
        """abspath 挡不住符号链接：static/ 里放一个指向 /etc/passwd 的 pwn.png
        就能把文件读出去。用 realpath 之后必须 404。"""
        # 文件名带 pid + 随机后缀：pid 只在同一个 pid 命名空间内唯一，两套门禁各自跑在
        # 独立 pid 命名空间（bwrap --unshare-pid）里会算出同一个 pid；共用同一个 checkout
        # 的 static/ 时后到的 os.symlink 会 FileExistsError 被 skip 掉，而 SKIP 不算通过。
        name = "pwn-test-%d-%s.png" % (os.getpid(), uuid.uuid4().hex[:8])
        link = os.path.join(self.config.root, "static", name)
        try:
            os.symlink("/etc/passwd", link)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不能创建符号链接")
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:%d/static/%s" % (self.port, name))
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            try:
                os.unlink(link)
            except FileNotFoundError:
                pass

    def test_sources_cron_route_success_clear_and_errors(self):
        old_sources = FakePool.sources
        FakePool.sources = [{"id": "s1", "name": "sub", "url": "https://x/sub",
                             "enabled": True, "order": 0},
                            {"id": "local", "name": "本机", "url": "",
                             "enabled": True, "order": 1}]
        try:
            code, data = self.req(
                "/api/v1/sources/cron", "POST",
                json.dumps({"id": "s1", "cron": "*/5 * * * *"}))
            self.assertEqual(200, code, data)
            self.assertTrue(data["ok"])
            self.assertEqual("*/5 * * * *", data["cron"])
            self.assertGreater(data["next_run"], 0)
            self.assertTrue(data["next_run_at"])
            self.assertEqual("*/5 * * * *", data["source"]["cron"])
            self.assertTrue(data["saved"])
            self.assertFalse(data.get("write"))
            # 清空
            code, data = self.req(
                "/api/v1/sources/cron", "POST",
                json.dumps({"id": "s1", "cron": ""}))
            self.assertEqual(200, code, data)
            self.assertEqual("", data["cron"])
            self.assertIsNone(data["next_run"], "清空后不编下一次时间")
            self.assertIsNone(data["next_run_at"])
            # 非法 cron：400 可读、不改配置
            code, data = self.req(
                "/api/v1/sources/cron", "POST",
                json.dumps({"id": "s1", "cron": "61 * * * *"}))
            self.assertEqual(400, code, data)
            self.assertIn("超出范围", data["error"])
            self.assertEqual("", FakePool.sources[0]["cron"])
            # 缺 id / 缺 cron -> 400；未知/本地来源 -> 409
            code, _ = self.req("/api/v1/sources/cron", "POST", json.dumps({}))
            self.assertEqual(400, code)
            code, _ = self.req("/api/v1/sources/cron", "POST",
                               json.dumps({"id": "s1"}))
            self.assertEqual(400, code)
            code, _ = self.req("/api/v1/sources/cron", "POST",
                               json.dumps({"id": "local", "cron": "* * * * *"}))
            self.assertEqual(409, code)
            code, _ = self.req("/api/v1/sources/cron", "POST",
                               json.dumps({"id": "nope", "cron": "* * * * *"}))
            self.assertEqual(409, code)
        finally:
            FakePool.sources = old_sources

    def test_cron_route_impossible_expressions_400_and_no_mutation(self):
        # 用真实 Pool 走 route + set_source_cron + sources.json 落盘，验证
        # 永不匹配 cron 被 400 拒绝后原 cron/next_run 与磁盘内容都不动。
        p = self._restore_test_pool()
        p.add_source(self._restore_test_cfg("a-01", prefix="a"), "sub.yaml",
                     url="https://sub.example/sub")
        sid = p.sources[0]["id"]
        p.set_source_cron(sid, "*/5 * * * *")
        with open(p.sources_index_path, "rb") as fh:
            before_disk = fh.read()
        before_mem = json.loads(json.dumps(p.sources))
        with mock.patch.object(self.app, "pool", p), \
                mock.patch.object(self.config, "root", p.root):
            for expr in ("0 0 31 2 *", "0 0 30 2 *", "0 0 31 4 *"):
                with self.subTest(expr=expr):
                    code, data = self.req(
                        "/api/v1/sources/cron", "POST",
                        json.dumps({"id": sid, "cron": expr}))
                    self.assertEqual(400, code, data)
                    self.assertIn("没有匹配时刻", data["error"])
                    self.assertEqual(before_mem, p.sources,
                                     "永不匹配 cron 不得改原 cron/next_run")
                    with open(p.sources_index_path, "rb") as fh:
                        self.assertEqual(before_disk, fh.read(),
                                         "永不匹配 cron 不得落盘")

    def test_import_url_impossible_cron_keeps_existing_sources(self):
        old_pool = self.app.pool
        old_sources = FakePool.sources
        try:
            self.app.pool = FakePool()
            FakePool.sources = [
                {"id": "s1", "name": "sub", "url": "https://sub.example/sub",
                 "enabled": True, "order": 0, "cron": "*/5 * * * *",
                 "next_run": 1700000300.0}]
            before = json.loads(json.dumps(FakePool.sources))
            with mock.patch.object(self.app, "fetch_source") as fetcher:
                for expr in ("0 0 31 2 *", "0 0 30 2 *"):
                    with self.subTest(expr=expr):
                        code, data = self.req(
                            "/api/v1/config/import_url", "POST",
                            json.dumps({"url": "https://sub.example/new",
                                        "cron": expr}))
                        self.assertEqual(400, code, data)
                        self.assertIn("没有匹配时刻", data["error"])
                        self.assertEqual([], fetcher.call_args_list,
                                         "永不匹配 cron 必须在拉取前拒绝")
                        self.assertEqual(before, FakePool.sources,
                                         "拒绝后不得改原来源/cron")
        finally:
            self.app.pool = old_pool
            FakePool.sources = old_sources

    def test_import_url_invalid_cron_400_without_fetch(self):
        old_pool = self.app.pool
        try:
            self.app.pool = FakePool()
            with mock.patch.object(self.app, "fetch_source") as fetcher:
                code, data = self.req(
                    "/api/v1/config/import_url", "POST",
                    json.dumps({"url": "https://sub.example/sub",
                                "cron": "* * *"}))
            self.assertEqual(400, code, data)
            self.assertIn("cron", data["error"])
            self.assertIn("5 段", data["error"])
            self.assertEqual([], fetcher.call_args_list,
                             "非法 cron 必须在拉取前拒绝")
        finally:
            self.app.pool = old_pool

    def test_import_url_impossible_cron_400_without_fetch(self):
        old_pool = self.app.pool
        try:
            self.app.pool = FakePool()
            with mock.patch.object(self.app, "fetch_source") as fetcher:
                code, data = self.req(
                    "/api/v1/config/import_url", "POST",
                    json.dumps({"url": "https://sub.example/sub",
                                "cron": "0 0 31 2 *"}))
            self.assertEqual(400, code, data)
            self.assertIn("cron", data["error"])
            self.assertIn("没有匹配时刻", data["error"])
            self.assertEqual([], fetcher.call_args_list,
                             "语法合法但永不匹配的 cron 也必须在拉取前拒绝")
        finally:
            self.app.pool = old_pool


class TestAuthHonesty(unittest.TestCase):
    """item 112：鉴权结论要有唯一判据，而且两个回执都带出去。

    改前服务端只在 `/api/v1/auth` 回了 `auth_required`，面板一个字没读（`boot()` 只看
    200/401），所以没设 `MPOOL_TOKEN` 时照样弹登录层、随便输都能进；`.env.example` 里的
    `changeme` 和真 token 也没有任何区别。判据收进 `auth_state()` 之后，这组用例钉住：

    * 空 token → `required:false, weak:true`，reason 能读到「同网段」与四类可写操作；
    * `changeme`（大小写变体）→ `required:true, weak:true`，reason 说清是公开示例值；
    * 真 token → `weak:false`，reason 里没有警告字样（空态不许假警报）；
    * `/api/v1/status` 的 `auth` 段与 `/api/v1/auth` 走同一处判据；
    * 端到端：不设 `MPOOL_TOKEN` 时真 Handler + FakePool + 真 HTTP 回
      `required:false, weak:true`。
    """

    httpd = None
    port = None

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.config = make_config(cls._tmp.name, token="")
        cls.app = make_app(FakePool(), cls.config, log=lambda s: None)
        cls.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(cls.app, cls.config))
        cls.port = cls.httpd.server_address[1]
        cls._thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._thread.join(timeout=5)
        cls._tmp.cleanup()

    def req(self, path, token=None):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path))
        if token is not None:
            req.add_header("X-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_empty_token_says_who_can_change_things(self):
        state = views.auth_state("")
        self.assertFalse(state["required"])
        self.assertTrue(state["weak"])
        self.assertIn("同网段", state["reason"], "空 token 的 reason 必须能读到「同网段」")
        for word in ("端口条目", "设置", "重载", "导入订阅"):
            self.assertIn(word, state["reason"],
                          "空 token 的后果要写清（%s）：%s" % (word, state["reason"]))
        self.assertNotEqual(state["reason"].strip(), "不安全", "不是一句「不安全」就完了")

    def test_example_token_is_weak_case_insensitive(self):
        for token in ("changeme", "ChangeMe", "CHANGEME", " changeme "):
            state = views.auth_state(token)
            self.assertTrue(state["required"], "示例值 %r 也是要填 token 的" % token)
            self.assertTrue(state["weak"], "示例值 %r 必须被判成 weak" % token)
            self.assertIn(".env.example", state["reason"])
            self.assertIn("示例", state["reason"])
            self.assertIn("公开", state["reason"])
            self.assertIn("等于没有 token", state["reason"])

    def test_real_token_is_not_a_warning(self):
        state = views.auth_state("s3cret-abc-123")
        self.assertTrue(state["required"])
        self.assertFalse(state["weak"])
        for word in ("不安全", "等于没有", "示例", "公开", "任何人", "警告", "风险"):
            self.assertNotIn(word, state["reason"],
                             "强 token 的 reason 不许带警告字样：%s" % state["reason"])

    def test_auth_endpoint_carries_the_verdict(self):
        with mock.patch.object(self.config, "token", "changeme"):
            code, data = self.req("/api/v1/auth", token="changeme")
        self.assertEqual(code, 200)
        self.assertTrue(data["auth_required"], "旧字段保持不变，老客户端还能读")
        self.assertTrue(data["required"])
        self.assertTrue(data["weak"])
        self.assertIn("示例", data["reason"])

    def test_status_carries_the_same_verdict(self):
        with mock.patch.object(self.config, "token", "changeme"):
            code, data = self.req("/api/v1/status", token="changeme")
        self.assertEqual(code, 200)
        self.assertEqual(data["status"]["auth"], views.auth_state("changeme"),
                         "/status 的 auth 段与 /api/v1/auth 必须是同一处判据")

    def test_strong_token_status_has_no_warning(self):
        with mock.patch.object(self.config, "token", "s3cret-abc-123"):
            code, data = self.req("/api/v1/status", token="s3cret-abc-123")
        self.assertEqual(code, 200)
        self.assertTrue(data["status"]["auth"]["required"])
        self.assertFalse(data["status"]["auth"]["weak"])

    def test_end_to_end_without_token_says_not_required(self):
        # 真实 Handler + FakePool + 真 HTTP，不设 MPOOL_TOKEN、请求也不带 token：
        # 服务端必须把「这里根本不要求鉴权」说出来，而不是再回一个 401/200 让人猜。
        with mock.patch.object(self.config, "token", ""):
            code_auth, auth = self.req("/api/v1/auth")
            code_status, status = self.req("/api/v1/status")
        self.assertEqual(code_auth, 200)
        self.assertFalse(auth["auth_required"])
        self.assertFalse(auth["required"])
        self.assertTrue(auth["weak"])
        self.assertIn("同网段", auth["reason"])
        self.assertEqual(code_status, 200)
        self.assertEqual(status["status"]["auth"],
                         {k: auth[k] for k in ("required", "weak", "reason")},
                         "两个回执的鉴权结论必须是同一份")


class TestPanelVersionSource(unittest.TestCase):
    """「线上跑的是哪一版」必须问得出来源，而且不能替没查过的树担保。

    2026-12-13 实测线上（NAS 镜像）：`{"commit": "", "source": "mtime", "dirty": false}`
    ——容器里没有 `.git`，版本只能翻部署日志；`dirty: false` 更是没有证据的判断。
    """

    def test_image_build_reports_the_commit_it_was_built_from(self):
        # 容器里的面板没有 .git：CI 的 GIT_SHA build-arg 经 Dockerfile 写成 MPOOL_BUILD_COMMIT，
        # 这是唯一能问出「我是哪个 commit 变的」的来源。
        sha = "04647dba90fdee1234567890abcdef1234567890"
        with mock.patch.dict(os.environ, {"MPOOL_BUILD_COMMIT": sha}, clear=False):
            pv = version_mod.panel_version(ROOT_DIR)
        self.assertEqual(pv["source"], "image")
        self.assertEqual(pv["commit"], "04647dba90fd")   # 前 12 位，与镜像 tag 对得上
        self.assertIs(pv["dirty"], False)                # 镜像里的文件就是那一版编译产物

    def test_env_sha_wins_over_a_dirty_checkout(self):
        # 镜像里同时留着垃圾 .git 时也不能报成 +dirty：构建 sha 才是那一版的真相
        with mock.patch.dict(os.environ, {"MPOOL_BUILD_COMMIT": "abcdef1234567890"}, clear=False):
            pv = version_mod.panel_version(ROOT_DIR)
        self.assertEqual(pv["commit"], "abcdef123456")
        self.assertNotIn("+dirty", pv["commit"])

    def test_without_git_the_tree_is_unknown_not_clean(self):
        # 没有 .git 的源码包：dirty 只能是 None（未知）。写 false = 替没查过的树担保。
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MPOOL_BUILD_COMMIT", None)
            with mock.patch.object(version_mod.subprocess, "check_output", side_effect=OSError):
                pv = version_mod.panel_version(ROOT_DIR)
        self.assertEqual(pv["source"], "mtime")
        self.assertEqual(pv["commit"], "")
        self.assertIsNone(pv["dirty"])

    def test_git_checkout_reports_twelve_chars(self):
        # 12 位而不是 git 默认 7 位：部署回执与镜像 tag 都用前 12 位，长度不一致全靠人眼数位
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MPOOL_BUILD_COMMIT", None)
            pv = version_mod.panel_version(ROOT_DIR)
        if pv["source"] != "git":
            self.skipTest("这份检出没有 .git（源码包）")
        self.assertEqual(len(pv["commit"].split("+")[0]), 12)
        self.assertIsInstance(pv["dirty"], bool)


class TestLocalNodeView(unittest.TestCase):
    """「本地节点」页递给别人的地址：每个节点先回答「这个口上有没有人在听」。

    2026-12-13（item 89）的教训：这一族前面每一处都是「把地址递出去之前先问一句」——
    `/api/v1/pick` 口上是别人的服务时回 409（#72）、「连接信息」对话框在地址前插
    一行 `# ⚠`（#69）、API 页的示例命令先挑一条能跑通的（#86）。剩下这一页同时递给
    三种消费者：可复制的 vmess 链接、`/local-node.yaml` 订阅、`/local-merged.yaml`
    合并订阅。它们以前只说「地址长什么样」：公网 IP 探不到时链接里就是
    `add: <服务器公网IP>`，CF 那个还标着「推荐」，而镜像里根本没装 sing-box
    （`.dockerignore` 把 `bin` 排除了），8443 上从来没有 listener。

    这一组真起 listener（`port_listening` 只能真连一次才验得出来）喂真 `local_view`。
    """

    @staticmethod
    @contextlib.contextmanager
    def _listen():
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(8)
        try:
            yield srv_sock.getsockname()[1]
        finally:
            srv_sock.close()

    @staticmethod
    def _closed_port():
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        port = srv_sock.getsockname()[1]
        srv_sock.close()
        return port

    def _pool(self, cf_port, direct_port):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": direct_port, "cfws_port": cf_port,
                   "cf_base": "example.live"}
        p.log = lambda s: None
        return p

    def _view(self, p, ip="1.2.3.4", age=125):
        with tempfile.TemporaryDirectory() as d:
            config = make_config(d)
            probe = PublicIpProbe(
                config, cache={"ip": ip, "ts": 1_700_000_000.0},
                clock=lambda: 1_700_000_000.0 + (age or 0))
            app = make_app(p, config, log=lambda s: None, public_ip_probe=probe)
            return app.local_view({"Host": "nas.example.live"})

    def test_both_listeners_hand_out_real_addresses(self):
        with self._listen() as cf_port, self._listen() as direct_port:
            view = self._view(self._pool(cf_port, direct_port), age=125)
        self.assertEqual(set(view["vmess_urls"]), {"cf", "direct"})

        def decode(link):
            import base64
            self.assertTrue(link.startswith("vmess://"))
            return json.loads(base64.b64decode(link[len("vmess://"):]).decode("utf-8"))

        self.assertEqual(decode(view["vmess_urls"]["cf"])["add"], "%d-example.live" % cf_port)
        self.assertEqual(decode(view["vmess_urls"]["direct"])["add"], "1.2.3.4")
        self.assertEqual(view["public_ip_age_s"], 125)
        self.assertEqual([n["available"] for n in view["nodes"]], [True, True])
        self.assertIn("1.2.3.4-直连IP", view["snippets"]["clash"])

    def test_no_listener_means_no_address(self):
        """两个口都没人在听：一个地址都不递，并说清是哪种「没有」。"""
        p = self._pool(self._closed_port(), self._closed_port())
        view = self._view(p)
        self.assertEqual(view["vmess_urls"], {})
        self.assertNotIn("vmess://", view["snippets"]["clash"])
        reasons = {n["kind"]: n["reason"] for n in view["nodes"]}
        self.assertIn(str(p.local["cfws_port"]), reasons["cf"])
        self.assertIn("%d" % p.local["vless_port"], reasons["direct"])
        # 占位符绝不许出现在任何会被复制走的地方
        self.assertNotIn("<服务器公网IP>", json.dumps(view, ensure_ascii=False))

    def test_unknown_public_ip_is_said_not_guessed(self):
        """公网 IP 没探到：直连那一条不生成，并且明写「还没探到」，不写 <未知> 当地址。"""
        with self._listen() as cf_port:
            view = self._view(self._pool(cf_port, self._closed_port()), ip="")
        self.assertEqual(view["public_ip"], "")
        self.assertIsNone(view["public_ip_ts"])
        self.assertIsNone(view["public_ip_age_s"], "不知道是哪次探的就得是 None，不是 0")
        self.assertNotIn("direct", view["vmess_urls"])
        direct = {n["kind"]: n for n in view["nodes"]}["direct"]
        self.assertFalse(direct["available"])
        self.assertIn("还没探到本机公网 IP", direct["reason"])

    def test_cf_reason_does_not_blame_the_domain_when_it_was_learned(self):
        """域名学到了、口上没人听：原因必须是 sing-box，不是「域名没学习到」。"""
        with self._listen() as direct_port:
            view = self._view(self._pool(self._closed_port(), direct_port))
        cf = {n["kind"]: n for n in view["nodes"]}["cf"]
        self.assertFalse(cf["available"])
        self.assertNotIn("域名还没学习到", cf["reason"])
        self.assertIn("sing-box", cf["reason"])


class TestLocalNodeYamlRoute(unittest.TestCase):
    """下载那份订阅走同一句判据：给不出真地址就 409，不给文件。

    订阅是「下载一次、用很久」的东西——用户装上之后不会再回来看这一页，所以
    「这次有没有节点」只能在这一刻说清楚。
    """

    def setUp(self):
        self.saved = []

    @contextlib.contextmanager
    def _server(self, cf_port, direct_port):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": direct_port, "cfws_port": cf_port,
                   "cf_base": "example.live"}
        p.log = lambda s: None
        tmp = tempfile.TemporaryDirectory()
        config = make_config(tmp.name)
        app = make_app(p, config, log=lambda s: None)
        httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(app, config))
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        with mock.patch.object(app, "public_ip", lambda: "1.2.3.4"), \
                mock.patch.object(app, "save_local_node_file",
                                  lambda text=None: self.saved.append(text)):
            try:
                yield "http://127.0.0.1:%d/local-node.yaml" % port
            finally:
                httpd.shutdown()
                httpd.server_close()
                tmp.cleanup()

    def _get(self, url):
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_route_refuses_with_409_when_nothing_listens(self):
        with self._server(TestLocalNodeView._closed_port(),
                          TestLocalNodeView._closed_port()) as url:
            code, body = self._get(url)
        self.assertEqual(code, 409, "口上没人在听时必须 409，不能给文件：%s" % body[:300])
        self.assertIn("CF", body)
        self.assertIn("直连IP", body)
        self.assertEqual(self.saved, [], "没有节点的订阅不许写到 configs/local-node.yaml")

    def test_route_serves_the_file_when_a_listener_is_up(self):
        with TestLocalNodeView._listen() as direct_port:
            with self._server(TestLocalNodeView._closed_port(), direct_port) as url:
                code, body = self._get(url)
        self.assertEqual(code, 200)
        self.assertIn("-直连IP", body)
        self.assertNotIn("<服务器公网IP>", body)
        # 下载到的和存盘的是同一份（各探一次口会得到两份不一样的真相）
        self.assertEqual(self.saved, [body])


class TestDesignGuards(unittest.TestCase):
    """把 UI 自查接进测试：亮暗两侧的断言必须在 `run_all.py` 里就红，
    只靠手动跑 node 脚本等于没有守卫。"""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _run(self, script):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        path = os.path.join(self.ROOT, "tools", script)
        if not os.path.exists(path):
            self.skipTest("缺 %s" % script)
        proc = subprocess.run([node, path], capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "%s 失败：\n%s\n%s" % (script, proc.stdout[-3000:], proc.stderr[-1000:]))

    def test_ui_audit_passes(self):
        """圆角/字号/字重白名单、令牌三块一致、禁用色、卡片不投影、单色图表。"""
        self._run("ui-audit.mjs")

    def test_contrast_passes(self):
        """亮暗两侧的文字对比度实测 ≥ 4.5:1，含状态 chip 在普通行与选中行两种底上。"""
        self._run("contrast-check.mjs")


if __name__ == "__main__":
    unittest.main(verbosity=1)


class TestNodeTestParallelApi(unittest.TestCase):
    """item 221：settings test_parallel 与 nodes/test analyze_only 路由契约。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mpool-api-221-")
        self.root = self.tmp
        self.pool = ContractPoolFor221()
        self.config = make_config(self.root, token="")
        self.app = make_app(self.pool, self.config, log=lambda s: None)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, self.config))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)

    def _req(self, path, method="GET", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Content-Type": "application/json"}
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        raw = r.read().decode("utf-8")
        conn.close()
        return r.status, json.loads(raw)

    def test_settings_get_and_invalid_test_parallel(self):
        code, data = self._req("/api/v1/settings")
        self.assertEqual(200, code)
        self.assertEqual(8, data["settings"]["test_parallel"])
        code, data = self._req("/api/v1/settings", "POST",
                               json.dumps({"test_parallel": 4}))
        self.assertEqual(200, code, data)
        self.assertEqual(4, data["settings"]["test_parallel"])
        code, data = self._req("/api/v1/settings", "POST",
                               json.dumps({"test_parallel": 0}))
        self.assertEqual(409, code)
        self.assertIn("test_parallel", data.get("error", ""))
        code, data = self._req("/api/v1/settings", "POST",
                               json.dumps({"test_parallel": "x"}))
        self.assertEqual(400, code)
        self.assertIn("test_parallel", data.get("error", ""))

    def test_nodes_test_analyze_only_scopes_ipq_without_measuring(self):
        before = len(self.pool.proxy_calls)
        code, data = self._req("/api/v1/nodes/test", "POST",
                               json.dumps({"nodes": ["a", "b"], "analyze_only": True}))
        self.assertEqual(200, code, data)
        self.assertTrue(data["ok"])
        self.assertEqual(["a", "b"], data["scope"])
        self.assertEqual(0, len(self.pool.proxy_calls) - before, "analyze_only 不得重测延迟")
        self.assertEqual({"scope": ["a", "b"]}, self.pool.ipq_scope_kwargs)
        self.assertEqual("ok", data["ipq"]["status"])
        code, data = self._req("/api/v1/nodes/test", "POST",
                               json.dumps({"analyze_only": True}))
        self.assertEqual(400, code)
        self.assertIn("analyze_only", data.get("error", ""))


class ContractPoolFor221(FakePool):
    """带 settings 校验与 analyze_only 记录的假池子。"""

    def __init__(self):
        self.settings = dict(m.DEFAULT_SETTINGS)
        self.proxy_calls = []
        self.ipq_scope_kwargs = None

    def update_settings_with_report(self, patch):
        if "test_parallel" in patch:
            val = patch["test_parallel"]
            if isinstance(val, bool) or not isinstance(val, int):
                raise ValueError("test_parallel 需为整数（1-64）")
            if not 1 <= val <= 64:
                raise m.PoolError("test_parallel 需在 1-64 之间")
            self.settings["test_parallel"] = val
        return {"settings": dict(self.settings), "zone_sync": None,
                "saved": True, "write": None}

    def refresh_delays(self, nodes=None):
        if nodes:
            self.proxy_calls.extend(list(nodes))
        return {n: 100 for n in (nodes or self.node_list)}

    def analyze_delays(self, scope):
        self.ipq_scope_kwargs = {"scope": list(scope)}
        return {"checked": 1, "status": "ok", "geo_enabled": True}
