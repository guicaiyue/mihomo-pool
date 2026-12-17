import contextlib
import copy
import errno
import json
import os
import socket
import sys
import threading
import shutil
import tempfile
import time
import unittest
import unittest.mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mihomo_mgr as m
import portpool

# 用例里那个假池子会被写一次 local.json（`save_local` 落在 `local_path` 上）。以前它写在
# `/tmp/mpool-test-local-<pid>.json`、从不删——跑一次门禁就在 /tmp 留一个文件，2026-12-13
# 数了一下已经攒了 195 个。现在给它一个自己的临时目录，进程退出时整目录收掉。
LOCAL_TMPDIR = tempfile.mkdtemp(prefix="mpool-test-local-")


def tearDownModule():
    shutil.rmtree(LOCAL_TMPDIR, ignore_errors=True)


def _port_was_stolen_note(port):
    """「free_port() 之后这个口被别的进程抢走」的人话说明，给断言当 msg 用。

    ``portpool.free_port()`` 只保证探的那一刻口是空的：返回口号到用例真去连/真去
    查之间还有几微秒，同机别的进程（另一套门禁、临时服务）可以正好占走。这时断言
    看到的是 foreign / ok，看起来像 listener 判据坏了，其实重跑一次这条用例就好。
    把这句写进失败信息，省下「这次改动是不是把测试弄坏了」那趟排查。
    """
    return ("端口 %d 在 portpool.free_port() 之后被别的进程抢走了："
            "这不是 listener 判据坏了，重跑一次这条用例即可" % port)


# 生产代码对**新条目**先查宿主占用（`mihomo_mgr.host_port_busy`），再跑字段口径校验。
# 端口要是正好被抢走，它抛的第一条错也是 `PoolError`——裸 `assertRaises(m.PoolError)`
# 照样通过，字段校验一次没跑。这一族里最坏的长相不是红，是**假绿**：绿得看起来
# 这一轮验过了。下面两个助手把它挑出来改报断言失败。
_PORT_TAKEN_WORDS = "已被别的进程占用"


def _stolen_port_assertion(port, exc, what="这一条要验的是字段口径，不是宿主占用"):
    """把「口被抢」这条 PoolError 改报成断言失败（带「重跑一次」那句人话）。"""
    return AssertionError(
        "%s（%s；原始报错：%s）" % (_port_was_stolen_note(port), what, exc))


def _expect_pool_error(pool, payload, why):
    """调用 ``save_port_entry``，断言它按 ``why`` 说的那条判据抛 ``PoolError``。

    与 ``assertRaises(m.PoolError)`` 只差一处：端口被抢时生产代码先抛的是「已被别的
    进程占用」，那也是 ``PoolError``，裸 ``assertRaises`` 会把它算成通过——字段校验
    一次没跑，用例却绿了。这里把「被抢」单独挑出来改报 ``AssertionError``：假绿变红，
    红的信息指向重跑。
    """
    try:
        pool.save_port_entry(payload)
    except m.PoolError as exc:
        if _PORT_TAKEN_WORDS in str(exc):
            raise _stolen_port_assertion(payload.get("port"), exc)
        return exc
    raise AssertionError("预期 PoolError（%s），实际存下来了：%r" % (why, payload))


def _save_entry(pool, payload):
    """预期成功的 ``save_port_entry``：口被抢时失败信息里直接说「重跑一次」。

    存下来什么、落不落盘全照旧，只把「被抢」这种环境窗口从产品口径的「已被别的进程
    占用……换个端口，或先停掉占着它的服务」改成人话，省下「这次改动是不是把产品弄
    坏了」那趟排查。
    """
    try:
        return pool.save_port_entry(payload)
    except m.PoolError as exc:
        if _PORT_TAKEN_WORDS in str(exc):
            raise _stolen_port_assertion(payload.get("port"), exc,
                                         "这一条要验的是能存下来")
        raise


class TestNoTmpLitter(unittest.TestCase):
    """假池子写的 local.json 不许再散落在 /tmp 根上。

    它是每个用例都会碰一次的写入路径（`learn_cf_base` / `save_local`）。写进一个自己的
    临时目录、模块结束整目录删掉；退回去写 `/tmp/mpool-test-local-<pid>.json` 的话，
    跑一次门禁留一个文件，而且 pid 复用那天还可能读到上一次的残留。
    """

    def test_local_json_lives_in_the_temp_dir_that_gets_removed(self):
        p = TestInject._fake_pool(TestInject("test_local_listeners_pinned_direct"))
        self.assertEqual(os.path.dirname(p.local_path), LOCAL_TMPDIR)
        # 真的写一次（learn_cf_base 就会落一次盘）：文件必须落在那个目录里
        self.assertTrue(p.learn_cf_base("8443-deadbeef12345678.monkeycode-ai.live"))
        self.assertTrue(os.path.exists(os.path.join(LOCAL_TMPDIR, "local.json")),
                        "假池子把 local.json 写到别处去了")


class TestKeywords(unittest.TestCase):
    def test_split_supports_chinese_comma(self):
        self.assertEqual(m.keywords_split("家庭, 香港，日本 "), ["家庭", "香港", "日本"])

    def test_match_empty_matches_all(self):
        self.assertTrue(m.keywords_match("anything", ""))

    def test_match_or_case_insensitive(self):
        self.assertTrue(m.keywords_match("🇭🇰 香港 01", "家庭,香港"))
        self.assertTrue(m.keywords_match("HK-IPLC", "hk"))
        self.assertFalse(m.keywords_match("🇯🇵 日本 01", "香港,家庭"))

    def test_stable_index_bounds_and_stability(self):
        self.assertEqual(m.stable_index("acc-1", 5), m.stable_index("acc-1", 5))
        for key in ("a", "b", "account-42", "关键词", None):
            self.assertLess(m.stable_index(key, 7), 7)
        with self.assertRaises(m.PoolError):
            m.stable_index("x", 0)


class TestDelayCache(unittest.TestCase):
    def test_ttl_expiry(self):
        import time
        c = m.DelayCache()
        c.put("a", 100)
        self.assertEqual(c.fresh(30), {"a": 100})
        with c._lock:
            c._d["a"] = (time.time() - 60, 100)
        self.assertEqual(c.fresh(30), {})
        self.assertEqual(c.all(), {"a": 100})

    def test_bulk_put_marks_failures(self):
        c = m.DelayCache()
        c.bulk_put({"a": 120, "b": None})
        self.assertEqual(c.fresh(30), {"a": 120, "b": None})


class TestInject(unittest.TestCase):
    def _doc(self):
        return {
            "mixed-port": 7890,
            "port": 8080,
            "allow-lan": True,
            "mode": "rule",
            "proxies": [
                {"name": "🇭🇰 香港 01", "type": "ss", "server": "1.1.1.1", "port": 443, "cipher": "aes-128-gcm", "password": "x"},
                {"name": "home-01", "type": "ss", "server": "2.2.2.2", "port": 443, "cipher": "aes-128-gcm", "password": "y"},
            ],
            "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": ["🇭🇰 香港 01", "home-01"]}],
            "listeners": [{"name": "old", "type": "mixed", "port": 7899}],
        }

    def _fake_pool(self):
        p = m.Pool.__new__(m.Pool)
        p.controller_addr = "127.0.0.1:9090"
        p.secret = "sec"
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.port_entries = []
        p.entry_skips = {}
        p.entry_groups = {}
        p.runtime_ok = False
        p.node_list = []
        p.ipq_port = 7894
        p.last_delays = {}
        # 真实 Pool 在 __init__ 里就建好测速缓存（_phase2_doc 要连同「这批数是哪一刻的」
        # 一起生成提示）：用例别造一个应用从不产生的形状。
        p.cache = m.DelayCache()
        p.node_quality = {}
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893, "vless_port": 17990, "cfws_port": 8443, "cf_base": "example.live"}
        p.local_path = os.path.join(LOCAL_TMPDIR, "local.json")
        # status() 要报「这次启动有哪些状态文件读不出来」：真实 Pool 在 __init__ 里就
        # 有这两个目录和这张表，用例池也得有，否则 status 直接 AttributeError。
        p.runtime_dir = LOCAL_TMPDIR
        p.cfg_dir = LOCAL_TMPDIR
        p.state_errors = []
        p.log = lambda s: None
        return p

    def test_local_listeners_pinned_direct(self):
        p = self._fake_pool()
        by_name = {l["name"]: l for l in p._local_listeners()}
        self.assertEqual(by_name["HUB-IN-LOCAL"]["type"], "mixed")
        self.assertEqual(by_name["HUB-IN-LOCAL"]["proxy"], "DIRECT")
        v = by_name["HUB-IN-LOCAL-VMESS"]
        self.assertEqual((v["type"], v["port"]), ("vmess", 17990))
        self.assertEqual(v["users"][0]["uuid"], "u-1")
        self.assertNotIn("ws-transport", v)

    def test_cf_domain_learning(self):
        p = self._fake_pool()
        self.assertEqual(p.cf_domain(), "8443-example.live")
        self.assertFalse(p.learn_cf_base("8.8.8.8"))
        self.assertFalse(p.learn_cf_base("localhost:8006"))
        self.assertFalse(p.learn_cf_base("127.0.0.1:8006"))
        self.assertTrue(p.learn_cf_base("8443-deadbeef12345678.monkeycode-ai.live"))
        self.assertEqual(p.local["cf_base"], "deadbeef12345678.monkeycode-ai.live")
        self.assertEqual(p.cf_domain(), "8443-deadbeef12345678.monkeycode-ai.live")

    def test_node_display_name_defaults_to_ip(self):
        p = self._fake_pool()
        self.assertEqual(p.node_display_name("1.2.3.4"), "1.2.3.4")
        p.settings["node_name"] = "家庭宽带"
        self.assertEqual(p.node_display_name("1.2.3.4"), "家庭宽带")

    def test_port_order_alive_first(self):
        p = TestInject._fake_pool(self)
        p.last_delays = {"fast": 80, "slow": 400, "dead": "x"}
        order = p._port_order(["dead", "slow", "unknown-node", "fast", "zz"])
        self.assertEqual(order[:2], ["fast", "slow"])
        self.assertEqual(order[2:4], ["unknown-node", "zz"])
        self.assertEqual(order[-1], "dead")

    def test_singbox_config_keeps_only_the_direct_cf_inbound(self):
        # 共享出口退场后，CF-固定/轮换/分配三条桥没有终点了，不能留成连不上的节点。
        p = TestInject._fake_pool(self)
        cfg = p._singbox_config()
        self.assertEqual([i["tag"] for i in cfg["inbounds"]], ["cfws-in"])
        self.assertEqual([i["listen_port"] for i in cfg["inbounds"]], [8443])
        self.assertEqual([o["tag"] for o in cfg["outbounds"]], ["direct"])
        self.assertNotIn("route", cfg)

    def test_ipq_score(self):
        self.assertEqual(m.ipq_score({}), (100, "住宅"))
        self.assertEqual(m.ipq_score({"mobile": True}), (100, "住宅"))
        s, kind = m.ipq_score({"hosting": True})
        self.assertEqual((s, kind), (65, "机房"))
        s, kind = m.ipq_score({"hosting": True, "proxy": True})
        self.assertEqual((s, kind), (40, "代理"))
        self.assertEqual(m.ipq_score({"proxy": True, "mobile": True}), (80, "代理"))

    def test_ipq_score_dual_source(self):
        self.assertEqual(m.ipq_score({"risk_score": 0}), (100, "住宅"))
        s, kind = m.ipq_score({"hosting": True, "risk_score": 80})
        self.assertEqual((s, kind), (42, "机房"))
        s, _ = m.ipq_score({"risk_score": 30, "is_vpn": True})
        self.assertEqual(s, 78)
        self.assertIsNone(m.ipq_risk_label(None))
        self.assertEqual(m.ipq_risk_label(75), "高风险")
        self.assertEqual(m.ipq_risk_label(40), "中风险")
        self.assertEqual(m.ipq_risk_label(39), "低风险")

    def test_ipq_asn_keyword(self):
        # vpngate-clean-mihomo 口径：ASN/ISP 文本命中托管/VPN 关键词 → -15
        self.assertEqual(m.ipq_asn_kw({"as": "AS9848 Yancy Limited"}), [])
        self.assertEqual(m.ipq_asn_kw({"as": "AS16509 Amazon Cloud"}), ["cloud"])
        self.assertEqual(m.ipq_asn_kw({"isp": "OVH SAS"}), ["ovh"])
        self.assertEqual(m.ipq_asn_kw({"isp": "阿里云"}), ["云"])
        self.assertEqual(m.ipq_asn_kw({"company": {"name": "Hetzner Online"}}), ["hetzner"])
        s, kind = m.ipq_score({"as": "AS14061 DigitalOcean"})
        self.assertEqual((s, kind), (85, "住宅"))
        s, kind = m.ipq_score({"hosting": True, "isp": "Some VPS Ltd"})
        self.assertEqual((s, kind), (50, "机房"))
        self.assertEqual(m.ipq_score({}), (100, "住宅"))

    def test_probe_listener(self):
        p = TestInject._fake_pool(self)
        by_name = {l["name"]: l for l in p._probe_listener()}
        self.assertEqual(by_name["HUB-IN-PROBE"]["port"], 7894)
        self.assertEqual(by_name["HUB-IN-PROBE"]["proxy"], m.GROUP_PROBE)
        self.assertEqual(by_name["HUB-IN-PROBE"]["listen"], "127.0.0.1")
        self.assertNotIn("HUB-IN-7890", by_name)

    def test_ipq_probe_without_port(self):
        import threading as _th
        with tempfile.TemporaryDirectory() as d:
            p = TestInject._fake_pool(self)
            p.settings["ipq_enabled"] = 1
            p._lock = _th.RLock()
            p.node_list = ["port-a", "grp-b", "dead-c"]
            p.last_delays = {"port-a": 50, "grp-b": 80, "dead-c": "x"}
            p._ipq_path = os.path.join(d, "ipq.json")
            p._ipq_cache = {"ips": {}, "node_ip": {}}
            selects = []

            class FakeCtrl:
                def select(self, group, name):
                    selects.append((group, name))

            p.ctrl = FakeCtrl()
            # 没有逐节点端口了，所有节点都经探测口量出口 IP。
            pips = {"7894": "2.2.2.2"}
            p._exit_ip_via_port = lambda port: pips.get(str(port))
            # 四个源都返回 (数据, 失败原因)：None 原因是「没重问/没数据」，不是挂。
            p._ipq_query = lambda ips: ({ip: {"query": ip, "isp": "Residential ISP %s" % ip[-1]} for ip in ips}, None)
            p._ipq_query_ipapi = lambda ip: (None, None)
            p._ipq_query_proxycheck = lambda ip: (None, None)
            p._ipq_query_sfs = lambda ip: (None, None)
            res = p.check_ip_quality()
            self.assertEqual(res["checked"], 2)
            self.assertEqual(res["probed"], 2)
            self.assertEqual(sorted(selects), sorted([(m.GROUP_PROBE, "grp-b"), (m.GROUP_PROBE, "port-a")]))
            self.assertEqual(p.node_quality["port-a"]["ip"], "2.2.2.2")
            self.assertEqual(p.node_quality["grp-b"]["ip"], "2.2.2.2")
            self.assertNotIn("dead-c", p.node_quality)
            selects.clear()
            res2 = p.check_ip_quality()
            self.assertEqual((res2["checked"], res2["probed"]), (2, 0))
            self.assertEqual(selects, [])
            self.assertEqual(p._ipq_cache["node_ip"]["grp-b"]["ip"], "2.2.2.2")
            p2 = TestInject._fake_pool(self)
            p2._ipq_path = p._ipq_path
            p2._ipq_cache = {"ips": {}, "node_ip": {}}
            p2.node_quality = {}
            p2._load_ipq()
            self.assertEqual(p2._ipq_cache["node_ip"]["grp-b"]["ip"], "2.2.2.2")

    def test_port_order_quality_first(self):
        p = TestInject._fake_pool(self)
        p.last_delays = {"dirty-fast": 50, "clean-slow": 300}
        import time as _t
        p.node_quality = {
            "clean-slow": {"score": 95, "ts": _t.time()},
            "dirty-fast": {"score": 40, "ts": _t.time()},
        }
        self.assertEqual(p._port_order(["dirty-fast", "clean-slow"])[0], "clean-slow")
        self.assertEqual(p._qkey("dirty-fast"), (-38, 50))
        stale = {"score": 95, "ts": _t.time() - 200000}
        p.node_quality["clean-slow"] = stale
        self.assertEqual(p._qscore("clean-slow"), 60)

    def test_eff_score_delay_and_proxy_penalty(self):
        # 综合分 = 纯度 − min(50, 延迟/20) − 代理 8：快而干净的节点优先拿端口
        import time as _t
        p = TestInject._fake_pool(self)
        now = _t.time()
        p.last_delays = {"fast-clean": 76, "slow-clean": 774, "fast-proxy": 80, "mid-clean": 200}
        p.node_quality = {
            "fast-clean": {"score": 100, "kind": "住宅", "ts": now},
            "slow-clean": {"score": 100, "kind": "住宅", "ts": now},
            "fast-proxy": {"score": 80, "kind": "代理", "ts": now},
            "mid-clean": {"score": 96, "kind": "住宅", "ts": now},
        }
        self.assertEqual(p._eff_score("fast-clean"), 97)
        self.assertEqual(p._eff_score("slow-clean"), 62)
        self.assertEqual(p._eff_score("fast-proxy"), 68)
        self.assertEqual(p._eff_score("mid-clean"), 86)
        self.assertEqual(
            p._port_order(list(p.last_delays)),
            ["fast-clean", "mid-clean", "fast-proxy", "slow-clean"],
        )

    def test_update_ipq_enabled(self):
        with tempfile.TemporaryDirectory() as d:
            p = TestSettings._pool(self, d)
            self.assertEqual(p.update_settings({"ipq_enabled": 0})["ipq_enabled"], 0)
            self.assertEqual(p.update_settings({"ipq_enabled": True})["ipq_enabled"], 1)
            self.assertEqual(p.update_settings({"ipq_enabled": "0"})["ipq_enabled"], 0)

    def test_ipq_score_multi_source(self):
        self.assertEqual(m.ipq_score({"pc_risk": 20}), (90, "住宅"))
        s, kind = m.ipq_score({"pc_risk": 60, "pc_type": "VPN"})
        self.assertEqual((s, kind), (62, "代理"))
        self.assertEqual(m.ipq_score({"sfs_appears": 2}), (75, "住宅"))
        s, kind = m.ipq_score({"pc_type": "Hosting"})
        self.assertEqual(kind, "机房")

    @staticmethod
    @contextlib.contextmanager
    def _listen(port=0):
        """在 127.0.0.1 上真起一个 listener（只 listen 不 accept，连接会进 backlog）。

        「这个口上有没有人在听」这条判据只能真去连一次才验得出来——把
        `port_listening` mock 掉就等于把被测的东西换掉了。yield 的是端口号。
        """
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(8)
        try:
            yield srv.getsockname()[1]
        finally:
            srv.close()

    @staticmethod
    def _closed_port():
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.close()
        return port

    def _pool_on(self, cf_port, direct_port):
        p = self._fake_pool()
        p.local["cfws_port"] = cf_port
        p.local["vless_port"] = direct_port
        return p

    def test_local_node_yaml(self):
        import yaml as _yaml
        with self._listen() as cf_port, self._listen() as direct_port:
            p = self._pool_on(cf_port, direct_port)
            text = p.local_node_yaml("1.2.3.4", p.cf_domain())
        doc = _yaml.safe_load(text)
        self.assertEqual(doc["mixed-port"], 7890)
        names = [n["name"] for n in doc["proxies"]]
        self.assertEqual(
            names,
            [
                "1.2.3.4-CF(推荐)",
                "1.2.3.4-直连IP",
            ],
        )
        cf = doc["proxies"][0]
        self.assertEqual((cf["server"], cf["port"], cf["network"], cf["tls"]),
                         ("%d-example.live" % cf_port, 443, "ws", True))
        self.assertEqual(cf["ws-opts"]["path"], "/ws-x")
        direct = doc["proxies"][1]
        self.assertEqual((direct["server"], direct["port"]), ("1.2.3.4", direct_port))
        self.assertEqual(doc["rules"], ["MATCH,PROXY"])
        self.assertEqual(doc["proxy-groups"][0]["proxies"], names)
        # 两个口都有人在听：文件头不许报警。
        self.assertNotIn("⚠", text)
        # 没有 CF 域名时只生成直连那一条（直连口仍然在听）。
        with contextlib.ExitStack() as stack:
            direct_only = stack.enter_context(self._listen())
            p2 = self._pool_on(self._closed_port(), direct_only)
            p2.settings.update({"node_name": "家庭宽带"})
            custom = _yaml.safe_load(p2.local_node_yaml("1.2.3.4", ""))
        self.assertEqual([n["name"] for n in custom["proxies"]], ["家庭宽带-直连IP"])

    def test_local_node_yaml_refuses_instead_of_handing_out_a_dead_address(self):
        """两个口都没人在听：不给文件。给出去的那份订阅里没有节点，用户装上了才发现。"""
        p = self._pool_on(self._closed_port(), self._closed_port())
        with self.assertRaises(m.LocalNodeUnavailable) as ctx:
            p.local_node_yaml("1.2.3.4", p.cf_domain())
        message = str(ctx.exception)
        self.assertIn("CF（", message)
        self.assertIn("直连IP（", message)

    def test_local_node_yaml_never_bakes_in_the_placeholder(self):
        """公网 IP 没探到：直连那一条不生成，也不许把 `<服务器公网IP>` 写进地址里。

        以前 `server = public_ip or "<服务器公网IP>"`——一个语法正确、永远连不上的
        节点，旁边就是「复制」。
        """
        with self._listen() as cf_port:
            p = self._pool_on(cf_port, self._closed_port())
            text = p.local_node_yaml("", p.cf_domain())
        self.assertNotIn("<服务器公网IP>", text)
        self.assertIn("还没探到本机公网 IP", text)
        self.assertIn("只生成了 1/2 个节点", text)

    def test_local_node_cf_reasons_are_distinct(self):
        """「没有 CF 节点」有四种原因，分开说——合成一句「异常」就等于没说。"""
        with self._listen() as direct_port:
            p = self._pool_on(self._closed_port(), direct_port)
            plan = {n["kind"]: n for n in p.local_node_plan("1.2.3.4", "")}
            self.assertIn("域名还没学习到", plan["cf"]["reason"])
            self.assertFalse(plan["cf"]["available"])
            self.assertIsNone(plan["cf"]["server"])
            # 装了 sing-box 但没起来
            box = os.path.join(LOCAL_TMPDIR, "sing-box")
            with open(box, "w", encoding="utf-8"):
                pass
            p.singbox_bin = box
            p.singbox_proc = None
            plan = {n["kind"]: n for n in p.local_node_plan("1.2.3.4", p.cf_domain())}
            self.assertIn("没在运行", plan["cf"]["reason"])
            # 连二进制都没有（容器里就是这样）
            p.singbox_bin = os.path.join(LOCAL_TMPDIR, "sing-box-missing")
            plan = {n["kind"]: n for n in p.local_node_plan("1.2.3.4", p.cf_domain())}
            self.assertIn("没装", plan["cf"]["reason"])

    def test_local_node_direct_reason_says_the_core_is_down(self):
        with self._listen() as cf_port:
            p = self._pool_on(cf_port, self._closed_port())
            plan = {n["kind"]: n for n in p.local_node_plan("1.2.3.4", p.cf_domain())}
        self.assertTrue(plan["cf"]["available"])
        self.assertFalse(plan["direct"]["available"])
        self.assertIn("内核没在应答", plan["direct"]["reason"])

    def test_merged_yaml(self):
        import yaml as _yaml
        their = """
proxies:
  - {name: 机场HK, type: ss, server: a.com, port: 1, cipher: aes-128-gcm, password: x}
proxy-groups:
  - {name: 🚀 节点选择, type: select, proxies: [机场HK]}
  - {name: 自动测速, type: url-test, proxies: [机场HK], url: 'http://x/204'}
  - {name: 其他手动, type: select, proxies: [机场HK]}
rules:
  - MATCH,🚀 节点选择
"""
        with self._listen() as cf_port, self._listen() as direct_port:
            p = self._pool_on(cf_port, direct_port)
            doc = _yaml.safe_load(p.merged_yaml(their, "1.2.3.4", p.cf_domain()))
            names = [n["name"] for n in doc["proxies"]]
            self.assertEqual(len(names), 3)
            self.assertIn("1.2.3.4-CF(推荐)", names)
            self.assertIn("1.2.3.4-直连IP", names)
            sel = {g["name"]: g["proxies"] for g in doc["proxy-groups"]}
            self.assertIn("1.2.3.4-CF(推荐)", sel["🚀 节点选择"])
            self.assertIn("1.2.3.4-直连IP", sel["其他手动"])
            self.assertEqual(len(sel["自动测速"]), 1)
            again = _yaml.safe_load(p.merged_yaml(p.merged_yaml(their, "1.2.3.4", p.cf_domain()),
                                                  "1.2.3.4", p.cf_domain()))
            self.assertEqual(len(again["proxies"]), 3)

    def test_merged_yaml_keeps_their_nodes_when_ours_are_dead(self):
        """本机的节点给不出地址，也不该把整份机场订阅废掉——但少了什么要写在文件里。"""
        import yaml as _yaml
        their = ("proxies:\n  - {name: 机场HK, type: ss, server: a.com, port: 1, "
                 "cipher: aes-128-gcm, password: x}\nrules: [MATCH,DIRECT]\n")
        p = self._pool_on(self._closed_port(), self._closed_port())
        text = p.merged_yaml(their, "1.2.3.4", p.cf_domain())
        doc = _yaml.safe_load(text)
        self.assertEqual([n["name"] for n in doc["proxies"]], ["机场HK"])
        self.assertIn("只生成了 0/2 个节点", text)
        self.assertNotIn("<服务器公网IP>", text)

    def test_merged_yaml_rejects_base64_sub(self):
        p = self._fake_pool()
        with self.assertRaises(m.ConfigError):
            p.merged_yaml("dm1lc3M6Ly9hYmM=", "1.2.3.4", "")

    def test_merged_yaml_no_group_creates_one(self):
        import yaml as _yaml
        p = self._fake_pool()
        their = "proxies:\n  - {name: hk, type: ss, server: a.com, port: 1, cipher: aes-128-gcm, password: x}\nrules: [MATCH,DIRECT]\n"
        doc = _yaml.safe_load(p.merged_yaml(their, "1.2.3.4", ""))
        gnames = [g["name"] for g in doc["proxy-groups"]]
        self.assertIn("本地节点", gnames)

    def test_phase1_strips_inbounds_and_adds_groups(self):
        p = self._fake_pool()
        doc = self._doc()
        removed, dropped = p._phase1_doc(doc)
        self.assertEqual(sorted(removed), ["mixed-port", "port"])
        self.assertEqual(dropped, 1)
        self.assertEqual(doc["external-controller"], "127.0.0.1:9090")
        self.assertEqual(doc["secret"], "sec")
        ports = [l["port"] for l in doc["listeners"]]
        self.assertEqual(ports, [7894, 7893, 17990])
        gnames = {g["name"] for g in doc["proxy-groups"]}
        self.assertEqual(gnames, {"HUB-PROBE", "PROXY"})
        probe = next(g for g in doc["proxy-groups"] if g["name"] == "HUB-PROBE")
        self.assertEqual(probe["proxies"], ["DIRECT"])

    def test_phase1_idempotent_groups(self):
        p = self._fake_pool()
        doc = self._doc()
        p._phase1_doc(doc)
        n = len(doc["proxy-groups"])
        p._phase1_doc(doc)
        self.assertEqual(len(doc["proxy-groups"]), n)

    def test_phase2_without_entries_keeps_only_local_and_probe(self):
        p = self._fake_pool()
        p.node_list = ["🇭🇰 香港 01", "home-01"]
        doc = self._doc()
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, ["🇭🇰 香港 01", "home-01"])
        self.assertEqual(stats["port_entries"], 0)
        self.assertEqual(stats["skipped_entries"], [])
        listeners = {l["name"]: l for l in doc["listeners"]}
        self.assertEqual(set(listeners), {"HUB-IN-PROBE", "HUB-IN-LOCAL", "HUB-IN-LOCAL-VMESS"})
        probe = next(g for g in doc["proxy-groups"] if g["name"] == "HUB-PROBE")
        self.assertEqual(probe["proxies"], ["🇭🇰 香港 01", "home-01", "DIRECT"])
        self.assertFalse([g for g in doc["proxy-groups"] if g["name"].startswith("POOL-")])

    def test_dump_roundtrip_unicode(self):
        doc = self._doc()
        p = self._fake_pool()
        p.node_list = ["🇭🇰 香港 01", "home-01"]
        p.port_entries = [{
            "port": 20001, "name": "香港池", "mode": "random",
            "members": ["🇭🇰 香港 01", "home-01"], "users": {}, "via": "",
            "note": "", "enabled": True,
        }]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.yaml")
            p._phase1_doc(doc)
            p._phase2_doc(doc, p.node_list)
            m.Pool._dump(doc, path)
            import yaml
            back = yaml.safe_load(open(path, encoding="utf-8"))
            names = {l["name"]: l for l in back["listeners"]}
            self.assertEqual(names["PORT-20001"]["proxy"], "POOL-20001")
            group = next(g for g in back["proxy-groups"] if g["name"] == "POOL-20001")
            self.assertEqual(group["proxies"], ["🇭🇰 香港 01", "home-01"])


class TestImport(unittest.TestCase):
    def _pool(self, d):
        p = m.Pool.__new__(m.Pool)
        p.cfg_dir = d
        p.hist_dir = os.path.join(d, "history")
        p.source_path = os.path.join(d, "source.yaml")
        p.settings_path = os.path.join(d, "settings.json")
        p.secret_path = os.path.join(d, "secret")
        os.makedirs(p.hist_dir, exist_ok=True)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.source_meta = None
        p.log = lambda s: None
        return p

    def test_valid_import_writes_source_and_history(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            data = "proxies:\n  - {name: a, type: ss, server: 1.1.1.1, port: 1, cipher: aes-128-gcm, password: x}\n".encode()
            meta = p.import_source(data, "sub one.yaml")
            self.assertTrue(os.path.exists(p.source_path))
            self.assertEqual(len(os.listdir(p.hist_dir)), 1)
            self.assertEqual(meta["size"], len(data))

    def test_invalid_yaml_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with self.assertRaises(m.ConfigError):
                p.import_source(b"proxies: [ {name", "x.yaml")

    def test_no_proxies_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with self.assertRaises(m.ConfigError):
                p.import_source(b"port: 7890\n", "x.yaml")
            with self.assertRaises(m.ConfigError):
                p.import_source(b"proxies:\n  - {type: ss}\n", "x.yaml")

    def test_providers_only_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            data = b"proxy-providers:\n  sub:\n    type: http\n    url: http://x/y\n"
            meta = p.import_source(data, "p.yaml")
            self.assertEqual(meta["name"], "p.yaml")


class TestNodeDisable(unittest.TestCase):
    def _pool(self, d):
        p = m.Pool.__new__(m.Pool)
        p.disabled_nodes = set()
        p._disabled_path = os.path.join(d, "disabled_nodes.json")
        p._lock = __import__("threading").RLock()
        return p

    def _doc(self):
        return {
            "proxies": [
                {"name": "a", "type": "ss", "server": "1.1.1.1", "port": 443},
                {"name": "b", "type": "ss", "server": "2.2.2.2", "port": 443},
                {"name": "c", "type": "ss", "server": "3.3.3.3", "port": 443},
            ],
            "proxy-groups": [
                {"name": "PROXY", "type": "select", "proxies": ["a", "b", "c"]},
                {"name": "AUTO", "type": "url-test", "proxies": ["a", "b", "c"]},
            ],
        }

    def test_drop_removes_proxies_and_group_refs(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.disabled_nodes = {"b"}
            doc = self._doc()
            dropped = p._drop_disabled(doc)
            self.assertEqual(dropped, {"b"})
            self.assertEqual([x["name"] for x in doc["proxies"]], ["a", "c"])
            for g in doc["proxy-groups"]:
                self.assertEqual(g["proxies"], ["a", "c"])

    def test_drop_noop_when_nothing_disabled(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            doc = self._doc()
            dropped = p._drop_disabled(doc)
            self.assertEqual(dropped, set())
            self.assertEqual([x["name"] for x in doc["proxies"]], ["a", "b", "c"])

    def test_group_emptied_by_disable_is_removed(self):
        # mihomo 对「proxies 为空且没有 use」的组直接拒绝整份配置
        # （proxy group[N]: `use` or `proxies` missing）。批量禁用把某个组
        # 的成员全剔掉时，组本身也必须删掉，否则一次禁用就把网关打挂。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.disabled_nodes = {"a", "b", "c"}
            doc = self._doc()
            p._drop_disabled(doc)
            self.assertEqual(doc["proxy-groups"], [])

    def test_rules_pointing_at_removed_group_dropped(self):
        # 组被删后，规则里指向它的目标就不存在了，mihomo 会报
        # 「proxy [X] not found」并拒绝整份配置。这类规则必须一起剔除。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.disabled_nodes = {"a", "b", "c"}
            doc = self._doc()
            doc["rules"] = [
                "DOMAIN-SUFFIX,x.com,PROXY",
                "GEOIP,CN,DIRECT",
                "MATCH,DIRECT",
            ]
            p._drop_disabled(doc)
            self.assertEqual(doc["proxy-groups"], [])
            self.assertEqual(doc["rules"], ["GEOIP,CN,DIRECT", "MATCH,DIRECT"])

    def test_rules_for_surviving_group_kept(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.disabled_nodes = {"a", "b"}
            doc = self._doc()
            doc["rules"] = ["DOMAIN-SUFFIX,x.com,PROXY", "MATCH,PROXY"]
            p._drop_disabled(doc)
            self.assertEqual(doc["rules"], ["DOMAIN-SUFFIX,x.com,PROXY", "MATCH,PROXY"])

    def test_group_kept_when_use_present(self):
        # 走 proxy-providers 的组没有 proxies 字段但有 use，不能删。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.disabled_nodes = {"a", "b", "c"}
            doc = {
                "proxies": [{"name": n, "type": "ss", "server": "1.1.1.1", "port": 443}
                            for n in ("a", "b", "c")],
                "proxy-groups": [
                    {"name": "FROM_PROVIDER", "type": "select", "use": ["sub"]},
                ],
            }
            p._drop_disabled(doc)
            self.assertEqual([g["name"] for g in doc["proxy-groups"]], ["FROM_PROVIDER"])

    def test_partial_disable_keeps_non_empty_group(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.disabled_nodes = {"a", "b"}
            doc = self._doc()
            p._drop_disabled(doc)
            self.assertEqual([g["name"] for g in doc["proxy-groups"]], ["PROXY", "AUTO"])
            for g in doc["proxy-groups"]:
                self.assertEqual(g["proxies"], ["c"])

    def test_set_disable_persists_and_toggles(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self.assertTrue(p.set_node_disabled("b", True))
            self.assertIn("b", p.disabled_nodes)
            self.assertTrue(os.path.exists(p._disabled_path))
            # A fresh load sees the persisted name.
            p2 = self._pool(d)
            self.assertEqual(p2._load_disabled(), {"b"})
            # Re-enabling removes it.
            p.set_node_disabled("b", False)
            self.assertNotIn("b", p.disabled_nodes)
            p3 = self._pool(d)
            self.assertEqual(p3._load_disabled(), set())

    def test_set_disable_rejects_empty_name(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with self.assertRaises(m.PoolError):
                p.set_node_disabled("   ", True)

    def test_set_disable_rejects_unknown_node(self):
        # A typo'd name must be rejected before it reaches the reload path;
        # otherwise the API would persist a bogus entry and do a pointless
        # full reload.
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.node_list = ["a", "b"]
            with self.assertRaises(m.PoolError):
                p.set_node_disabled("nope", True)
            self.assertEqual(p.disabled_nodes, set())
            # A disabled node can still be re-enabled (it is in the known set).
            p.disabled_nodes = {"c"}
            self.assertFalse(p.set_node_disabled("c", False))
            self.assertNotIn("c", p.disabled_nodes)

    def test_set_disable_allows_any_name_before_first_reload(self):
        # node_list is empty until the first successful reload; do not block
        # operations in that window.
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.node_list = []
            self.assertTrue(p.set_node_disabled("anything", True))
            self.assertIn("anything", p.disabled_nodes)

    def test_disabled_nodes_listed_in_view(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.node_list = ["a", "c"]
            p.node_types = {"a": "ss", "c": "ss"}
            p.node_quality = {}
            p.cache = m.DelayCache()
            p.settings = dict(m.DEFAULT_SETTINGS)
            p.disabled_nodes = {"b"}
            view = {n["name"]: n for n in p.nodes_view()}
            self.assertIn("b", view)
            self.assertTrue(view["b"]["disabled"])
            self.assertFalse(view["a"]["disabled"])
            self.assertNotIn("listener_port", view["a"])


class TestSettings(unittest.TestCase):
    def _pool(self, d):
        p = m.Pool.__new__(m.Pool)
        p.settings_path = os.path.join(d, "settings.json")
        p.settings = dict(m.DEFAULT_SETTINGS)
        p._lock = __import__("threading").RLock()
        return p

    def test_update_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            s = p.update_settings({"max_ms": 800, "keywords": "香港,家庭"})
            self.assertEqual((s["max_ms"], s["keywords"]), (800, "香港,家庭"))
            self.assertTrue(os.path.exists(p.settings_path))
            with self.assertRaises(m.PoolError):
                p.update_settings({"max_ms": 10})
            with self.assertRaises(m.PoolError):
                p.update_settings({"test_url": "ftp://x"})
            # 轮换 / 逐节点端口的设置项已退场：传了也不该再写进 settings。
            p.update_settings({"interval_s": 60, "fixed_node": "a", "listen_max": 64})
            self.assertNotIn("interval_s", p.settings)
            self.assertNotIn("fixed_node", p.settings)
            self.assertNotIn("listen_max", p.settings)

    def test_test_parallel_default_validation_and_persist(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self.assertEqual(p.settings["test_parallel"], 8)
            s = p.update_settings({"test_parallel": 4})
            self.assertEqual(s["test_parallel"], 4)
            self.assertTrue(os.path.exists(p.settings_path))
            with open(p.settings_path, encoding="utf-8") as fh:
                before = fh.read()
            for bad in (0, 65, -1, 1.5, "3.5", "", True, "abc", None):
                with self.assertRaises(m.PoolError, msg="非法 test_parallel 应拒绝：%r" % (bad,)) as ctx:
                    p.update_settings({"test_parallel": bad})
                self.assertIn("test_parallel", str(ctx.exception))
            self.assertEqual(p.settings["test_parallel"], 4, "非法值不得改内存")
            with open(p.settings_path, encoding="utf-8") as fh:
                after = fh.read()
            self.assertEqual(before, after, "非法值不得落盘")
            q = m.Pool.__new__(m.Pool)
            q.settings_path = p.settings_path
            q.settings = dict(m.DEFAULT_SETTINGS)
            q._lock = __import__("threading").RLock()
            q._load_settings()
            self.assertEqual(4, q.settings["test_parallel"], "重启/重载保留")

    def test_update_auto_test_s(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self.assertEqual(p.settings["auto_test_s"], 300)
            self.assertEqual(p.update_settings({"auto_test_s": 60})["auto_test_s"], 60)
            self.assertEqual(p.update_settings({"auto_test_s": 0})["auto_test_s"], 0)
            with self.assertRaises(m.PoolError):
                p.update_settings({"auto_test_s": 90000})
            with self.assertRaises(m.PoolError):
                p.update_settings({"auto_test_s": -1})

    def test_nodes_view_globe_positions(self):
        p = TestInject._fake_pool(self)
        p.node_list = ["JP-Tokyo", "HK-Central", "unknown"]
        p.node_types = {}
        p.cache = m.DelayCache()
        p.node_quality = {"JP-Tokyo": {"lat": 35.7, "lon": 139.7}}
        rows = {n["name"]: n for n in p.nodes_view(dedupe=False)}
        self.assertEqual(rows["JP-Tokyo"]["geo"], (35.7, 139.7))
        self.assertEqual(rows["JP-Tokyo"]["geo_source"], "measured")
        self.assertEqual(rows["HK-Central"]["geo_source"], "region:HK")
        self.assertIsNone(rows["unknown"]["geo"])

    def test_nodes_view_tested_flag(self):
        p = TestInject._fake_pool(self)
        p.node_list = ["a", "b", "c"]
        p.node_types = {}
        p.cache = m.DelayCache()
        p.cache.put("a", 123)
        p.cache.put("b", None)
        view = {n["name"]: n for n in p.nodes_view()}
        self.assertEqual(view["a"]["delay_ms"], 123)
        self.assertTrue(view["a"]["tested"])
        self.assertIsNone(view["b"]["delay_ms"])
        self.assertTrue(view["b"]["tested"])
        self.assertIsNone(view["c"]["delay_ms"])
        self.assertFalse(view["c"]["tested"])
        self.assertNotIn("listener_port", view["a"])

    def test_nodes_view_stale_fallback(self):
        import time as _t
        p = TestInject._fake_pool(self)
        p.node_list = ["a", "b"]
        p.node_types = {}
        p.cache = m.DelayCache()
        p.cache.put("a", 200)
        with p.cache._lock:
            p.cache._d["a"] = (_t.time() - 999, 200)
        p.settings["ttl_s"] = 30
        view = {n["name"]: n for n in p.nodes_view()}
        self.assertEqual(view["a"]["delay_ms"], 200)
        self.assertTrue(view["a"]["tested"])

    def test_persist_roundtrip(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.update_settings({"keywords": "香港"})
            q = m.Pool.__new__(m.Pool)
            q.settings_path = p.settings_path
            q.settings = dict(m.DEFAULT_SETTINGS)
            q._load_settings()
            self.assertEqual(q.settings["keywords"], "香港")
            self.assertIsInstance(json.load(open(p.settings_path)), dict)


class TestNodesView(unittest.TestCase):
    """节点页：出口 IP 字段、按 IP 去重、标签与可用判据。"""

    def _pool(self, nodes=("a", "b"), delays=None, quality=None, disabled=()):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.node_list = list(nodes)
        p.node_types = {n: "ss" for n in nodes}
        p.last_delays = {}
        p.node_quality = {k: dict(v) for k, v in (quality or {}).items()}
        p.disabled_nodes = set(disabled)
        p.sources = []
        p.cache = m.DelayCache()
        for name, delay in (delays or {}).items():
            p.cache.put(name, delay)
        return p

    def _by_name(self, view):
        return {n["name"]: n for n in view}

    @staticmethod
    def _q(ip, score=80, hosting=False, mobile=False, proxy=False,
           pc_type="", country="NL", city="Amsterdam", isp="ISP", asn="AS1"):
        return {"ip": ip, "score": score, "hosting": hosting, "mobile": mobile,
                "proxy": proxy, "pc_type": pc_type, "country": country,
                "city": city, "isp": isp, "as": asn}

    def test_dedupe_merges_same_exit_ip(self):
        p = self._pool(
            nodes=("slow", "fast"),
            delays={"slow": 300, "fast": 100},
            quality={"slow": self._q("1.2.3.4", score=40),
                     "fast": self._q("1.2.3.4", score=90)},
        )
        view = p.nodes_view()
        self.assertEqual(len(view), 1)
        row = view[0]
        self.assertEqual(row["aliases"], 2)
        self.assertEqual(row["names"], ["fast", "slow"])
        self.assertEqual(row["name"], "fast")
        self.assertEqual(row["delay_ms"], 100)
        self.assertEqual(row["ip"], "1.2.3.4")
        self.assertEqual(row["quality"]["score"], 90)

    def test_dedupe_off_lists_every_node(self):
        p = self._pool(
            nodes=("a", "b"),
            delays={"a": 100, "b": 300},
            quality={"a": self._q("1.2.3.4"), "b": self._q("1.2.3.4")},
        )
        view = p.nodes_view(dedupe=False)
        self.assertEqual(len(view), 2)
        self.assertEqual([r["name"] for r in view], ["a", "b"])
        self.assertTrue(all(r["aliases"] == 1 for r in view))
        self.assertTrue(all(r["names"] == [r["name"]] for r in view))

    def test_nodes_without_ip_are_not_merged(self):
        p = self._pool(nodes=("a", "b", "c"), delays={"a": 100, "b": 200})
        view = p.nodes_view()
        self.assertEqual(len(view), 3)
        self.assertEqual(sorted(r["name"] for r in view), ["a", "b", "c"])
        self.assertTrue(all(r["aliases"] == 1 for r in view))
        self.assertTrue(all(r["ip"] == "" for r in view))
        self.assertTrue(all(r["tags"] == [] for r in view))

    def test_no_ip_node_kept_apart_from_same_ip_group(self):
        p = self._pool(
            nodes=("a", "b", "noip"),
            delays={"a": 100, "b": 200},
            quality={"a": self._q("1.2.3.4"), "b": self._q("1.2.3.4")},
        )
        view = p.nodes_view()
        self.assertEqual(len(view), 2)
        merged = next(r for r in view if r["aliases"] == 2)
        self.assertEqual(merged["ip"], "1.2.3.4")
        lonely = next(r for r in view if r["aliases"] == 1)
        self.assertEqual((lonely["name"], lonely["ip"]), ("noip", ""))

    def test_tags_hosting_and_residential_are_exclusive(self):
        p = self._pool(
            nodes=("host", "home", "mobile", "vpn", "tor"),
            delays={n: 100 for n in ("host", "home", "mobile", "vpn", "tor")},
            quality={
                "host": self._q("1.1.1.1", hosting=True, pc_type="HTTPS"),
                "home": self._q("2.2.2.2", hosting=False, pc_type="Business"),
                "mobile": self._q("3.3.3.3", hosting=False, mobile=True, pc_type="Mobile"),
                "vpn": self._q("4.4.4.4", hosting=False, proxy=True, pc_type="VPN"),
                "tor": self._q("5.5.5.5", hosting=False, pc_type="Tor"),
            },
        )
        view = self._by_name(p.nodes_view(dedupe=False))
        self.assertIn("hosting", view["host"]["tags"])
        self.assertNotIn("residential", view["host"]["tags"])
        self.assertIn("residential", view["home"]["tags"])
        self.assertNotIn("hosting", view["home"]["tags"])
        self.assertIn("mobile", view["mobile"]["tags"])
        self.assertIn("proxy", view["vpn"]["tags"])
        self.assertIn("tor", view["tor"]["tags"])

    def test_availability_ok_timeout_untested_disabled(self):
        p = self._pool(nodes=("ok", "timeout", "slow", "untested"),
                       delays={"ok": 100, "timeout": None, "slow": 900},
                       disabled=("off",))
        p.node_quality = {"off": self._q("9.9.9.9")}
        view = self._by_name(p.nodes_view())
        self.assertTrue(view["ok"]["available"])
        self.assertEqual(view["ok"]["availability"], "ok")
        self.assertFalse(view["timeout"]["available"])
        self.assertEqual(view["timeout"]["availability"], "timeout")
        self.assertFalse(view["slow"]["available"])
        self.assertEqual(view["slow"]["availability"], "timeout")
        self.assertFalse(view["untested"]["available"])
        self.assertEqual(view["untested"]["availability"], "untested")
        self.assertFalse(view["off"]["available"])
        self.assertEqual(view["off"]["availability"], "disabled")
        self.assertTrue(view["off"]["disabled"])

    def test_keyword_match_and_availability_are_independent(self):
        p = self._pool(nodes=("香港 01", "US-fast"),
                       delays={"香港 01": None, "US-fast": 100},
                       quality={"香港 01": self._q("1.1.1.1"),
                                "US-fast": self._q("2.2.2.2")})
        p.settings["keywords"] = "香港"
        view = self._by_name(p.nodes_view(dedupe=False))
        self.assertTrue(view["香港 01"]["match"])
        self.assertFalse(view["香港 01"]["available"])
        self.assertFalse(view["US-fast"]["match"])
        self.assertTrue(view["US-fast"]["available"])
        # 兼容字段名保留，面板只是不再把它叫「门限」。
        self.assertIn("match", view["US-fast"])

    def test_default_order_available_then_score_then_delay(self):
        p = self._pool(
            nodes=("a", "b", "c", "d"),
            delays={"a": 100, "b": 120, "c": 900},
            quality={
                "a": self._q("1.1.1.1", score=70),
                "b": self._q("2.2.2.2", score=90),
                "c": self._q("3.3.3.3", score=95),
            },
        )
        self.assertEqual([r["name"] for r in p.nodes_view()], ["b", "a", "c", "d"])

    def test_dedupe_disabled_only_when_every_alias_disabled(self):
        p = self._pool(
            nodes=("a", "b"),
            delays={"a": 100},
            quality={"a": self._q("1.2.3.4"), "b": self._q("1.2.3.4")},
            disabled=("b",),
        )
        row = p.nodes_view()[0]
        self.assertEqual(row["aliases"], 2)
        self.assertFalse(row["disabled"])
        self.assertTrue(row["available"])
        p.disabled_nodes = {"a", "b"}
        row = p.nodes_view()[0]
        self.assertTrue(row["disabled"])
        self.assertFalse(row["available"])
        self.assertEqual(row["availability"], "disabled")

    def test_dedupe_prefers_enabled_alias_when_delay_is_tied(self):
        # 两个别名都没测出延迟时，代表名要优先取启用的那个；
        # 否则合并行会顶着禁用节点的名字、却不带「已禁用」标记。
        p = self._pool(
            nodes=("b", "a"),
            quality={"a": self._q("1.2.3.4"), "b": self._q("1.2.3.4")},
            disabled=("b",),
        )
        row = p.nodes_view()[0]
        self.assertEqual(row["name"], "a")
        self.assertFalse(row["disabled"])

    def test_dedupe_does_not_borrow_a_disabled_alias_delay(self):
        """合并行的延迟只从**启用的**别名里取。

        停用节点不参与测速（`refresh_delays()` 的名单是 node_list，停用的不在里面），
        它手里的那个数是**停用之前**测到的，却一直挂在同一个出口 IP 的合并行上：
        快的别名停用后，整行仍写「100ms」在门限内，而可用性判据要求「组里有未停用
        且达标的行」——同一行于是「延迟 100ms 很健康 + 可用列说超时」。代表名同理，
        不能顶着这个停用别名的名字。
        """
        p = self._pool(
            nodes=("fast-off", "slow-on"),
            delays={"fast-off": 100, "slow-on": 900},
            quality={"fast-off": self._q("1.2.3.4", score=90),
                     "slow-on": self._q("1.2.3.4", score=40)},
            disabled=("fast-off",),
        )
        row = p.nodes_view()[0]
        self.assertEqual(row["aliases"], 2)
        self.assertEqual(row["delay_ms"], 900,
                         "停用别名的 100ms 不算这一行的延迟：那个口现在只有 900ms 的别名能用")
        self.assertFalse(row["available"])
        self.assertEqual(row["availability"], "timeout")
        self.assertEqual(row["name"], "slow-on", "代表名取启用的别名，别让整行顶着停用节点的名字")

    def test_dedupe_enabled_alias_untested_does_not_borrow_disabled_delay(self):
        """启用的别名还没测过时，合并行写「未测」，不能拿停用别名的旧数当本行延迟。"""
        p = self._pool(
            nodes=("fast-off", "slow-on"),
            delays={"fast-off": 100},
            quality={"fast-off": self._q("1.2.3.4"), "slow-on": self._q("1.2.3.4")},
            disabled=("fast-off",),
        )
        row = p.nodes_view()[0]
        self.assertIsNone(row["delay_ms"])
        self.assertFalse(row["tested"])
        self.assertEqual(row["availability"], "untested")

    def test_dedupe_all_aliases_disabled_keeps_the_delay_it_had(self):
        """整组都停用时延迟照给（那是它上次测到的数），可用性写 disabled——面板据此写「已禁用」。"""
        p = self._pool(
            nodes=("a", "b"),
            delays={"a": 100, "b": 900},
            quality={"a": self._q("1.2.3.4"), "b": self._q("1.2.3.4")},
            disabled=("a", "b"),
        )
        row = p.nodes_view()[0]
        self.assertTrue(row["disabled"])
        self.assertEqual(row["availability"], "disabled")
        self.assertEqual(row["delay_ms"], 100)
        self.assertEqual(row["aliases"], 2)


class TestPortModel(unittest.TestCase):
    """端口范围 + 端口条目：存储、生成、pick。"""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _pool(self, d=None, entries=None, nodes=("a", "b", "c")):
        p = m.Pool.__new__(m.Pool)
        p.secret = "sec"
        p.controller_addr = "127.0.0.1:9090"
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.node_list = list(nodes)
        p.node_types = {}
        p.ipq_port = 7894
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": 17990, "cfws_port": 8443, "cf_base": ""}
        p.disabled_nodes = set()
        p.port_entries = [dict(e) for e in (entries or [])]
        p.entry_skips = {}
        p.entry_groups = {}
        p.runtime_ok = False
        p.proc = None
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = {}
        p.node_quality = {}
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.log = lambda s: None
        p._lock = threading.RLock()
        p.cache = m.DelayCache()
        p._auto_stop = threading.Event()
        p._auto_thread = None
        p._next_auto = 0.0
        if d:
            p.runtime_dir = d
            p.cfg_dir = os.path.join(d, "configs")
            os.makedirs(p.cfg_dir, exist_ok=True)
            p._entries_path = os.path.join(d, "port_entries.json")
            p.port_conf_path = os.path.join(p.cfg_dir, "ports.conf")
            p.runtime_path = os.path.join(d, "config.yaml")
        return p

    @staticmethod
    def _entry(port, mode="random", members=("a", "b"), **kw):
        entry = {
            "port": port, "name": "entry-%d" % port, "mode": mode,
            "members": list(members), "users": {}, "via": "", "note": "", "enabled": True,
        }
        entry.update(kw)
        return entry

    @staticmethod
    def _doc(names=("a", "b", "c")):
        proxies = [
            {"name": n, "type": "ss", "server": "%s.example.com" % n,
             "port": 443, "cipher": "aes-128-gcm", "password": "x"}
            for n in names
        ]
        return {
            "proxies": proxies,
            "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": list(names)}],
            "rules": ["MATCH,PROXY"],
        }

    # ---- 端口范围 ----

    def test_port_range_defaults_to_20000_20999(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self.assertEqual(p._load_port_range(), ((20000, 20999), "default"))
            self.assertTrue(p.port_in_range(20000))
            self.assertTrue(p.port_in_range(20999))
            self.assertFalse(p.port_in_range(19999))
            self.assertFalse(p.port_in_range(21000))

    def test_port_range_file_overrides_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with open(p.port_conf_path, "w", encoding="utf-8") as fh:
                fh.write("# 端口区\nrange = 21000-21999\n")
            self.assertEqual(p._load_port_range(), ((21000, 21999), "file"))

    def test_port_range_env_used_when_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self.assertEqual(p._load_port_range("23000-23999"), ((23000, 23999), "env"))

    def test_broken_port_range_is_an_error_not_a_silent_default(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            for bad in ("range = 2000-3000\n", "range = 30000-29999\n", "range = abc\n",
                        "range = 20000\n"):
                with open(p.port_conf_path, "w", encoding="utf-8") as fh:
                    fh.write(bad)
                with self.assertRaises(m.ConfigError):
                    p._load_port_range()

    # ---- 存储 ----

    def test_save_in_range_persists_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b"))
            # 端口是数据，但 save_port_entry 对新条目会真的查宿主占用：
            # 写死 20001 时，本机另一个 mihomo 占着 20000-20031 就会红成环境故障。
            port = portpool.free_port()
            res = _save_entry(p, {
                "port": port, "name": "香港池", "mode": "random",
                "members": ["a", "b"], "note": "测试",
            })
            self.assertEqual(res["entry"]["port"], port)
            self.assertTrue(res["entry"]["enabled"])
            q = self._pool(d, nodes=("a", "b"))
            q.port_entries = q._load_port_entries()
            self.assertEqual(len(q.port_entries), 1)
            self.assertEqual(q.port_entries[0]["port"], port)
            self.assertEqual(q.port_entries[0]["name"], "香港池")
            self.assertEqual(q.port_entries[0]["members"], ["a", "b"])

    def test_save_out_of_range_is_conflict_with_the_range_in_the_message(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            for bad in (19999, 21000, 7890, 17901):
                with self.assertRaises(m.PoolError) as ctx:
                    p.save_port_entry({"port": bad, "members": ["a"]})
                self.assertIn("20000-20999", str(ctx.exception))
            self.assertEqual(p.port_entries, [])

    def test_save_rejects_bad_mode_empty_members_and_unknown_nodes(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b"))
            # 这几条要验的是字段校验，不是「这个口空着」：口先挑空着的；真被抢走时
            # 生产代码会先抛「已被别的进程占用」，走 _expect_pool_error 让它变成红。
            port = portpool.free_port()
            _expect_pool_error(p, {"port": port, "mode": "magic", "members": ["a"]},
                               "mode 不在允许集合里")
            _expect_pool_error(p, {"port": port, "mode": "random", "members": []},
                               "成员是空表")
            _expect_pool_error(p, {"port": port, "mode": "random", "members": ["nope"]},
                               "成员节点不在池子里")
            with self.assertRaises((m.PoolError, ValueError)):
                p.save_port_entry({"port": "abc", "members": ["a"]})

    def test_chain_requires_a_different_via(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b", "c"))
            port = portpool.free_port()   # 同上：口径是 via，不是宿主占用
            _expect_pool_error(p, {"port": port, "mode": "chain", "members": ["a"]},
                               "chain 没给 via")
            _expect_pool_error(
                p, {"port": port, "mode": "chain", "members": ["a"], "via": "a"},
                "via 和落点节点相同")
            _expect_pool_error(
                p, {"port": port, "mode": "chain", "members": ["a"], "via": "nope"},
                "via 节点不存在")
            # members[1] 当默认 via
            res = _save_entry(p, {"port": port, "mode": "chain", "members": ["a", "b"]})
            self.assertEqual(res["entry"]["via"], "b")

    def test_update_toggle_and_remove(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b"))
            port, other = portpool.free_ports(2)   # 新建条目要查宿主占用；两个口也不能重复
            _save_entry(p, {"port": port, "mode": "random", "members": ["a"],
                            "name": "first"})
            _save_entry(p, {"port": port, "mode": "random", "members": ["a", "b"],
                            "name": "renamed"})
            self.assertEqual(len(p.port_entries), 1)
            self.assertEqual(p.port_entries[0]["name"], "renamed")
            self.assertEqual(p.port_entries[0]["members"], ["a", "b"])
            res = p.toggle_port_entry(port, False)
            self.assertFalse(res["enabled"])
            self.assertFalse(p.port_entries[0]["enabled"])
            with self.assertRaises(m.PoolError):
                p.toggle_port_entry(other, False)
            res = p.remove_port_entry(port)
            self.assertEqual(res["removed"], port)
            self.assertEqual(p.port_entries, [])
            with self.assertRaises(m.PoolError):
                p.remove_port_entry(port)

    # ---- 生成 ----

    def test_random_generates_round_robin_group_and_proxy_listener(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a", "b"])])
        doc = self._doc()
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, ["a", "b", "c"])
        self.assertEqual(stats["port_entries"], 1)
        group = next(g for g in doc["proxy-groups"] if g["name"] == "POOL-20001")
        self.assertEqual((group["type"], group["strategy"]), ("load-balance", "round-robin"))
        self.assertEqual(group["proxies"], ["a", "b"])
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20001")
        self.assertEqual((listener["port"], listener["proxy"]), (20001, "POOL-20001"))
        self.assertNotIn("users", listener)
        self.assertEqual(doc["rules"][-1], "MATCH,PROXY")

    def test_sticky_generates_consistent_hashing_users_and_rules(self):
        p = self._pool(entries=[self._entry(
            20002, "sticky", ["a", "b"], users={"acct-1": "a"})])
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["a", "b", "c"])
        group = next(g for g in doc["proxy-groups"] if g["name"] == "POOL-20002")
        self.assertEqual((group["type"], group["strategy"], group["hash-key"]),
                         ("load-balance", "consistent-hashing", "in-user"))
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20002")
        # listener 写 proxy 会绕过 IN-USER（实测），账号→节点就对不上了；
        # 所以 sticky 不写 proxy，用 IN-USER 钉账号，组做兜底。
        self.assertNotIn("proxy", listener)
        self.assertEqual(listener["users"][0]["username"], "acct-1")
        self.assertEqual(listener["users"][0]["password"], p._entry_password(20002, "acct-1"))
        self.assertEqual(doc["rules"][0], "IN-USER,acct-1,a")
        self.assertIn("IN-PORT,20002,POOL-20002", doc["rules"])

    def test_specify_generates_per_node_users_and_in_port_fallback(self):
        p = self._pool(entries=[self._entry(20003, "specify", ["a", "b"])])
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["a", "b", "c"])
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20003")
        # listener 不能写 proxy：写了就绕过 IN-USER 规则，用户名就分不出节点了。
        self.assertNotIn("proxy", listener)
        users = {u["username"]: u for u in listener["users"]}
        self.assertEqual(len(users), 2)
        pairs = m.Pool._specify_users(20003, ["a", "b"])
        by_node = {pair["node"]: pair["username"] for pair in pairs}
        self.assertEqual(set(users), set(by_node.values()))
        for pair in pairs:
            self.assertEqual(users[pair["username"]]["password"],
                             p._entry_password(20003, pair["username"]))
            self.assertIn("IN-USER,%s,%s" % (pair["username"], pair["node"]), doc["rules"])
        self.assertIn("IN-PORT,20003,POOL-20003", doc["rules"])
        self.assertEqual(doc["rules"][-1], "MATCH,PROXY")

    def test_chain_generates_a_dialer_proxy_copy(self):
        p = self._pool(entries=[self._entry(20004, "chain", ["a", "b"], via="c")])
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["a", "b", "c"])
        chain = next(x for x in doc["proxies"] if x["name"] == "POOL-20004-CHAIN")
        self.assertEqual(chain["server"], "a.example.com")
        self.assertEqual(chain["dialer-proxy"], "c")
        self.assertEqual(chain["password"], "x")
        group = next(g for g in doc["proxy-groups"] if g["name"] == "POOL-20004")
        self.assertEqual(group["proxies"], ["POOL-20004-CHAIN", "DIRECT"])
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20004")
        self.assertEqual(listener["proxy"], "POOL-20004")

    # ---- chain 的 via 判据（item 47）：测速不达标 ≠ 死，只有「确凿死」才丢 ----
    #
    # 线上反证（2026-12-12 22:3x，只读）：条目 20004 的落点 US-Los Angeles-81993519-xeks
    # 与手写 via TH-Bangkok-h-471533-xxmu 在节点表里都是 delay_ms: null /
    # availability: timeout，但 POST /portentries/probe 连打 2 次都 ok
    # （3801ms / 3699ms，出口 138.199.35.198 正是落点自己的 quality.ip）——这趟流量
    # 确实走了那条手写 via 并成功出去。线上 max_ms: 500、301 个节点只有 58 个 ok，
    # 门限这么紧的时候「测速 timeout」几乎等于「这一轮没抢到测速名额」，不是不可用。
    # 所以 last_delays 只当参考值：摘 via 会让同端口静默换出口路径，那是最不该发生的事。
    #
    # 判据分两层：
    #   · hard_dead（才允许摘）：via / 落点不在本次节点名单里 → 整条条目跳过；
    #   · slow（不摘）：测速超门限 / timeout / 没测过 → 照旧拼进 dialer-proxy，
    #     只写 warn_reason「via 偏慢：<节点>（测速 timeout，门限 500ms，仍在使用）」。
    # 三态：ok 可用 / degraded 慢但可用（alive 仍 1）/ dead 实测不通（只认「测通」
    # 明确失败且 ≤ PROBE_STATE_TTL_S，alive 0）。不新增探活。

    CHAIN_NAMES = ("a", "b", "c")

    def _chain_generate(self, p, names=None):
        """生成一遍配置，返回 (doc, stats, 该端口的 -CHAIN 代理或 None)。"""
        names = list(names or self.CHAIN_NAMES)
        doc = self._doc(tuple(names))
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, names)
        chain = next((x for x in doc["proxies"] if x["name"] == "POOL-20004-CHAIN"), None)
        return doc, stats, chain

    def _chain_pool(self, delays, members=("a",), via="c", names=None, age_s=600):
        p = self._pool(entries=[self._entry(20004, "chain", list(members), via=via)],
                       nodes=tuple(names or self.CHAIN_NAMES))
        # 一批延迟总属于某一刻：`age_s` 秒前那次测速（None = 不知道是哪次）。
        # 提示文字里要写出这一刻，所以用例也得把这一刻摆出来，而不是让它落进「不知道」。
        # 缓存也清空：`_visible_delays_with_ts` 先认 ttl 内的结果，留一份上一轮的数在
        # 缓存里，用例想演的「这次测速说 timeout」根本走不到。
        p.cache = m.DelayCache()
        p.last_delays = dict(delays)
        p.last_delays_ts = None if age_s is None else time.time() - age_s
        return p

    def _chain_view(self, p):
        """条目视图里 20004 那一条（需要 runtime_ok + ctrl.proxies）。"""
        if not getattr(p, "ctrl", None):
            p.runtime_ok = True

            class Ctrl:
                def proxies(self):
                    return {"POOL-20004": {"type": "Selector", "now": "POOL-20004-CHAIN"}}

            p.ctrl = Ctrl()
        return next(e for e in p.port_entries_view()["entries"] if e["port"] == 20004)

    def test_chain_keeps_a_healthy_via(self):
        # 回归：via 健康时和改之前一模一样，也不该凭空多出提示。
        p = self._chain_pool({"a": 200, "c": 120})
        _doc, stats, chain = self._chain_generate(p)
        self.assertEqual(chain["dialer-proxy"], "c")
        self.assertEqual(stats["entry_reasons"], [])
        self.assertEqual(stats["skipped_entries"], [])
        self.assertEqual(p.entry_skips, {})

    def test_chain_keeps_a_slow_via_and_warns(self):
        # 线上 20004 的形态：via 测速 timeout，但实测这条路是通的 → 不许摘，只出黄条。
        p = self._chain_pool({"a": 200, "c": "x"})
        _doc, stats, chain = self._chain_generate(p)
        self.assertEqual(chain["dialer-proxy"], "c", "测速 timeout 不算确凿死，出口路径不变")
        self.assertEqual(chain["server"], "a.example.com")
        self.assertEqual(stats["port_entries"], 1)
        self.assertEqual(stats["skipped_entries"], [])
        self.assertEqual(stats["entry_reasons"],
                         [{"port": 20004, "kind": "via_slow",
                           "reason": "via 偏慢：c（测速 timeout，门限 500ms；按 10 分钟前那次测速）"}])

        view = self._chain_view(p)
        self.assertEqual(view["state"], "degraded")
        self.assertEqual(view["state_label"], "慢但可用")
        self.assertEqual(view["alive"], 1, "链还在，slow 不算死")
        self.assertEqual(view["warn_reason"],
                         "via 偏慢：c（测速 timeout，门限 500ms；按 10 分钟前那次测速）")
        self.assertEqual(view["skip_reason"], "", "条目是生成的，不是 skip")

    def test_chain_keeps_a_via_over_the_threshold_and_says_how_slow(self):
        p = self._chain_pool({"a": 200, "c": 900})  # 测通了，但 900ms > 门限 500ms
        _doc, stats, chain = self._chain_generate(p)
        self.assertEqual(chain["dialer-proxy"], "c", "超门限只算偏慢，不许摘")
        self.assertEqual(stats["entry_reasons"],
                         [{"port": 20004, "kind": "via_slow",
                           "reason": "via 偏慢：c（900ms > 门限 500ms；按 10 分钟前那次测速）"}])

    def test_chain_keeps_an_untested_via_and_says_so(self):
        p = self._chain_pool({"a": 200})  # c 没测过
        _doc, stats, chain = self._chain_generate(p)
        self.assertEqual(chain["dialer-proxy"], "c")
        self.assertEqual(stats["entry_reasons"],
                         [{"port": 20004, "kind": "via_slow",
                        "reason": "via 未测速：c（这批测速里没有它的结果；按 10 分钟前那次测速）"}])

    def test_chain_skips_a_via_missing_from_the_node_list_and_says_why(self):
        # 唯一能判「确凿死」的名单口径：via 已经不在本次加载的节点里。
        p = self._chain_pool({"a": 200}, names=("a", "b"))  # c 不在名单
        doc, stats, chain = self._chain_generate(p, ("a", "b"))
        self.assertIsNone(chain, "整条条目不生成，不留半条链")
        self.assertNotIn("PORT-20004", {l["name"] for l in doc["listeners"]})
        self.assertEqual(stats["port_entries"], 0)
        self.assertEqual(stats["skipped_entries"],
                         [{"port": 20004, "reason": "via 节点不可用: c"}])
        self.assertEqual(stats["entry_reasons"],
                         [{"port": 20004, "kind": "via_dead",
                           "reason": "via 节点不可用: c"}])
        view = self._chain_view(p)
        self.assertEqual(view["skip_reason"], "via 节点不可用: c")
        self.assertEqual(view["alive"], 0)
        self.assertEqual(view["state"], "", "没生成的条目没有三态，只有 skip_reason")

    def test_chain_marks_the_landing_dead_separately(self):
        # 落点不可用是另一件事：原因文案与 via 的情形必须分开读得出来。
        p = self._chain_pool({"c": 120}, names=("b", "c"))  # 落点 a 不在名单
        _doc, stats, chain = self._chain_generate(p, ("b", "c"))
        self.assertIsNone(chain)
        self.assertEqual(stats["skipped_entries"],
                         [{"port": 20004, "reason": "落点节点不可用: a"}])
        self.assertEqual(stats["entry_reasons"],
                         [{"port": 20004, "kind": "landing_dead",
                           "reason": "落点节点不可用: a"}])
        self.assertNotEqual(stats["skipped_entries"][0]["reason"], "via 节点不可用: c")
        view = self._chain_view(p)
        self.assertEqual(view["skip_reason"], "落点节点不可用: a")
        self.assertEqual(view["alive"], 0)

    def test_chain_reason_separates_landing_from_via(self):
        # 落点与 via 各自不达标要分别读得出来（两条提示、两个 kind，不合并成一句）。
        p = self._chain_pool({"a": "x", "c": "x"})
        _doc, stats, chain = self._chain_generate(p)
        self.assertEqual(chain["dialer-proxy"], "c")
        self.assertEqual(
            stats["entry_reasons"],
            [{"port": 20004, "kind": "landing_slow",
              "reason": "落点偏慢：a（测速 timeout，门限 500ms；按 10 分钟前那次测速）"},
             {"port": 20004, "kind": "via_slow",
              "reason": "via 偏慢：c（测速 timeout，门限 500ms；按 10 分钟前那次测速）"}])
        view = self._chain_view(p)
        self.assertEqual(view["warn_reason"],
                         "落点偏慢：a（测速 timeout，门限 500ms；按 10 分钟前那次测速）；"
                         "via 偏慢：c（测速 timeout，门限 500ms；按 10 分钟前那次测速）")
        self.assertEqual(view["alive"], 1)

    def test_chain_state_is_slow_not_dead_when_the_speed_test_fails(self):
        # 三态：可用 / 慢但可用 / 实测不通。测速不达标只能落「慢但可用」，不能算死。
        p = self._chain_pool({"a": 200, "c": 120})
        p.cache.put("a", 200)
        p.cache.put("c", 120)
        healthy = self._chain_view(p)
        self.assertEqual((healthy["state"], healthy["state_label"], healthy["alive"]),
                         ("ok", "可用", 1))
        self.assertEqual(healthy["warn_reason"], "")

        # 20004 线上实况：落点与 via 测速都 timeout —— 状态是「慢但可用」，不是死。
        # 新一轮测速要连缓存一起换：`_visible_delays_with_ts` 先认 ttl 内的结果，留一份
        # 上一轮的 a=200 / c=120 在缓存里，这一轮就永远读不到「timeout」（那正是以前
        # 条目表与节点页各挑一份的来源——一个说 timeout、一个说 200ms）。
        p.cache = m.DelayCache()
        p.last_delays_ts = time.time() - 600
        p.last_delays = {"a": "x", "c": "x"}
        slow = self._chain_view(p)
        self.assertEqual((slow["state"], slow["state_label"]), ("degraded", "慢但可用"))
        self.assertEqual(slow["alive"], 1, "慢但可用不许算死")
        self.assertIn("via 偏慢：c（测速 timeout，门限 500ms", slow["warn_reason"])
        self.assertIn("落点偏慢：a（测速 timeout，门限 500ms", slow["warn_reason"])
        self.assertTrue(slow["listener_ok"])
        self.assertEqual(slow["skip_reason"], "", "条目是生成的，不是 skip")

    # ---- 「偏慢 / timeout」是某一轮测速的结论：说清是哪一轮，且与节点页读同一份 ----
    # 以前这里读 self.last_delays、节点页读 _visible_delays_with_ts()，两处各挑一份：同一个
    # 节点可以在节点页显示「未测」、在条目表里被判「测速 timeout」。这句话还读起来像此刻的
    # 事实——换订阅、重启、几小时没测速之后，那句 timeout 可能早就不成立了。

    def test_hint_says_which_test_round_it_judged(self):
        p = self._chain_pool({"a": 200, "c": "x"}, age_s=600)
        _doc, stats, _chain = self._chain_generate(p)
        self.assertEqual(stats["entry_reasons"],
                         [{"port": 20004, "kind": "via_slow",
                           "reason": "via 偏慢：c（测速 timeout，门限 500ms；"
                                     "按 10 分钟前那次测速）"}])
        # 粒度与面板一致：小时 / 天不再写成「120 分钟前」。
        p = self._chain_pool({"a": 200, "c": 900}, age_s=3 * 86400)
        _doc, stats, _chain = self._chain_generate(p)
        self.assertIn("按 3 天前那次测速", stats["entry_reasons"][0]["reason"])

    def test_hint_never_invents_a_time(self):
        # 给不出时点就说不知道：写「按 0 秒前那次测速」= 把「不知道」写成「刚测的」。
        p = self._chain_pool({"a": 200, "c": "x"}, age_s=None)
        _doc, stats, _chain = self._chain_generate(p)
        reason = stats["entry_reasons"][0]["reason"]
        self.assertIn("不知道是哪次测的", reason)
        for bogus in ("秒前", "分钟前", "小时前", "天前"):
            self.assertNotIn(bogus, reason)

    def test_hint_reads_the_same_batch_as_the_nodes_page(self):
        # 这一轮测出来两个都快（缓存），上一轮落盘的是 timeout：节点页显示 100/100，
        # 条目表就不许再喊 timeout。反过来也一样。
        p = self._chain_pool({"a": "x", "c": "x"}, age_s=7200)
        p.cache.put("a", 100)
        p.cache.put("c", 100)
        seen, _ts = p._visible_delays_with_ts()
        self.assertEqual({"a": 100, "c": 100}, seen, "节点页看到的就是这份数据")
        _doc, stats, _chain = self._chain_generate(p)
        self.assertEqual(stats["entry_reasons"], [],
                         "节点页说 100ms，条目表不许说 timeout")

        p = self._chain_pool({"a": 200, "c": 120}, age_s=7200)
        p.cache.put("a", None)   # 这一轮：测了但超时
        p.cache.put("c", None)
        _doc, stats, _chain = self._chain_generate(p)
        self.assertEqual([r["kind"] for r in stats["entry_reasons"]],
                         ["landing_slow", "via_slow"],
                         "缓存说 timeout，就不许拿上一轮的 200ms 报「达标」")

    def test_port_entries_view_uses_one_read_for_hints_and_envelope(self):
        # 回执里的时刻与徽标里的时刻必须出自同一次读取：分两次读，中间刷新一次，
        # 就会出现「徽标说刚测的、页头说一小时前」。
        p = self._chain_pool({"a": 200, "c": "x"}, age_s=3600)
        self._chain_view(p)  # 装好 ctrl（只读一次视图）
        stamp = time.time() - 3600
        with unittest.mock.patch.object(
                p, "_visible_delays_with_ts",
                return_value=({"a": 200, "c": "x"}, stamp)) as one_read:
            view = p.port_entries_view()
        self.assertEqual(1, one_read.call_count, "一次回执只读一次这批延迟")
        self.assertEqual(stamp, view["delays_ts"])
        self.assertAlmostEqual(3600, view["delays_age_s"], delta=5)
        chain = next(e for e in view["entries"] if e["port"] == 20004)
        self.assertIn("按 1 小时前那次测速", chain["warn_reason"])

    def test_receipt_of_a_generated_config_carries_the_stamp(self):
        # 重载 / 生成的回执里那句「偏慢」是按哪一轮判的，程序读回执时才知道该不该信。
        p = self._chain_pool({"a": 200, "c": "x"}, age_s=600)
        _doc, stats, _chain = self._chain_generate(p)
        self.assertIsInstance(stats["delays_ts"], float)
        self.assertAlmostEqual(600, stats["delays_age_s"], delta=5)

    def test_chain_probe_ok_wins_over_the_speed_test(self):        # 「测通」是比测速更硬的证据：线上 20004 就是这样，测速说死、实测 3.8s 通。
        p = self._chain_pool({"a": "x", "c": "x"})
        p._last_probes = {20004: {"ok": True, "ms": 3801, "ip": "138.199.35.198",
                                  "error": "", "ts": time.time()}}
        view = self._chain_view(p)
        self.assertEqual((view["state"], view["state_label"], view["alive"]),
                         ("ok", "可用", 1))
        self.assertEqual(view["warn_reason"], "")
        self.assertEqual(view["probe"]["ms"], 3801)
        self.assertEqual(view["probe"]["ip"], "138.199.35.198")
        # 生成结果也不该再喊「偏慢」：测通已经证明它能用，两处口径别打架；出口依旧不变。
        _doc, stats, chain = self._chain_generate(p)
        self.assertEqual(chain["dialer-proxy"], "c")
        self.assertEqual(stats["entry_reasons"], [])

    def test_chain_probe_failure_marks_the_entry_dead_and_expires(self):
        p = self._chain_pool({"a": 200, "c": 120})
        p._last_probes = {20004: {"ok": False, "ms": 5000, "ip": "",
                                  "error": "URLError: timed out", "ts": time.time()}}
        dead = self._chain_view(p)
        self.assertEqual((dead["state"], dead["state_label"], dead["alive"]),
                         ("dead", "实测不通", 0))
        self.assertIn("实测不通", dead["warn_reason"])
        self.assertIn("URLError: timed out", dead["warn_reason"])
        self.assertEqual(dead["skip_reason"], "", "条目还在，只是实测不通")

        # 旧结果不能一直判死：过了 PROBE_STATE_TTL_S 就退回测速口径。
        p._last_probes = {20004: {"ok": False, "ms": 5000, "ip": "",
                                  "error": "URLError: timed out",
                                  "ts": time.time() - m.PROBE_STATE_TTL_S - 1}}
        stale = self._chain_view(p)
        self.assertEqual((stale["state"], stale["alive"]), ("ok", 1))

    def test_disabled_members_are_dropped_and_empty_entries_skipped(self):
        p = self._pool(entries=[
            self._entry(20001, "random", ["a", "b"]),
            self._entry(20002, "random", ["c"]),
        ], nodes=("a", "b"))
        p.disabled_nodes = {"b", "c"}
        doc = self._doc(("a",))
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, ["a"])
        group = next(g for g in doc["proxy-groups"] if g["name"] == "POOL-20001")
        self.assertEqual(group["proxies"], ["a"])
        self.assertNotIn("PORT-20002", {l["name"] for l in doc["listeners"]})
        self.assertEqual(stats["skipped_entries"],
                         [{"port": 20002, "reason": "成员都被禁用或不可用"}])

    def test_specify_skips_member_names_with_commas(self):
        p = self._pool(entries=[self._entry(20003, "specify", ["a", "x,y"])], nodes=("a", "x,y"))
        doc = self._doc(("a", "x,y"))
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, ["a", "x,y"])
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20003")
        self.assertEqual(len(listener["users"]), 1)
        self.assertFalse(any(r.endswith(",x,y") for r in doc["rules"]))
        self.assertEqual(stats["port_entries"], 1)

    def test_disabled_entry_is_not_generated(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a"], enabled=False)])
        doc = self._doc()
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, ["a", "b", "c"])
        self.assertEqual(stats["port_entries"], 0)
        self.assertNotIn("PORT-20001", {l["name"] for l in doc["listeners"]})

    def test_specify_usernames_change_with_port_not_with_entry_order(self):
        # 用户名用端口做前缀：新增一个更小的端口条目不会改掉已有用户名。
        before = m.Pool._specify_users(20009, ["a"])
        p = self._pool(entries=[self._entry(20001, "random", ["a"]),
                                self._entry(20009, "specify", ["a"])])
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["a", "b", "c"])
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20009")
        self.assertEqual(listener["users"][0]["username"], before[0]["username"])
        self.assertIn("u20009-", before[0]["username"])

    # ---- pick ----

    def test_pick_defaults_to_the_first_enabled_entry(self):
        p = self._pool(entries=[
            self._entry(20001, "random", ["a"], enabled=False),
            self._entry(20003, "random", ["a", "b"]),
        ])
        res = p.pick()
        self.assertEqual(res["port"], 20003)
        self.assertFalse(res["sticky"])

    def test_pick_is_stable_per_key(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a", "b", "c"])])
        r1 = p.pick(key="acct-42")
        r2 = p.pick(key="acct-42")
        self.assertEqual(r1["node"], r2["node"])
        self.assertEqual(r1["node"], ["a", "b", "c"][m.stable_index("acct-42", 3)])
        self.assertEqual(r1["user"], "")
        self.assertEqual(r1["password"], "")
        self.assertTrue(r1["sticky"])

    def test_pick_unknown_port_is_a_conflict(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a"])])
        with self.assertRaises(m.PoolError):
            p.pick(port=20099)
        with self.assertRaises(m.PoolError):
            p.pick(port="abc")

    def test_pick_specify_returns_the_nodes_username_and_password(self):
        p = self._pool(entries=[self._entry(20003, "specify", ["a", "b"])])
        res = p.pick(port=20003, key="user-1")
        pairs = {pair["node"]: pair["username"] for pair in m.Pool._specify_users(20003, ["a", "b"])}
        self.assertEqual(res["user"], pairs[res["node"]])
        self.assertEqual(res["password"], p._entry_password(20003, res["user"]))
        self.assertGreater(len(res["password"]), 10)

    def test_pick_sticky_provisions_a_new_account(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d=d, entries=[
                self._entry(20002, "sticky", ["a", "b"]),
            ])
            res = p.pick(port=20002, key="acct-9")
            self.assertEqual(res["user"], "acct-9")
            self.assertEqual(res["password"], p._entry_password(20002, "acct-9"))
            self.assertEqual(p.port_entries[0]["users"]["acct-9"], res["node"])
            # 第二次同 key 仍同节点
            again = p.pick(port=20002, key="acct-9")
            self.assertEqual((again["node"], again["user"]), (res["node"], "acct-9"))

    def test_pick_sticky_without_accounts_explains(self):
        p = self._pool(entries=[self._entry(20002, "sticky", ["a"])])
        with self.assertRaises(m.PoolError) as ctx:
            p.pick(port=20002)
        self.assertIn("账号", str(ctx.exception))

    def test_pick_chain_lands_on_members_zero(self):
        p = self._pool(entries=[self._entry(20004, "chain", ["a", "b"], via="c")])
        res = p.pick(port=20004, key="whatever")
        self.assertEqual(res["node"], "a")
        self.assertEqual(res["user"], "")

    def test_sticky_rejects_comma_in_account_name(self):
        p = self._pool(entries=[self._entry(20002, "sticky", ["a"])])
        with self.assertRaises(m.PoolError):
            p.pick(port=20002, key="a,b")
        with self.assertRaises(m.PoolError):
            p.pick(port=20002, key="a\x01b")

    def test_save_rejects_account_pointing_outside_members(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b", "c"))
            port = portpool.free_port()   # 验的是账号/成员校验，不是宿主占用
            _expect_pool_error(
                p, {"port": port, "mode": "sticky", "members": ["a"],
                    "users": {"acct-1": "c"}},
                "账号指的节点不在成员里")
            _expect_pool_error(
                p, {"port": port, "mode": "sticky", "members": ["a"],
                    "users": {"a,b": "a"}},
                "账号名里有逗号")

    def test_entries_file_sorts_and_dedupes_by_port(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with open(p._entries_path, "w", encoding="utf-8") as fh:
                fh.write('{"entries":[{"port":20002,"members":["a"]},'
                         '{"port":20001,"members":["a"]},'
                         '{"port":20002,"members":["b"]}]}')
            loaded = p._load_port_entries()
            self.assertEqual([e["port"] for e in loaded], [20001, 20002])
            self.assertEqual(loaded[1]["members"], ["a"])

    def test_view_reports_group_status_skip_and_credentials(self):
        p = self._pool(entries=[
            self._entry(20001, "random", ["a", "b"]),
            self._entry(20003, "specify", ["a", "b"]),
            self._entry(20999, "random", ["a"]),
        ])
        p.port_range = (20000, 20998)  # 让 20999 越界，模拟改小范围后的旧条目
        p.runtime_ok = True

        class Ctrl:
            def proxies(self):
                return {"POOL-20001": {"type": "LoadBalance", "all": ["a", "b"]}}

        p.ctrl = Ctrl()
        p.cache.put("a", 100)
        view = p.port_entries_view()
        by_port = {e["port"]: e for e in view["entries"]}
        self.assertTrue(by_port[20001]["listener_ok"])
        self.assertEqual(by_port[20001]["alive"], 1)
        self.assertFalse(by_port[20003]["listener_ok"])
        self.assertEqual(len(by_port[20003]["credentials"]), 2)
        self.assertIn("20999", {str(x["port"]) for x in view["skipped"]})
        self.assertIn("范围", [x["reason"] for x in view["skipped"] if x["port"] == 20999][0])

    def test_view_alive_speaks_from_the_same_round_as_the_nodes_page(self):
        # 重启（= 每次上线）之后到首轮测速之间：内存缓存空的，上一轮的数在 last_delays 里。
        # 以前这里只认内存缓存，alive 一律 0——「成员全死了」；节点页同一时刻是有数的。
        # 现在两处读同一批延迟，回执还把「是哪一轮」一起给出来（给不出就是 null）。
        p = self._pool(entries=[self._entry(20001, "random", ["a", "b"])])
        p.runtime_ok = False
        p.cache = m.DelayCache()
        p.last_delays = {"a": 120, "b": "x"}
        p.last_delays_ts = time.time() - 900
        view = p.port_entries_view()
        self.assertEqual(1, view["entries"][0]["alive"],
                         "成员里有测速数值的个数与节点表同源（旧代码这里是 0）")
        self.assertAlmostEqual(900, view["delays_age_s"], delta=5)
        # 给不出时点：字段是 null，不是 0（0 会被读成「刚测的」）。
        p.last_delays_ts = None
        view = p.port_entries_view()
        self.assertEqual(1, view["entries"][0]["alive"])
        self.assertIsNone(view["delays_ts"])
        self.assertIsNone(view["delays_age_s"])

    def test_apply_rebuilds_from_source_without_piling_up_rules(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, entries=[self._entry(20003, "specify", ["a", "b"])])
            p.source_path = os.path.join(d, "source.yaml")
            p.runtime_path = os.path.join(d, "config.yaml")
            p.runtime_ok = True
            with open(p.source_path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(self._doc(), fh)

            class Ctrl:
                def __init__(self):
                    self.loaded = []

                def load_config(self, path):
                    self.loaded.append(path)

            p.ctrl = Ctrl()
            p.apply_port_entries()
            first = yaml.safe_load(open(p.runtime_path, encoding="utf-8"))
            n1 = len(first["rules"])
            p.apply_port_entries()
            second = yaml.safe_load(open(p.runtime_path, encoding="utf-8"))
            self.assertEqual(len(second["rules"]), n1)
            self.assertEqual(sum(1 for r in second["rules"] if r.startswith("IN-USER,")), 2)
            self.assertEqual(len(p.ctrl.loaded), 2)

    def _apply_source_doc(self, p, d, doc):
        """把 doc 写成 source.yaml，跑一次 apply_port_entries，返回重建后的 runtime doc。"""
        import yaml
        p.source_path = os.path.join(d, "source.yaml")
        p.runtime_path = os.path.join(d, "config.yaml")
        p.runtime_ok = True
        with open(p.source_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(doc, fh, allow_unicode=True)

        class Ctrl:
            def __init__(self):
                self.loaded = []

            def load_config(self, path):
                self.loaded.append(path)

        p.ctrl = Ctrl()
        p.apply_port_entries()
        with open(p.runtime_path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)

    def test_apply_keeps_rule_providers_from_source(self):
        # 重建配置这条路上 providers 不能丢：source.yaml 里有，runtime 就得有，
        # 否则 apply 一次（改条目 / 重载）又把池子写成必 fatal 的样子。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, entries=[self._entry(20003, "random", ["a", "b"])])
            doc = self._doc()
            doc["rule-providers"] = {"lan": {
                "type": "http", "behavior": "ipcidr",
                "url": "https://rules.example/lan.yaml",
                "path": "./rules/lan.yaml"}}
            doc["rules"] = ["RULE-SET,lan,DIRECT", "MATCH,PROXY"]
            got = self._apply_source_doc(p, d, doc)
            self.assertEqual(doc["rule-providers"], got.get("rule-providers"),
                             "apply 重建后 rule-providers 要原样还在")
            self.assertIn("RULE-SET,lan,DIRECT", got["rules"],
                          "provider 在，规则就得留着")

    def test_apply_drops_rule_set_left_over_from_a_broken_merge(self):
        # 升级前的合并产物只搬了 rules、没搬 providers。开机 reload 走的就是这条
        # 重建路，要先把引用缺失的 RULE-SET 剔掉，池子才能起来；否则升级完还是 fatal。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, entries=[self._entry(20003, "random", ["a", "b"])])
            logs = []
            p.log = logs.append
            doc = self._doc()
            doc["rules"] = ["RULE-SET,legacy_missing,DIRECT", "MATCH,PROXY"]
            got = self._apply_source_doc(p, d, doc)
            self.assertFalse(any("legacy_missing" in r for r in got["rules"]),
                             "source.yaml 里缺 provider 的旧规则不能进 runtime → %r"
                             % (got["rules"],))
            self.assertTrue(any(r.upper().startswith("MATCH,") for r in got["rules"]),
                            "MATCH 兜底不受影响")
            self.assertTrue(any("legacy_missing" in line for line in logs),
                            "剔旧规则要进日志 → %r" % (logs,))

    def test_apply_is_a_noop_before_the_first_reload(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a"])])
        p.runtime_ok = False
        self.assertEqual(p.apply_port_entries()["applied"], False)

    def test_save_rolls_back_when_runtime_apply_fails(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b"))
            p.source_path = os.path.join(d, "source.yaml")
            p.runtime_path = os.path.join(d, "config.yaml")
            p.runtime_ok = True
            with open(p.source_path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(self._doc(), fh)

            class Ctrl:
                def load_config(self, path):
                    raise m.ControllerError("boom")

            p.ctrl = Ctrl()
            # 新建条目会先查宿主占用：口是数据，挑一个此刻真空着的。
            port = portpool.free_port()
            with self.assertRaises(m.ControllerError):
                _save_entry(p, {"port": port, "members": ["a"]})
            self.assertEqual(p.port_entries, [])
            q = self._pool(d, nodes=("a", "b"))
            q.port_entries = q._load_port_entries()
            self.assertEqual(q.port_entries, [])

    def test_status_reports_range_and_enabled_entry_count(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a"]),
                                self._entry(20002, "random", ["a"], enabled=False)])
        # status 会带 timeout 探一次内核活下去（见 TestCoreSupervision），桩要接住它。
        p.ctrl = type("C", (), {"version": lambda self, timeout=None: {"version": "1.19.33"}})()
        st = p.status()
        self.assertTrue(st["core_alive"])
        self.assertEqual(st["mihomo_version"], "1.19.33")
        self.assertEqual((st["port_range"]["first"], st["port_range"]["last"]), (20000, 20999))
        self.assertEqual(st["port_entries"], 1)
        self.assertNotIn("hub_ports", st)
        self.assertNotIn("node_ports", st)

    def test_generated_listeners_do_not_use_retired_ports(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a"])])
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["a", "b", "c"])
        ports = {l["port"] for l in doc["listeners"]}
        for retired in (7890, 7891, 7892, 17901, 17902):
            self.assertNotIn(retired, ports)
        self.assertTrue({7893, 17990, 7894} <= ports)
        names = {g["name"] for g in doc["proxy-groups"]}
        self.assertFalse({"HUB-FIXED", "HUB-ROTATE", "HUB-ASSIGN"} & names)
        self.assertIn("HUB-PROBE", names)

    # ---- 测通（probe）----

    def test_probe_credentials_are_empty_for_open_entries(self):
        p = self._pool(entries=[
            self._entry(20001, "random", ["a", "b"]),
            self._entry(20004, "chain", ["a", "b"], via="c"),
        ])
        for port in (20001, 20004):
            self.assertEqual(p._probe_credentials(p._find_entry(port)), {})

    def test_probe_credentials_follow_listener_users_for_specify(self):
        p = self._pool(entries=[self._entry(20003, "specify", ["a", "b"])])
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["a", "b", "c"])
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20003")
        creds = p._probe_credentials(p._find_entry(20003))
        self.assertIn(creds["user"], {u["username"] for u in listener["users"]})
        self.assertEqual(creds["password"], p._entry_password(20003, creds["user"]))

    def test_probe_credentials_for_specify_skip_dropped_members(self):
        # listener 只给活下来的成员发账号；测通要挑同样的一个，否则照样 407。
        p = self._pool(entries=[self._entry(20003, "specify", ["a", "b"])], nodes=("b",))
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["b", "c"])
        listener = next(l for l in doc["listeners"] if l["name"] == "PORT-20003")
        creds = p._probe_credentials(p._find_entry(20003))
        self.assertEqual(creds["user"], listener["users"][0]["username"])
        self.assertEqual(creds["user"], m.Pool._specify_users(20003, ["b"])[0]["username"])

    def test_probe_credentials_use_an_existing_sticky_account(self):
        p = self._pool(entries=[self._entry(
            20002, "sticky", ["a", "b"], users={"acct-1": "a"})])
        creds = p._probe_credentials(p._find_entry(20002))
        self.assertEqual(creds["user"], "acct-1")
        self.assertEqual(creds["password"], p._entry_password(20002, "acct-1"))

    def test_probe_credentials_are_empty_when_sticky_has_no_accounts(self):
        # 没有账号的 sticky listener 不写 users，是开放口，此时不该硬塞凭据。
        p = self._pool(entries=[self._entry(20002, "sticky", ["a", "b"])])
        self.assertEqual(p._probe_credentials(p._find_entry(20002)), {})

    def _fake_opener(self, proxy_sink, result=None, error=None):
        class _Resp:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *a):
                return False

            def read(self_inner):
                return (result or "203.0.113.7").encode()

        class _Opener:
            def open(self_inner, req, timeout=None):
                if error is not None:
                    raise error
                return _Resp()

        def build(*handlers):
            for h in handlers:
                if getattr(h, "proxies", None):
                    proxy_sink.update(h.proxies)
            return _Opener()

        return build

    def test_probe_sends_entry_credentials_in_the_proxy_url(self):
        # 这三条只关心「凭据怎么拼」：先声明这个口上是本池内核，否则测通会先问一句
        # 谁在应答（见 test_probe_says_who_answers_before_blaming_the_chain）。
        p = self._pool(entries=[self._entry(20003, "specify", ["a", "b"])])
        sink = {}
        with unittest.mock.patch.object(m, "listener_answer", return_value=m.LISTENER_OK), \
             unittest.mock.patch.object(m.urllib.request, "build_opener",
                                        self._fake_opener(sink)):
            res = p.probe_port_entry(20003)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["ip"], "203.0.113.7")
        self.assertEqual(res["user"], m.Pool._specify_users(20003, ["a", "b"])[0]["username"])
        proxy = sink["https"]
        self.assertIn("@127.0.0.1:20003", proxy)
        self.assertIn(res["user"] + ":" + p._entry_password(20003, res["user"]) + "@", proxy)

    def test_probe_leaves_open_entries_without_credentials(self):
        p = self._pool(entries=[self._entry(20001, "random", ["a"])])
        sink = {}
        with unittest.mock.patch.object(m, "listener_answer", return_value=m.LISTENER_OK), \
             unittest.mock.patch.object(m.urllib.request, "build_opener",
                                       self._fake_opener(sink)):
            res = p.probe_port_entry(20001)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["user"], "")
        self.assertEqual(sink["https"], "http://127.0.0.1:20001")

    def test_probe_explains_a_407_instead_of_dumping_the_url_error(self):
        p = self._pool(entries=[self._entry(
            20002, "sticky", ["a", "b"], users={"acct-1": "a"})])
        err = __import__("urllib.error", fromlist=["URLError"]).URLError(
            "Tunnel connection failed: 407 Proxy Authentication Required")
        with unittest.mock.patch.object(m, "listener_answer", return_value=m.LISTENER_OK), \
             unittest.mock.patch.object(m.urllib.request, "build_opener",
                                       self._fake_opener({}, error=err)):
            res = p.probe_port_entry(20002)
        self.assertFalse(res["ok"])
        self.assertIn("账号密码", res["error"])
        self.assertEqual(res["user"], "acct-1")

    def test_generated_config_passes_mihomo_t(self):
        binary = os.path.join(self.ROOT, "bin", "mihomo")
        if not os.access(binary, os.X_OK):
            self.skipTest("没有 bin/mihomo")
        p = self._pool(entries=[
            self._entry(20001, "random", ["a", "b"]),
            self._entry(20002, "sticky", ["a", "b"], users={"acct-1": "a"}),
            self._entry(20003, "specify", ["a", "b"]),
            self._entry(20004, "chain", ["a", "b"], via="c"),
        ])
        doc = self._doc()
        p._phase1_doc(doc)
        p._phase2_doc(doc, ["a", "b", "c"])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.yaml")
            m.Pool._dump(doc, path)
            proc = __import__("subprocess").run(
                [binary, "-t", "-f", path, "-d", d],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + proc.stderr[-2000:])
        self.assertIn("test is successful", proc.stdout + proc.stderr)


    # ---- item 152：成员轮换后的检测与显式重挑 ----
    def _repair_pool(self, d, entries, nodes):
        """重挑用例的池：runtime 就绪、source.yaml 里有 nodes、内核接口用桩。

        apply_port_entries 是从 source.yaml 真重建 runtime 配置的，所以这里必须有一份
        真配置；只桩掉 apply 的话，「重挑后有 listener」验的就是 mock 而不是真生成的组。
        """
        import yaml
        p = self._pool(d, entries=entries, nodes=nodes)
        p.source_path = os.path.join(d, "source.yaml")
        p.runtime_path = os.path.join(d, "config.yaml")
        p.runtime_ok = True
        with open(p.source_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(self._doc(nodes), fh, allow_unicode=True)

        class Ctrl:
            def __init__(self):
                self.loaded = []

            def load_config(self, path):
                self.loaded.append(path)

            def proxies(self):
                # 视图会读组归属；用例只看成员检测，不起真内核也不探 listener。
                raise m.ControllerError("没有可用内核（用例不探 listener）")

        p.ctrl = Ctrl()
        return p

    def test_all_members_gone_repair_writes_back_and_builds_a_listener(self):
        # 线上形态：订阅换了一批住宅节点名，三条条目 members_active=0、listener 不生成。
        # 显式重挑后：条目成员写回盘、组与 listener 按新成员重建（不是只改内存）。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._repair_pool(d, [self._entry(20001, "random",
                                                  ["hk-old-1", "hk-old-2"])],
                                  ("hk-new-1", "hk-new-2"))
            logs = []
            p.log = logs.append
            res = p.repair_port_entry(20001)
            self.assertTrue(res["changed"])
            self.assertEqual(["hk-new-1", "hk-new-2"], res["members_after"])
            self.assertEqual([{"from": "hk-old-1", "to": "hk-new-1"},
                              {"from": "hk-old-2", "to": "hk-new-2"}], res["replaced"])
            # 盘上必须真的换了：重启后不能又退回旧名单。
            with open(p._entries_path, encoding="utf-8") as fh:
                self.assertEqual(["hk-new-1", "hk-new-2"],
                                 yaml.safe_load(fh)["entries"][0]["members"])
            with open(p.runtime_path, encoding="utf-8") as fh:
                runtime = yaml.safe_load(fh)
            group = next(g for g in runtime["proxy-groups"] if g["name"] == "POOL-20001")
            self.assertEqual(["hk-new-1", "hk-new-2"], group["proxies"])
            self.assertIn({"name": "PORT-20001", "type": "mixed", "port": 20001,
                           "proxy": "POOL-20001"}, runtime["listeners"],
                          "重挑后这条端口要有 listener")
            # 日志说清谁替换了谁。
            self.assertTrue(any("hk-old-1 -> hk-new-1" in line for line in logs), logs)

    def test_partial_member_loss_only_fills_the_missing_slot(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._repair_pool(d, [self._entry(20001, "random",
                                                  ["hk-alive", "hk-gone"])],
                                  ("hk-b", "hk-alive", "hk-c"))
            res = p.repair_port_entry(20001)
            self.assertTrue(res["changed"])
            self.assertEqual(["hk-alive", "hk-b"], res["members_after"],
                             "还在池里的成员原地保留，只补缺的那一个")
            self.assertEqual([{"from": "hk-gone", "to": "hk-b"}], res["replaced"])
            with open(p._entries_path, encoding="utf-8") as fh:
                self.assertEqual(["hk-alive", "hk-b"],
                                 yaml.safe_load(fh)["entries"][0]["members"])

    def test_view_reports_dead_and_partial_but_never_when_core_is_down(self):
        # 内核没起来 / 名单还没建立：条目里那些名字看起来全不在池里，但这只是没加载。
        # 面板必须收到「判不了」（members_state=unknown、不给重挑），修复动作也必须
        # 409，而且一个字节都不写。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, entries=[self._entry(20001, "random", ["old-1", "old-2"])],
                           nodes=())
            p.runtime_ok = False
            view = p.port_entries_view()
            item = view["entries"][0]
            self.assertEqual("unknown", item["members_state"])
            self.assertEqual([], item["members_missing"], "判不了时不能报成员缺失")
            self.assertFalse(item["repair_available"], "内核没起时不许给重挑动作")
            self.assertNotIn("成员都被禁用或不可用", item["skip_reason"])
            with self.assertRaises(m.PoolError):
                p.repair_port_entry(20001)
            self.assertEqual(["old-1", "old-2"], p.port_entries[0]["members"])
            self.assertFalse(os.path.exists(p._entries_path), "判不了时不许写盘")

    def test_view_reports_dead_and_partial_members_when_pool_is_known(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._repair_pool(d, [
                self._entry(20001, "random", ["old-1"]),
                self._entry(20002, "random", ["hk-new-1", "old-2"]),
                self._entry(20003, "random", ["hk-new-1"]),
            ], ("hk-new-1", "hk-new-2"))
            view = {e["port"]: e for e in p.port_entries_view()["entries"]}
            self.assertEqual("dead", view[20001]["members_state"])
            self.assertEqual(["old-1"], view[20001]["members_missing"])
            self.assertTrue(view[20001]["repair_available"])
            self.assertEqual("partial", view[20002]["members_state"])
            self.assertEqual(["old-2"], view[20002]["members_missing"])
            self.assertTrue(view[20002]["repair_available"])
            self.assertEqual("ok", view[20003]["members_state"])
            self.assertFalse(view[20003]["repair_available"])

    def test_sticky_repair_remaps_accounts_and_the_receipt_names_them(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            entry = self._entry(20001, "sticky", ["old-a", "old-b"],
                                users={"acct-1": "old-a", "acct-2": "old-b",
                                       "acct-3": "", "acct-4": "never-a-member"})
            p = self._repair_pool(d, [entry], ("new-a", "new-b"))
            logs = []
            p.log = logs.append
            res = p.repair_port_entry(20001)
            self.assertTrue(res["changed"])
            # 账号映射跟着成员走：写在盘上、也写在回执里（谁换成了谁）。
            with open(p._entries_path, encoding="utf-8") as fh:
                stored = yaml.safe_load(fh)["entries"][0]
            self.assertEqual({"acct-1": "new-a", "acct-2": "new-b", "acct-3": "",
                              "acct-4": "new-a"}, stored["users"])
            moved = {x["user"]: (x["from"], x["to"]) for x in res["users_changed"]}
            self.assertEqual(("old-a", "new-a"), moved["acct-1"])
            self.assertEqual(("old-b", "new-b"), moved["acct-2"])
            self.assertEqual(("never-a-member", "new-a"), moved["acct-4"])
            self.assertNotIn("acct-3", moved, "空映射是正常用法，不算失效")
            self.assertTrue(any("acct-1: old-a -> new-a" in line for line in logs), logs)
            # IN-USER 规则按新映射生成：账号仍恒定指向同一个节点。
            with open(p.runtime_path, encoding="utf-8") as fh:
                runtime = yaml.safe_load(fh)
            self.assertIn("IN-USER,acct-1,new-a", runtime["rules"])
            self.assertIn("IN-USER,acct-2,new-b", runtime["rules"])

    def test_specify_repair_reports_the_derived_usernames_that_changed(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._repair_pool(d, [self._entry(20001, "specify", ["old-a"])],
                                  ("new-a",))
            res = p.repair_port_entry(20001)
            self.assertTrue(res["changed"])
            changed = res["credentials_changed"]
            self.assertEqual(1, len(changed))
            self.assertEqual("old-a", changed[0]["from_node"])
            self.assertEqual("new-a", changed[0]["to_node"])
            self.assertTrue(changed[0]["from_user"].startswith("u20001-"))
            self.assertTrue(changed[0]["to_user"].startswith("u20001-"))
            with open(p.runtime_path, encoding="utf-8") as fh:
                runtime = yaml.safe_load(fh)
            self.assertIn("IN-USER,%s,new-a" % changed[0]["to_user"], runtime["rules"])

    def test_repair_is_a_noop_when_members_and_mappings_are_fine(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._repair_pool(d, [self._entry(20001, "sticky", ["n-1"],
                                                  users={"acct-1": "n-1"})],
                                  ("n-1",))
            res = p.repair_port_entry(20001)
            self.assertFalse(res["changed"])
            self.assertEqual([], p.ctrl.loaded, "不用重挑就不该重载内核")
            self.assertEqual(["n-1"], p.port_entries[0]["members"])

    def test_repair_refuses_auto_zone_entries(self):
        with tempfile.TemporaryDirectory() as d:
            entry = dict(self._entry(20001, "random", ["old-1"]), auto_country="JP")
            p = self._repair_pool(d, [entry], ("new-1",))
            with self.assertRaises(m.PoolError) as ctx:
                p.repair_port_entry(20001)
            self.assertIn("自动条目", str(ctx.exception))
            self.assertEqual(["old-1"], p.port_entries[0]["members"])


class _FakePeer:
    """在端口池挑的 127.0.0.1 口上冒充应答者（真 socket，不是 mock 掉的握手）。

    ``reply=None`` = 连得上但一句话不说，那是 ``listener_answer`` 的 ``unknown``
    （超时 / 判不了），不是故障。
    """

    def __init__(self, reply, port=None):
        # 拿到的 socket 已经 bind + listen，不从「探空—关掉—再 bind」里来。
        self.sock, self.port = portpool.bind("127.0.0.1", port)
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
                if self.reply is not None:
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


class TestPickAsksWhoAnswers(unittest.TestCase):
    """``pick`` 递出去的是程序会真的拿去用的地址，所以它也得先问「这个口上是谁」。

    「面板说谎」那一族前五处修的都是**面板上看得到**的地方（条目表 / 分区表 /
    「连接」对话框 / 重载 toast / 概览卡）。这处不一样：``GET /api/v1/pick`` 的
    ``proxy_url`` 是**程序拿走的**——口被别人的服务占着时（内核 bind 失败只往
    runtime/mihomo.log 打一行 listen err，PR #40 的 21063 就是这种），以前的 pick
    照样回 200，程序把流量、sticky/specify 连代理凭据一起交给对方，而调用方只会
    觉得「代理能用」。

    取舍与本族的「测通」一致：只在 ``foreign`` / ``none`` 上下手，``unknown``
    （超时）照旧放行——内核重建 listener 那几秒天天超时，拿它拦取路等于把客户端打死。
    """

    def _pool(self, entries, runtime_ok=True):
        p = TestPortModel._pool(self, entries=entries)
        p.runtime_ok = runtime_ok
        return p

    def test_refuses_a_port_where_someone_elses_service_answers(self):
        peer = _FakePeer(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        p = self._pool([TestPortModel._entry(peer.port, "random", ["a"])])
        port = peer.port
        try:
            self.assertEqual(m.listener_answer(port), m.LISTENER_FOREIGN)
            with self.assertRaises(m.PoolError) as ctx:
                p.pick(port=port)
        finally:
            peer.close()
        msg = str(ctx.exception)
        self.assertIn(str(port), msg)
        self.assertIn("别人的服务", msg)

    def test_refuses_a_port_where_nothing_listens(self):
        port = portpool.free_port()
        p = self._pool([TestPortModel._entry(port, "random", ["a"])])
        with self.assertRaises(m.PoolError, msg=_port_was_stolen_note(port)) as ctx:
            p.pick(port=port)
        self.assertIn("没有任何进程在监听", str(ctx.exception),
                      msg=_port_was_stolen_note(port))

    def test_hands_the_url_out_when_the_answer_is_unreadable(self):
        peer = _FakePeer(None)
        p = self._pool([TestPortModel._entry(peer.port, "random", ["a"])])
        try:
            self.assertEqual(m.listener_answer(peer.port), m.LISTENER_UNKNOWN)
            res = p.pick(port=peer.port)
        finally:
            peer.close()
        self.assertEqual(res["port"], peer.port)

    def test_goes_through_when_our_own_listener_answers(self):
        # 本池的 mixed listener 对 sticky/specify 回 05 02（要账号），一样算「是我们的」。
        with tempfile.TemporaryDirectory() as d:
            peer = _FakePeer(b"\x05\x02")
            try:
                p = TestPortModel._pool(self, d=d, entries=[
                    TestPortModel._entry(peer.port, "sticky", ["a", "b"])])
                p.runtime_ok = True
                self.assertEqual(m.listener_answer(peer.port), m.LISTENER_OK)
                res = p.pick(port=peer.port, key="acct-1")
            finally:
                peer.close()
            self.assertEqual(res["user"], "acct-1")

    def test_asks_before_it_provisions_anything(self):
        # pick 有副作用：sticky 的新账号会写进条目并重生成 listener。先问口、后动手
        # ——口是别人的时候不该留下一个「已登记但永远用不上」的账号。
        with tempfile.TemporaryDirectory() as d:
            peer = _FakePeer(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            try:
                p = TestPortModel._pool(self, d=d, entries=[
                    TestPortModel._entry(peer.port, "sticky", ["a", "b"])])
                p.runtime_ok = True
                with self.assertRaises(m.PoolError):
                    p.pick(port=peer.port, key="acct-7")
            finally:
                peer.close()
            self.assertEqual(p.port_entries[0]["users"], {})
            self.assertFalse(os.path.exists(p._entries_path), "被拦下的 pick 不该落盘")

    def test_does_not_hold_the_lock_while_asking(self):
        # 握手最坏 0.5s、判到故障还要隔 150ms 复问：拿着 _lock 做这件事会把
        # reload / 测速 / 建条目一起堵住。这一问必须在锁外。
        port = portpool.free_port()
        p = self._pool([TestPortModel._entry(port, "random", ["a"])])
        seen = []

        def ask(port):
            def grab():
                got = p._lock.acquire(timeout=0.3)
                seen.append(got)
                if got:
                    p._lock.release()
            t = threading.Thread(target=grab)
            t.start()
            t.join()
            return m.LISTENER_OK

        p._ensure_our_listener = ask
        res = p.pick(port=port)
        self.assertEqual(res["port"], port)
        self.assertEqual(seen, [True], "问「谁在应答」的时候不该拿着 _lock")

    def test_does_not_ask_before_the_core_has_the_config(self):
        # 还没加载过配置时根本没有 listener 可言，那是「没查」而不是端口故障：
        # 别让刚导入完的第一次 pick 报「这个口没人听」。
        port = portpool.free_port()
        p = self._pool([TestPortModel._entry(port, "random", ["a"])], runtime_ok=False)

        def boom(port):
            raise AssertionError("配置还没被内核收下，不该去问端口")

        p._ensure_our_listener = boom
        res = p.pick(port=port)
        self.assertEqual(res["port"], port)


class TestExportConfig(unittest.TestCase):
    """导出给「别的 pool」用的独立配置：只带勾选的节点，不带本 pool 的入站。"""

    def _pool(self, d, doc=None):
        p = m.Pool.__new__(m.Pool)
        p.source_path = os.path.join(d, "source.yaml")
        p.log = lambda s: None
        data = doc if doc is not None else {
            "mixed-port": 7890,
            "proxies": [
                {"name": "🇭🇰 香港 01", "type": "ss", "server": "1.1.1.1", "port": 443,
                 "cipher": "aes-128-gcm", "password": "x"},
                {"name": "🇯🇵 日本 01", "type": "ss", "server": "2.2.2.2", "port": 443,
                 "cipher": "aes-128-gcm", "password": "y"},
                {"name": "home-01", "type": "ss", "server": "3.3.3.3", "port": 443,
                 "cipher": "aes-128-gcm", "password": "z"},
            ],
            "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": ["🇭🇰 香港 01"]}],
            "rules": ["MATCH,PROXY"],
        }
        import yaml
        with open(p.source_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(data, fh, allow_unicode=True)
        return p

    def test_exports_only_selected_nodes(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            res = p.export_config(["🇭🇰 香港 01", "home-01"], "my-sub")
            doc = yaml.safe_load(res["content"])
            names = [x["name"] for x in doc["proxies"]]
            self.assertEqual(names, ["🇭🇰 香港 01", "home-01"])
            self.assertNotIn("🇯🇵 日本 01", names)
            self.assertEqual(res["count"], 2)
            self.assertEqual(res["filename"], "my-sub.yaml")

    def test_export_drops_pool_listeners_and_hub_groups(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            doc = yaml.safe_load(p.export_config(["home-01"])["content"])
            # 本 pool 的入站端口 / 监听器不能带出去，否则导到别的 pool 会撞端口
            for key in ("listeners", "port", "socks-port", "redir-port", "tproxy-port", "secret"):
                self.assertNotIn(key, doc)
            groups = [g["name"] for g in doc["proxy-groups"]]
            self.assertEqual(groups, ["PROXY"])
            self.assertTrue(all(not g.startswith("HUB-") for g in groups))
            self.assertEqual(doc["rules"], ["MATCH,PROXY"])
            self.assertEqual(doc["proxy-groups"][0]["proxies"], ["home-01", "DIRECT"])

    def test_export_keeps_selection_order_and_dedupes(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            res = p.export_config(["home-01", "🇭🇰 香港 01", "home-01"])
            doc = yaml.safe_load(res["content"])
            self.assertEqual([x["name"] for x in doc["proxies"]], ["home-01", "🇭🇰 香港 01"])
            self.assertEqual(res["count"], 2)

    def test_empty_selection_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            for bad in ([], [""], ["  "], None):
                with self.assertRaises(m.PoolError):
                    p.export_config(bad)

    def test_unknown_node_rejected_instead_of_silently_skipped(self):
        # 拼错的节点名必须报错：静默跳过会导出一份「少了一个节点」的配置，
        # 而运维以为已经导全了。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with self.assertRaises(m.PoolError) as ctx:
                p.export_config(["home-01", "不存在的节点"])
            self.assertIn("不存在的节点", str(ctx.exception))

    def test_no_source_config_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = m.Pool.__new__(m.Pool)
            p.source_path = os.path.join(d, "missing.yaml")
            p.log = lambda s: None
            with self.assertRaises(m.PoolError):
                p.export_config(["a"])

    def test_providers_only_source_explains_why(self):
        # proxy-providers 的节点不在 source.yaml 的 proxies 里，没法按名字拆。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, doc={"proxy-providers": {"sub": {"type": "http", "url": "http://x/y"}}})
            with self.assertRaises(m.ConfigError) as ctx:
                p.export_config(["a"])
            self.assertIn("proxy-providers", str(ctx.exception))

    def test_filename_is_sanitized(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            res = p.export_config(["home-01"], "../../etc/passwd")
            self.assertNotIn("/", res["filename"])
            self.assertEqual(res["filename"], "passwd.yaml")
            self.assertTrue(res["filename"].endswith(".yaml"))

    def test_chinese_filename_kept_readable(self):
        # 清洗成下划线的话「拆分测试」会变成「_.yaml」，运维认不出是哪个文件。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self.assertEqual(p.export_config(["home-01"], "拆分测试")["filename"], "拆分测试.yaml")
            self.assertEqual(p.export_config(["home-01"], "台湾 01")["filename"], "台湾 01.yaml")

    def test_filename_rejects_path_chars_and_keeps_extension(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self.assertEqual(p.export_config(["home-01"], "a:b*c?")["filename"], "a_b_c.yaml")
            self.assertEqual(p.export_config(["home-01"], "sub.yml")["filename"], "sub.yml")
            self.assertEqual(p.export_config(["home-01"], "   ")["filename"], "mihomo-pool-export.yaml")


class TestMultiSource(unittest.TestCase):
    """多来源：叠加导入、按内容去重、按来源分组、批量启停。"""

    def _pool(self, d):
        p = m.Pool.__new__(m.Pool)
        p.root = d
        p.cfg_dir = os.path.join(d, "configs")
        p.hist_dir = os.path.join(p.cfg_dir, "history")
        p.sources_dir = os.path.join(p.cfg_dir, "sources")
        p.sources_index_path = os.path.join(p.cfg_dir, "sources.json")
        p.source_path = os.path.join(p.cfg_dir, "source.yaml")
        p.disabled_nodes = set()
        p._disabled_path = os.path.join(d, "disabled.json")
        p.source_meta = None
        p.source_groups = []
        p.node_list = []
        p.sources = []
        p.log = lambda s: None
        for x in (p.cfg_dir, p.hist_dir, p.sources_dir):
            os.makedirs(x, exist_ok=True)
        return p

    @staticmethod
    def _cfg(*names, prefix="hk"):
        return ("proxies:\n" + "".join(
            "  - {name: %s, type: ss, server: %s.example.com, port: 443,"
            " cipher: aes-128-gcm, password: p}\n" % (n, prefix + str(i))
            for i, n in enumerate(names)
        ) + "rules:\n  - MATCH,DIRECT\n").encode()

    def test_two_sources_are_stacked(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", "hk-02", prefix="a"), "机场A.yaml")
            p.add_source(self._cfg("jp-01", "jp-02", prefix="b"), "机场B.yaml")
            self.assertEqual(len(p.sources), 2)
            import yaml
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            self.assertEqual(len(doc["proxies"]), 4)
            groups = [g["name"] for g in doc["proxy-groups"]]
            self.assertIn("[来源] 机场A.yaml", groups)
            self.assertIn("[来源] 机场B.yaml", groups)
            self.assertIn("汇总出口", groups)

    def test_same_url_updates_instead_of_adding(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            url = "https://sub.example.com/a"
            r1 = p.add_source(self._cfg("hk-01"), "a.yaml", url=url)
            r2 = p.add_source(self._cfg("hk-02"), "a.yaml", url=url)
            self.assertEqual(r1["action"], "added")
            self.assertEqual(r2["action"], "updated")
            self.assertEqual(len(p.sources), 1)
            self.assertEqual(r1["source"]["id"], r2["source"]["id"])

    def test_same_basename_different_urls_are_separate_sources(self):
        # 两个订阅都叫 clash，但地址不同：各占一条，id 不能撞。
        # 旧行为靠「同名就加 -2」，改名重导会换钥匙；现在按 URL 身份派生后缀。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            u1 = "https://x.example/sub/KEY1/clash"
            u2 = "https://x.example/pure/KEY2/clash"
            r1 = p.add_source(self._cfg("a-01", prefix="a"), "clash", url=u1)
            r2 = p.add_source(self._cfg("b-01", prefix="b"), "clash", url=u2)
            self.assertEqual(r1["action"], "added")
            self.assertEqual(r2["action"], "added")
            self.assertEqual(len(p.sources), 2)
            ids = {r1["source"]["id"], r2["source"]["id"]}
            self.assertEqual(len(ids), 2)
            self.assertTrue(r2["source"]["id"].startswith("clash-"))

    def test_rename_does_not_change_source_id(self):
        # 同一地址重导、只是名字变了：仍然是那条来源，id 不变（历史与端口指派才跟得住）。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            url = "https://x.example/a/clash"
            r1 = p.add_source(self._cfg("a-01", prefix="a"), "clash", url=url)
            r2 = p.add_source(self._cfg("a-02", prefix="a"), "renamed.yaml", url=url)
            self.assertEqual(r2["action"], "updated")
            self.assertEqual(r1["source"]["id"], r2["source"]["id"])

    def test_looks_like_ip_accepts_v4_and_v6(self):
        # IPv6 带 a-f：旧的手写 isdigit/dot/colon 判断会把 2403:27c0:c03:1::71 判成「不是 IP」，
        # 2026-12-12 容器里实测就是这条把探测结果丢掉的。
        self.assertTrue(m.looks_like_ip("1.2.3.4"))
        self.assertTrue(m.looks_like_ip("2403:27c0:c03:1::71"))
        self.assertTrue(m.looks_like_ip("2001:db8::1"))
        self.assertFalse(m.looks_like_ip("not-an-ip"))
        self.assertFalse(m.looks_like_ip(""))
        self.assertFalse(m.looks_like_ip("1.2.3.999"))

    def test_looks_like_clash_rejects_non_clash(self):
        html = b"<!DOCTYPE html><html><body>challenge</body></html>"
        base64_sub = b"c3R1ZmY="  # 随便一段 base64，不是 YAML
        self.assertFalse(m.Pool.looks_like_clash(html))
        self.assertFalse(m.Pool.looks_like_clash(base64_sub))
        self.assertFalse(m.Pool.looks_like_clash(b"mixed-port: 7890\n"))
        self.assertTrue(m.Pool.looks_like_clash(self._cfg("hk-01")))

    def test_identical_content_updates_not_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            data = self._cfg("hk-01")
            r1 = p.add_source(data, "one.yaml")
            r2 = p.add_source(data, "renamed.yaml")
            self.assertEqual(r2["action"], "updated")
            self.assertEqual(len(p.sources), 1)
            self.assertEqual(r1["source"]["id"], r2["source"]["id"])

    def test_same_node_in_two_sources_merged_once(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            node = {"name": "shared", "type": "ss", "server": "1.1.1.1",
                    "port": 443, "cipher": "aes-128-gcm", "password": "p"}
            import yaml
            p.add_source(yaml.safe_dump({"proxies": [node]}).encode(), "a.yaml")
            dup = dict(node, name="shared-renamed")
            p.add_source(yaml.safe_dump({"proxies": [dup]}).encode(), "b.yaml")
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            names = [x["name"] for x in doc["proxies"]]
            self.assertEqual(names, ["shared"])

    # ---- 来源被丢了 / 节点被去重了，都不许静默 ----

    @staticmethod
    def _summary(logs):
        """取合并收尾那行汇总；没有就断言失败（这本身就是「静默」的形态）。"""
        lines = [x for x in logs if x.startswith("sources=")]
        if not lines:
            raise AssertionError("合并收尾没有汇总行，丢来源/去重都是静默的 → %r" % (logs,))
        return lines[-1]

    def test_missing_source_file_is_dropped_and_merge_still_succeeds(self):
        # 线上形态：来源索引还在、盘上文件被删。旧行为是 rebuild 里 continue：
        # 整条来源消失且一个字都不记；现在别的来源照常合并，日志必须点名+说原因。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            logs = []
            p.log = logs.append
            p.add_source(self._cfg("good-01", prefix="a"), "good.yaml")
            r = p.add_source(self._cfg("gone-01", prefix="b"), "gone.yaml")
            os.remove(p._source_file(r["source"]["id"]))
            logs.clear()
            p.rebuild_source()
            with open(p.source_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            self.assertEqual(["good-01"], [x["name"] for x in doc["proxies"]],
                             "坏来源只隔离它自己，好来源照常合并")
            self.assertTrue(any("gone.yaml" in line and "文件不见了" in line
                                and "本应 1 个节点" in line for line in logs),
                            "文件被删要进日志（来源名+原因+本应几个节点）→ %r" % (logs,))
            self.assertIn("sources=2 dropped_sources=1(gone.yaml)", self._summary(logs))
            self.assertIn("proxies_in=1 proxies_out=1", self._summary(logs))

    def test_broken_yaml_source_is_dropped_and_logged(self):
        # 文件在、但内容坏了：同样是整条来源消失，必须写「YAML 解析失败」。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            logs = []
            p.log = logs.append
            p.add_source(self._cfg("good-01", prefix="a"), "good.yaml")
            r = p.add_source(self._cfg("bad-01", prefix="b"), "bad.yaml")
            with open(p._source_file(r["source"]["id"]), "wb") as fh:
                fh.write(b"proxies: [\n  - {name: broken\n")
            logs.clear()
            p.rebuild_source()
            with open(p.source_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            self.assertEqual(["good-01"], [x["name"] for x in doc["proxies"]])
            self.assertTrue(any("bad.yaml" in line and "YAML 解析失败" in line
                                for line in logs),
                            "坏 YAML 要进日志（来源名+原因）→ %r" % (logs,))
            self.assertIn("sources=2 dropped_sources=1(bad.yaml)", self._summary(logs))

    def test_duplicate_fingerprint_is_dropped_and_logged(self):
        # 同一节点（指纹只看内容，名字不同也算）只留一份；丢了几份要进汇总。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            logs = []
            p.log = logs.append
            node = {"name": "shared", "type": "ss", "server": "1.1.1.1",
                    "port": 443, "cipher": "aes-128-gcm", "password": "p"}
            p.add_source(yaml.safe_dump({"proxies": [node]}).encode(), "a.yaml")
            dup = dict(node, name="shared-renamed")
            p.add_source(yaml.safe_dump({"proxies": [dup]}).encode(), "b.yaml")
            logs.clear()
            p.rebuild_source()
            with open(p.source_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            self.assertEqual(["shared"], [x["name"] for x in doc["proxies"]])
            summary = self._summary(logs)
            self.assertIn("dedupe_fp=1", summary, "指纹去重数必须进汇总")
            self.assertIn("dedupe_name=0", summary)
            self.assertIn("proxies_in=2 proxies_out=1", summary)

    def test_same_name_different_content_first_wins_and_is_logged(self):
        # 同名不同内容：先出现的赢（来源按 order 排），后出现的整条丢掉；
        # 这曾是最隐蔽的一种丢节点——名字在页面上还在，内容却悄悄换了人。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            logs = []
            p.log = logs.append
            first = {"name": "same", "type": "ss", "server": "a.example.com",
                     "port": 443, "cipher": "aes-128-gcm", "password": "p"}
            second = dict(first, server="b.example.com")
            p.add_source(yaml.safe_dump({"proxies": [first]}).encode(), "a.yaml")
            p.add_source(yaml.safe_dump({"proxies": [second]}).encode(), "b.yaml")
            logs.clear()
            p.rebuild_source()
            with open(p.source_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            self.assertEqual(["same"], [x["name"] for x in doc["proxies"]])
            self.assertEqual("a.example.com", doc["proxies"][0]["server"],
                             "同名冲突保留先出现的来源")
            self.assertIn("dedupe_name=1", self._summary(logs))
            self.assertTrue(
                any("名字 same 来自来源 b.yaml 与 a.yaml 冲突，保留 a.yaml" in line
                    for line in logs),
                "同名冲突要单独记一句 → %r" % (logs,))

    def test_name_conflicts_list_at_most_five_and_summarize_the_rest(self):
        # 冲突可能几十条，逐条刷屏等于把日志变成噪音；最多列 5 条，其余给总数。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            logs = []
            p.log = logs.append
            for i in range(8):
                node = {"name": "dup", "type": "ss", "server": "10.0.0.%d" % i,
                        "port": 443, "cipher": "aes-128-gcm", "password": "p"}
                p.add_source(yaml.safe_dump({"proxies": [node]}).encode(),
                             "s%d.yaml" % i)
            logs.clear()
            p.rebuild_source()
            detail = [x for x in logs if "冲突，保留" in x]
            self.assertEqual(5, len(detail), "冲突最多逐条列 5 条 → %r" % (logs,))
            self.assertTrue(any("…共 7 条" in x for x in logs),
                            "其余冲突要给总数 → %r" % (logs,))
            self.assertIn("dedupe_name=7", self._summary(logs))

    def test_disabled_source_excluded_from_merge(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01"), "a.yaml")
            r = p.add_source(self._cfg("jp-01"), "b.yaml")
            p.set_source_enabled(r["source"]["id"], False)
            import yaml
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            names = [x["name"] for x in doc["proxies"]]
            self.assertEqual(names, ["hk-01"])

    def test_remove_source_rebuilds_merge(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01"), "a.yaml")
            r = p.add_source(self._cfg("jp-01"), "b.yaml")
            p.remove_source(r["source"]["id"])
            import yaml
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            self.assertEqual([x["name"] for x in doc["proxies"]], ["hk-01"])
            self.assertEqual(len(p.sources), 1)

    def test_all_sources_disabled_is_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            r = p.add_source(self._cfg("hk-01"), "a.yaml")
            with self.assertRaises(m.ConfigError):
                p.set_source_enabled(r["source"]["id"], False)

    def test_toggle_last_readable_source_preserves_index_and_config(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            active = p.add_source(self._cfg("hk"), "sub-29.yaml")["source"]
            standby = p.add_source(self._cfg("jp", prefix="jp"), "standby.yaml")["source"]
            os.remove(p._source_file(standby["id"]))
            p.rebuild_source()

            def snapshot():
                with open(p.sources_index_path, "rb") as index, open(p.source_path, "rb") as config:
                    return index.read(), config.read()

            before = snapshot()
            with self.assertRaises(m.ConfigError) as error:
                p.set_source_enabled(active["id"], False)
            self.assertTrue(self._ready_sources_view(p)[0]["enabled"])
            self.assertEqual(snapshot(), before)
            self.assertIn("未停用", str(error.exception))
            self.assertIn("先", str(error.exception))

    def test_toggle_with_unmeasured_alternative_and_write_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            active = p.add_source(self._cfg("hk"), "sub-29.yaml")["source"]
            p.add_source(self._cfg("d1", "d2", "d3", prefix="dead"), "dead-3.yaml")
            with unittest.mock.patch.object(p, "_write_state_text", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    p.set_source_enabled(active["id"], False)
            self.assertTrue(p.sources[0]["enabled"])
            with open(p.sources_index_path) as fh:
                self.assertTrue(json.load(fh)[0]["enabled"])
            p.set_source_enabled(active["id"], False)
            a, b = self._ready_sources_view(p)
            self.assertFalse(a["enabled"])
            self.assertEqual((0, 3), (a["merged_count"], b["merged_count"]))

    def test_duplicate_count_distinguishes_within_source(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("a"), "first.yaml")
            data = self._cfg("b", "c", "d").replace(b"hk2.example", b"hk1.example")
            p.add_source(data, "second.yaml")
            row = self._ready_sources_view(p)[1]
            self.assertEqual(2, row["duplicate_count"])
            self.assertEqual(1, row["other_source_duplicate_count"])

    def test_rules_pointing_at_missing_nodes_dropped(self):
        # 来源 A 的规则指向来源 B 的组名，B 停用后这条规则必须丢，
        # 否则 mihomo 会因为未知目标整份配置加载失败。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            cfg_a = ("proxies:\n"
                     "  - {name: hk-01, type: ss, server: a.example.com, port: 443,"
                     " cipher: aes-128-gcm, password: p}\n"
                     "rules:\n  - DOMAIN,x.com,不存在的组\n  - MATCH,DIRECT\n").encode()
            p.add_source(cfg_a, "a.yaml")
            p.add_source(self._cfg("jp-01"), "b.yaml")
            import yaml
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            rules = doc["rules"]
            self.assertFalse(any("不存在的组" in r for r in rules))
            self.assertTrue(any(r.upper().startswith("MATCH,") for r in rules))

    def test_rule_set_providers_are_carried_with_the_rules_they_back(self):
        # 根因回归（2026-12-14 线上整池掉线）：合并只搬 rules、不搬 rule-providers，
        # 于是 `RULE-SET,lan_non_ip,DIRECT` 没有定义 → 内核 `rule set [lan_non_ip]
        # not found` fatal。这里两份来源：A 自带 provider 并用它，A 的另一条规则
        # 引用只在 B 里定义的 provider——合并后两类都得在。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            cfg_a = yaml.safe_dump({
                "proxies": [{"name": "hk-01", "type": "ss", "server": "a.example.com",
                             "port": 443, "cipher": "aes-128-gcm", "password": "p"}],
                "rule-providers": {"lan_non_ip": {
                    "type": "http", "behavior": "ipcidr",
                    "url": "https://rules.example/lan.yaml",
                    "path": "./rules/lan.yaml", "interval": 86400}},
                "rules": ["RULE-SET,lan_non_ip,DIRECT",
                          "RULE-SET,cross_source,DIRECT",
                          "DOMAIN,keep.example.com,DIRECT",
                          "MATCH,DIRECT"],
            }, allow_unicode=True).encode()
            cfg_b = yaml.safe_dump({
                "proxies": [{"name": "jp-01", "type": "ss", "server": "b.example.com",
                             "port": 443, "cipher": "aes-128-gcm", "password": "p"}],
                "rule-providers": {"cross_source": {
                    "type": "http", "behavior": "domain",
                    "url": "https://rules.example/cross.yaml",
                    "path": "./rules/cross.yaml"}},
                "rules": ["MATCH,DIRECT"],
            }, allow_unicode=True).encode()
            p.add_source(cfg_a, "a.yaml")
            p.add_source(cfg_b, "b.yaml")
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            providers = doc.get("rule-providers")
            self.assertIsInstance(providers, dict, "合并结果必须带上 rule-providers")
            self.assertEqual({"lan_non_ip", "cross_source"}, set(providers))
            # 定义是原样搬过来的，不是只搬了个名字。
            self.assertEqual("ipcidr", providers["lan_non_ip"]["behavior"])
            self.assertEqual("https://rules.example/lan.yaml", providers["lan_non_ip"]["url"])
            # 留下的每条 RULE-SET 规则，引用的 provider 都必须在。
            rule_set = [r for r in doc["rules"] if r.upper().startswith("RULE-SET,")]
            self.assertEqual(2, len(rule_set), "两条 RULE-SET 都得留住 → %r" % (doc["rules"],))
            for r in rule_set:
                self.assertIn(r.split(",")[1], providers, "规则 %r 的 provider 不在合并结果里" % r)

    def test_rule_set_without_provider_is_dropped_and_logged(self):
        # 变异用例：删掉 merge 里那道「provider 不存在就丢规则」的滤网，这条必红——
        # ghost 规则会留在 source.yaml 里，内核下次启动就是 fatal。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            logs = []
            p.log = logs.append
            cfg_a = yaml.safe_dump({
                "proxies": [{"name": "hk-01", "type": "ss", "server": "a.example.com",
                             "port": 443, "cipher": "aes-128-gcm", "password": "p"}],
                "rules": ["RULE-SET,ghost,DIRECT",
                          "DOMAIN,keep.example.com,DIRECT",
                          "MATCH,DIRECT"],
            }, allow_unicode=True).encode()
            cfg_b = yaml.safe_dump({
                "proxies": [{"name": "jp-01", "type": "ss", "server": "b.example.com",
                             "port": 443, "cipher": "aes-128-gcm", "password": "p"}],
                "rule-providers": {"real": {
                    "type": "http", "behavior": "domain",
                    "url": "https://rules.example/real.yaml",
                    "path": "./rules/real.yaml"}},
                "rules": ["RULE-SET,real,DIRECT", "MATCH,DIRECT"],
            }, allow_unicode=True).encode()
            p.add_source(cfg_a, "a.yaml")
            p.add_source(cfg_b, "b.yaml")
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            rules = doc["rules"]
            self.assertFalse(any("ghost" in r for r in rules),
                             "引用缺失 provider 的规则必须丢 → %r" % (rules,))
            self.assertIn("RULE-SET,real,DIRECT", rules,
                          "provider 齐全的 RULE-SET 不能陪葬")
            self.assertIn("DOMAIN,keep.example.com,DIRECT", rules, "其余规则不受影响")
            self.assertTrue(any(r.upper().startswith("MATCH,") for r in rules), "MATCH 兜底要在")
            dropped = [line for line in logs if "dropped 1" in line and "ghost" in line]
            self.assertTrue(dropped, "丢规则要进日志（几条、缺哪个 provider）→ %r" % (logs,))

    def test_rule_set_inside_logical_rule_is_checked_too(self):
        # 内嵌写法 `AND,((RULE-SET,x),(DOMAIN,y)),DIRECT` 一样会让内核 fatal；
        # 按逗号切第二段会把 provider 名看错，所以这里钉住「整条扫」。
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            logs = []
            p.log = logs.append
            cfg = yaml.safe_dump({
                "proxies": [{"name": "hk-01", "type": "ss", "server": "a.example.com",
                             "port": 443, "cipher": "aes-128-gcm", "password": "p"}],
                "rules": ["AND,((RULE-SET,ghost),(DOMAIN,x.example.com)),DIRECT",
                          "MATCH,DIRECT"],
            }, allow_unicode=True).encode()
            p.add_source(cfg, "a.yaml")
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            self.assertFalse(any("ghost" in r for r in doc["rules"]),
                             "逻辑规则里缺 provider 也要丢 → %r" % (doc["rules"],))
            self.assertTrue(any("ghost" in line for line in logs), "要记下缺的是哪个 provider")

    def test_bulk_disable_saves_once(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p._lock = threading.RLock()
            p.node_list = ["a", "b", "c"]
            res = p.set_nodes_disabled(["a", "b"], True)
            self.assertEqual(res["changed"], 2)
            self.assertEqual(p.disabled_nodes, {"a", "b"})
            p.set_nodes_disabled(["a"], False)
            self.assertEqual(p.disabled_nodes, {"b"})

    def test_bulk_disable_empty_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with self.assertRaises(m.PoolError):
                p.set_nodes_disabled([], True)

    def test_legacy_source_yaml_migrated_to_one_source(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with open(p.source_path, "wb") as fh:
                fh.write(self._cfg("legacy-01", "legacy-02"))
            p._ensure_sources_migrated()
            self.assertEqual(len(p.sources), 1)
            self.assertEqual(p.sources[0]["name"], "source.yaml")

    def test_migration_skipped_when_sources_exist(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01"), "a.yaml")
            with open(p.source_path, "wb") as fh:
                fh.write(self._cfg("legacy-01"))
            p._ensure_sources_migrated()
            self.assertEqual(len(p.sources), 1)
            self.assertEqual(p.sources[0]["name"], "a.yaml")

    def test_sources_view_counts_alive_from_persisted_delays(self):
        # 进程刚起来时内存缓存是空的，若只认内存就会把一屋子活节点报成
        # 「测出延迟 0」，运维据此会误停一个正常来源。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", "hk-02", prefix="a"), "a.yaml")
            p.node_list = ["hk-01", "hk-02"]
            p.cache = m.DelayCache()
            p.settings = dict(m.DEFAULT_SETTINGS)
            # 整数=测通，'x'=超时。超时的不能算「有测速结果」。
            p.last_delays = {"hk-01": 120, "hk-02": "x"}
            view = p.sources_view()["sources"]
            self.assertEqual(view[0]["node_count"], 2)
            self.assertEqual(view[0]["measured_count"], 1)
            self.assertEqual(view[0]["alive_count"], 1)  # 老字段名，语义 = measured
            self.assertEqual(view[0]["loaded_count"], 2)

    def test_sources_view_separates_measured_from_usable(self):
        # 2026-12-12 线上快照：node_count=307、有测速结果 64、门限 500ms 下真可用 2。
        # 三个数必须分开给：把 measured 当可用就是那张「存活 64」的来源列。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            names = ["n%d" % i for i in range(10)]
            p.add_source(self._cfg(*names, prefix="a"), "a.yaml")
            p.node_list = list(names)
            p.cache = m.DelayCache()
            p.settings = dict(m.DEFAULT_SETTINGS)
            p.settings["max_ms"] = 500
            # 4 个测出数值：100、400（≤ 门限可用）、900（超门限）、1500（超门限且已停用）
            p.last_delays = {names[0]: 100, names[1]: 400, names[2]: 900,
                             names[3]: 1500, names[4]: "x"}
            p.disabled_nodes = {names[2]}
            view = p.sources_view()["sources"]
            self.assertEqual(view[0]["node_count"], 10)
            self.assertEqual(view[0]["measured_count"], 4)
            self.assertEqual(view[0]["usable_count"], 2)
            # 门限必须真的参与：把 max_ms 调到 1000 只会多出 names[2]，但它已停用。
            p.settings["max_ms"] = 1000
            self.assertEqual(p.sources_view()["sources"][0]["usable_count"], 2)
            p.disabled_nodes = set()
            self.assertEqual(p.sources_view()["sources"][0]["usable_count"], 3)

    # ---- 这两个数是哪一轮测速的：与节点表同源同刻 ----

    def test_sources_view_reads_the_same_delays_as_the_nodes_page(self):
        # 以前这份视图自己挑数据：逐节点「内存缓存里有整数就用，否则退回上次落盘的旧值」。
        # 于是同一个节点可以在节点页显示「未测」、在来源页被算进「测出延迟」——同一份
        # 测速在两页各挑一份，两个数互相打脸。现在只由 _visible_delays_with_ts 判一次：
        # last_delays 打底 + cache 覆盖同名（item 228：scoped 覆盖 hk-01，不丢 hk-02）。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", "hk-02", prefix="a"), "a.yaml")
            p.node_list = ["hk-01", "hk-02"]
            p.cache = m.DelayCache()
            p.settings = dict(m.DEFAULT_SETTINGS)
            p.last_delays = {"hk-01": 120, "hk-02": 300}   # 上一轮（甚至上个进程）的结果
            p.cache.put("hk-01", 120)                      # 本轮只测到了 hk-01
            seen, _ts = p._visible_delays_with_ts()
            view = p.sources_view()
            self.assertEqual({"hk-01", "hk-02"}, set(seen),
                             "节点表看到的就是这份合并数据（scoped 覆盖同名、旧节点保留）")
            self.assertEqual(2, view["sources"][0]["measured_count"],
                             "来源页只数节点表也认的那些节点，与节点页同源")
            self.assertTrue(view["sources"][0]["tested"], "来源页「测过没有」同样看这一份")

    def test_sources_view_reports_when_the_numbers_were_measured(self):
        # 「有一批数字」不等于「知道它是哪一刻的」：年龄跟着「正在用的那批数」走。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", prefix="a"), "a.yaml")
            p.node_list = ["hk-01"]
            p.cache = m.DelayCache()
            p.settings = dict(m.DEFAULT_SETTINGS)
            p.last_delays = {"hk-01": 120}
            p.last_delays_ts = None
            p.cache.put("hk-01", 120)
            view = p.sources_view()
            self.assertEqual(1, view["sources"][0]["measured_count"])
            self.assertEqual(p.cache.newest_ts(), view["delays_ts"],
                             "时刻必须与这批数字出自同一次读取")
            self.assertIsInstance(view["delays_age_s"], int)
            self.assertLess(view["delays_age_s"], 60)
            # 重启之后（还没测过速）：数字来自上次落盘的记录，就报那个文件的时间，不报现在。
            p.cache = m.DelayCache()
            p.last_delays_ts = time.time() - 7200
            view = p.sources_view()
            self.assertEqual(1, view["sources"][0]["measured_count"])
            self.assertAlmostEqual(7200, view["delays_age_s"], delta=5)
            # 确实给不出时点：两个都必须是 None——写 0 会被面板读成「刚测的」。
            p.last_delays_ts = None
            view = p.sources_view()
            self.assertEqual(1, view["sources"][0]["measured_count"])
            self.assertIsNone(view["delays_ts"])
            self.assertIsNone(view["delays_age_s"], "给不出时点就是 None，绝不写 0")

    def test_sources_view_time_and_numbers_come_from_one_read(self):
        # 数据与时刻分两次取，中间跑完一轮测速，就会出现「表里是刚测的、页头说两小时前」。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", prefix="a"), "a.yaml")
            p.node_list = ["hk-01"]
            p.cache = m.DelayCache()
            p.settings = dict(m.DEFAULT_SETTINGS)
            p.last_delays = {}
            p.last_delays_ts = None
            stamp = time.time() - 3600
            with unittest.mock.patch.object(
                    p, "_visible_delays_with_ts",
                    return_value=({"hk-01": 120}, stamp)) as one_read:
                view = p.sources_view()
            self.assertEqual(1, one_read.call_count,
                             "只许读一次：数字与时刻必须来自同一次读取")
            self.assertEqual(1, view["sources"][0]["measured_count"])
            self.assertEqual(stamp, view["delays_ts"])
            self.assertAlmostEqual(3600, view["delays_age_s"], delta=5)

    def test_source_file_name_has_single_extension(self):
        # _source_file() 会补 .yaml，来源 id 若自带扩展名就成了 x.yaml.yaml。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", prefix="a"), "sub.yaml")
            p.add_source(self._cfg("jp-01", prefix="b"), "other.yml")
            names = sorted(os.listdir(p.sources_dir))
            self.assertEqual(names, ["other.yaml", "sub.yaml"])
            for n in names:
                self.assertFalse(n.endswith(".yaml.yaml") or n.endswith(".yml.yaml"))

    def test_node_fingerprint_ignores_name(self):
        a = {"name": "x", "type": "ss", "server": "1.1.1.1", "port": 443}
        b = {"name": "y", "type": "ss", "server": "1.1.1.1", "port": 443}
        c = {"name": "x", "type": "ss", "server": "2.2.2.2", "port": 443}
        self.assertEqual(m.Pool.node_fingerprint(a), m.Pool.node_fingerprint(b))
        self.assertNotEqual(m.Pool.node_fingerprint(a), m.Pool.node_fingerprint(c))

    # ---- item 161：来源文件读不到时不许画 0；进了配置几个要有差额原因 ----

    def _ready_sources_view(self, p):
        """sources_view 要读测速缓存与设置；这里把它们摆成最小可用的真实形状。"""
        p.node_list = []
        p.cache = m.DelayCache()
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.last_delays = {}
        p.last_delays_ts = None
        return p.sources_view()["sources"]

    def test_sources_view_missing_file_is_not_zero(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", "hk-02", prefix="a"), "clash")
            p.node_list = ["hk-01", "hk-02"]
            view = self._ready_sources_view(p)[0]
            self.assertEqual("ok", view["file_state"])
            self.assertEqual(2, view["node_count"])
            self.assertEqual(2, view["merged_count"])
            path = p._source_file(view["id"])
            os.remove(path)
            view = self._ready_sources_view(p)[0]
            self.assertEqual("missing", view["file_state"])
            # 读不到 ≠ 0：节点数、加载数、测出数、可用数、进配置数都必须是 None。
            for key in ("node_count", "loaded_count", "measured_count",
                        "usable_count", "merged_count", "skipped_count"):
                self.assertIsNone(view[key], "%s 读不到文件时不许写成 0" % key)
            self.assertEqual(2, view["nodes"],
                             "导入记录里的上次节点数（2）还在，供面板说「是上次的」")
            self.assertIn("读不到", view["file_error"])

    def test_sources_view_unreadable_yaml_is_not_zero(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01"), "a.yaml")
            view = self._ready_sources_view(p)[0]
            with open(p._source_file(view["id"]), "wb") as fh:
                fh.write(b"proxies: [unclosed\n")
            view = self._ready_sources_view(p)[0]
            self.assertEqual("unreadable", view["file_state"])
            self.assertIsNone(view["node_count"])
            self.assertIsNone(view["merged_count"])
            self.assertIn("YAML", view["file_error"])
            self.assertEqual(1, view["nodes"], "上次导入记录还在")

    def test_sources_view_reports_merge_skips_with_first_reason(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            a_nodes = [
                {"name": "hk-01", "type": "ss", "server": "a1.example.com",
                 "port": 443, "cipher": "aes-128-gcm", "password": "p"},
                {"name": "hk-02", "type": "ss", "server": "a2.example.com",
                 "port": 443, "cipher": "aes-128-gcm", "password": "p"},
                {"name": "shared", "type": "ss", "server": "a3.example.com",
                 "port": 443, "cipher": "aes-128-gcm", "password": "p"},
            ]
            b_nodes = [
                # 与 hk-01 内容相同、名字不同：指纹去重会挡掉。
                dict(a_nodes[0], name="hk-01-copy"),
                # 与 hk-02 同名、内容不同：同名跳过会挡掉。
                dict(a_nodes[1], server="b2.example.com"),
                # 正常进配置。
                {"name": "jp-01", "type": "ss", "server": "b3.example.com",
                 "port": 443, "cipher": "aes-128-gcm", "password": "p"},
            ]
            p.add_source(yaml.safe_dump({"proxies": a_nodes}).encode(), "a.yaml")
            r = p.add_source(yaml.safe_dump({"proxies": b_nodes}).encode(), "b.yaml")
            # 来源文件在导入后可能被人改坏 / 换成不完整内容：缺 type 的节点
            # rebuild_source 会跳过。导入接口本身会先拒绝这种条目，所以这里
            # 直接改盘，模拟「文件里确实有、但进不了配置」的那一份。
            with open(p._source_file(r["source"]["id"]), "wb") as fh:
                fh.write(yaml.safe_dump({"proxies": b_nodes + [
                    {"name": "jp-02", "server": "b4.example.com", "port": 443},
                ]}).encode())
            p.node_list = ["hk-01", "hk-02", "shared", "jp-01"]
            view = {x["id"]: x for x in self._ready_sources_view(p)}
            a_view = view[next(k for k in view if k.startswith("a"))]
            b_view = view[r["source"]["id"]]
            self.assertEqual((3, 3, 0), (a_view["node_count"],
                                         a_view["merged_count"],
                                         a_view["skipped_count"]))
            self.assertEqual(4, b_view["node_count"])
            self.assertEqual(1, b_view["merged_count"])
            self.assertEqual(3, b_view["skipped_count"])
            self.assertEqual(1, b_view["duplicate_count"])
            self.assertEqual(1, b_view["name_conflict_count"])
            self.assertEqual(1, b_view["invalid_count"])
            self.assertIn("内容重复", b_view["skip_reason"])
            self.assertIn("a.yaml", b_view["skip_reason"])
            # 与真正的合并结果对齐：source.yaml 里只有 A 的三个 + jp-01。
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            self.assertEqual({"hk-01", "hk-02", "shared", "jp-01"},
                             {x["name"] for x in doc["proxies"]})

    def test_sources_view_disabled_source_says_not_merged(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("hk-01", prefix="a"), "a.yaml")
            r = p.add_source(self._cfg("jp-01", prefix="b"), "b.yaml")
            p.set_source_enabled(r["source"]["id"], False)
            p.node_list = ["hk-01"]
            view = {x["id"]: x for x in self._ready_sources_view(p)}
            b_view = view[r["source"]["id"]]
            self.assertEqual("ok", b_view["file_state"])
            self.assertEqual(1, b_view["node_count"])
            self.assertEqual(0, b_view["merged_count"])
            self.assertEqual(1, b_view["skipped_count"])
            self.assertIn("停用", b_view["skip_reason"])

    def test_reimport_reports_only_persisted_metadata_changes(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            data = self._cfg("hk-01", prefix="a")
            p.add_source(data, "a.yaml")
            url = "https://sub.example/a"
            linked = p.add_source(data, "a.yaml", url=url)
            self.assertTrue(linked["url_changed"])
            self.assertFalse(linked["name_changed"])
            renamed = p.add_source(data, "b.yaml", url=url)
            self.assertTrue(renamed["same_content"])
            self.assertTrue(renamed["name_changed"])
            self.assertFalse(renamed["url_changed"])
            kept = p.add_source(data, "upload.yaml", url=url + "2")
            self.assertFalse(kept["name_changed"])
            self.assertFalse(kept["url_changed"])

    def test_add_source_flags_unchanged_content(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            data = self._cfg("hk-01", prefix="a")
            url = "https://sub.example/a"
            r1 = p.add_source(data, "a.yaml", url=url)
            r2 = p.add_source(data, "a.yaml", url=url)
            r3 = p.add_source(self._cfg("hk-02", prefix="a"), "a.yaml", url=url)
            self.assertFalse(r1["same_content"], "第一次导入不是「内容没变」")
            self.assertEqual("updated", r2["action"])
            self.assertTrue(r2["same_content"],
                            "同一份 sha256 再导入要说「内容与上次相同」")
            self.assertEqual("updated", r3["action"])
            self.assertFalse(r3["same_content"], "内容变了就不能说同一 sha256")


class TestCoreSupervision(unittest.TestCase):
    """内核退出后面板不许继续报绿，而且自己得把它拉回来。

    2026-12-11 实测：内核 22:48:33 退出，/api/v1/status 仍回
    runtime_ok=true、last_error=""（只有 mihomo_pid=null 露马脚），
    控制口到 23:00 还在每 30s 刷一行 connection refused。
    """

    def _pool(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090",
                   mixed_port=7893, ipq_port=7894)
        p.log = lambda msg: None
        return p

    def _dead(self, timeout=None):
        raise m.ControllerError("controller GET /version 失败: Connection refused")

    def _alive(self, timeout=None):
        return {"version": "1.19.0", "meta": True}

    def test_status_not_ok_when_core_dead(self):
        p = self._pool()
        p.runtime_ok = True
        p._ever_ok = True
        p.ctrl.version = self._dead
        st = p.status()
        self.assertFalse(st["core_alive"])
        self.assertFalse(st["runtime_ok"])
        self.assertIn("内核", st["last_error"])
        self.assertEqual(st["mihomo_version"], "")
        # 运行态被摘掉，写接口才会给出「运行时未就绪」而不是超时。
        self.assertFalse(p.runtime_ok)

    def test_status_ok_when_core_alive(self):
        p = self._pool()
        p.runtime_ok = True
        p._ever_ok = True
        p.ctrl.version = self._alive
        st = p.status()
        self.assertTrue(st["core_alive"])
        self.assertTrue(st["runtime_ok"])
        self.assertEqual(st["last_error"], "")
        self.assertEqual(st["mihomo_version"], "1.19.0")

    def test_fresh_install_is_not_reported_as_core_lost(self):
        p = self._pool()          # 从没加载成功过，runtime_ok=False
        p.ctrl.version = self._alive
        st = p.status()
        self.assertTrue(st["core_alive"])
        self.assertFalse(st["runtime_ok"])
        self.assertEqual(st["last_error"], "")

    def test_status_probes_core_once(self):
        p = self._pool()
        p._ever_ok = True
        p.runtime_ok = True
        calls = []

        def count(timeout=None):
            calls.append(timeout)
            return {"version": "1.19.0"}

        p.ctrl.version = count
        p.status()
        self.assertEqual(len(calls), 1)

    def test_supervise_restarts_dead_core_and_reloads(self):
        p = self._pool()
        p._ever_ok = True
        p.runtime_ok = True
        with open(p.runtime_path, "w", encoding="utf-8") as fh:
            fh.write("mixed-port: 7893\n")
        p.ctrl.version = self._dead
        started, loaded = [], []
        p.ensure_running = lambda: started.append(1)
        p.ctrl.load_config = lambda path: loaded.append(path)
        p._supervise()
        self.assertEqual(started, [1])
        self.assertEqual(loaded, [p.runtime_path])
        self.assertTrue(p.runtime_ok)
        self.assertEqual(p.last_error, "")

    def test_supervise_backs_off_after_failed_restart(self):
        p = self._pool()
        p._ever_ok = True
        p.runtime_ok = True
        with open(p.runtime_path, "w", encoding="utf-8") as fh:
            fh.write("mixed-port: 7893\n")
        p.ctrl.version = self._dead
        tries = []

        def boom():
            tries.append(1)
            raise m.ControllerError("mihomo 启动即退出(code=1)")

        p.ensure_running = boom
        p._supervise()                     # 第 1 次失败，进入退避
        self.assertEqual(len(tries), 1)
        self.assertEqual(p._supervise_fail, 1)
        p._next_supervise = 0.0            # 绕开 5s 的探活限频
        p._supervise()                     # 还在退避窗口里，不该再试
        self.assertEqual(len(tries), 1)
        p._core_retry_at = 0.0             # 退避到期
        p._next_supervise = 0.0
        p._supervise()
        self.assertEqual(len(tries), 2)
        self.assertEqual(p._supervise_fail, 2)

    def test_supervise_does_not_start_core_without_loaded_config(self):
        p = self._pool()                   # 没导入过配置，内核本来就不该在
        p.ctrl.version = self._dead
        started = []
        p.ensure_running = lambda: started.append(1)
        p._supervise()
        self.assertEqual(started, [])
        self.assertFalse(p.runtime_ok)
        self.assertEqual(p.last_error, "")

    def test_supervise_probes_at_most_once_per_interval(self):
        p = self._pool()
        p._ever_ok = True
        p.runtime_ok = True
        calls = []

        def alive(timeout=None):
            calls.append(1)
            return {"version": "1.19.0"}

        p.ctrl.version = alive
        p._supervise()
        p._supervise()
        p._supervise()
        self.assertEqual(len(calls), 1)

    def test_backoff_delay_grows_and_caps(self):
        self.assertEqual(m.backoff_delay(1, 30, 300), 30)
        self.assertEqual(m.backoff_delay(2, 30, 300), 60)
        self.assertEqual(m.backoff_delay(3, 30, 300), 120)
        self.assertEqual(m.backoff_delay(4, 30, 300), 240)
        self.assertEqual(m.backoff_delay(5, 30, 300), 300)
        self.assertEqual(m.backoff_delay(9, 30, 300), 300)
        self.assertEqual(m.backoff_delay(0, 30, 300), 30)

    # ── 自动重启这条路上「没人按按钮」的三件事（item 92） ──────────────────────
    # 前一条线修的是「用户按了按钮，回执说了假话」；这一段是看护自己动手的那条路：
    # 内核退出 → 面板拉起它。起不来时失败了几次 / 为什么 / 多久再试，以及拉起来之后
    # 那些口还在不在——以前四件事全在 runtime/service.log 里，面板只会写一句
    # 「内核已退出·自动重启中」。用户在面板上看到的「正在好转」和「一直在失败」
    # 长得一模一样；而内核重启会把全部 listener 拆了重建，口在这几秒里被抢走时
    # 内核照样回 204（见 host_port_busy），那条 listener 根本没建成。

    @staticmethod
    @contextlib.contextmanager
    def _foreign_peer(port=None):
        """冒充别人的服务：对 SOCKS5 问候回一句 HTTP（不是 05 xx）。"""
        with portpool.hold("0.0.0.0", port) as (srv, bound):
            srv.settimeout(0.2)
            stop = threading.Event()

            def serve():
                while not stop.is_set():
                    try:
                        conn, _ = srv.accept()
                    except (socket.timeout, OSError):
                        continue
                    try:
                        conn.recv(16)
                        conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    except OSError:
                        pass
                    finally:
                        conn.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield bound
            finally:
                stop.set()
                srv.close()
                thread.join(timeout=2)

    def _supervised(self, ports=(), nodes=("a",)):
        """已经加载过一次配置、内核刚好退出的池子：看护会尝试拉起它。"""
        p = self._pool()
        p._ever_ok = True
        p.runtime_ok = True
        with open(p.runtime_path, "w", encoding="utf-8") as fh:
            fh.write("mixed-port: 7893\n")
        with open(p.source_path, "w", encoding="utf-8") as fh:
            fh.write("proxies: []\n")
        p.ctrl.version = self._dead
        p.node_list = list(nodes)
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_entries = [
            {"port": port, "name": "e%d" % port, "mode": "random", "members": list(nodes),
             "users": {}, "via": "", "note": "", "enabled": True}
            for port in ports]
        return p

    def _dead_then_alive(self, p):
        """内核先是不应答，被 ensure_running 拉起来之后才开始回版本。

        `_supervise` 只在**探到内核已退出**时动手，所以光把 version 换成活的
        等于什么都不做——这两条分支正是这一段要分开钉的地方。
        """
        state = {"up": False}

        def version(timeout=None):
            if not state["up"]:
                raise m.ControllerError("controller GET /version 失败: Connection refused")
            return {"version": "1.19.33"}

        p.ctrl.version = version
        p.ensure_running = lambda: state.update(up=True)
        p.ctrl.load_config = lambda path: None
        return state

    def test_failed_restart_says_why_and_when_it_retries(self):
        p = self._supervised()

        def boom():
            raise m.ControllerError("mihomo 启动即退出(code=1)")

        p.ensure_running = boom
        p._supervise()
        h = p.status()["core_health"]
        self.assertEqual(h["failures"], 1)
        self.assertIn("启动即退出", h["last_fail"], "失败原因要照抄，不能只说一句「自动重启中」")
        self.assertIsNotNone(h["last_fail_age_s"], "失败也要有时点，否则不知道它是不是刚才")
        self.assertGreaterEqual(h["retry_in_s"], 0)
        self.assertFalse(h["checked"])
        self.assertIsNone(h["listener_problems"],
                          "没核对时必须是 None：空数组读起来是「查了、全绿」")

    def test_failure_count_persists_until_a_restart_succeeds(self):
        p = self._supervised()

        def boom():
            raise m.ControllerError("还是起不来")

        p.ensure_running = boom
        p._supervise()
        p._core_retry_at = 0.0
        p._next_supervise = 0.0
        p._supervise()
        self.assertEqual(p.status()["core_health"]["failures"], 2)
        self._dead_then_alive(p)
        p._core_retry_at = 0.0
        p._next_supervise = 0.0
        p._supervise()
        h = p.status()["core_health"]
        self.assertEqual(h["restarts"], 1, "拉起成功过一次要记下来")
        self.assertEqual(h["failures"], 0, "成功之后连续失败数清零（历史留在 last_fail 里）")
        self.assertIsNotNone(h["last_restart_age_s"])

    def test_restart_checks_who_answers_on_every_port(self):
        with TestPortOccupancy._our_listener() as own_port:
            with self._foreign_peer() as foreign_port:
                none_port = portpool.free_port()
                p = self._supervised(ports=(own_port, foreign_port, none_port))
                self._dead_then_alive(p)
                p._supervise()
        h = p.status()["core_health"]
        self.assertTrue(h["checked"], "自动重启之后要真去问每个口，而不是「重载成功」就算了")
        self.assertEqual(h["listeners_count"], 3)
        self.assertEqual(h["listeners_ok"], 1,
                         "3 个口里只有 1 个确认是本池在应答（别人的服务、没人听都不算）")
        self.assertEqual(h["check_kind"], "core-restart")
        states = {item["port"]: item["state"] for item in h["listener_problems"]}
        self.assertEqual(states, {foreign_port: m.LISTENER_FOREIGN,
                                  none_port: m.LISTENER_NONE},
                         "别人的服务占着 / 根本没建成，两个都要点名；"
                         + _port_was_stolen_note(none_port))
        self.assertNotIn(own_port, states, "本池在应答的口不许报警")

    def test_confirmed_port_count_matches_count_when_every_port_answers(self):
        """全是本池在应答时，确认口数就等于条目口数（面板照抄它说「N 个口确认」）。"""
        with TestPortOccupancy._our_listener() as first:
            with TestPortOccupancy._our_listener() as second:
                p = self._supervised(ports=(first, second))
                self._dead_then_alive(p)
                p._supervise()
        h = p.status()["core_health"]
        self.assertEqual(h["listeners_count"], 2)
        self.assertEqual(h["listeners_ok"], h["listeners_count"],
                         "每个口都核到是本池在应答，确认口数要等于口数")
        self.assertEqual(h["listener_unchecked"], [])
        self.assertEqual(h["listener_unknown"], [],
                         "都核到是本池在应答时没有判不了的口：给 []，不是 None")

    def test_confirmed_port_count_excludes_ports_it_could_not_check(self):
        """没查到的口（state=None）不许算成「确认是本池在应答」。

        现场就是这条：3 个口里 1 个没查到，旧面板把 listeners_count 当确认数，
        写成「3 个口都还是本池在应答」——比证据强的那句话正是这一族在修的东西。
        用一次只核了一半的探测结果钉住口径，不靠 socket 的时序。
        """
        ports = (portpool.free_port(), portpool.free_port())
        p = self._supervised(ports=ports)
        self._dead_then_alive(p)
        p._listeners_report = lambda wanted, budget=None: [
            {"port": wanted[0], "state": m.LISTENER_OK, "note": ""},
            {"port": wanted[1], "state": None, "note": ""},
        ]
        p._supervise()
        h = p.status()["core_health"]
        self.assertEqual(h["listeners_count"], 2)
        self.assertEqual(h["listeners_ok"], h["listeners_count"] - 1,
                         "没查到的口不许算进确认口数")
        self.assertEqual(h["listener_unchecked"], [ports[1]],
                         "没查到的口要单独列出来（面板据此说「另有 M 个口没查到」）")

    def test_unjudgeable_port_is_not_counted_as_confirmed(self):
        """「判不了」的口不许算成「确认是本池在应答」。

        现场：连上不回话 / 超时 / 回的字节不认识时 `listener_answer()` 给的是
        `LISTENER_UNKNOWN`，它的语义就是「判不了，不据此报警」。旧口径按
        「既不是 foreign/none 也不是 None」数确认口，把它一起数进去了——3 个口
        （ok + unknown + none）面板会说「2 个口确认是本池在应答」，其中一个是判不出来的。
        """
        ports = (portpool.free_port(), portpool.free_port(), portpool.free_port())
        p = self._supervised(ports=ports)
        self._dead_then_alive(p)
        p._listeners_report = lambda wanted, budget=None: [
            {"port": wanted[0], "state": m.LISTENER_OK, "note": ""},
            {"port": wanted[1], "state": m.LISTENER_UNKNOWN, "note": ""},
            {"port": wanted[2], "state": m.LISTENER_NONE, "note": ""},
        ]
        p._supervise()
        h = p.status()["core_health"]
        self.assertEqual(h["listeners_count"], 3)
        self.assertEqual(h["listeners_ok"], 1,
                         "只有 state==ok 才算确认是本池在应答；判不了的那个不算")
        self.assertEqual(h["listener_unknown"], [ports[1]],
                         "判不了的口要单独列出来（面板据此说「另有 K 个口判不了」）")
        self.assertEqual(h["listener_unchecked"], [],
                         "「判不了」不是「没查到」：两类分开记，别混进 unchecked")
        self.assertEqual([item["port"] for item in h["listener_problems"]], [ports[2]],
                         "判不了不据此报警：listener_problems 里只许有确凿的故障")

    def test_restart_with_no_entries_does_not_claim_a_green_check(self):
        p = self._supervised(ports=())
        self._dead_then_alive(p)
        p._supervise()
        h = p.status()["core_health"]
        self.assertEqual(h["restarts"], 1)
        self.assertFalse(h["checked"], "没有条目就没有核对过任何口，不许说「核对过」")
        self.assertIsNone(h["listeners_ok"],
                          "没核对过就没有「确认口数」：给 None，不许给 0")
        self.assertIsNone(h["listener_unknown"],
                          "没核对过就没有「判不了」的口：给 None，不许给 []")

    def test_failed_probe_is_not_reported_as_a_clean_bill(self):
        p = self._supervised(ports=(portpool.free_port(),))
        self._dead_then_alive(p)

        def boom(ports, budget=None):
            raise RuntimeError("socket 自己出错了")

        p._listeners_report = boom
        p._supervise()
        h = p.status()["core_health"]
        self.assertEqual(h["restarts"], 1, "探测失败不许把内核重启判成失败")
        self.assertFalse(h["checked"])
        self.assertIsNone(h["listeners_ok"],
                          "没核对成时确认口数是 None：0 读起来是「一个口都没在应答」")
        self.assertIsNone(h["listener_unknown"],
                          "没核对成时「判不了」的口也是 None，不是空数组")
        self.assertIn("socket", h["check_error"])
        self.assertIsNone(h["listener_problems"])

    def test_startup_keeps_the_reload_receipt(self):
        p = self._supervised()
        p._controller_alive = lambda: False
        port = portpool.free_port()
        p.reload = lambda: {
            "nodes": 1, "port_entries": 1,
            "listeners": [{"port": port, "state": m.LISTENER_FOREIGN,
                           "note": m._listen_note(port, m.LISTENER_FOREIGN)}],
            "listener_problems": [{"port": port, "state": m.LISTENER_FOREIGN}],
        }
        p.startup()
        h = p.status()["core_health"]
        self.assertTrue(h["checked"], "开机那次 reload 的回执以前拿到就扔了")
        self.assertEqual(h["check_kind"], "startup")
        self.assertEqual([item["port"] for item in h["listener_problems"]], [port])

    def test_startup_receipt_without_listeners_is_unchecked(self):
        p = self._supervised()
        p._controller_alive = lambda: False
        p.reload = lambda: {"nodes": 1, "port_entries": 1}   # 老形状：没有 listeners
        p.startup()
        h = p.status()["core_health"]
        self.assertFalse(h["checked"])
        self.assertIsNone(h["listener_problems"])

    def test_fresh_pool_has_no_restart_history(self):
        h = self._pool().status()["core_health"]
        self.assertEqual(h["restarts"], 0)
        self.assertIsNone(h["last_restart_age_s"],
                          "没重启过就不许给 0 秒——那读起来是「刚刚重启过」")
        self.assertFalse(h["checked"])


if __name__ == "__main__":
    unittest.main(verbosity=1)


class TestProcessOrigin(unittest.TestCase):
    """item 140：`status.process` 是面板上所有「本进程」计数的唯一起点。

    重启次数 / 日志轮转次数 / 写盘失败次数 / 这次启动读不出来的状态文件都是**进程内**
    计数；服务端以前从来没给过「这个进程是什么时候起的」，于是 3 次/10 分钟（崩溃循环）
    与 3 次/5 天（偶发）在面板上一模一样。这里钉住数据本身：构造时取一次、状态里带出去、
    给不出来是 null 而不是 0（0 会被读成「刚启动」）。
    """

    def _pool(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
        p.log = lambda msg: None
        p.ctrl.version = lambda timeout=None: {"version": "1.19.0"}
        return p

    def test_pool_records_the_start_time_once(self):
        before = time.time()
        p = self._pool()
        after = time.time()
        self.assertIsInstance(p.started_ts, float)
        self.assertGreaterEqual(p.started_ts, before)
        self.assertLessEqual(p.started_ts, after)
        first = p.process_view()
        time.sleep(0.01)
        second = p.process_view()
        self.assertEqual(first["started_ts"], second["started_ts"],
                         "起点只在构造时取一次，不会被每次 status 重新取（那会把「多久」清零）")
        self.assertEqual(first["started_ts"], p.started_ts)
        self.assertIsInstance(first["started_age_s"], int)
        self.assertGreaterEqual(first["started_age_s"], 0)

    def test_started_age_uses_the_same_clock_as_the_other_views(self):
        p = self._pool()
        p.started_ts = time.time() - 7200
        age = p.process_view()["started_age_s"]
        self.assertIn(age, (7200, 7201), "年龄走 _age_since 的同一把尺 → %r" % age)

    def test_status_carries_process_origin(self):
        p = self._pool()
        st = p.status()
        self.assertIn("process", st)
        self.assertEqual(st["process"], p.process_view())
        self.assertIsInstance(st["process"]["started_ts"], float)
        self.assertIsInstance(st["process"]["started_age_s"], int)

    def test_unknown_start_is_null_never_zero(self):
        bare = m.Pool.__new__(m.Pool)      # 用例池：没有构造过，起点真的不知道
        self.assertEqual(bare.process_view(), {"started_ts": None, "started_age_s": None})
        self.assertIsNone(bare.process_view()["started_age_s"],
                          "不知道起点时给 null，不是 0（0 = 刚启动，是一句假话）")
        bare.started_ts = "not-a-number"   # 坏值同样按「不知道」处理
        self.assertEqual(bare.process_view(), {"started_ts": None, "started_age_s": None})


class TestChainSuggest(unittest.TestCase):
    """链式推荐：用地理距离 + 中转延迟给慢节点/超时节点排序候选。"""

    def _pool(self):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.log = lambda s: None
        p.node_list = []
        p.last_delays = {}
        p.node_quality = {}
        p.port_entries = []
        p.port_range = (20000, 20009)
        p._lock = __import__("threading").RLock()
        return p

    def test_haversine_basics(self):
        hk = (22.3, 114.2)
        self.assertAlmostEqual(m.haversine_km(hk, hk), 0.0, places=3)
        self.assertGreater(m.haversine_km(hk, (23.7, 121.0)), 600)   # HK → 台北
        self.assertLess(m.haversine_km(hk, (23.7, 121.0)), 900)
        self.assertGreater(m.haversine_km(hk, (39.0, -98.0)), 11000)  # HK → 美国中部

    def test_region_hint_from_name(self):
        self.assertEqual(m.name_region_hint("AE-slow"), "AE")
        self.assertEqual(m.name_region_hint("JP-Tokyo-h-623111625-xgrr"), "JP")
        self.assertEqual(m.name_region_hint("CN_Test"), "CN")
        self.assertEqual(m.name_region_hint("Residential & Quality"), "")
        self.assertEqual(m.name_region_hint(""), "")

    def test_node_geo_prefers_measured_then_region(self):
        p = self._pool()
        p.node_quality = {
            "US-New York-h-1": {"lat": 40.71, "lon": -74.0},
        }
        geo, src = p.node_geo("US-New York-h-1")
        self.assertEqual(src, "measured")
        self.assertAlmostEqual(geo[0], 40.71)
        geo, src = p.node_geo("AE-slow")
        self.assertEqual(src, "region:AE")
        geo, src = p.node_geo("Residential & Quality")
        self.assertIsNone(geo)
        self.assertEqual(src, "")

    def test_suggest_lists_timeouts_first_and_skips_useless_chains(self):
        p = self._pool()
        p.node_list = ["HK-fast", "AE-slow", "US-slow", "HK-gain"]
        p.last_delays = {"HK-fast": 300, "AE-slow": "x", "US-slow": "x", "HK-gain": 900}
        p.node_quality = {"HK-fast": {"lat": 22.3, "lon": 114.2}}
        res = p.suggest_chains(limit=10)
        targets = [t["target"] for t in res["targets"]]
        self.assertEqual(targets[:2], ["AE-slow", "US-slow"], "超时的先列")
        self.assertIn("HK-gain", targets, "900ms 的节点链式能变快，应该给候选")
        for t in res["targets"]:
            self.assertTrue(t["candidates"])
            ests = [c["est_ms"] for c in t["candidates"]]
            self.assertEqual(ests, sorted(ests), "候选按估算延迟升序")

    def test_suggest_says_which_measurement_it_picked_from(self):
        # 中转是「有延迟的节点」里挑的、排序也按那批延迟：result 里要能看出是哪一刻的。
        p = self._pool()
        p.node_list = ["HK-fast", "AE-slow"]
        p.last_delays = {"HK-fast": 300, "AE-slow": "x"}
        p.node_quality = {"HK-fast": {"lat": 22.3, "lon": 114.2}}
        p.last_delays_ts = time.time() - 2 * 3600
        res = p.suggest_chains(limit=10)
        self.assertAlmostEqual(2 * 3600, res["delays_age_s"], delta=5)
        self.assertAlmostEqual(p.last_delays_ts, res["delays_ts"], delta=0.001)
        # 不知道就报 None，不许当成「刚测的」
        p.last_delays_ts = None
        res2 = p.suggest_chains(limit=10)
        self.assertIsNone(res2["delays_ts"])
        self.assertIsNone(res2["delays_age_s"])

    def test_slow_node_without_gain_is_not_suggested(self):
        p = self._pool()
        p.node_list = ["HK-fast", "US-far"]
        p.last_delays = {"HK-fast": 120, "US-far": 700}
        p.node_quality = {"HK-fast": {"lat": 22.3, "lon": 114.2},
                          "US-far": {"lat": 39.0, "lon": -98.0}}
        res = p.suggest_chains(limit=10)
        # HK→US 约 12000km ≈ 120ms，估 120+120+60=300 < 700，所以会给；把中转延迟抬高再试
        self.assertTrue(any(t["target"] == "US-far" for t in res["targets"]))
        p.last_delays = {"HK-fast": 800, "US-far": 700}
        res2 = p.suggest_chains(limit=10)
        self.assertFalse(any(t["target"] == "US-far" for t in res2["targets"]),
                         "链式只会更慢时不推荐")

    def _chain_fixture(self, timeouts=30, no_geo=0):
        """生产形状：64 个有测速数值的节点（全在门限内）+ N 个超时节点。

        超时节点都带位置（按名字估不出位置的那几个由 no_geo 追加），这样「截断前有多少个
        需要救」与「这次列了几条」是两个不同的数，用例才有意义。
        """
        p = self._pool()
        p.node_list = []
        p.last_delays = {}
        p.node_quality = {}
        for i in range(64):
            name = "T%02d-fast" % i
            p.node_list.append(name)
            p.last_delays[name] = 100 + i * 6            # 100..478ms，都 ≤ 门限 500
            p.node_quality[name] = {"lat": 10.0 + i, "lon": 20.0 + i}
        for i in range(timeouts):
            name = "G%02d-timeout" % i
            p.node_list.append(name)
            p.last_delays[name] = "x"                    # 测速超时
            p.node_quality[name] = {"lat": -10.0 - i, "lon": -20.0 - i}
        for i in range(no_geo):
            name = "N%02d-nogeo" % i                     # 名字不带地区码、也没有实测坐标
            p.node_list.append(name)
            p.last_delays[name] = "x"
        return p

    def test_separates_counts_before_and_after_truncation(self):
        """截断前的「需要救」与这次列出的「shown」不许混成一个数（item 100）。"""
        p = self._chain_fixture()
        res = p.suggest_chains(limit=12)
        self.assertEqual(res["alive"], 64, "alive 仍是有测速数值的节点数")
        self.assertEqual(res["transits_used"], 20, "真正被当中转算过的只有最快 20 个")
        self.assertEqual(res["transits_used"], m.TRANSIT_POOL)
        self.assertEqual(res["needing"], 30, "needing 是截断前的条数")
        self.assertEqual(res["shown"], 12, "shown 是这次目标列表实际几条")
        self.assertEqual(len(res["targets"]), 12)
        self.assertEqual(res["candidates_min"], 3, "这个池子里每行都该给满 3 个")
        self.assertEqual(res["candidates_max"], 3)
        self.assertNotIn("candidates_per_target", res,
                         "上限不再单独报一份：候选数只有 candidates_min/max 这条真相")
        self.assertEqual(res["no_candidates"], 0, "这个池子每行都排得出候选")
        self.assertEqual(res["not_improved"], 0, "超时节点不按「链式更慢」筛掉")
        self.assertEqual(res["skipped_no_geo"], 0)
        for t in res["targets"]:
            self.assertEqual(len(t["candidates"]), 3, "这个池子里每条都该给满 3 个候选")

    def test_no_geo_targets_are_counted_but_not_listed(self):
        """猜不出位置的超时节点没法救，但仍算「需要救」——不许从 needing 里消失。"""
        p = self._chain_fixture(no_geo=3)
        res = p.suggest_chains(limit=12)
        self.assertEqual(res["skipped_no_geo"], 3)
        self.assertEqual(res["needing"], 33, "被跳过的 3 个仍算进 needing")
        self.assertEqual(res["shown"], 12)
        self.assertEqual(len(res["targets"]), 12)
        listed = {t["target"] for t in res["targets"]}
        self.assertFalse(any(name.startswith("N") for name in listed),
                         "猜不出位置的不许出现在目标列表里")

    def test_shown_equals_needing_when_limit_is_big_enough(self):
        p = self._chain_fixture()
        res = p.suggest_chains(limit=100)
        self.assertEqual(res["needing"], 30)
        self.assertEqual(res["shown"], 30, "limit 大于 needing 时全列出来")
        self.assertEqual(res["shown"], res["needing"])

    def test_only_the_fastest_transits_are_used_as_candidates(self):
        """报出来的 transits_used 必须就是真用过的那批：第 21 快的中转不许出现。"""
        p = self._chain_fixture()
        res = p.suggest_chains(limit=100)
        fastest = set()
        for name in p.node_list:
            delay = p.last_delays.get(name)
            if isinstance(delay, int):
                fastest.add(name)
        order = sorted(fastest, key=lambda n: p.last_delays[n])
        used = set(order[:m.TRANSIT_POOL])
        self.assertEqual(res["transits_used"], len(used))
        seen = set()
        for t in res["targets"]:
            for c in t["candidates"]:
                seen.add(c["transit"])
        self.assertTrue(seen, "这个池子应该能挑出候选")
        self.assertLessEqual(seen, used, "候选只能是 transits_used 那个池里的节点")
        self.assertNotIn(order[m.TRANSIT_POOL], seen, "第 %d 快的中转不该出现在任何候选里"
                         % (m.TRANSIT_POOL + 1))

    def test_no_measurements_at_all_still_counts_the_needing(self):
        """一个测速数值都没有时，needing 也要照数——别退回「全部在门限内」那句话。"""
        p = self._pool()
        p.node_list = ["Node-A", "Node-B", "Node-C"]
        p.last_delays = {"Node-A": "x", "Node-B": "x", "Node-C": "x"}
        res = p.suggest_chains(limit=10)
        self.assertEqual(res["alive"], 0)
        self.assertEqual(res["transits_used"], 0)
        self.assertEqual(res["needing"], 3)
        self.assertEqual(res["shown"], 0)
        self.assertEqual(res["targets"], [])
        self.assertEqual(res["skipped_no_geo"], 3, "这三个都猜不出位置")
        self.assertEqual(res["no_candidates"], 0, "猜不出位置的不算「排不出候选」")
        self.assertEqual(res["not_improved"], 0)
        self.assertIsNone(res["candidates_min"], "没有列出任何行时不许拿上限顶替")
        self.assertIsNone(res["candidates_max"], "没有列出任何行时不许拿上限顶替")

    def test_candidates_are_actual_counts_not_the_per_target_cap(self):
        """池子里只有 2 个可用中转时，每行只能有 2 个候选——回执要报 2，不许报上限 3。"""
        p = self._pool()
        p.node_list = ["T1-fast", "T2-fast", "G1-timeout", "G2-timeout"]
        p.last_delays = {"T1-fast": 100, "T2-fast": 200,
                         "G1-timeout": "x", "G2-timeout": "x"}
        p.node_quality = {"T1-fast": {"lat": 22.3, "lon": 114.2},
                          "T2-fast": {"lat": 23.7, "lon": 121.0},
                          "G1-timeout": {"lat": 39.0, "lon": -98.0},
                          "G2-timeout": {"lat": 51.5, "lon": -0.1}}
        res = p.suggest_chains(limit=10)
        self.assertEqual([t["target"] for t in res["targets"]],
                         ["G1-timeout", "G2-timeout"])
        for t in res["targets"]:
            self.assertEqual(len(t["candidates"]), 2,
                             "两个可用中转 → 每行只能排 2 个候选")
        self.assertEqual(res["candidates_min"], 2)
        self.assertEqual(res["candidates_max"], 2)
        self.assertNotIn("candidates_per_target", res,
                         "候选数只报实际值，旧的上限字段不许留")

    def test_candidates_min_and_max_follow_the_listed_rows(self):
        """各行候选数不同时，顶层 min/max 要是这次列出各行的实际汇总。"""
        p = self._pool()
        # T1 自己也是待救目标：排候选时会跳过自己，所以它那行只有 2 个；
        # US-timeout 不在中转池里，能拿到 3 个。min=2、max=3。
        p.node_list = ["T1-slow", "T2-fast", "T3-fast", "US-timeout"]
        p.last_delays = {"T1-slow": 900, "T2-fast": 100, "T3-fast": 200,
                         "US-timeout": "x"}
        p.node_quality = {"T1-slow": {"lat": 22.3, "lon": 114.2},
                          "T2-fast": {"lat": 22.3, "lon": 114.2},
                          "T3-fast": {"lat": 22.3, "lon": 114.2},
                          "US-timeout": {"lat": 39.0, "lon": -98.0}}
        res = p.suggest_chains(limit=10)
        rows = {t["target"]: len(t["candidates"]) for t in res["targets"]}
        self.assertEqual(rows.get("T1-slow"), 2, "自己不能给自己当中转")
        self.assertEqual(rows.get("US-timeout"), 3)
        self.assertEqual(res["candidates_min"], 2)
        self.assertEqual(res["candidates_max"], 3)

    def test_no_candidates_is_counted_apart_from_not_improved(self):
        """「排不出候选」是另一批节点：不能混进「链式只会更慢」或 needing-shown。"""
        p = self._pool()
        # 唯一有位置的中转就是 HK-fast 自己；它超门限需要救，排候选时又会跳过自己。
        # 另一个中转 NoGeo-transit 有延迟但猜不出位置，任何目标都拿不到它当候选。
        p.node_list = ["HK-fast", "NoGeo-transit"]
        p.last_delays = {"HK-fast": 900, "NoGeo-transit": 50}
        p.node_quality = {"HK-fast": {"lat": 22.3, "lon": 114.2}}
        res = p.suggest_chains(limit=10)
        self.assertEqual(res["needing"], 1)
        self.assertEqual(res["no_candidates"], 1, "HK-fast 排不出候选（另一个中转没位置）")
        self.assertEqual(res["not_improved"], 0, "没排出的不是「链式更慢」")
        self.assertEqual(res["skipped_no_geo"], 0, "HK-fast 自己的位置猜得出")
        self.assertEqual(res["shown"], 0)
        self.assertEqual(res["targets"], [])
        self.assertIsNone(res["candidates_min"])
        self.assertIsNone(res["candidates_max"])

    def test_not_improved_is_counted_apart_from_no_candidates(self):
        """慢节点链式只会更慢：要单独计数，不能当成「排不出候选」或 limit 截断。"""
        p = self._pool()
        # HK-fast 在门限内（500ms，不用救）；US-far 650ms 需要救。
        # 经 500ms 的 HK 中转估算 500+~120+60≈680ms，比 650ms 还慢 → 不推荐。
        p.node_list = ["HK-fast", "US-far"]
        p.last_delays = {"HK-fast": 500, "US-far": 650}
        p.node_quality = {"HK-fast": {"lat": 22.3, "lon": 114.2},
                          "US-far": {"lat": 39.0, "lon": -98.0}}
        res = p.suggest_chains(limit=10)
        self.assertEqual(res["needing"], 1)
        self.assertEqual(res["not_improved"], 1, "US-far 经 HK 中转只会更慢")
        self.assertEqual(res["no_candidates"], 0, "候选排得出来，只是不划算")
        self.assertEqual(res["skipped_no_geo"], 0)
        self.assertEqual(res["shown"], 0)
        self.assertEqual(res["targets"], [])

    def test_limit_truncation_does_not_mix_with_other_reasons(self):
        """没有排不出候选 / 链式更慢 / 没位置时，needing-shown 的差只来自 limit 截断。"""
        p = self._chain_fixture()
        res = p.suggest_chains(limit=12)
        truncated = (res["needing"] - res["no_candidates"] - res["not_improved"]
                     - res["skipped_no_geo"] - res["shown"])
        self.assertEqual(res["no_candidates"], 0)
        self.assertEqual(res["not_improved"], 0)
        self.assertEqual(res["skipped_no_geo"], 0)
        self.assertEqual(truncated, 18, "30 个待救只列出 12 个，差只能是 limit 截断")

    def test_create_chain_entries_uses_free_ports_in_range(self):
        p = self._pool()
        p.port_entries = [{"port": 20000}]
        created = []

        def fake_save(patch):
            created.append(patch)
            p.port_entries.append({"port": patch["port"]})
            return {"entry": patch}

        p.save_port_entry = fake_save
        res = p.create_chain_entries([
            {"target": "AE-slow", "transit": "HK-fast"},
            {"target": "", "transit": "HK-fast"},
        ])
        self.assertEqual([c["port"] for c in res["created"]], [20001])
        self.assertEqual(res["created"][0]["transit"], "HK-fast")
        self.assertEqual(created[0]["mode"], "chain")
        self.assertEqual(created[0]["members"], ["AE-slow"])
        self.assertEqual(len(res["failed"]), 1)


class _NodeChainKernel:
    """假内核：按下发的配置读回 /proxies 的 dialer-proxy，能验路径与失败态。"""

    def __init__(self, nodes, delays=None, dialer_override=None,
                 proxies_down=False, load_fail=False, block_event=None):
        self.nodes_list = list(nodes)
        self.delays = dict(delays if delays is not None
                           else {n: 50 for n in nodes})
        self.dialer_override = dialer_override
        self.proxies_down = proxies_down
        self.load_fail = load_fail
        self.block_event = block_event
        self.entered = threading.Event()
        self.last_doc = None
        self.loaded = []
        self.group_calls = 0
        self.proxy_calls = []

    def version(self, timeout=None):
        return {"version": "v1.19.33"}

    def load_config(self, path, timeout=None):
        if self.load_fail:
            raise m.ControllerError("kernel reload failed")
        import yaml
        self.loaded.append(path)
        with open(path, encoding="utf-8") as fh:
            self.last_doc = yaml.safe_load(fh) or {}

    def nodes(self):
        out = {}
        for p in (self.last_doc or {}).get("proxies") or []:
            if isinstance(p, dict) and p.get("name"):
                name = str(p.get("name"))
                if name.startswith(("POOL-", "HUB-")):
                    continue
                out[name] = {"type": p.get("type", "ss")}
        return out or {n: {"type": "ss"} for n in self.nodes_list}

    def proxies(self):
        if self.proxies_down:
            raise m.ControllerError("controller GET /proxies 失败: Connection refused")
        out = {}
        for p in (self.last_doc or {}).get("proxies") or []:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            name = str(p.get("name"))
            dialer = p.get("dialer-proxy")
            if self.dialer_override is not None:
                if callable(self.dialer_override):
                    dialer = self.dialer_override(name, dialer)
                else:
                    dialer = self.dialer_override
            info = {"type": p.get("type", "ss")}
            if dialer:
                info["dialer-proxy"] = str(dialer)
            out[name] = info
        return out

    def group_delay(self, group, url, timeout_ms):
        self.group_calls += 1
        self.entered.set()
        if self.block_event is not None:
            self.block_event.wait(timeout=10)
        return {n: self.delays.get(n, "x") for n in self.nodes_list}

    def proxy_delay_detail(self, name, url, timeout_ms):
        self.proxy_calls.append(name)
        val = self.delays.get(name)
        if isinstance(val, int):
            return {"delay": val, "error": ""}
        return {"delay": None, "error": "timeout"}


class TestNodeChains(unittest.TestCase):
    """item 207：节点级链式配置、生效一致性与内核路径读回。"""

    @staticmethod
    def _make_runtime_pool(d, nodes=("a", "b", "c"), chains=None,
                           entries=None, delays=None, disabled=()):
        import yaml
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9095",
                   log=lambda s: None)
        p.settings["auto_test_s"] = 0
        p._ensure_autotest = lambda: None
        p._listeners_report = lambda ports: []
        p.ctrl = _NodeChainKernel(nodes, delays=delays)
        p.node_list = list(nodes)
        p.disabled_nodes = set(disabled)
        p.port_entries = [dict(e) for e in (entries or [])]
        p.node_chains = {k: dict(v) for k, v in (chains or {}).items()}
        doc = {
            "proxies": [{"name": n, "type": "ss", "server": "%s.example.com" % n,
                         "port": 443, "cipher": "aes-128-gcm", "password": "x"}
                        for n in nodes],
            "proxy-groups": [{"name": "PROXY", "type": "select",
                              "proxies": list(nodes)}],
            "rules": ["MATCH,PROXY"],
        }
        with open(p.source_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(doc, fh)
        p.runtime_ok = True
        p.reload()
        return p

    @staticmethod
    def _gen_pool(nodes=("a", "b", "c", "d"), entries=None, chains=None,
                  disabled=()):
        p = m.Pool.__new__(m.Pool)
        p.secret = "sec"
        p.controller_addr = "127.0.0.1:9090"
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.node_list = list(nodes)
        p.node_types = {}
        p.ipq_port = 7894
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": 17990, "cfws_port": 18443, "cf_base": ""}
        p.disabled_nodes = set(disabled)
        p.port_entries = [dict(e) for e in (entries or [])]
        p.entry_skips = {}
        p.entry_groups = {}
        p.runtime_ok = False
        p.proc = None
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = {}
        p.last_delays_ts = None
        p.node_quality = {}
        p.node_chains = {k: dict(v) for k, v in (chains or {}).items()}
        p.node_chain_state = None
        p.chain_delays = {}
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.log = lambda s: None
        p._lock = threading.RLock()
        p.cache = m.DelayCache()
        p._auto_stop = threading.Event()
        p._auto_thread = None
        p._next_auto = 0.0
        return p

    @staticmethod
    def _doc(names=("a", "b", "c", "d")):
        proxies = [
            {"name": n, "type": "ss", "server": "%s.example.com" % n,
             "port": 443, "cipher": "aes-128-gcm", "password": "x"}
            for n in names
        ]
        return {
            "proxies": proxies,
            "proxy-groups": [{"name": "PROXY", "type": "select",
                              "proxies": list(names)}],
            "rules": ["MATCH,PROXY"],
        }

    @staticmethod
    def _entry(port, mode="random", members=("a",), **kw):
        entry = {"port": port, "name": "e%d" % port, "mode": mode,
                 "members": list(members), "users": {}, "via": "", "note": "",
                 "enabled": True}
        entry.update(kw)
        return entry

    def test_save_modify_clear_and_restart_persist_injected_dialer(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(d)
            res = p.set_node_chain("a", "b")
            self.assertEqual("b", res["via"])
            self.assertFalse(res["cleared"])
            self.assertTrue(res["saved"])
            self.assertEqual("b", res["chain"]["via"])
            self.assertTrue(res["chain"]["effective"])
            with open(p._node_chains_path, encoding="utf-8") as fh:
                disk = json.load(fh)
            self.assertEqual("b", disk["chains"]["a"]["via"])
            with open(p.runtime_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            by_name = {x["name"]: x for x in doc["proxies"]}
            self.assertEqual("b", by_name["a"].get("dialer-proxy"))
            self.assertNotIn("dialer-proxy", by_name["b"])
            # 重启后配置仍在
            p2 = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9095",
                        log=lambda s: None)
            p2.settings["auto_test_s"] = 0
            p2._ensure_autotest = lambda: None
            p2._listeners_report = lambda ports: []
            p2.ctrl = _NodeChainKernel(("a", "b", "c"))
            p2.reload()
            self.assertEqual("b", p2.node_chains["a"]["via"])
            with open(p2.runtime_path, encoding="utf-8") as fh:
                doc2 = yaml.safe_load(fh)
            self.assertEqual("b", {x["name"]: x for x in doc2["proxies"]}["a"]
                             .get("dialer-proxy"))
            # 修改
            res = p.set_node_chain("a", "c")
            self.assertEqual("c", res["chain"]["via"])
            with open(p.runtime_path, encoding="utf-8") as fh:
                doc3 = yaml.safe_load(fh)
            self.assertEqual("c", {x["name"]: x for x in doc3["proxies"]}["a"]
                             .get("dialer-proxy"))
            # 清除
            res = p.set_node_chain("a", "")
            self.assertTrue(res["cleared"])
            self.assertIsNone(res["chain"])
            with open(p._node_chains_path, encoding="utf-8") as fh:
                self.assertEqual({}, json.load(fh)["chains"])
            with open(p.runtime_path, encoding="utf-8") as fh:
                doc4 = yaml.safe_load(fh)
            self.assertNotIn("dialer-proxy",
                             {x["name"]: x for x in doc4["proxies"]}["a"])

    def test_multi_hop_chain_generates_nested_dialer_proxy(self):
        import yaml
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(d)
            p.set_node_chain("b", "c")
            p.set_node_chain("a", "b")
            with open(p.runtime_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            by_name = {x["name"]: x for x in doc["proxies"]}
            self.assertEqual("b", by_name["a"].get("dialer-proxy"))
            self.assertEqual("c", by_name["b"].get("dialer-proxy"))
            row = {r["name"]: r for r in p.nodes_view()}
            self.assertEqual(["a", "b", "c"], row["a"]["chain"]["configured_path"])
            self.assertEqual(2, row["a"]["chain"]["hops"])

    def test_invalid_parameters_cycles_and_provider_are_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(d, nodes=("a", "b", "c", "d", "e", "f"))
            with self.assertRaises(ValueError):
                p.set_node_chain("", "b")
            with self.assertRaises(ValueError) as ctx:
                p.set_node_chain("a", "a")
            self.assertIn("同一个", str(ctx.exception))
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("nope", "b")
            self.assertIn("不在当前池里", str(ctx.exception))
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("a", "nope")
            self.assertIn("不在当前池里", str(ctx.exception))
            p.disabled_nodes.add("c")
            p.node_list.remove("c")
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("a", "c")
            self.assertIn("已停用", str(ctx.exception))
            p.set_node_chain("a", "b")
            with self.assertRaises(ValueError) as ctx:
                p.set_node_chain("b", "a")
            self.assertIn("成环", str(ctx.exception))
            # 最多 4 跳：a←b←c←d←e 允许（4 跳），再加 f 拒绝
            p.disabled_nodes.clear()
            p.node_list = ["a", "b", "c", "d", "e", "f"]
            p.set_node_chain("a", "b")
            p.set_node_chain("b", "c")
            p.set_node_chain("c", "d")
            p.set_node_chain("d", "e")
            with self.assertRaises(ValueError) as ctx:
                p.set_node_chain("e", "f")
            self.assertIn("超过", str(ctx.exception))
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(d, nodes=("a", "b"))
            # 来源里只定义 b，a 模拟 provider 节点
            import yaml
            with open(p.source_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            doc["proxies"] = [x for x in doc["proxies"] if x["name"] == "b"]
            doc["proxy-providers"] = {"p": {"type": "http", "url": "http://x"}}
            with open(p.source_path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(doc, fh)
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("a", "b")
            self.assertIn("proxy-providers", str(ctx.exception))

    def test_write_failure_rolls_back_memory_disk_and_is_visible(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(d)
            p.set_node_chain("a", "b")
            orig = p._write_state_json

            def boom(path, data, **kw):
                if str(path).endswith("node_chains.json"):
                    raise OSError("disk full")
                return orig(path, data, **kw)

            p._write_state_json = boom
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("a", "c")
            self.assertIn("没写进盘", str(ctx.exception))
            self.assertIn("回滚", str(ctx.exception))
            self.assertEqual("b", p.node_chains["a"]["via"])
            with open(p._node_chains_path, encoding="utf-8") as fh:
                self.assertEqual("b", json.load(fh)["chains"]["a"]["via"])
            sw = p.state_write_view()
            self.assertGreaterEqual(sw["failures"], 1)
            self.assertEqual("node_chains.json", sw["last"]["file"])
            self.assertIn("重启后", sw["last"]["consequence"])
            # runtime config 仍按旧配置生成
            import yaml
            with open(p.runtime_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            self.assertEqual("b", {x["name"]: x for x in doc["proxies"]}["a"]
                             .get("dialer-proxy"))

    def test_reload_failure_rolls_back_persisted_chain(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(d)
            p.set_node_chain("a", "b")
            p.ctrl.load_fail = True
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("a", "c")
            self.assertIn("回滚", str(ctx.exception))
            self.assertIn("重载失败", str(ctx.exception))
            self.assertEqual("b", p.node_chains["a"]["via"])
            with open(p._node_chains_path, encoding="utf-8") as fh:
                self.assertEqual("b", json.load(fh)["chains"]["a"]["via"])

    def test_generation_injects_chain_for_all_entry_modes_and_probe_group(self):
        p = self._gen_pool(
            entries=[
                self._entry(20001, "random", ["a", "d"]),
                self._entry(20002, "sticky", ["a"],
                            users={"acct": "a"}),
                self._entry(20003, "specify", ["a"]),
                self._entry(20004, "chain", ["a"], via="d"),
            ],
            chains={"a": {"via": "b"}, "b": {"via": "c"}},
        )
        doc = self._doc()
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, ["a", "b", "c", "d"])
        by_name = {x["name"]: x for x in doc["proxies"]}
        self.assertEqual("b", by_name["a"].get("dialer-proxy"))
        self.assertEqual("c", by_name["b"].get("dialer-proxy"))
        self.assertNotIn("dialer-proxy", by_name["d"])
        groups = {g["name"]: g for g in doc["proxy-groups"]}
        self.assertIn("a", groups["POOL-20001"]["proxies"])
        self.assertIn("a", groups["POOL-20002"]["proxies"])
        self.assertIn("IN-USER", " ".join(doc["rules"]))
        chain = by_name["POOL-20004-CHAIN"]
        self.assertEqual("d", chain.get("dialer-proxy"),
                         "端口条目 chain 模式显式 via 优先于落点节点链式")
        self.assertEqual([chain["name"], "DIRECT"],
                         groups["POOL-20004"]["proxies"])
        self.assertIn("a", groups[m.GROUP_PROBE]["proxies"])
        self.assertEqual(4, stats["port_entries"])

    def test_invalid_chain_skips_entries_and_probe_group_but_explicit_via_wins(self):
        p = self._gen_pool(
            entries=[
                self._entry(20001, "random", ["a", "d"]),
                self._entry(20002, "random", ["d"]),
                self._entry(20003, "chain", ["a"], via="d"),
            ],
            chains={"a": {"via": "b"}},
            disabled=("b",),
        )
        doc = self._doc()
        p._phase1_doc(doc)
        stats = p._phase2_doc(doc, ["a", "c", "d"])
        groups = {g["name"]: g for g in doc["proxy-groups"]}
        self.assertNotIn("a", groups[m.GROUP_PROBE]["proxies"])
        self.assertIn("d", groups[m.GROUP_PROBE]["proxies"])
        skipped = {x["port"]: x["reason"] for x in stats["skipped_entries"]}
        self.assertIn("节点链式不可用", skipped[20001])
        self.assertNotIn(20002, skipped)
        self.assertIn("POOL-20003-CHAIN", {x["name"] for x in doc["proxies"]})
        by_name = {x["name"]: x for x in doc["proxies"]}
        self.assertEqual("d", by_name["POOL-20003-CHAIN"].get("dialer-proxy"))
        self.assertNotIn("dialer-proxy", by_name["a"])

    def test_refresh_measures_chain_end_to_end_and_reads_kernel_path(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(
                d, nodes=("a", "b", "c"),
                delays={"a": 321, "b": 50, "c": 70})
            p.set_node_chain("a", "b")
            out = p.refresh_delays()
            self.assertEqual(321, out["a"])
            self.assertEqual(50, out["b"])
            self.assertEqual(1, p.ctrl.group_calls)
            rec = p.chain_delays["a"]
            self.assertEqual("ok", rec["status"])
            self.assertEqual(321, rec["delay_ms"])
            self.assertEqual(["a", "b"], rec["path"])
            self.assertEqual("kernel", rec["path_source"])
            rows = {r["name"]: r for r in p.nodes_view()}
            self.assertEqual(321, rows["a"]["chain_delay_ms"])
            self.assertEqual(["a", "b"], rows["a"]["chain_path"])
            self.assertEqual("kernel", rows["a"]["path_source"])
            self.assertEqual("", rows["a"]["chain_error"])
            self.assertIsNone(rows["b"]["chain"])
            self.assertEqual(50, rows["b"]["delay_ms"])
            # 单节点测速走 /proxies/<name>/delay，只更新请求节点
            p.ctrl.delays["a"] = 222
            out2 = p.refresh_delays(nodes=["a"])
            self.assertEqual(222, out2["a"])
            self.assertEqual(["a"], p.ctrl.proxy_calls)
            self.assertEqual(50, p.last_delays["b"])
            counts = p.last_test_counts(names=["a"])
            self.assertEqual(1, counts["total"])
            self.assertEqual(1, counts["measured"])
            view = p.node_chains_view()
            self.assertEqual(1, view["configured"])
            self.assertEqual(1, view["effective"])
            self.assertEqual(0, view["broken"])

    def test_kernel_path_missing_or_mismatch_or_unavailable_is_chain_failure(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(
                d, nodes=("a", "b"), delays={"a": 321, "b": 50})
            p.set_node_chain("a", "b")
            p.ctrl.dialer_override = lambda name, dialer: None
            out = p.refresh_delays()
            self.assertEqual("x", out["a"], "内核没给 dialer-proxy 时不许把直连成功当链式成功")
            rec = p.chain_delays["a"]
            self.assertEqual("fail", rec["status"])
            self.assertIsNone(rec["delay_ms"])
            self.assertEqual("kernel-missing", rec["path_source"])
            self.assertIn("dialer-proxy", rec["error"])
            self.assertIsNone({r["name"]: r for r in p.nodes_view()}["a"]
                              ["delay_ms"],
                              "链式失败不能显示成直连延迟")
            p.ctrl.dialer_override = lambda name, dialer: "c" if name == "a" else dialer
            out2 = p.refresh_delays()
            self.assertEqual("x", out2["a"])
            rec2 = p.chain_delays["a"]
            self.assertEqual("kernel-mismatch", rec2["path_source"])
            self.assertIn("不是配置的", rec2["error"])
            p.ctrl.dialer_override = None
            p.ctrl.proxies_down = True
            out3 = p.refresh_delays()
            self.assertEqual("x", out3["a"])
            rec3 = p.chain_delays["a"]
            self.assertEqual("kernel-unavailable", rec3["path_source"])
            self.assertIn("内核不可用", rec3["error"])

    def test_chain_timeout_is_failure_and_disabled_via_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(
                d, nodes=("a", "b"), delays={"a": None, "b": 50})
            p.set_node_chain("a", "b")
            out = p.refresh_delays(nodes=["a"])
            self.assertEqual("x", out["a"])
            rec = p.chain_delays["a"]
            self.assertEqual("fail", rec["status"])
            self.assertIsNone(rec["delay_ms"])
            self.assertIn("没有延迟", rec["error"])
            # 禁用中转：配置保留但显式无效，不测直连当成功
            p.disabled_nodes.add("b")
            p.node_list = ["a"]
            p.reload()
            self.assertFalse(p.node_chain_state["a"]["effective"])
            self.assertIn("已停用", p.node_chain_state["a"]["error"])
            out2 = p.refresh_delays()
            self.assertEqual("x", out2["a"])
            self.assertIn("已停用", p.chain_delays["a"]["error"])
            # 恢复启用：自动恢复链式
            p.disabled_nodes.discard("b")
            p.reload()
            self.assertTrue(p.node_chain_state["a"]["effective"])
            p.ctrl.delays["a"] = 180
            out3 = p.refresh_delays()
            self.assertEqual(180, out3["a"])
            self.assertEqual("kernel", p.chain_delays["a"]["path_source"])

    def test_deleted_target_chain_is_pruned(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(
                d, nodes=("a", "b", "c"),
                chains={"a": {"via": "b"}, "c": {"via": "b"}})
            import yaml
            with open(p.source_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            doc["proxies"] = [x for x in doc["proxies"] if x["name"] != "a"]
            doc["proxy-groups"] = [{"name": "PROXY", "type": "select",
                                    "proxies": ["b", "c"]}]
            with open(p.source_path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(doc, fh)
            p.reload()
            self.assertNotIn("a", p.node_chains)
            self.assertIn("c", p.node_chains)
            with open(p._node_chains_path, encoding="utf-8") as fh:
                disk = json.load(fh)["chains"]
            self.assertNotIn("a", disk)
            self.assertIn("c", disk)

    def test_single_flight_shares_same_scope_and_rejects_conflicts(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._gen_pool(nodes=("a", "b"))
            p.runtime_dir = d
            p.runtime_ok = True
            p.ctrl = _NodeChainKernel(("a", "b"), delays={"a": 100, "b": 200},
                                      block_event=threading.Event())
            p.check_ip_quality = lambda: {"ok": True}
            results = []
            errors = []

            def run():
                try:
                    results.append(p.refresh_delays())
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            t1 = threading.Thread(target=run)
            t1.start()
            self.assertTrue(p.ctrl.entered.wait(timeout=5))
            t2 = threading.Thread(target=run)
            t2.start()
            time.sleep(0.05)
            with self.assertRaises(m.PoolError) as ctx:
                p.refresh_delays(nodes=["a"])
            self.assertIn("正在进行中", str(ctx.exception))
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("a", "b")
            self.assertIn("正在进行中", str(ctx.exception))
            p.ctrl.block_event.set()
            t1.join(timeout=5)
            t2.join(timeout=5)
            self.assertEqual([], errors)
            self.assertEqual(1, p.ctrl.group_calls, "并发同范围只测一轮")
            self.assertEqual(2, len(results))
            self.assertEqual({"a": 100, "b": 200}, dict(results[0]))
            self.assertEqual({"a": 100, "b": 200}, dict(results[1]))
            self.assertEqual({"ok": True}, results[1].ipq)

    def test_status_and_node_rows_carry_chain_view(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._make_runtime_pool(d, nodes=("a", "b"))
            p.set_node_chain("a", "b")
            st = p.status()
            self.assertIn("node_chains", st)
            self.assertEqual(1, st["node_chains"]["configured"])
            self.assertEqual(1, st["node_chains"]["effective"])
            row = {r["name"]: r for r in p.nodes_view()}["a"]
            self.assertEqual("b", row["chain"]["via"])
            self.assertEqual("untested", row["chain"]["status"])
            self.assertIsNone(row["chain_delay_ms"])


class _ChainProbeCtrl:
    """假内核：按下发路径读回临时配置，像真 mihomo 一样回 /proxies 的 dialer-proxy。

    关键点：``dialer`` 与请求里的中转是**两个独立输入**。用例把它改成别的值/空串，
    就能钉住「面板显示的路径来自内核回执，不是拿请求参数冒充」。
    """

    def __init__(self, dialer="b", delay=88, delay_error="", reject_temp=False,
                 reject_restore=False, kernel_down=False, hide_temp=False,
                 proxies_down=False):
        self.dialer = dialer
        self.delay = delay
        self.delay_error = delay_error
        self.reject_temp = reject_temp
        self.reject_restore = reject_restore
        self.kernel_down = kernel_down
        self.hide_temp = hide_temp
        self.proxies_down = proxies_down
        self.loaded = []
        self.delay_args = {}
        self.probe_proxy = None
        self.version_calls = 0

    def version(self, timeout=None):
        self.version_calls += 1
        if self.kernel_down:
            raise m.ControllerError("controller GET /version 失败: Connection refused")
        return {"version": "v1.19.33"}

    def load_config(self, path, timeout=None):
        self.loaded.append(path)
        if self.kernel_down:
            raise m.ControllerError("controller PUT /configs 失败: Connection refused")
        if self.reject_temp and path.endswith(".tmp"):
            raise m.ControllerError(
                'controller PUT /configs -> 400 {"message":"proxy not found"}')
        if self.reject_restore and path.endswith("config.yaml"):
            raise m.ControllerError(
                'controller PUT /configs -> 500 {"message":"reload failed"}')
        import yaml
        with open(path, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
        found = [p for p in (doc.get("proxies") or [])
                 if isinstance(p, dict) and str(p.get("name") or "").startswith("POOL-PROBE-")]
        if found:
            self.probe_proxy = dict(found[-1])

    def proxies(self):
        if self.kernel_down or self.proxies_down:
            raise m.ControllerError("controller GET /proxies 失败: Connection refused")
        if not self.probe_proxy or self.hide_temp:
            return {}
        return {self.probe_proxy["name"]: {
            "type": self.probe_proxy.get("type", ""),
            "dialer-proxy": self.dialer,
        }}

    def proxy_delay_detail(self, name, url, timeout_ms):
        self.delay_args = {"name": name, "url": url, "timeout_ms": timeout_ms}
        if self.delay_error:
            return {"delay": None, "error": self.delay_error}
        return {"delay": self.delay, "error": ""}


class TestChainProbe(unittest.TestCase):
    """item 162：指定目标 + 中转打一次真实链路，路径从内核 /proxies 读。

    每一条都对着用户那句话：
      · 目标/中转必须在池里且未停用 → 400；
      · 不能测时给原因（没有测速值 / 中转不可用 / 内核不可用 / 配置拒绝）；
      · 路径来自内核 /proxies，内核没给就明写「内核没给路径」，不许编；
      · 临时配置用完删除并重载回原配置，失败也清理；
      · runtime/port_entries.json 与 configs/sources.json 前后 sha 不变。
    """

    def _pool(self, d, nodes=("a", "b"), delays=None, disabled=(), config_proxies=None):
        """能跑 probe_chain 的最小池子：真 runtime 配置 + 假内核。"""
        import yaml
        p = m.Pool.__new__(m.Pool)
        p.root = d
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["max_ms"] = 500
        p.settings["test_url"] = "https://probe.test/generate_204"
        p.log = lambda s: None
        p.node_list = list(nodes)
        p.disabled_nodes = set(disabled)
        p.last_delays = dict(delays if delays is not None
                             else {n: 100 for n in nodes})
        p.last_delays_ts = time.time()
        p.cache = m.DelayCache()
        p.port_entries = []
        p.runtime_ok = True
        p.runtime_path = os.path.join(d, "config.yaml")
        p.source_path = os.path.join(d, "source.yaml")
        p._entries_path = os.path.join(d, "runtime", "port_entries.json")
        p.sources_index_path = os.path.join(d, "configs", "sources.json")
        os.makedirs(os.path.dirname(p._entries_path), exist_ok=True)
        os.makedirs(os.path.dirname(p.sources_index_path), exist_ok=True)
        doc = {
            "proxies": config_proxies if config_proxies is not None else [
                {"name": n, "type": "ss", "server": "1.1.1.1", "port": 443}
                for n in nodes],
            "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": list(nodes)}],
            "rules": ["MATCH,PROXY"],
        }
        with open(p.runtime_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(doc, fh)
        p._lock = threading.RLock()
        p.ctrl = _ChainProbeCtrl()
        return p

    @staticmethod
    def _sha(path):
        import hashlib
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()

    def test_unknown_and_disabled_nodes_are_rejected_before_any_work(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            cases = [
                ({"target": "", "transit": "b"}, "缺少目标"),
                ({"target": "a", "transit": ""}, "缺少中转"),
                ({"target": "a", "transit": "a"}, "不能是同一个"),
                ({"target": "不在池里", "transit": "b"}, "目标节点不在当前池里"),
                ({"target": "a", "transit": "不在池里"}, "中转节点不在当前池里"),
            ]
            for kw, why in cases:
                with self.assertRaises(ValueError, msg=why) as ctx:
                    p.probe_chain(**kw)
                self.assertIn(why, str(ctx.exception))
            self.assertEqual([], p.ctrl.loaded, "入参不合法时不许碰内核")
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, disabled=("a",))
            with self.assertRaises(ValueError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("目标节点已停用", str(ctx.exception))
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, disabled=("b",))
            with self.assertRaises(ValueError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("中转节点已停用", str(ctx.exception))
        # 生产形态：node_list 已经剔掉停用节点，此时不能把「停用」说成「不在池里」。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("b",), disabled=("a",),
                           delays={"a": 120, "b": 80})
            with self.assertRaises(ValueError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("目标节点已停用", str(ctx.exception))

    def test_target_without_any_measurement_is_refused_with_reason(self):
        # 「目标没有测速值」是任务点名的四种不能测之一：从没进过任何一轮测速才算。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={"b": 100})
            with self.assertRaises(m.PoolError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("目标没有测速值", str(ctx.exception))
            self.assertEqual([], p.ctrl.loaded, "测不了就别改内核配置")

    def test_transit_without_numeric_delay_is_refused_with_reason(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={"a": 120, "b": "x"})
            with self.assertRaises(m.PoolError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("中转不可用", str(ctx.exception))

    def test_timeout_target_is_allowed_because_that_is_what_we_rescue(self):
        # 目标上一轮记成 "x" 是「有测速值（超时）」，链式实测正是要救它，不能拒。
        # 中转超门限（900ms > 500ms）也只标慢，不拒绝——它仍是一个可用中转。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={"a": "x", "b": 900})
            res = p.probe_chain("a", "b")
            self.assertTrue(res["reachable"])
            self.assertEqual("timeout", res["target_state"])
            self.assertIsNone(res["target_delay_ms"])
            self.assertEqual(900, res["transit_delay_ms"])
            self.assertTrue(res["transit_slow"])

    def test_delay_uses_settings_test_url_and_the_same_timeout_formula(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            res = p.probe_chain("a", "b")
            self.assertEqual(p.settings["test_url"], p.ctrl.delay_args["url"],
                             "测速 URL 必须取设置里的 test_url")
            self.assertEqual(min(3000, max(1000, int(p.settings["max_ms"]) * 3)),
                             p.ctrl.delay_args["timeout_ms"],
                             "与 refresh_delays() 同一个超时公式，不另立判据")
            self.assertEqual(res["test_url"], p.settings["test_url"])
            self.assertTrue(p.ctrl.delay_args["name"].startswith("POOL-PROBE-"),
                            "测的是临时链路代理，不是目标节点直连")

    def test_path_comes_from_kernel_and_target_fields_are_copied(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            res = p.probe_chain("a", "b")
            temp = p.ctrl.probe_proxy
            self.assertIsNotNone(temp, "临时配置里要有一条 POOL-PROBE-* 代理")
            self.assertEqual("b", temp.get("dialer-proxy"))
            self.assertEqual("ss", temp.get("type"))
            self.assertEqual("1.1.1.1", temp.get("server"), "落点字段要从目标节点复制")
            self.assertEqual(["a", "b"], res["path"])
            self.assertEqual("kernel", res["path_source"])
            self.assertEqual("b", res["kernel_dialer"])

    def test_kernel_missing_path_is_not_invented_from_the_request(self):
        # 内核不给 dialer-proxy：只能说「内核没给路径」，不许拿请求里的中转凑一条。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.dialer = ""
            res = p.probe_chain("a", "b")
            self.assertTrue(res["reachable"], "延迟测出来了，链路是通的")
            self.assertIsNone(res["path"])
            self.assertEqual("kernel-missing", res["path_source"])
            self.assertIn("内核没给路径", res["path_note"])

    def test_other_kernel_dialer_is_reported_verbatim(self):
        # 内核回的拨号与请求不同（例如它自己又套了一层）：写内核说的那条，并说明差异。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.dialer = "kernel-chosen"
            res = p.probe_chain("a", "b")
            self.assertEqual(["a", "kernel-chosen"], res["path"])
            self.assertIn("kernel-chosen", res["path_note"])
            self.assertIn("b", res["path_note"], "要说明请求的中转和内核回执不一致")

    def test_temp_config_is_removed_and_original_config_reloaded(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            res = p.probe_chain("a", "b")
            temp_path, restore_path = p.ctrl.loaded[0], p.ctrl.loaded[-1]
            self.assertTrue(temp_path.endswith(".tmp"), "临时配置用 .tmp 文件名")
            self.assertEqual(p.runtime_path, restore_path, "测完必须重载回原配置")
            self.assertFalse(os.path.exists(temp_path), "临时配置用完必须删除")
            self.assertTrue(res["temp"]["removed"])
            self.assertTrue(res["temp"]["restore_ok"])
            self.assertIn("临时", res["temp"]["note"])
            self.assertIn("已删除", res["temp"]["note"])
            self.assertIn("已重载回原配置", res["temp"]["note"])
            # 原配置本身一个字节都没被改：它还是我们写进去的那份。
            import yaml
            with open(p.runtime_path, encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
            self.assertFalse([x for x in doc["proxies"]
                              if str(x.get("name", "")).startswith("POOL-PROBE-")],
                             "runtime/config.yaml 里不许留下临时代理")

    def test_failed_measurement_still_cleans_up(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.delay_error = 'controller GET /proxies/X/delay -> 503 {"message":"An error occurred in the delay test"}'
            res = p.probe_chain("a", "b")
            self.assertFalse(res["reachable"])
            self.assertEqual("fail", res["status"])
            self.assertIn("不通", res["reason"])
            self.assertNotIn("\n", res["reason"], "面板首行只放一句原因")
            self.assertIn("503", res["detail"], "全文给 detail，别把原因丢掉")
            self.assertEqual(p.runtime_path, p.ctrl.loaded[-1])
            self.assertFalse(os.path.exists(p.ctrl.loaded[0]))
            self.assertTrue(res["temp"]["removed"])
            self.assertTrue(res["temp"]["restore_ok"])

    def test_kernel_rejecting_temp_config_still_removes_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.reject_temp = True
            with self.assertRaises(m.PoolError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("配置拒绝", str(ctx.exception))
            self.assertIn("已删除", str(ctx.exception), "失败回执也要说临时文件删了")
            self.assertEqual(1, len(p.ctrl.loaded), "内核没载入成功就不该再重载一次")
            self.assertFalse(os.path.exists(p.ctrl.loaded[0]))

    def test_kernel_down_is_refused_before_touching_config(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.kernel_down = True
            with self.assertRaises(m.PoolError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("内核不可用", str(ctx.exception))
            self.assertEqual([], p.ctrl.loaded)

    def test_kernel_that_loses_proxies_after_load_still_restores(self):
        # 临时配置收下了，但读 /proxies 时内核失联：按「内核不可用」回，且照样清理。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.proxies_down = True
            with self.assertRaises(m.PoolError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("内核不可用", str(ctx.exception))
            self.assertEqual(p.runtime_path, p.ctrl.loaded[-1],
                             "临时配置载入过，失败路径也要重载回原配置")
            self.assertFalse(os.path.exists(p.ctrl.loaded[0]))
            self.assertIn("已删除", str(ctx.exception))

    def test_kernel_not_listing_temp_proxy_is_config_refused_and_cleaned(self):
        # PUT 收了但 /proxies 里看不到临时代理（配置没生效）：按「配置拒绝」说清楚。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.hide_temp = True
            with self.assertRaises(m.PoolError) as ctx:
                p.probe_chain("a", "b")
            self.assertIn("配置拒绝", str(ctx.exception))
            self.assertIn("没有临时代理", str(ctx.exception))
            self.assertEqual(p.runtime_path, p.ctrl.loaded[-1])
            self.assertFalse(os.path.exists(p.ctrl.loaded[0]))

    def test_provider_landing_is_config_refused(self):
        # proxy-providers 的节点在运行时配置里没有可复制的字段：按「配置拒绝」说清楚。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b", "p1"),
                           delays={"a": 100, "b": 80, "p1": 120},
                           config_proxies=[
                               {"name": "a", "type": "ss", "server": "1.1.1.1", "port": 443},
                               {"name": "b", "type": "ss", "server": "1.1.1.1", "port": 443},
                           ])
            with self.assertRaises(m.PoolError) as ctx:
                p.probe_chain("p1", "b")
            self.assertIn("配置拒绝", str(ctx.exception))
            self.assertIn("proxy-providers", str(ctx.exception))
            self.assertEqual([], p.ctrl.loaded)

    def test_persistent_state_sha_unchanged(self):
        # 任务点名要钉住：port_entries.json（运行时持久状态）与 sources.json 前后 sha 一致。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.port_entries = [{"port": 20001, "name": "别人的条目", "mode": "random",
                               "members": ["a"], "enabled": True}]
            with open(p._entries_path, "w", encoding="utf-8") as fh:
                json.dump({"entries": p.port_entries}, fh, ensure_ascii=False)
            with open(p.sources_index_path, "w", encoding="utf-8") as fh:
                json.dump({"sources": [{"id": "s1", "name": "s.yaml"}]}, fh)
            before = (self._sha(p._entries_path), self._sha(p.sources_index_path))
            p.probe_chain("a", "b")
            after = (self._sha(p._entries_path), self._sha(p.sources_index_path))
            self.assertEqual(before, after,
                             "一次性实测不许改端口条目与来源的持久状态")
            self.assertEqual([{"port": 20001, "name": "别人的条目", "mode": "random",
                               "members": ["a"], "enabled": True}], p.port_entries)

    def test_restore_failure_is_reported_not_hidden(self):
        # 清理也失败时不许装作成功：结果里带 restore_ok=false + 原因；临时文件仍删掉。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.ctrl.reject_restore = True
            res = p.probe_chain("a", "b")
            self.assertTrue(res["reachable"], "链本身测通了，这个事实不能被清理失败盖掉")
            self.assertFalse(res["temp"]["restore_ok"])
            self.assertIn("reload failed", res["temp"]["restore_error"])
            self.assertIn("重载回原配置失败", res["temp"]["note"])
            self.assertFalse(os.path.exists(p.ctrl.loaded[0]))

    def test_receipt_states_the_max_duration(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            res = p.probe_chain("a", "b")
            self.assertEqual(m.CHAIN_PROBE_MAX_S, res["max_s"])
            self.assertLessEqual(m.CHAIN_PROBE_MAX_S, 30,
                                 "一次实测最久不能超过半分钟，按钮不许永远转")
            self.assertIsInstance(res["elapsed_ms"], int)
            self.assertGreaterEqual(res["elapsed_ms"], 0)


class TestNodeBestPath(unittest.TestCase):
    """每节点最短路径：直连优先、超时找中转、链式可拼接、深度受限。"""

    def _pool(self):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["max_ms"] = 500
        p.log = lambda s: None
        p.node_list = []
        p.last_delays = {}
        p.node_quality = {}
        p._lock = __import__("threading").RLock()
        return p

    def test_fast_node_paths_to_itself(self):
        p = self._pool()
        p.node_list = ["HK-fast"]
        p.last_delays = {"HK-fast": 200}
        self.assertEqual(p.resolve_path("HK-fast"), ["HK-fast"])

    def test_timeout_node_picks_nearest_alive_transit(self):
        p = self._pool()
        p.node_list = ["HK-fast", "JP-fast", "US-dead"]
        p.last_delays = {"HK-fast": 200, "JP-fast": 400, "US-dead": "x"}
        p.node_quality = {"US-dead": {"lat": 39.0, "lon": -98.0}}
        path = p.resolve_path("US-dead")
        self.assertEqual(path[0], "US-dead")
        self.assertEqual(len(path), 2, "一跳中转")
        self.assertEqual(path[1], "HK-fast", "延迟更低的中转优先（估算含距离）")

    def test_no_alive_transit_falls_back_to_direct(self):
        p = self._pool()
        p.node_list = ["AE-dead"]
        p.last_delays = {"AE-dead": "x"}
        self.assertEqual(p.resolve_path("AE-dead"), ["AE-dead"])

    def test_chain_of_chains_composes_and_is_capped(self):
        p = self._pool()
        p.node_list = ["A", "B", "C", "D"]
        # A 超时、B 超时、C 健康：A 的路径会经 B 再经 C（两跳），D 不再追加
        p.last_delays = {"A": "x", "B": "x", "C": 120, "D": "x"}
        p.node_quality = {"A": {"lat": 22.3, "lon": 114.2}, "B": {"lat": 23.7, "lon": 121.0},
                          "C": {"lat": 35.0, "lon": 139.0}, "D": {"lat": -25.0, "lon": 134.0}}
        path = p.resolve_path("A")
        self.assertEqual(path[0], "A")
        self.assertLessEqual(len(path), m.AUTO_PATH_MAX_HOPS)
        self.assertTrue(all(isinstance(x, str) for x in path))

    def test_path_proxy_synthesis_sets_dialer(self):
        p = self._pool()
        p.node_list = ["HK-fast", "US-dead"]
        p.last_delays = {"HK-fast": 200, "US-dead": "x"}
        proxies = [{"name": "HK-fast", "type": "ss", "server": "1.1.1.1"},
                   {"name": "US-dead", "type": "ss", "server": "2.2.2.2"}]
        by_name = {x["name"]: x for x in proxies}
        cache = {}
        name = p._ensure_path_proxy("US-dead", proxies, by_name, cache)
        self.assertTrue(name and name.startswith("AUTO-"))
        synth = [x for x in proxies if x["name"] == name][0]
        self.assertEqual(synth["dialer-proxy"], "HK-fast")
        self.assertEqual(synth["server"], "2.2.2.2", "落点是 US-dead，出口 IP 由它决定")

    def test_fast_node_uses_no_synthetic_proxy(self):
        p = self._pool()
        p.node_list = ["HK-fast"]
        p.last_delays = {"HK-fast": 200}
        proxies = [{"name": "HK-fast", "type": "ss", "server": "1.1.1.1"}]
        by_name = {"HK-fast": proxies[0]}
        self.assertEqual(p._ensure_path_proxy("HK-fast", proxies, by_name, {}), "HK-fast")


class TestCountryZones(unittest.TestCase):
    """item 44：按国家自动分区端口。

    一个国家的「阈值内可用节点」收成一条自动条目；阈值跨线、国家归零、端口复用
    与让位都在这里钉住——这些都是自动测速与手写条目会打架的地方。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _pool(self, d, nodes, delays, quality=None):
        p = m.Pool.__new__(m.Pool)
        p.secret = "sec"
        p.controller_addr = "127.0.0.1:9090"
        # 分配器从 port_range 低往高找空闲口：窗口按 pid 派生，注入本进程的窗口，
        # 断言就只依赖「这个窗口里按规则依次分配」，不再写死 20000/20050 此刻空着。
        p.port_range = portpool.process_range(20)
        p.port_range_source = "default"
        p.node_list = list(nodes)
        p.node_types = {}
        p.ipq_port = 7894
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": 17990, "cfws_port": 8443, "cf_base": ""}
        p.disabled_nodes = set()
        p.port_entries = []
        p.entry_skips = {}
        p.entry_groups = {}
        p.runtime_ok = False
        p.proc = None
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = dict(delays)
        p.node_quality = dict(quality or {})
        # 浅拷贝：country_bindings 此刻与模块默认值是同一个对象，正好用来钉「不许原地改」。
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["country_zones"] = 1
        p.log = lambda s: None
        p._lock = threading.RLock()
        p.cache = m.DelayCache()
        p._auto_stop = threading.Event()
        p._auto_thread = None
        p._next_auto = 0.0
        p.runtime_dir = d
        p.cfg_dir = os.path.join(d, "configs")
        os.makedirs(p.cfg_dir, exist_ok=True)
        p._entries_path = os.path.join(d, "port_entries.json")
        p.settings_path = os.path.join(d, "settings.json")
        return p

    @staticmethod
    def _auto_ports(p):
        return {e["auto_country"]: e["port"] for e in p.port_entries if e.get("auto_country")}

    @staticmethod
    def _zone_rows(p):
        return {row["code"]: row for row in p.zones_view()["zones"]}

    def test_settings_report_carries_the_zone_sync_it_triggered(self):
        """改分区设置会当场重算自动条目（建/删 listener），它以前被直接丢掉。

        面板那句「已保存」于是同时代表「什么都没动」和「打开了分区却一个都没建起来」。
        回执要把这一步的结果一起带出去；没动分区设置时是 None，不是「同步了 0 个国家」。
        """
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["HK-1", "US-1"], {"HK-1": 100, "US-1": 200})
            rep = p.update_settings_with_report({"country_threshold_ms": 500})
            self.assertEqual(500, rep["settings"]["country_threshold_ms"])
            self.assertIsNotNone(rep["zone_sync"], "改了阈值就该有同步回执")
            self.assertTrue(rep["zone_sync"]["ok"])
            self.assertEqual(2, rep["zone_sync"]["zones"])
            self.assertIn("applied", rep["zone_sync"])
            # 老契约不变：直接调 update_settings 还是只回设置本身
            self.assertEqual(800, p.update_settings({"max_ms": 800})["max_ms"])
            # 没动分区设置：None（不是 0 个国家）
            self.assertIsNone(p.update_settings_with_report({"keywords": "香港"})["zone_sync"])

    def test_settings_report_says_when_the_zone_sync_raised(self):
        # 同步抛异常时设置照样要存下（不能回滚），但回执必须说它失败了。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["HK-1"], {"HK-1": 100})
            def boom():
                raise m.PoolError("端口段已用满")
            p.sync_country_zones = boom
            rep = p.update_settings_with_report({"country_zones": 0})
            self.assertEqual(0, rep["settings"]["country_zones"])
            self.assertFalse(rep["zone_sync"]["ok"])
            self.assertIn("端口段已用满", rep["zone_sync"]["error"])

    def test_zone_views_say_which_measurement_the_members_come_from(self):
        # 「阈值内有几个节点」是按某一次测速算的：分区表与预览都要能说出是哪一次，
        # 否则「5/8」会被读成此刻的事实（重启/换订阅之后可能是几小时前的）。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["HK-1", "HK-2", "US-1"], {"HK-1": 100, "HK-2": 200, "US-1": 900})
            p.last_delays_ts = time.time() - 90 * 60
            view = p.zones_view()
            self.assertAlmostEqual(90 * 60, view["delays_age_s"], delta=5)
            preview = p.preview_country_zones()
            self.assertAlmostEqual(90 * 60, preview["delays_age_s"], delta=5)
            self.assertAlmostEqual(view["delays_ts"], preview["delays_ts"], delta=0.001)
            # 没测过（时间未知）：两个接口都报 None，不拿 0 冒充「刚测的」
            p.last_delays_ts = None
            self.assertIsNone(p.zones_view()["delays_ts"])
            self.assertIsNone(p.preview_country_zones()["delays_age_s"])

    # ---- 国家识别 ----

    def test_country_code_folds_english_chinese_and_short_spellings(self):
        self.assertEqual(m.country_code("JP-Tokyo-h-1"), "JP")
        self.assertEqual(m.country_code("node", {"country": "Hong Kong"}), "HK")
        self.assertEqual(m.country_code("node", {"country": "日本"}), "JP")
        self.assertEqual(m.country_code("node", {"country": "US"}), "US")
        # 实测国家优先于名字：名字说的是日本，出口其实在美国。
        self.assertEqual(m.country_code("JP-Tokyo", {"country": "United States"}), "US")
        self.assertEqual(m.country_code("unknown-node-1", {}), "")

    def test_country_tables_cover_the_same_keys(self):
        # 两张表各写各的会造出「能分区但估不出 RTT」的幽灵国家。
        self.assertEqual(set(m.COUNTRY_LABELS), set(m.COUNTRY_CENTROID))
        self.assertEqual(m.country_label("JP"), "日本")
        self.assertEqual(m.country_label("ZZ"), "ZZ")

    # ---- 阈值 ----

    def test_members_follow_the_threshold_when_delays_cross_it(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b"], {"JP-a": 300, "JP-b": 1500})
            first = p.port_range[0]
            res = p.sync_country_zones()
            self.assertTrue(res["ok"])
            self.assertEqual(res["ports"], {"JP": first})
            entry = p.port_entries[0]
            self.assertEqual(entry["members"], ["JP-a"], "1500ms 超阈值不该进分区")
            self.assertEqual(entry["auto_country"], "JP")
            self.assertEqual(entry["mode"], "random")
            self.assertTrue(entry["name"].startswith(m.ZONE_NAME_PREFIX))

            # 延迟掉进阈值 → 收进同一个条目（端口不变，不新建第二条）
            p.last_delays["JP-b"] = 800
            p.sync_country_zones()
            self.assertEqual(self._auto_ports(p), {"JP": first})
            self.assertEqual(p.port_entries[0]["members"], ["JP-a", "JP-b"])

            # 反过来跨出去 → 又被移出
            p.last_delays["JP-a"] = 1200
            p.sync_country_zones()
            self.assertEqual(p.port_entries[0]["members"], ["JP-b"])

    def test_threshold_is_configurable_and_validated(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b"], {"JP-a": 300, "JP-b": 1500})
            p.update_settings({"country_threshold_ms": 2000})
            self.assertEqual(p.port_entries[0]["members"], ["JP-a", "JP-b"])
            self.assertEqual(p.settings["country_threshold_ms"], 2000)
            p.update_settings({"country_threshold_ms": 800})
            self.assertEqual(p.port_entries[0]["members"], ["JP-a"])
            for bad in (0, 49, 10001, "abc"):
                with self.assertRaises(m.PoolError):
                    p.update_settings({"country_threshold_ms": bad})
            self.assertEqual(p.settings["country_threshold_ms"], 800)

    def test_disabled_and_timeout_nodes_stay_out_of_the_zone(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b", "JP-c"],
                           {"JP-a": 100, "JP-b": 100, "JP-c": "x"})
            p.disabled_nodes = {"JP-b"}
            p.sync_country_zones()
            self.assertEqual(p.port_entries[0]["members"], ["JP-a"])

    # ---- 归零与端口归还 ----

    def test_zero_node_country_drops_the_entry_and_returns_its_port(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["HK-a", "JP-a", "SG-a"],
                           {"HK-a": 100, "JP-a": 200, "SG-a": "x"})
            first = p.port_range[0]
            p.sync_country_zones()
            self.assertEqual(self._auto_ports(p), {"HK": first, "JP": first + 1},
                             "窗口里按国家码排序从低往高分配")

            # JP 全超时、SG 出现 → JP 的条目消失，first+1 被 SG 拿走（端口真的归还了）
            p.last_delays.update({"JP-a": "x", "SG-a": 120})
            res = p.sync_country_zones()
            self.assertEqual(res["removed"], ["JP"])
            self.assertEqual(self._auto_ports(p), {"HK": first, "SG": first + 1})
            self.assertEqual(p.settings["country_bindings"], {"HK": first, "SG": first + 1})
            rows = self._zone_rows(p)
            self.assertEqual(rows["JP"]["members"], 0)
            self.assertEqual(rows["JP"]["port"], 0, "条目没了就不该还挂着一个端口")
            self.assertFalse(rows["JP"]["active"])

            # 没有任何自留条目，磁盘上也不该有
            self.assertEqual([e["port"] for e in p._load_port_entries()], [first, first + 1])

    def test_turning_zones_off_drops_auto_entries_only(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            manual = p.port_range[0] + 5   # 窗口里给「手写条目」留一个位置
            p.save_port_entry({"port": manual, "name": "手写", "members": ["JP-a"]})
            p.sync_country_zones()
            self.assertEqual(len(p.port_entries), 2)

            p.update_settings({"country_zones": 0})
            self.assertEqual([e["port"] for e in p.port_entries], [manual])
            self.assertEqual(p.settings["country_bindings"], {})
            zone = p.zones_view()
            self.assertFalse(zone["enabled"])
            self.assertEqual(zone["bindings"], {})
            # 关掉只是不建条目，国家清单还在（面板要把「还没分配」也画出来）
            self.assertEqual([row["port"] for row in zone["zones"]], [0])
            # 关掉之后即使再同步也不会自己长回来
            p.sync_country_zones()
            self.assertEqual([e["port"] for e in p.port_entries], [manual])

    # ---- 预览（item 56）：只读预算，零写入 ----
    #
    # 面板「端口」页关闭状态下让用户点「立即同步」看预算，可 sync 在关闭时 wanted 恒空、
    # 只清自动条目并回「0 个国家」——那句文案是假话。预算改由 preview_country_zones 给，
    # 它的价值全在「只读」：写坏了等于每次试阈值都改线上分区。

    @staticmethod
    def _bomb(name):
        def boom(*a, **kw):
            raise AssertionError("preview 不许调 %s" % name)
        return boom

    @staticmethod
    def _read(path):
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def _state(self, p):
        """条目 / 设置 / 绑定 / 两个落盘文件的可比快照（含绑定 dict 的对象身份）。"""
        return {
            "entries": json.dumps(p.port_entries, sort_keys=True, ensure_ascii=False),
            "settings": json.dumps(p.settings, sort_keys=True, ensure_ascii=False),
            "bindings_is_same_object": id(p.settings.get("country_bindings")),
            "default_bindings": json.dumps(m.DEFAULT_SETTINGS["country_bindings"], sort_keys=True),
            "entries_file": self._read(p._entries_path),
            "settings_file": self._read(p.settings_path),
        }

    def test_preview_is_read_only_when_zones_are_off(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b", "HK-a"],
                           {"JP-a": 300, "JP-b": 1500, "HK-a": 200})
            first = p.port_range[0]
            p.save_port_entry({"port": first + 5, "name": "手写", "members": ["JP-a"]})
            p.settings["country_zones"] = 0
            p.save_settings()  # 两个落盘文件都先存在，「前后逐字节一致」才不是空断言
            before = self._state(p)
            self.assertIsNotNone(before["entries_file"])
            self.assertIsNotNone(before["settings_file"])
            for name in ("apply_port_entries", "_save_port_entries", "save_settings"):
                setattr(p, name, self._bomb(name))

            res = p.preview_country_zones(800)
            self.assertEqual(res["threshold_ms"], 800)
            self.assertFalse(res["enabled"])
            self.assertEqual([(z["code"], z["members"], z["total"]) for z in res["zones"]],
                             [("HK", 1, 1), ("JP", 1, 2)], "阈值 800ms：JP 只有 300ms 那只进得来")
            self.assertEqual(res["entries"], 2)
            # 手写条目占了窗口里的第 6 个口，预览的端口分配从窗口第一个口起，
            # 且与 sync 真会用的那批一致。
            self.assertEqual(res["ports"], {"HK": first, "JP": first + 1})

            self.assertEqual(before, self._state(p),
                             "关闭状态 preview 写状态了：条目/设置/绑定/落盘文件必须逐字节不变")
            self.assertEqual(p.settings["country_bindings"], {})

    def test_preview_is_read_only_when_zones_are_on(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b", "HK-a"],
                           {"JP-a": 300, "JP-b": 1500, "HK-a": 200})
            p.save_port_entry({"port": p.port_range[0] + 5, "name": "手写",
                               "members": ["JP-a"]})
            p.sync_country_zones()
            self.assertEqual(p.settings["country_threshold_ms"], 1000)
            before = self._state(p)
            for name in ("apply_port_entries", "_save_port_entries", "save_settings"):
                setattr(p, name, self._bomb(name))

            # 试一个更严的阈值：预算里 JP 掉到 1 个成员，但已建的条目与绑定一个都不许动
            res = p.preview_country_zones(300)
            self.assertEqual(res["threshold_ms"], 300)
            self.assertTrue(res["enabled"])
            self.assertEqual({z["code"]: z["members"] for z in res["zones"]},
                             {"HK": 1, "JP": 1})
            self.assertEqual(before, self._state(p),
                             "开启状态 preview 写状态了：试阈值不许改线上分区")
            # 设置里的阈值也没被预览改掉（那是 update_settings 的事）
            self.assertEqual(p.settings["country_threshold_ms"], 1000)

    def test_preview_ports_are_the_ports_sync_would_use(self):
        # 「预览说 A、同步却建在 B」是这类功能最坏的 bug：两边共用 _zone_plan。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b", "HK-a", "HK-b"],
                           {"JP-a": 300, "JP-b": 1500, "HK-a": 200, "HK-b": 250})
            p.update_settings({"country_bindings": {"JP": p.port_range[0] + 10}})
            for threshold in (400, 800, 1600):
                p.settings["country_threshold_ms"] = threshold
                preview = p.preview_country_zones()
                res = p.sync_country_zones()
                self.assertEqual(res["ok"], True)
                self.assertEqual(preview["ports"], res["ports"],
                                 "阈值 %dms：预览端口与同步端口不一致" % threshold)
                self.assertEqual({z["code"]: z["members"] for z in preview["zones"]},
                                 {c: len(mb) for c, mb in
                                  p._country_groups(threshold).items()})
                self.assertEqual(preview["entries"], res["zones"])

    def test_preview_threshold_default_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 300})
            p.settings["country_threshold_ms"] = 800
            self.assertEqual(p.preview_country_zones()["threshold_ms"], 800,
                             "不传阈值要用设置里的值")
            self.assertEqual(p.preview_country_zones(None)["threshold_ms"], 800)
            self.assertEqual(p.preview_country_zones("")["threshold_ms"], 800)
            for bad in (0, 49, 10001, "abc", True):
                with self.assertRaises(m.PoolError):
                    p.preview_country_zones(bad)
            with self.assertRaises(m.PoolError) as ctx:
                p.preview_country_zones(49)
            self.assertIn("50-10000", str(ctx.exception))

    def test_sync_still_clears_auto_entries_after_a_preview(self):
        # 关闭即清空是既有语义（面板文案改真话，不许顺手把它改软）。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            p.sync_country_zones()
            self.assertEqual(self._auto_ports(p), {"JP": p.port_range[0]})
            p.update_settings({"country_zones": 0})
            self.assertEqual(self._auto_ports(p), {})
            # 预览照样给预算，但不许把条目/绑定写回来
            res = p.preview_country_zones(1000)
            self.assertEqual([z["code"] for z in res["zones"]], ["JP"])
            self.assertEqual(self._auto_ports(p), {}, "预览把自动条目写回来了")
            self.assertEqual(p.settings["country_bindings"], {}, "预览把绑定写回来了")
            again = p.sync_country_zones()
            self.assertEqual((again["zones"], again["ok"]), (0, True))
            self.assertEqual(self._auto_ports(p), {})
            self.assertEqual(p.settings["country_bindings"], {})

    # ---- 绑定与端口分配 ----

    def test_binding_is_reused_and_stays_stable(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            bound = p.port_range[0] + 10   # 绑定口落在本进程窗口里，分配器才可能复用它
            p.update_settings({"country_bindings": {"JP": bound}})
            self.assertEqual(self._auto_ports(p), {"JP": bound})
            # 第二轮同步不该换口（换口等于把客户端从正在用的端口上踢下去）
            res = p.sync_country_zones()
            self.assertEqual(res["ports"], {"JP": bound})
            self.assertEqual(p.settings["country_bindings"], {"JP": bound})

    def test_bindings_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            port = p.port_range[0] + 10
            for bad in ({"XX": port}, {"JP": 19999}, {"JP": "abc"},
                        {"JP": port, "HK": port}):
                with self.assertRaises(m.PoolError):
                    p.update_settings({"country_bindings": bad})
            p.update_settings({"country_bindings": {"jp": port}})
            self.assertEqual(p.settings["country_bindings"], {"JP": port})
            self.assertEqual(self._auto_ports(p), {"JP": port})

    def test_zone_allocation_skips_manual_ports(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "HK-a"], {"JP-a": 100, "HK-a": 100})
            first = p.port_range[0]
            p.save_port_entry({"port": first, "name": "手写", "members": ["JP-a"]})
            p.sync_country_zones()
            self.assertEqual(self._auto_ports(p), {"HK": first + 1, "JP": first + 2})
            self.assertEqual([e["port"] for e in p.port_entries],
                             [first, first + 1, first + 2])

    def test_manual_entry_cannot_take_a_zone_port(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            p.sync_country_zones()
            port = p.port_entries[0]["port"]
            with self.assertRaises(m.PoolError) as ctx:
                p.save_port_entry({"port": port, "name": "抢口", "members": ["JP-a"]})
            self.assertIn("国家分区", str(ctx.exception))
            # 条目没被改：成员还是同步算出来的那份
            self.assertEqual(p.port_entries[0]["members"], ["JP-a"])
            self.assertEqual(p.port_entries[0]["name"], m.ZONE_NAME_PREFIX + "日本")
            # 停用 / 删除同样不接受手写：否则下一轮同步会和操作者互相打架
            with self.assertRaises(m.PoolError):
                p.toggle_port_entry(port, False)
            with self.assertRaises(m.PoolError):
                p.remove_port_entry(port)

    def test_zone_entries_are_flagged_after_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            p.sync_country_zones()
            q = self._pool(d, ["JP-a"], {"JP-a": 100})
            q.port_entries = q._load_port_entries()
            q._load_settings()
            self.assertEqual([e["auto_country"] for e in q.port_entries], ["JP"])
            # 断言读的是「上次同步写下的绑定」，与 q 这次拿到哪段窗口无关。
            self.assertEqual(q.zones_view()["bindings"], {"JP": p.port_range[0]})

    def test_zone_entry_generates_a_random_listener(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b"], {"JP-a": 100, "JP-b": 200})
            p.sync_country_zones()
            port = p.port_entries[0]["port"]
            doc = {
                "proxies": [{"name": n, "type": "ss", "server": "%s.example.com" % n,
                             "port": 443, "cipher": "aes-128-gcm", "password": "x"}
                            for n in ("JP-a", "JP-b")],
                "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": ["JP-a", "JP-b"]}],
                "rules": ["MATCH,PROXY"],
            }
            p._phase1_doc(doc)
            stats = p._phase2_doc(doc, ["JP-a", "JP-b"])
            self.assertEqual(stats["port_entries"], 1)
            group = next(g for g in doc["proxy-groups"] if g["name"] == "POOL-%d" % port)
            self.assertEqual((group["type"], group["strategy"]), ("load-balance", "round-robin"))
            self.assertEqual(sorted(group["proxies"]), ["JP-a", "JP-b"])
            listener = next(l for l in doc["listeners"] if l["port"] == port)
            self.assertEqual((listener["name"], listener["type"]), ("PORT-%d" % port, "mixed"))
            self.assertEqual(listener["proxy"], "POOL-%d" % port)

    # ---- 默认值 / 错误 ----

    def test_default_settings_bindings_are_replaced_never_mutated(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            p.sync_country_zones()
            self.assertEqual(p.settings["country_bindings"], {"JP": p.port_range[0]})
            self.assertIsNot(p.settings["country_bindings"], m.DEFAULT_SETTINGS["country_bindings"],
                              "dict(DEFAULT_SETTINGS) 只复制引用，同步必须整体替换")
            self.assertEqual(m.DEFAULT_SETTINGS["country_bindings"], {})
            p.settings["country_zones"] = 0
            p.sync_country_zones()
            self.assertEqual(m.DEFAULT_SETTINGS["country_bindings"], {})

    def test_zone_error_goes_to_last_error_and_success_clears_only_its_own_line(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a"], {"JP-a": 100})
            p.last_error = "reload 失败：配置根节点必须是映射"

            def boom():
                raise m.ConfigError("端口范围已经用满")

            p.apply_port_entries = boom
            res = p.sync_country_zones()
            self.assertFalse(res["ok"])
            self.assertIn(m.ZONE_ERR_PREFIX, p.last_error)
            self.assertIn("reload 失败", p.last_error, "别人的错误不能被分区同步顶掉")
            self.assertEqual(p.port_entries, [], "失败要回滚条目")
            self.assertEqual(p.settings["country_bindings"], {})

            del p.apply_port_entries  # 回到类上的真实方法（runtime_ok=False 直接返回）
            res = p.sync_country_zones()
            self.assertTrue(res["ok"])
            self.assertEqual(p.last_error, "reload 失败：配置根节点必须是映射")

    def test_zone_config_passes_the_real_kernel(self):
        # 自动条目和手写 random 条目走同一条生成路径，但「同一条路径」是读代码得出的，
        # 不能代替真跑：把分区条目生成出来交给 bin/mihomo -t 判一次。
        binary = os.path.join(self.ROOT, "bin", "mihomo")
        if not os.access(binary, os.X_OK):
            self.skipTest("没有 bin/mihomo")
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, ["JP-a", "JP-b"], {"JP-a": 100, "JP-b": 200})
            res = p.sync_country_zones()
            self.assertTrue(res["ok"])
            port = res["ports"]["JP"]
            doc = {
                "proxies": [{"name": n, "type": "ss", "server": "%s.example.com" % n,
                             "port": 443, "cipher": "aes-128-gcm", "password": "x"}
                            for n in ("JP-a", "JP-b")],
                "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": ["JP-a", "JP-b"]}],
                "rules": ["MATCH,PROXY"],
            }
            p._phase1_doc(doc)
            p._phase2_doc(doc, ["JP-a", "JP-b"])
            path = os.path.join(d, "config.yaml")
            m.Pool._dump(doc, path)
            proc = __import__("subprocess").run([binary, "-t", "-f", path, "-d", d],
                                                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + proc.stderr[-2000:])
        self.assertIn("test is successful", proc.stdout + proc.stderr)
        self.assertEqual(port, p.port_entries[0]["port"])


class TestPortOccupancy(unittest.TestCase):
    """item 61：开端口前先查宿主占用。

    mihomo v1.19.33 实测：端口被别的进程占着时 `PUT /configs?force=true` 照样回 204，
    只在日志里打一行 `Listener PORT-20998 listen err: listen tcp 0.0.0.0:20998:
    bind: address already in use`。「内核会报错」这条假设不成立——所以面板自己开端口
    之前先 bind 一次，被占着就不开。用例里真占一个口来钉，不 mock 到「假装 busy」为止
    （只有「自己条目不受影响」那条必须 mock：我们自己的 listener 天天占着那些口）。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _pool(self, d, nodes=("a", "b"), delays=None):
        p = m.Pool.__new__(m.Pool)
        p.secret = "sec"
        p.controller_addr = "127.0.0.1:9090"
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.node_list = list(nodes)
        p.node_types = {}
        p.ipq_port = 7894
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": 17990, "cfws_port": 8443, "cf_base": ""}
        p.disabled_nodes = set()
        p.port_entries = []
        p.entry_skips = {}
        p.entry_groups = {}
        p.runtime_ok = False
        p.proc = None
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = dict(delays or {})
        p.node_quality = {}
        p.settings = dict(m.DEFAULT_SETTINGS)
        # 打开分区同步，_allocate_zone_port 才会被走到。
        p.settings["country_zones"] = 1
        p.log = lambda s: None
        p._lock = threading.RLock()
        p.cache = m.DelayCache()
        p._auto_stop = threading.Event()
        p._auto_thread = None
        p._next_auto = 0.0
        p.runtime_dir = d
        p.cfg_dir = os.path.join(d, "configs")
        os.makedirs(p.cfg_dir, exist_ok=True)
        p._entries_path = os.path.join(d, "port_entries.json")
        p.settings_path = os.path.join(d, "settings.json")
        return p

    @staticmethod
    @contextlib.contextmanager
    def _occupied(port=None):
        """真占一个口：从端口池拿一个已经 bind+listen 的 socket，yield 它的口。"""
        with portpool.hold("0.0.0.0", port, listen=1) as (_sock, bound):
            yield bound

    def test_host_port_busy_sees_a_real_listener_and_a_free_port(self):
        with self._occupied() as port:
            self.assertTrue(m.host_port_busy(port), "端口 %d 自己占着要报占用" % port)
        self.assertFalse(m.host_port_busy(port), "端口 %d socket 关了就不该再报占用" % port)

    def test_save_new_entry_on_an_occupied_port_is_a_409_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a",))
            old_port, free_port, busy = portpool.free_ports(3)
            _save_entry(p, {"port": old_port, "name": "老条目", "members": ["a"]})
            before_entries = [dict(e) for e in p.port_entries]
            with open(p._entries_path, "r", encoding="utf-8") as fh:
                before_file = fh.read()
            with self._occupied(busy):
                with self.assertRaises(m.PoolError) as ctx:
                    p.save_port_entry({"port": busy, "name": "抢别人的口", "members": ["a"]})
                self.assertIn("端口 %d 已被别的进程占用" % busy, str(ctx.exception))
                self.assertEqual(p.port_entries, before_entries, "被占的端口不该动现有条目")
                with open(p._entries_path, "r", encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), before_file, "被占的端口不该写盘")
                # 同一个进程、同一时刻：没被占的口照建（检查是按端口做的，不是一刀切）
                res = _save_entry(p, {"port": free_port, "name": "空口", "members": ["a"]})
                self.assertEqual(res["entry"]["port"], free_port)
            self.assertEqual([e["port"] for e in p.port_entries], [old_port, free_port])

    def test_existing_entry_is_exempt_from_the_occupancy_check(self):
        # 我们自己的 mihomo listener 天天占着条目端口，那正是「不是别人的」：
        # 若把这种情况也当冲突，改个名字都会 409，等于把运维锁在门外。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b"))
            port, other = portpool.free_ports(2)
            _save_entry(p, {"port": port, "name": "原名", "members": ["a"]})
            with unittest.mock.patch.object(m, "host_port_busy", return_value=True) as busy:
                res = p.save_port_entry({"port": port, "name": "改名", "members": ["a", "b"]})
                self.assertEqual(res["entry"]["name"], "改名")
                self.assertEqual([e["port"] for e in p.port_entries], [port])
                # mock 确实生效：同时新建别人的口仍然被拦住
                with self.assertRaises(m.PoolError):
                    p.save_port_entry({"port": other, "name": "新口", "members": ["a"]})
                self.assertGreater(busy.call_count, 0)

    def test_zone_sync_and_preview_skip_a_port_occupied_on_the_host(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("JP-a",), delays={"JP-a": 100})
            # 占住窗口里的第一个口，把下一个口让给分配器：这样验的还是「低往高找、
            # 跳过被外人占着的那个」，但不依赖 20000 这两个具体数字。
            with portpool.hold_pair("0.0.0.0", listen=1) as (_held, busy, next_sock, next_port):
                next_sock.close()
                p.port_range = (busy, next_port)
                preview = p.preview_country_zones()
                res = p.sync_country_zones()
                self.assertTrue(res["ok"], res.get("error"))
                self.assertNotEqual(res["ports"]["JP"], busy, "被外人占着的口不许分给国家")
                self.assertEqual(res["ports"], {"JP": next_port})
                self.assertEqual(preview["ports"], res["ports"], "预览与同步必须是同一批端口")
                self.assertEqual([e["port"] for e in p.port_entries], [next_port])
                self.assertEqual(p.settings["country_bindings"], {"JP": next_port})
                # 再同步一次不该无谓换口（端口被我们自己的条目占着，属于「我们的」）
                again = p.sync_country_zones()
                self.assertEqual(again["ports"], {"JP": next_port})

    def test_zone_binding_moves_off_an_occupied_port(self):
        # 绑定口是「上次定的」，不是「我们的 listener 正在听的」：被别人占了就得换口，
        # 并把新口写回绑定表，否则下一轮还会回到那个口。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("JP-a",), delays={"JP-a": 100})
            with self._occupied() as busy:
                p.settings["country_bindings"] = {"JP": busy}
                res = p.sync_country_zones()
            self.assertTrue(res["ok"], res.get("error"))
            self.assertNotEqual(res["ports"]["JP"], busy)
            self.assertEqual(p.settings["country_bindings"], {"JP": res["ports"]["JP"]})
            self.assertEqual([e["port"] for e in p.port_entries], [res["ports"]["JP"]])

    # ── 第三道门：内核跑起来之后，那个口上到底是**谁**在应答 ──────────────────
    # item 61 管「开之前查占用」、item 63 管「停用→启用查占用」，但还有一个窗口：
    # 内核 start / 重建 listener 的那几秒口是空的，外人可以占走；内核 bind 失败只写
    # 一行日志、回 204，于是条目在面板上一直是绿的。光判「有没有人在听」不够——
    # 别人的服务正在听才是最难发现的形态（NAS 上 21063 被 Home Assistant 占着），
    # 所以问一句 SOCKS5：本池 mixed listener 会回 05 00 / 05 02。

    def _view_with_ctrl(self, p, proxies=None, core_up=True):
        class Ctrl:
            def proxies(self_inner):
                if not core_up:
                    raise m.ControllerError("内核不在")
                return proxies if proxies is not None else {"POOL-20001": {"type": "LoadBalance", "now": ""}}
        p.runtime_ok = True
        p.ctrl = Ctrl()

    @staticmethod
    @contextlib.contextmanager
    def _socks_listener(port=None):
        """冒充别人的服务：接得上、但对 SOCKS5 问候回一段不知道是什么的字节。"""
        with portpool.hold("0.0.0.0", port) as (srv, bound):
            srv.settimeout(0.2)
            stop = threading.Event()

            def serve():
                while not stop.is_set():
                    try:
                        conn, _ = srv.accept()
                    except (socket.timeout, OSError):
                        continue
                    try:
                        conn.recv(16)
                        conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    except OSError:
                        pass
                    finally:
                        conn.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield bound
            finally:
                stop.set()
                srv.close()
                thread.join(timeout=2)

    def test_listener_answer_tells_ours_from_foreign_and_nobody(self):
        # 真起一个「别人的服务」：对 SOCKS5 问候回 HTTP 400 → foreign
        with self._socks_listener() as port:
            self.assertEqual(m.listener_answer(port), m.LISTENER_FOREIGN)
        # 关掉之后没人听 → none
        self.assertEqual(m.listener_answer(port), m.LISTENER_NONE)

    def test_view_flags_a_listener_that_was_never_created(self):
        with tempfile.TemporaryDirectory() as d:
            port = portpool.free_port()
            p = self._pool(d, nodes=("a",))
            _save_entry(p, {"port": port, "name": "空口", "members": ["a"]})
            self._view_with_ctrl(
                p, proxies={m.POOL_PREFIX + str(port): {"type": "LoadBalance", "now": ""}})
            view = p.port_entries_view()["entries"][0]
            self.assertEqual(view["listener_state"], m.LISTENER_NONE,
                             msg=_port_was_stolen_note(port))
            self.assertIn("没有任何进程在监听", view["bind_note"],
                          msg=_port_was_stolen_note(port))
            self.assertIn("listen err", view["bind_note"], "要指路到日志里的那一行")
            # listener_ok 仍然按「内核收下了配置」算——两个口径故意分开
            self.assertTrue(view["listener_ok"])

    def test_view_flags_a_port_taken_by_someone_else(self):
        # 这条才是最难发现的：端口上有人应答，但那个人不是本池内核。
        with tempfile.TemporaryDirectory() as d:
            with self._socks_listener() as port:
                p = self._reload_pool(d, [{"port": port, "name": "被占", "members": ["a"]}])
                self._view_with_ctrl(
                    p, proxies={m.POOL_PREFIX + str(port): {"type": "LoadBalance", "now": ""}})
                view = p.port_entries_view()["entries"][0]
            self.assertEqual(view["listener_state"], m.LISTENER_FOREIGN)
            self.assertIn("别人的服务", view["bind_note"])
            self.assertIn("不是本池的出口", view["bind_note"])

    # ---- 第四道门：连「测通」也要先说清这个口上是谁 ----
    # 面板绿着只是第四层证据的一部分：用户看到故障徽标后按的第一个按钮就是「测通」，
    # 而测通以前会往别人的服务上发一次 CONNECT，把对方的 400 报成「这条链不通」。

    def test_probe_does_not_send_a_request_to_a_foreign_service(self):
        with tempfile.TemporaryDirectory() as d:
            def no_request(*a, **kw):
                raise AssertionError("端口上是别人的服务，不该再往它身上发 CONNECT")

            with self._socks_listener() as port, \
                 unittest.mock.patch.object(m.urllib.request, "build_opener", no_request):
                p = self._reload_pool(d, [{"port": port, "name": "被占", "members": ["a"]}])
                res = p.probe_port_entry(port)
            self.assertFalse(res["ok"])
            self.assertEqual(res["listener_state"], m.LISTENER_FOREIGN)
            self.assertIn("别人的服务", res["error"])
            self.assertIn("不是本池的出口", res["error"])
            # 同一条证据要进「最近一次测通」：chain 条目的第三态与 warn_reason 都读它。
            self.assertIn("别人的服务", p._probe_of(port)["error"])

    def test_probe_says_nobody_listens_instead_of_a_url_error(self):
        with tempfile.TemporaryDirectory() as d:
            port = portpool.free_port()
            p = self._pool(d, nodes=("a",))
            _save_entry(p, {"port": port, "name": "空口", "members": ["a"]})
            res = p.probe_port_entry(port)   # 这个口上真没人听
            self.assertFalse(res["ok"])
            self.assertEqual(res["listener_state"], m.LISTENER_NONE,
                             msg=_port_was_stolen_note(port))
            self.assertIn("没有任何进程在监听", res["error"],
                          msg=_port_was_stolen_note(port))
            self.assertIn("listen err", res["error"], "要指路到日志里的那一行")
            self.assertNotIn("URLError", res["error"], "别把「listener 没建成」说成链的问题")

    def test_probe_still_runs_when_the_answer_is_unclear(self):
        # unknown 是「判不了」，不是故障：照旧真打一次，别拿它拦掉一次正常的测通。
        with tempfile.TemporaryDirectory() as d:
            port = portpool.free_port()
            p = self._pool(d, nodes=("a",))
            _save_entry(p, {"port": port, "name": "x", "members": ["a"]})
            sink = {}

            class _Resp:
                def __enter__(self_inner):
                    return self_inner

                def __exit__(self_inner, *a):
                    return False

                def read(self_inner):
                    return b"203.0.113.7"

            class _Opener:
                def open(self_inner, req, timeout=None):
                    return _Resp()

            def build(*handlers):
                for h in handlers:
                    if getattr(h, "proxies", None):
                        sink.update(h.proxies)
                return _Opener()

            with unittest.mock.patch.object(m, "listener_answer", return_value=m.LISTENER_UNKNOWN), \
                 unittest.mock.patch.object(m.urllib.request, "build_opener", build):
                res = p.probe_port_entry(port)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["listener_state"], m.LISTENER_UNKNOWN)
            self.assertEqual(sink["https"], "http://127.0.0.1:%d" % port)

    def test_probe_failure_is_reported_as_the_port_not_the_chain(self):
        # 链式条目：端口被别人占着时，第三态要按「端口上是谁在应答」说，
        # 而不是甩一句 Tunnel connection failed 让人去换中转节点。
        with tempfile.TemporaryDirectory() as d:
            with self._socks_listener() as port:
                p = self._reload_pool(d, [{"port": port, "name": "链", "mode": "chain",
                                           "members": ["a"], "via": "b"}])
                self._view_with_ctrl(
                    p, proxies={m.POOL_PREFIX + str(port): {"type": "LoadBalance", "now": ""}})
                res = p.probe_port_entry(port)
                view = p.port_entries_view()["entries"][0]
            self.assertFalse(res["ok"])
            self.assertEqual(view["state"], "dead")
            self.assertIn("别人的服务", view["warn_reason"])
            self.assertNotIn("Tunnel connection failed", view["warn_reason"])

    def test_probe_budget_keeps_the_view_fast(self):
        # 分区多起来（一个国家一条）时，13 条「接得上却不回话」的口能把面板拖 6 秒。
        # 预算用完就停：剩下的条目留 None（面板按「没查」渲染），下一轮再轮到它们。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a",))
            ports = portpool.free_ports(5)
            for port in ports:
                _save_entry(p, {"port": port, "name": "x", "members": ["a"]})
            self._view_with_ctrl(p)
            probed = []

            def slow(port, timeout=0.5):
                probed.append(port)
                time.sleep(0.2)
                return m.LISTENER_OK

            with unittest.mock.patch.object(m, "listener_answer", side_effect=slow), \
                 unittest.mock.patch.object(m, "LISTEN_PROBE_BUDGET_S", 0.3):
                view = p.port_entries_view()
            self.assertLess(len(probed), 5, "预算用完就不该继续探：%r" % (probed,))
            self.assertEqual(len(view["entries"]), 5, "没探的条目照样要出现在列表里")
            self.assertTrue(any(e["listener_state"] is None for e in view["entries"]),
                            "超预算的条目要留 None")

    def test_listener_state_is_null_when_the_core_does_not_answer(self):
        # 内核没应答时 listener 天然都不在，这时报「没在监听」等于把「内核挂了」
        # 这条已经有的信息再说一遍：留 None，面板自己降级。
        with tempfile.TemporaryDirectory() as d:
            port = portpool.free_port()
            p = self._pool(d, nodes=("a",))
            _save_entry(p, {"port": port, "name": "x", "members": ["a"]})
            self._view_with_ctrl(p, core_up=False)
            view = p.port_entries_view()["entries"][0]
            self.assertIsNone(view["listener_state"])
            self.assertEqual(view["bind_note"], "")
            self.assertFalse(view["listener_ok"])

    def test_disabled_entry_is_not_probed(self):
        # 停用条目的口本来就该是空的：探了必然报 none，等于给每条停用条目挂个故障。
        with tempfile.TemporaryDirectory() as d:
            port = portpool.free_port()
            p = self._pool(d, nodes=("a",))
            _save_entry(p, {"port": port, "name": "x", "members": ["a"]})
            p.toggle_port_entry(port, False)
            self._view_with_ctrl(p)
            view = p.port_entries_view()["entries"][0]
            self.assertIsNone(view["listener_state"])
            self.assertEqual(view["bind_note"], "")

    def test_skipped_entry_is_not_probed_even_if_the_port_is_free(self):
        # 成员全没了（这一轮根本没生成 listener）时原因归 skip_reason，
        # 别再叠一句「端口没人在听」。
        with tempfile.TemporaryDirectory() as d:
            port = portpool.free_port()
            p = self._pool(d, nodes=("a",))
            _save_entry(p, {"port": port, "name": "x", "members": ["a"]})
            p.node_list = ["b"]       # 成员节点被删掉了（不在名单里）
            p.disabled_nodes = set()
            self._view_with_ctrl(p)
            view = p.port_entries_view()["entries"][0]
            self.assertFalse(view["listener_ok"])
            self.assertTrue(view["skip_reason"], "没生成要由 skip_reason 说")
            self.assertIsNone(view["listener_state"])

    def test_occupancy_is_checked_per_candidate_not_by_sweeping_the_range(self):
        # 每次 reload / 每轮自动测速都全范围扫 1000 个口是不可接受的：只查候选的那几个。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("JP-a",), delays={"JP-a": 100})
            calls = []

            def fake_busy(port):
                calls.append(port)
                return port == 20000

            with unittest.mock.patch.object(m, "host_port_busy", side_effect=fake_busy):
                res = p.sync_country_zones()
            self.assertEqual(res["ports"], {"JP": 20001})
            self.assertEqual(calls, [20000, 20001], "只该查被问到的候选口，不做全范围扫描")

    # ── 第五道门：分区表也得说「这个口上是谁在应答」 ──────────────────────────
    # 条目表按 listener_state 画了故障徽标，但同一份故障在国家分区表里还是正常一行
    # （zones_view 的 active 只代表「条目在、启用着、有成员」）。两处画的是同一批口，
    # 证据也必须只有一份：port_entries_view 把探到的结果传进 zones_view，别各探一次。

    def _auto_zone_pool(self, d):
        p = self._pool(d, nodes=("JP-a",), delays={"JP-a": 100})
        # 让生产代码只在本进程的窗口里分配，两个门禁进程不会盯上同一个口。
        p.port_range = portpool.process_range(20)
        res = p.sync_country_zones()
        self.assertTrue(res["ok"], res.get("error"))
        port = res["ports"]["JP"]
        self._view_with_ctrl(p, proxies={m.POOL_PREFIX + str(port): {"type": "LoadBalance", "now": ""}})
        return p, port

    def test_zone_rows_carry_the_listener_evidence_from_the_entries_view(self):
        with tempfile.TemporaryDirectory() as d:
            p, port = self._auto_zone_pool(d)
            with self._socks_listener(port):
                view = p.port_entries_view()
            entry = [e for e in view["entries"] if e["port"] == port][0]
            zone = [z for z in view["zones"] if z["code"] == "JP"][0]
            self.assertEqual(entry["listener_state"], m.LISTENER_FOREIGN)
            self.assertEqual(zone["listener_state"], m.LISTENER_FOREIGN,
                             "分区表要带同一份 listener 证据，不许只有条目表说真话")
            self.assertEqual(zone["listen_note"], entry["bind_note"], "两处要说同一句话")
            self.assertIn("别人的服务", zone["listen_note"])
            self.assertIn("不是本池的出口", zone["listen_note"])

    def test_zones_view_alone_does_not_probe_the_ports(self):
        # 单独调 GET /api/v1/zones 时没有这份证据：字段留 None、也不额外探测
        # （探了就是同一个口一轮两次握手，两处结果还可能不一样）。
        with tempfile.TemporaryDirectory() as d:
            p, _port = self._auto_zone_pool(d)

            def boom(*a, **kw):
                raise AssertionError("zones_view 不该自己去探端口")

            with unittest.mock.patch.object(m, "listener_answer", boom):
                rows = p.zones_view()["zones"]
            row = [z for z in rows if z["code"] == "JP"][0]
            self.assertIsNone(row["listener_state"])
            self.assertEqual(row["listen_note"], "")
            self.assertTrue(row["active"], "active 只说「条目在、启用着、有成员」，不是「这个口通」")

    def test_the_panel_payload_probes_each_port_once(self):
        with tempfile.TemporaryDirectory() as d:
            p, port = self._auto_zone_pool(d)
            probed = []

            def ok(p_port, timeout=0.5):
                probed.append(p_port)
                return m.LISTENER_OK

            with unittest.mock.patch.object(m, "listener_answer", side_effect=ok):
                view = p.port_entries_view()
            self.assertEqual(probed, [port], "每个口一轮只探一次：分区表的证据从条目表顺过来")
            zone = [z for z in view["zones"] if z["code"] == "JP"][0]
            self.assertEqual(zone["listener_state"], m.LISTENER_OK)
            self.assertEqual(zone["listen_note"], "", "本池应答时没什么好说的")

    def test_a_zone_without_an_entry_has_no_listener_evidence(self):
        # 开关关着（或还没同步）时表里照样有预算行：没有条目就没有 listener，
        # 这时 listener_state 留 None，别凭空报「没人听」。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("JP-a",), delays={"JP-a": 100})
            self._view_with_ctrl(p)
            view = p.port_entries_view()
            zone = [z for z in view["zones"] if z["code"] == "JP"][0]
            self.assertEqual(zone["port"], 0)
            self.assertIsNone(zone["listener_state"])
            self.assertEqual(zone["listen_note"], "")

    # ── 第五道门：重载之后，回执自己去看一眼「这个口上是谁在应答」 ──────────────
    # 前四道门都在「用户去看的时候」说真话；可是 reload 才是那个拆掉重建全部 listener
    # 的操作（内核重启、改条目、导订阅、恢复历史、分区同步都走它），而它的回执只报配置
    # 层面的数目：「重载成功：3 个端口条目」在一条 listener 没建成时照样说出口。重载
    # 那一刻恰恰又是最可能 bind 失败的时刻——口就是在这几秒里被别人抢走的。

    @staticmethod
    @contextlib.contextmanager
    def _our_listener(port=None):
        """冒充本池的 mixed listener：对 SOCKS5 问候回 05 00（免认证）。"""
        with portpool.hold("0.0.0.0", port) as (srv, bound):
            srv.settimeout(0.2)
            stop = threading.Event()

            def serve():
                while not stop.is_set():
                    try:
                        conn, _ = srv.accept()
                    except (socket.timeout, OSError):
                        continue
                    try:
                        conn.recv(16)
                        conn.sendall(b"\x05\x00")
                    except OSError:
                        pass
                    finally:
                        conn.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield bound
            finally:
                stop.set()
                srv.close()
                thread.join(timeout=2)

    def _reload_pool(self, d, entries, nodes=("a", "b")):
        """能真跑完一次 reload() 的 pool：假控制口 + 一份只有 a/b 的 source.yaml。

        条目走 _normalize_entry（写盘再读），否则缺字段的裸 dict 不是真实形态。
        """
        import yaml
        p = self._pool(d, nodes=nodes)
        p.source_path = os.path.join(d, "source.yaml")
        p.runtime_path = os.path.join(d, "config.yaml")
        p.bin_path = os.path.join(d, "mihomo")  # 控制口活着时 ensure_running 不会用到它
        p.logs = []
        p.log = p.logs.append
        p._ensure_autotest = lambda: None  # 别让测速线程在用例里跑起来
        with open(p.source_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump({
                "proxies": [{"name": n, "type": "ss", "server": "1.1.1.1", "port": 443}
                            for n in nodes],
                "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": list(nodes)}],
            }, fh)
        with open(p._entries_path, "w", encoding="utf-8") as fh:
            json.dump({"entries": list(entries)}, fh)
        p.port_entries = p._load_port_entries()

        class Ctrl:
            def __init__(self):
                self.loaded = []

            def version(self):
                return {"version": "1.19.33"}

            def load_config(self, path):
                self.loaded.append(path)

            def nodes(self):
                return {n: {"type": "ss"} for n in nodes}

            def proxies(self):
                return {}

        p.ctrl = Ctrl()
        return p

    def test_reload_reports_who_answers_each_generated_port(self):
        with tempfile.TemporaryDirectory() as d:
            with self._our_listener() as own_port:
                none_port = portpool.free_port()
                p = self._reload_pool(d, [
                    {"port": own_port, "name": "本池在听", "members": ["a"]},
                    {"port": none_port, "name": "没人听", "members": ["a"]},
                ])
                res = p.reload()
            by_port = {item["port"]: item for item in res["listeners"]}
            self.assertEqual(by_port[own_port]["state"], m.LISTENER_OK)
            self.assertEqual(by_port[own_port]["note"], "", "本池应答时没什么好说的")
            self.assertEqual(by_port[none_port]["state"], m.LISTENER_NONE,
                             msg=_port_was_stolen_note(none_port))
            self.assertIn("没有任何进程在监听", by_port[none_port]["note"],
                          msg=_port_was_stolen_note(none_port))
            # listener_problems 只圈确凿的故障，且是回执里的独立字段（面板直接拿它标红）
            self.assertEqual([x["port"] for x in res["listener_problems"]], [none_port],
                             msg=_port_was_stolen_note(none_port))
            self.assertEqual(res["port_entries"], 2, "配置层面照样两条都生成了")
            self.assertTrue(any(str(none_port) in line for line in p.logs),
                            "日志里要留一行，事后能对上时间线")

    def test_reload_flags_a_port_taken_by_someone_else(self):
        with tempfile.TemporaryDirectory() as d:
            with self._socks_listener() as port:
                p = self._reload_pool(d, [{"port": port, "name": "被别人占", "members": ["a"]}])
                res = p.reload()
            item = res["listeners"][0]
            self.assertEqual(item["state"], m.LISTENER_FOREIGN)
            self.assertIn("别人的服务", item["note"])
            self.assertEqual([x["port"] for x in res["listener_problems"]], [port])

    def test_reload_only_asks_ports_it_actually_generated(self):
        # 停用的、越界的都不会建成 listener：去问它们等于给自己造一条没来由的故障。
        with tempfile.TemporaryDirectory() as d:
            with self._our_listener() as ok_port:
                disabled_port = portpool.free_port()
                p = self._reload_pool(d, [
                    {"port": disabled_port, "name": "停用", "members": ["a"], "enabled": False},
                    {"port": 20999, "name": "越界", "members": ["a"]},
                    {"port": ok_port, "name": "正常", "members": ["a"]},
                ])
                p.port_range = (20000, 20998)  # 让 20999 越界（模拟改小范围后的旧条目）
                res = p.reload()
            self.assertEqual([item["port"] for item in res["listeners"]], [ok_port])
            self.assertEqual(res["listener_problems"], [],
                             "停用 / 越界的口没建 listener，不该被报成故障")
            self.assertEqual({x["port"] for x in res["skipped_entries"]}, {disabled_port, 20999})

    def test_reload_probe_runs_outside_the_lock(self):
        # 握手是网络 I/O：占着 _lock 会让「重载」这两秒把测速 / 建条目 / 另一个请求一起堵住。
        with tempfile.TemporaryDirectory() as d:
            p = self._reload_pool(d, [{"port": 20006, "name": "慢口", "members": ["a"]}])
            started = threading.Event()

            def slow(port, timeout=0.5):
                started.set()
                time.sleep(0.3)
                return m.LISTENER_OK

            out = {}

            def run():
                with unittest.mock.patch.object(m, "listener_answer", side_effect=slow):
                    out["res"] = p.reload()

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            self.assertTrue(started.wait(5), "探测要真的开始")
            got = p._lock.acquire(blocking=False)
            try:
                self.assertTrue(got, "探测期间 _lock 必须是空的（锁外做握手）")
            finally:
                if got:
                    p._lock.release()
            thread.join(timeout=10)
            self.assertEqual(out["res"]["listeners"][0]["state"], m.LISTENER_OK)

    def test_reload_does_not_fail_when_the_probe_blows_up(self):
        # 探测是给「重载成功」加的证，不是它的前置条件：探不出来就记「没查」。
        with tempfile.TemporaryDirectory() as d:
            p = self._reload_pool(d, [{"port": 20007, "name": "x", "members": ["a"]}])

            def boom(port, timeout=0.5):
                raise OSError("socket 炸了")

            with unittest.mock.patch.object(m, "listener_answer", side_effect=boom):
                res = p.reload()
            self.assertEqual(res["port_entries"], 1, "重载本身照样成功")
            self.assertIsNone(res["listeners"][0]["state"])
            self.assertEqual(res["listeners"][0]["note"], "")
            self.assertEqual(res["listener_problems"], [], "没查到不等于故障，别报警")

    def test_reload_retries_before_calling_a_port_dead(self):
        # 内核拆了重建 listener：落盘回执之后到真正 bind 完有一小段窗口，第一次问不到
        # 很正常。把它报成「没人听」会让人去查一个不存在的故障。
        with tempfile.TemporaryDirectory() as d:
            p = self._reload_pool(d, [{"port": 20008, "name": "慢一拍", "members": ["a"]}])
            calls = []

            def flaky(port, timeout=0.5):
                calls.append(port)
                return m.LISTENER_NONE if len(calls) < 2 else m.LISTENER_OK

            with unittest.mock.patch.object(m, "listener_answer", side_effect=flaky):
                res = p.reload()
            self.assertEqual(len(calls), 2, "第一次问不准要再问一次")
            self.assertEqual(res["listeners"][0]["state"], m.LISTENER_OK)
            self.assertEqual(res["listener_problems"], [])

            # 一直不准就照实报，但只问 LISTEN_SETTLE_TRIES 次，不无限重试
            calls.clear()

            def always_none(port, timeout=0.5):
                calls.append(port)
                return m.LISTENER_NONE

            with unittest.mock.patch.object(m, "listener_answer", side_effect=always_none):
                res = p.reload()
            self.assertEqual(len(calls), m.LISTEN_SETTLE_TRIES)
            self.assertEqual([x["port"] for x in res["listener_problems"]], [20008])

    def test_an_unprobed_port_is_null_not_healthy(self):
        # 预算用完剩下的口 = 没查：state 留 None，note 空。读成「健康」就是又一句假话。
        with tempfile.TemporaryDirectory() as d:
            p = self._reload_pool(d, [{"port": 20009, "name": "x", "members": ["a"]}])
            rows = p._listeners_report([20009, 20010], budget=0)
            self.assertEqual([r["state"] for r in rows], [None, None])
            self.assertEqual([r["note"] for r in rows], ["", ""])
            self.assertEqual(
                [x for x in rows if x["state"] in (m.LISTENER_FOREIGN, m.LISTENER_NONE)], [])


class TestListenersSweep(unittest.TestCase):
    """给程序的那扇门（`GET /api/v1/listeners`）：一次问全「这个口上是谁在应答」。

    前面那些轮修的都是**眼睛看得见的**地方（条目表、分区表、概览卡、「连接」对话框、
    重载 toast），加上程序会用的两个动作（pick、测通）。但一个只关心健康状况的调用方
    ——上线核对脚本、监控、自动化——仍然没有地方问：`status` 只报 `port_entries: 3`，
    `/health` 只报进程活没活，两个都答不出「这三个口里有一个其实由别人的服务在应答」。
    它以前只能去 curl 那张给眼睛看的大表（要算组状态、成员、凭据、分区）。

    这里钉住这条入口的四件事：证据是真的（真 socket）、没查的不冒充健康、没生成的
    条目说得清为什么、握手不在锁里。
    """

    # 借用端口占用那组用例的脚手架（同一个 `_pool` / `_reload_pool`），不重写一套。
    _pool = TestPortOccupancy._pool
    _reload_pool = TestPortOccupancy._reload_pool

    @staticmethod
    @contextlib.contextmanager
    def _answering(reply, port=None):
        """在端口池挑的口上冒充应答者（真 socket，真回一句话）。"""
        with portpool.hold("0.0.0.0", port) as (srv, bound):
            srv.settimeout(0.2)
            stop = threading.Event()

            def serve():
                while not stop.is_set():
                    try:
                        conn, _ = srv.accept()
                    except (socket.timeout, OSError):
                        continue
                    try:
                        conn.recv(16)
                        conn.sendall(reply)
                    except OSError:
                        pass
                    finally:
                        conn.close()

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield bound
            finally:
                stop.set()
                srv.close()
                thread.join(timeout=2)

    def test_our_own_listener_is_ok_and_someone_elses_is_a_problem(self):
        # 一对真 socket 走同一条判据：回 05 00 的是本池内核，回 HTTP 400 的是别人。
        with tempfile.TemporaryDirectory() as d:
            with self._answering(b"\x05\x00") as own_port, \
                 self._answering(b"HTTP/1.1 400 Bad Request\r\n\r\n") as foreign_port:
                none_port = portpool.free_port()
                p = self._reload_pool(d, [
                    {"port": own_port, "name": "自己的口", "members": ["a"]},
                    {"port": foreign_port, "name": "别人的口", "members": ["a"]},
                    {"port": none_port, "name": "空口", "members": ["a"]},
                ])
                p.runtime_ok = True
                res = p.listeners_view()
            states = {row["port"]: row["state"] for row in res["listeners"]}
            self.assertEqual(states[own_port], m.LISTENER_OK)
            self.assertEqual(states[foreign_port], m.LISTENER_FOREIGN)
            self.assertEqual(states[none_port], m.LISTENER_NONE,
                             msg=_port_was_stolen_note(none_port))
            self.assertEqual(len(res["problems"]), 2, "problems 只圈确凿故障，ok 不算")
            problems_by_port = {row["port"]: row for row in res["problems"]}
            self.assertEqual(set(problems_by_port), {foreign_port, none_port},
                             "problems 的端口集合要正好是别人的口和空口，ok 不算")
            foreign_row = problems_by_port[foreign_port]
            self.assertEqual(foreign_row["state"], m.LISTENER_FOREIGN)
            self.assertIn("别人的服务", foreign_row["note"])
            none_row = problems_by_port[none_port]
            self.assertEqual(none_row["state"], m.LISTENER_NONE,
                             msg=_port_was_stolen_note(none_port))
            self.assertIn("没有任何进程在监听", none_row["note"],
                          msg=_port_was_stolen_note(none_port))
            self.assertEqual(res["unchecked"], [])
            self.assertEqual(res["count"], 3)

    def test_a_port_it_could_not_check_is_unchecked_not_healthy(self):
        # 预算完不成 = 没查。让它冒充「已核对」就是这一族问题最初的样子。
        with tempfile.TemporaryDirectory() as d:
            # _entry_plan 按端口升序探；free_ports 的返回受 checkout 路径哈希影响，
            # 不保证升序，先排序再命名「先查 / 后来没预算」才稳定。
            checked, unchecked = sorted(portpool.free_ports(2))
            p = self._reload_pool(d, [{"port": checked, "name": "a", "members": ["a"]},
                                      {"port": unchecked, "name": "b", "members": ["a"]}])

            p.runtime_ok = True

            def slow(port, timeout=0.5):
                time.sleep(0.6)  # 一个「接得上却不回话」的口就是这个量级
                return m.LISTENER_OK

            with unittest.mock.patch.object(m, "listener_answer", side_effect=slow):
                res = p.listeners_view(budget=0.5)
            self.assertEqual([row["state"] for row in res["listeners"]],
                             [m.LISTENER_OK, None])
            self.assertEqual(res["unchecked"], [unchecked])
            self.assertEqual(res["problems"], [], "没查不是故障——不许拿它报警")

    def test_unknown_is_neither_confirmed_nor_unchecked(self):
        # item 138：unknown（连上不回话）既不在 problems 里、也不在 unchecked 里，
        # 于是 `count - problems - unchecked` 把一个根本没判出来的口算成了
        # 「本池在应答」——机器读这条回执，读出来是「全绿」。
        # 回执现在自己给两个口径：listener_ok 只数 ok，listener_unknown 是判不了的口。
        with tempfile.TemporaryDirectory() as d:
            own = self._answering(b"\x05\x00")          # 真 SOCKS5 应答：本池在应答
            mute = self._answering(b"")                 # 连上不回话：判不了
            with own as ok_port, mute as unknown_port:
                none_port = portpool.free_port()
                p = self._reload_pool(d, [
                    {"port": ok_port, "name": "确认", "members": ["a"]},
                    {"port": unknown_port, "name": "判不了", "members": ["a"]},
                    {"port": none_port, "name": "没人听", "members": ["a"]},
                ])
                p.runtime_ok = True
                res = p.listeners_view()
            states = {row["port"]: row["state"] for row in res["listeners"]}
            self.assertEqual(states[ok_port], m.LISTENER_OK)
            self.assertEqual(states[unknown_port], m.LISTENER_UNKNOWN)
            self.assertEqual(states[none_port], m.LISTENER_NONE,
                             msg=_port_was_stolen_note(none_port))
            self.assertEqual(res["listener_ok"], 1, "只数 state == ok 的口")
            self.assertEqual(res["listener_unknown"], [unknown_port],
                             "判不了的口要自己列出来，没有就是 []")
            self.assertEqual([row["port"] for row in res["problems"]], [none_port],
                             "problems 只圈确凿故障：unknown 不在里面")
            self.assertEqual(res["unchecked"], [], "unknown 不是「这一轮没查」")
            # 这条正是调用方会踩的算式：三个聚合数之间不许互相顶替。
            self.assertNotEqual(
                res["count"] - len(res["problems"]) - len(res["unchecked"]),
                res["listener_ok"],
                "count - problems - unchecked 里混着 unknown，不许当确认口数")

    def test_entries_that_were_never_generated_say_why(self):
        # 没生成的口不该出现在 listeners 里（去了会报 none，等于假故障），
        # 但也不能就这样消失：调用方要能分清「没生成」和「生成坏了」。
        with tempfile.TemporaryDirectory() as d:
            disabled, not_generated = portpool.free_ports(2)
            p = self._reload_pool(d, [
                {"port": disabled, "name": "停用", "members": ["a"], "enabled": False},
                {"port": not_generated, "name": "落点没了", "members": ["没这个节点"]},
            ])
            res = p.listeners_view()
            self.assertEqual(res["listeners"], [], "一条都没生成，就一条都不探")
            self.assertEqual(res["problems"], [], "没生成不是端口故障")
            kinds = {row["port"]: row["kind"] for row in res["skipped"]}
            self.assertEqual(kinds[disabled], "disabled")
            self.assertEqual(kinds[not_generated], "not_generated")
            reasons = {row["port"]: row["reason"] for row in res["skipped"]}
            self.assertEqual(reasons[disabled], "已停用")
            self.assertIn("成员都被禁用或不可用", reasons[not_generated])

    def test_the_sweep_does_not_hold_the_lock(self):
        # 握手是网络 I/O：占着 _lock 会挡住 reload / 测速 / 建条目（与 pick 同一条理由）。
        with tempfile.TemporaryDirectory() as d:
            p = self._reload_pool(d, [{"port": portpool.free_port(), "name": "x",
                                       "members": ["a"]}])
            real = p._listeners_report
            seen = {}

            def spy(ports, budget=None):
                got = []

                def grab():
                    got.append(p._lock.acquire(timeout=0.5))
                    if got[-1]:
                        p._lock.release()

                thread = threading.Thread(target=grab)
                thread.start()
                thread.join()
                seen["free"] = bool(got and got[0])
                return real(ports, budget)

            p.runtime_ok = True
            p._listeners_report = spy
            p.listeners_view()
            self.assertTrue(seen.get("free"), "探测必须在锁外做：另一个线程要抢得到锁")

    def test_the_sweep_is_read_only(self):
        # 监控会一直调它：它绝对不能落盘、改条目或顺手重载一次。
        with tempfile.TemporaryDirectory() as d:
            p = self._reload_pool(d, [{"port": portpool.free_port(), "name": "x",
                                       "members": ["a"]}])
            with open(p._entries_path, "r", encoding="utf-8") as fh:
                before = fh.read()
            entries_before = [dict(e) for e in p.port_entries]
            p.runtime_ok = True
            p.reload = lambda *a, **k: self.fail("listeners_view 不该触发 reload")
            p.listeners_view()
            with open(p._entries_path, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), before)
            self.assertEqual(p.port_entries, entries_before)

    def test_a_dead_core_means_unchecked_not_broken(self):
        # 内核不在时每个口都会答「没人听」：照实报就是「三条 listener 全坏了」，
        # 而真正的故障是内核没起来（status 的 core_alive / /health 已经在说）。
        # 这条入口只许说「没查」，并且要说清为什么没查。
        with tempfile.TemporaryDirectory() as d:
            port = portpool.free_port()
            p = self._reload_pool(d, [{"port": port, "name": "x", "members": ["a"]}])
            p.runtime_ok = True

            class Dead:
                def version(self, timeout=1.5):
                    raise m.ControllerError("内核不在")

            p.ctrl = Dead()
            res = p.listeners_view()
            self.assertFalse(res["core_up"])
            self.assertEqual([row["state"] for row in res["listeners"]], [None])
            self.assertEqual(res["unchecked"], [port])
            # 一个口都没问，就没有「确认口数」可言：None，不是 0（0 读起来是
            # 「问过了，一个都不是本池在应答」——那是另一句话）。
            self.assertIsNone(res["listener_ok"])
            self.assertEqual(res["listener_unknown"], [])
            self.assertEqual(res["problems"], [], "内核没起来不该被报成端口故障")

    def test_budget_is_clamped_and_echoed(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._reload_pool(d, [])
            p.runtime_ok = True
            p._listeners_report = lambda ports, budget=None: []
            self.assertEqual(p.listeners_view()["budget_s"], m.LISTEN_PROBE_BUDGET_S)
            self.assertEqual(p.listeners_view("3")["budget_s"], 3.0)
            self.assertEqual(p.listeners_view(99)["budget_s"], m.LISTEN_SWEEP_MAX_S,
                             "一个 GET 不能凭参数把线程挂几分钟：越界夹紧")
            self.assertEqual(p.listeners_view(0.01)["budget_s"], m.LISTEN_SWEEP_MIN_S)
            with self.assertRaises(ValueError) as ctx:
                p.listeners_view("abc")
            self.assertIn("budget", str(ctx.exception))
            self.assertEqual(p.listeners_view("")["budget_s"], m.LISTEN_PROBE_BUDGET_S)


class TestAutoTestMetric(unittest.TestCase):
    """自动测速的两个口径：measured（测出数值）≠ usable（未停用且 ≤ 门限）。

    item 50 的线上事故：`_auto_loop` 把「这一轮拿到延迟数字的节点数」写进 status 的
    ok，面板照着渲染成「64/301 可用」，而真正 ≤ max_ms(500) 的只有 2 个 —— 差 32 倍。
    这里钉住三件事：两个数分开算、status 两个都发、日志措辞不再把 measured 说成 ok。
    """

    MAX_MS = 500

    def _pool(self, delays, names=None, disabled=()):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["auto_test_s"] = 300
        p.settings["max_ms"] = self.MAX_MS
        p.node_list = list(names if names is not None else delays)
        p.disabled_nodes = set(disabled)
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.controller_addr = "127.0.0.1:9090"
        p.port_entries = []
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = dict(delays)
        p.node_quality = {}
        p.node_types = {}
        p.cache = m.DelayCache()
        for name, val in delays.items():
            if isinstance(val, int):
                p.cache.put(name, val)
            else:
                p.cache.put(name, None)
        p.runtime_ok = True
        p.proc = None
        p._auto_fail = 0
        p._next_auto = 0.0
        p._auto_thread = None
        p.logs = []
        p.log = p.logs.append
        p._lock = threading.RLock()
        p._core_lost = lambda: None
        p.ctrl = unittest.mock.Mock()
        p.ctrl.version.side_effect = m.ControllerError("内核不在")
        # 测速只看数据、不碰网络：直接把这份结果当作 refresh_delays() 的返回。
        p.refresh_delays = lambda timeout_ms=None: dict(delays)
        p._supervise = lambda: None
        return p

    @staticmethod
    def _run_one_auto_round(p):
        """跑 _auto_loop 的一轮：wait() 第一次 False 进循环，第二次 True 退出。"""
        ticks = []

        class Stop:
            def wait(self, _timeout):
                ticks.append(1)
                return len(ticks) > 1

        p._auto_stop = Stop()
        p._auto_loop()

    def test_measured_is_not_usable(self):
        # 验收钉的那个例子：200 能用（≤500）、900 测出来了但超门限、"x" 没测出数值。
        measured, usable = m.auto_test_counts({"a": 200, "b": 900, "c": "x"}, self.MAX_MS)
        self.assertEqual(3, len({"a": 200, "b": 900, "c": "x"}))
        self.assertEqual(2, measured, "measured 该是拿到数字的 2 个")
        self.assertEqual(1, usable, "usable 只算 ≤ 门限的 1 个")
        self.assertNotEqual(measured, usable)

    def test_all_timeout_is_zero_and_does_not_raise(self):
        measured, usable = m.auto_test_counts({"a": "x", "b": "x", "c": "x"}, self.MAX_MS)
        self.assertEqual((0, 0), (measured, usable))
        self.assertEqual((0, 0), m.auto_test_counts({}, self.MAX_MS), "空结果不该炸")

    def test_receipt_counts_are_the_same_rule_as_the_overview_card(self):
        """「测速完成，成功 N 个」读的是 count = len(delays)：超时也算「成功」。

        线上 301 个节点、只有 64 个测出数值时，那句话说的是「成功 301 个」。回执要
        和概览卡用同一把尺（auto_test_counts），而且这批数字是什么时候的也要能说。
        """
        p = self._pool({"a": 200, "b": 900, "c": "x"}, names=("a", "b", "c"))
        p.last_delays_ts = time.time() - 120
        got = p.last_test_counts()
        self.assertEqual(3, got["total"])
        self.assertEqual(2, got["measured"], "拿到数字的 2 个（x 不算）")
        self.assertEqual(1, got["usable"], "≤ 门限的 1 个")
        self.assertEqual(self.MAX_MS, got["max_ms"])
        # 和概览卡同一个函数算的：两处各抄一份实现迟早打脸
        self.assertEqual((got["measured"], got["usable"]),
                         m.auto_test_counts(p.last_delays, self.MAX_MS,
                                            names=p.node_list, disabled=p.disabled_nodes))
        self.assertAlmostEqual(120, got["delays_age_s"], delta=5)
        # 换订阅留下的旧名字（缓存里有、名单里没有）既不进 total 也不进 measured
        p.last_delays["gone"] = 50
        self.assertEqual(2, p.last_test_counts()["measured"])
        # 不知道这批数字是什么时候测的：给 None，绝不写 0（=「刚测的」）
        p.last_delays_ts = None
        self.assertIsNone(p.last_test_counts()["delays_age_s"])
        self.assertIsNone(p.last_test_counts()["delays_ts"])

    def test_disabled_node_is_measured_but_not_usable(self):
        measured, usable = m.auto_test_counts(
            {"on": 100, "off": 80}, self.MAX_MS, names=("on", "off"), disabled={"off"})
        self.assertEqual((2, 1), (measured, usable))

    def test_names_limit_which_nodes_are_counted(self):
        measured, usable = m.auto_test_counts(
            {"kept": 100, "gone": 100}, self.MAX_MS, names=("kept",))
        self.assertEqual((1, 1), (measured, usable))

    def test_auto_loop_publishes_both_numbers(self):
        p = self._pool({"a": 200, "b": 900, "c": "x"})
        self._run_one_auto_round(p)
        at = p.last_auto_test
        self.assertEqual(3, at["total"])
        self.assertEqual(2, at["measured"])
        self.assertEqual(1, at["usable"])
        self.assertEqual(2, at["ok"], "ok 是老字段，值等于 measured，只为兼容保留")

    def test_auto_loop_all_timeout_still_reports(self):
        p = self._pool({"a": "x", "b": "x", "c": "x"})
        self._run_one_auto_round(p)
        self.assertEqual((0, 0), (p.last_auto_test["measured"], p.last_auto_test["usable"]))
        self.assertEqual(3, p.last_auto_test["total"])
        self.assertNotIn("error", p.last_auto_test)

    def test_status_carries_usable_and_measured(self):
        # 面板读的是 /api/v1/status 的 last_auto_test，所以真的走一遍 status()。
        p = self._pool({"a": 200, "b": 900, "c": "x"})
        self._run_one_auto_round(p)
        at = p.status()["last_auto_test"]
        self.assertEqual(1, at["usable"])
        self.assertEqual(2, at["measured"])
        self.assertEqual(3, at["total"])

    def test_log_says_measured_and_usable_not_ok(self):
        p = self._pool({"a": 200, "b": 900, "c": "x"})
        self._run_one_auto_round(p)
        line = next(x for x in p.logs if x.startswith("auto-test:"))
        self.assertIn("measured 2/3", line)
        self.assertIn("usable 1/3", line)
        self.assertNotIn("ok", line, "日志别再把 measured 叫 ok：那正是被读成可用数的口径")

    def test_status_separates_cache_usable_from_measured(self):
        # 概览页「缓存」卡：cache_fresh 数的是有延迟记录的节点数（含 "x"），
        # 把它当可用数就是那张卡以前和「2/301 可用」互相打脸的原因。
        p = self._pool({"fast": 200, "slow": 900, "timeout": "x", "off": 100},
                       disabled={"off"})
        st = p.status()
        self.assertEqual(4, st["cache_fresh"], "cache_fresh 保留原义：有记录的节点数")
        self.assertEqual(3, st["cache_measured"], "measured 只数拿到数值的（\"x\" 不算）")
        self.assertEqual(1, st["cache_usable"], "usable 再叠一条：未停用且 ≤ 门限")
        self.assertNotEqual(st["cache_usable"], st["cache_fresh"])

    def test_status_cache_counts_fall_back_to_last_delays(self):
        # 重启后到第一次测速之间，缓存是空的，只能读上次落盘的 last_delays。
        # 那里面超时记的是字符串 "x"，同样不能算成有数值。
        p = self._pool({"a": 200, "b": 900, "c": "x"})
        p.cache = m.DelayCache()
        p.last_delays = {"a": 200, "b": 900, "c": "x"}
        st = p.status()
        self.assertEqual(3, st["cache_fresh"])
        self.assertEqual(2, st["cache_measured"])
        self.assertEqual(1, st["cache_usable"])

    # ── 自动测速这条路的证据（item 96）──
    #
    # 以前失败一次就把 `last_auto_test` 整份换成 {"ts","error"}：上一批成功的数、
    # 以及「上次成功是什么时候」一起被删掉，而页面上每一处「按 N 分钟前那次测速」
    # 用的正是那批数；连续失败几次、多久再试也只有 runtime/service.log 知道。
    # 现在失败进 `auto_health`，`last_auto_test` 永远是上一次**成功**的那轮。

    def test_auto_health_says_when_the_last_success_was(self):
        p = self._pool({"a": 200, "b": 900, "c": "x"})
        self._run_one_auto_round(p)
        h = p.status()["auto_health"]
        self.assertEqual(0, h["failures"])
        self.assertIsNone(h["retry_in_s"],
                          "没在失败时不许报「N 秒后重试」——那是定时测速冒充重试（0 更是「马上重试」）")
        self.assertEqual(p.last_auto_test["ts"], h["last_ok_ts"],
                         "上一次成功的时点就是那批数的时点，不在两处各算一遍")
        self.assertAlmostEqual(0, h["last_ok_age_s"], delta=5)
        self.assertTrue(h["enabled"])

    def test_a_failure_does_not_erase_the_last_good_test(self):
        p = self._pool({"a": 200, "b": 900, "c": "x"})
        self._run_one_auto_round(p)
        good = dict(p.last_auto_test)

        def boom(timeout_ms=None):
            raise m.ControllerError("control: connection refused")

        p.refresh_delays = boom
        p._next_auto = 0.0
        self._run_one_auto_round(p)
        at = p.last_auto_test
        self.assertEqual(good["ts"], at["ts"], "失败不许把上一次成功的那轮盖掉")
        self.assertNotIn("error", at, "失败写进 auto_health，不写进 last_auto_test")
        self.assertEqual((2, 1), (at["measured"], at["usable"]), "卡上那批数还是上一次成功的")
        h = p.status()["auto_health"]
        self.assertEqual(1, h["failures"])
        self.assertIn("connection refused", h["last_fail"])
        self.assertIsNotNone(h["last_fail_ts"])
        self.assertAlmostEqual(0, h["last_fail_age_s"], delta=5)
        self.assertGreaterEqual(h["retry_in_s"], 0)
        self.assertLessEqual(h["retry_in_s"], m.AUTO_RETRY_MIN_S, "第一次失败按最短退避再试")
        self.assertAlmostEqual(0, h["last_ok_age_s"], delta=5)

    def test_consecutive_failures_count_and_back_off(self):
        p = self._pool({"a": 200})

        def boom(timeout_ms=None):
            raise m.ControllerError("control: connection refused")

        p.refresh_delays = boom
        self._run_one_auto_round(p)
        first = p.status()["auto_health"]
        p._next_auto = 0.0
        self._run_one_auto_round(p)
        second = p.status()["auto_health"]
        self.assertEqual(1, first["failures"])
        self.assertEqual(2, second["failures"], "连续失败要累计，不能每次都从 1 开始")
        self.assertGreaterEqual(second["retry_in_s"], first["retry_in_s"], "越失败退避越久")
        # 一次都没成功过：「上一次成功」是不知道，不是 0（0 读起来是「刚刚」）。
        self.assertIsNone(second["last_ok_ts"])
        self.assertIsNone(second["last_ok_age_s"])
        self.assertIsNone(p.last_auto_test, "一次都没成功过时，那批数就还是没有")

    def test_one_success_clears_the_failure_count(self):
        p = self._pool({"a": 200})

        def boom(timeout_ms=None):
            raise m.ControllerError("control: connection refused")

        p.refresh_delays = boom
        self._run_one_auto_round(p)
        self.assertEqual(1, p.status()["auto_health"]["failures"])
        p.refresh_delays = lambda timeout_ms=None: {"a": 200}
        p._next_auto = 0.0
        self._run_one_auto_round(p)
        h = p.status()["auto_health"]
        self.assertEqual(0, h["failures"], "成功一次就清零")
        self.assertIsNone(h["retry_in_s"], "不失败就不再是「重试」：留个 0 会被读成「马上重试」")
        self.assertIn("connection refused", h["last_fail"], "上一次失败的原因留作历史（与 core_health 一个做法）")

    def test_disabled_auto_test_is_reported_as_disabled(self):
        p = self._pool({"a": 200})
        p.settings["auto_test_s"] = 0
        self._run_one_auto_round(p)
        h = p.status()["auto_health"]
        self.assertFalse(h["enabled"])
        self.assertIsNone(p.last_auto_test, "关掉时不许凭空造一轮测速记录")
        self.assertEqual(0, h["failures"])

    def test_auto_health_on_a_pool_without_the_dict(self):
        """`Pool.__new__` 摆的池子没有 auto_health：不许 AttributeError，按「没记录」答。"""
        p = self._pool({"a": 200})
        self.assertFalse(hasattr(p, "auto_health"), "这行的前提：假池子确实没有那份字典")
        h = p.status()["auto_health"]
        self.assertEqual(0, h["failures"])
        self.assertEqual("", h["last_fail"])
        self.assertIsNone(h["last_fail_age_s"])
        self.assertIsNone(h["last_ok_age_s"])


class TestCacheFreshness(unittest.TestCase):
    """概览「缓存」卡的三个数都要说真话：数哪些节点、什么时候测的、哪些已经不在名单里。

    2026-12-13 实测（本轮修之前）：缓存里留着换订阅前的 4 个旧节点名、当前名单只剩 2 个，
    `status()` 直接给 cache_usable=4 —— 面板写「4/2 可用」，分子比总分大。原因是
    `_auto_loop` 统计时传了 `names=node_list`，`status()` 没传，于是按缓存键数。
    同一个地方还不知道这批数字是什么时候的：`last_delays.json` 里只有「名字→延迟」，
    重启之后面板只能说「缓存」，说不清是刚才还是三天前的。
    """

    MAX_MS = 500

    def _pool(self, runtime_dir=None, delays=None, names=None, disabled=()):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["max_ms"] = self.MAX_MS
        p.runtime_dir = runtime_dir or tempfile.mkdtemp()
        p.node_list = list(names if names is not None else (delays or {}))
        p.disabled_nodes = set(disabled)
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.controller_addr = "127.0.0.1:9090"
        p.port_entries = []
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = dict(delays or {})
        p.last_delays_ts = None
        p.node_quality = {}
        p.node_types = {}
        p.cache = m.DelayCache()
        p.runtime_ok = True
        p.proc = None
        p._lock = threading.RLock()
        p._core_lost = lambda: None
        p.log = lambda s: None
        p.ctrl = unittest.mock.Mock()
        p.ctrl.version.return_value = {"version": "vX"}
        return p

    # ---- 数哪些节点 ----

    def test_status_counts_only_nodes_still_in_the_pool(self):
        # 换订阅之后缓存里留着旧名字。以前 cache_usable 会数到它们，面板写出「4/2 可用」。
        p = self._pool(delays={"now-1": 200, "now-2": 400, "gone-1": 100, "gone-2": 120},
                       names=["now-1", "now-2"])
        for name, val in (("now-1", 200), ("now-2", 400), ("gone-1", 100), ("gone-2", 120)):
            p.cache.put(name, val)
        st = p.status()
        self.assertEqual(2, st["node_count"])
        self.assertEqual(2, st["cache_fresh"], "有记录数只数当前名单里的节点")
        self.assertEqual(2, st["cache_measured"])
        self.assertEqual(2, st["cache_usable"])
        self.assertLessEqual(st["cache_usable"], st["node_count"],
                             "可用数不许超过节点总数（分子比分母大就是面板那句 4/2 可用）")

    def test_status_reports_cache_records_that_left_the_pool(self):
        # 不丢掉也不混进来：和端口条目的 dropped_members 一个道理。
        p = self._pool(delays={"kept": 100, "gone": 100}, names=["kept"])
        p.cache.put("kept", 100)
        p.cache.put("gone", 100)
        st = p.status()
        self.assertEqual(1, st["cache_usable"])
        self.assertEqual(1, st["cache_stale"], "不在名单里的旧记录要单独报出来")

    def test_no_stale_records_when_cache_matches_the_pool(self):
        p = self._pool(delays={"a": 100, "b": 200})
        p.cache.put("a", 100)
        p.cache.put("b", 200)
        self.assertEqual(0, p.status()["cache_stale"])

    # ---- 什么时候测的 ----

    def test_status_says_when_the_cached_delays_were_measured(self):
        # 落盘文件没有时间字段，时间取 mtime：对这个文件来说那就是上一次写下的时刻。
        d = tempfile.mkdtemp()
        p = self._pool(runtime_dir=d, delays={"a": 100, "b": 300})
        p._save_last_delays({"a": 100, "b": 300})
        three_hours_ago = time.time() - 3 * 3600
        os.utime(p._last_delays_path(), (three_hours_ago, three_hours_ago))
        p.last_delays, p.last_delays_ts = p._load_last_delays()
        st = p.status()
        self.assertIsNotNone(st["cache_ts"])
        self.assertAlmostEqual(three_hours_ago, st["cache_ts"], delta=2)
        self.assertAlmostEqual(3 * 3600, st["cache_age_s"], delta=5)

    def test_unknown_age_is_not_reported_as_zero(self):
        # 没有文件 = 不知道这批数字是什么时候的；拿 0 充当「刚测的」比不说更坏。
        p = self._pool(runtime_dir=tempfile.mkdtemp(), delays={"a": 100})
        p.last_delays, p.last_delays_ts = p._load_last_delays()
        st = p.status()
        self.assertIsNone(st["cache_ts"])
        self.assertIsNone(st["cache_age_s"])

    def test_empty_or_broken_file_is_not_a_measurement(self):
        d = tempfile.mkdtemp()
        p = self._pool(runtime_dir=d, delays={"a": 100})
        with open(p._last_delays_path(), "w", encoding="utf-8") as fh:
            fh.write("{}")
        self.assertEqual(({}, None), p._load_last_delays(), "空文件不算一次测速")
        with open(p._last_delays_path(), "w", encoding="utf-8") as fh:
            fh.write("[1,2,3]")
        self.assertEqual(({}, None), p._load_last_delays(), "不是 dict 的内容也不认")

    def test_refresh_stamps_the_result_it_saved(self):
        # 真跑一轮测速（控制口用 mock）：写盘成功之后，这批数字的时间就是这一刻。
        d = tempfile.mkdtemp()
        p = self._pool(runtime_dir=d, delays={"a": 100})
        p.cache = m.DelayCache()
        p.ctrl.group_delay.return_value = {"a": 120, "b": "x"}
        before = time.time()
        p.refresh_delays()
        st = p.status()
        self.assertIsNotNone(st["cache_ts"])
        self.assertGreaterEqual(st["cache_ts"], before - 1)
        self.assertLessEqual(st["cache_age_s"], 2, "刚测完的那批数字不该被说成旧的")

    def test_fresh_measurement_beats_the_old_file_time(self):
        # 时间要跟着「正在用的这份数字」走：落盘文件可能是三小时前的，
        # 但这个进程刚测完一轮，那就是刚刚——拿文件的 mtime 冒充会把新的说成旧的。
        d = tempfile.mkdtemp()
        p = self._pool(runtime_dir=d, delays={"a": 100})
        p._save_last_delays({"a": 100})
        old = time.time() - 3 * 3600
        os.utime(p._last_delays_path(), (old, old))
        p.last_delays, p.last_delays_ts = p._load_last_delays()
        self.assertAlmostEqual(3 * 3600, p.status()["cache_age_s"], delta=5)
        p.cache.put("a", 120)
        self.assertLessEqual(p.status()["cache_age_s"], 2, "刚测过的一轮不该被文件 mtime 说成旧的")


class TestQualityFreshness(unittest.TestCase):
    """节点页的出口 IP / 纯度各自是什么时候量的。

    2026-12-13：`check_ip_quality` 给每条记录写 `ts=now`——不管这个节点的出口 IP 是
    这一轮真探的、还是 `node_ip_cache` 里 6 小时内的旧值，也不管纯度/ASN/风险是刚查的
    还是 `ips_cache` 里 48 小时内的旧情报。于是面板上「1.2.3.4 · 纯度 92」永远看着
    像此刻的事实；`_qscore`（选端口、选链都按它排序）也只认这个刷新时刻，等于拿两天
    前的结论当此刻的判断。修法：一条记录写三个时刻——ts（这一轮刷的）、ip_ts（这个
    节点的出口 IP 什么时候测的）、info_ts（这条 IP 的情报什么时候查的），给不出就是
    None，视图与面板都说「不知道」，绝不折成 0（=「刚刚」）。
    """

    def _pool(self):
        p = TestInject._fake_pool(self)
        p.settings["ipq_enabled"] = 1
        p._lock = threading.RLock()
        p._ipq_path = os.path.join(tempfile.mkdtemp(), "ipq.json")
        p._ipq_cache = {"ips": {}, "node_ip": {}}
        p._exit_ip_via_port = lambda port: {str(port): "9.9.9.9"}.get(str(port))
        # 四个源都返回 (数据, 失败原因)，与真实签同一副形状。
        p._ipq_query = lambda ips: ({ip: {"query": ip, "isp": "ISP %s" % ip} for ip in ips}, None)
        p._ipq_query_ipapi = lambda ip: (None, None)
        p._ipq_query_proxycheck = lambda ip: (None, None)
        p._ipq_query_sfs = lambda ip: (None, None)
        return p

    def test_reused_ip_and_intel_keep_their_own_timestamps(self):
        # 一个节点的出口 IP 是 5 小时前探的（6 小时内复用），那条 IP 的情报是 47 小时
        # 前查的（48 小时内复用）；另一个是这一轮真探的。三件事各是各的时刻。
        p = self._pool()
        now = time.time()
        p.node_list = ["reused", "fresh"]
        p.last_delays = {"reused": 80, "fresh": 80}
        p._ipq_cache["node_ip"]["reused"] = {"ip": "1.1.1.1", "ts": now - 5 * 3600}
        p._ipq_cache["ips"]["1.1.1.1"] = {"query": "1.1.1.1", "isp": "Home ISP",
                                          "ts": now - 47 * 3600}

        class FakeCtrl:
            def select(self, group, name):
                pass

        p.ctrl = FakeCtrl()
        p.check_ip_quality()
        reused = p.node_quality["reused"]
        self.assertAlmostEqual(now - 5 * 3600, reused["ip_ts"], delta=30,
                               msg="复用来的出口 IP 要报它真正的测量时刻，不是这一轮")
        self.assertAlmostEqual(now - 47 * 3600, reused["info_ts"], delta=30,
                               msg="复用来的 IP 情报要报它真正的查询时刻")
        self.assertAlmostEqual(now, reused["ts"], delta=30, msg="ts 仍是「这一轮什么时候刷的」")
        fresh = p.node_quality["fresh"]
        self.assertAlmostEqual(now, fresh["ip_ts"], delta=30, msg="这一轮探到的出口 IP 就是现在")
        self.assertAlmostEqual(now, fresh["info_ts"], delta=30)

    def test_cache_entry_without_a_time_is_reprobed_not_trusted(self):
        # 缓存里这条记录的时点读不出来（旧格式/坏了）= 不知道它有多新，那就重探一次，
        # 而不是拿这一轮的时刻给它盖章。重探之后 ip_ts / info_ts 都是这一刻，是真量出来的。
        p = self._pool()
        p.node_list = ["odd"]
        p.last_delays = {"odd": 50}
        p._ipq_cache["node_ip"]["odd"] = {"ip": "3.3.3.3", "ts": None}
        p.ctrl = unittest.mock.Mock()
        p._ipq_query = lambda ips: ({ip: {"query": ip, "isp": "ISP"} for ip in ips}, None)
        asked = []
        p._exit_ip_via_port = lambda port: asked.append(port) or "3.3.3.3"
        before = time.time()
        p.check_ip_quality()
        self.assertTrue(asked, "时点不可信的缓存条目要重新探一次")
        rec = p.node_quality["odd"]
        self.assertAlmostEqual(rec["ip_ts"], time.time(), delta=5)
        self.assertAlmostEqual(rec["info_ts"], time.time(), delta=5)
        self.assertGreaterEqual(rec["ip_ts"], before - 5)

    def test_qscore_gates_on_when_the_intel_was_fetched(self):
        now = time.time()
        p = TestInject._fake_pool(self)
        q = {"score": 95, "ts": now, "info_ts": now - m.IPQ_TTL - 60}
        p.node_quality = {"old-intel": q}
        self.assertEqual(60, p._qscore("old-intel"),
                         "情报过期就是过期，这一轮刷新过也不代表分数是新的")
        p.node_quality = {"fresh": {"score": 95, "ts": now, "info_ts": now}}
        self.assertEqual(95, p._qscore("fresh"))
        p.node_quality = {"legacy": {"score": 95, "ts": now}}
        self.assertEqual(95, p._qscore("legacy"), "旧记录没有 info_ts，按 ts（以前的语义）")
        p.node_quality = {"broken": {"score": 95, "ts": now, "info_ts": None}}
        self.assertEqual(60, p._qscore("broken"),
                         "字段在但不知道时刻 = 不替它担保")

    def _view_pool(self):
        p = TestInject._fake_pool(self)
        p.node_types = {}
        p.cache = m.DelayCache()
        p.settings["ttl_s"] = 300
        p.node_list = ["aged", "legacy", "bare"]
        p.last_delays = {"aged": 100, "legacy": 120, "bare": 140}
        p.last_delays_ts = time.time()
        now = time.time()
        p.node_quality = {
            "aged": {"ip": "1.1.1.1", "score": 90, "kind": "住宅", "ts": now,
                     "ip_ts": now - 3600, "info_ts": now - 2 * 3600},
            "legacy": {"ip": "2.2.2.2", "score": 70, "kind": "机房", "ts": now},
        }
        return p

    def test_nodes_view_carries_both_ages(self):
        p = self._view_pool()
        view = {r["name"]: r for r in p.nodes_view()}
        self.assertAlmostEqual(3600, view["aged"]["ip_age_s"], delta=5)
        self.assertAlmostEqual(2 * 3600, view["aged"]["quality_age_s"], delta=5)
        self.assertIsNone(view["legacy"]["ip_age_s"], "旧记录没有测量时点 → None，不是 0")
        self.assertIsNone(view["legacy"]["quality_age_s"])
        self.assertIsNone(view["bare"]["ip_age_s"], "没有出口记录 → None")
        self.assertIsNone(view["bare"]["quality_age_s"])

    def test_merged_rows_report_the_ip_they_show(self):
        # 同一出口 IP 合并成一行：显示哪个 IP，就报那个 IP 的年龄。
        p = self._view_pool()
        now = time.time()
        p.node_list = ["小飞机", "mirror"]
        p.last_delays = {"小飞机": 100, "mirror": 300}
        p.node_quality = {
            "小飞机": {"ip": "5.5.5.5", "score": 90, "ts": now,
                       "ip_ts": now - 60, "info_ts": now - 120},
            "mirror": {"ip": "5.5.5.5", "score": 20, "ts": now,
                       "ip_ts": now - 4 * 3600, "info_ts": now - 5 * 3600},
        }
        rows = p.nodes_view()
        self.assertEqual(1, len(rows), "同一出口 IP 合成一行")
        self.assertAlmostEqual(60, rows[0]["ip_age_s"], delta=5)
        self.assertAlmostEqual(120, rows[0]["quality_age_s"], delta=5)

    def test_delays_stamp_uses_the_numbers_the_table_shows(self):
        # 页头要说的是「表里这批数字」的年龄：与 nodes_view 同源（结果缓存），
        # 不是 last_delays_ts——两个时间源混用会出现「表里刚测的、页头说三天前」。
        p = self._view_pool()
        p.cache = m.DelayCache()
        p.cache.bulk_put({"aged": 100})
        p.last_delays_ts = time.time() - 3 * 86400
        stamp = p.delays_stamp()
        self.assertLessEqual(stamp["delays_age_s"], 5,
                             "表里的数来自本轮结果缓存，就该说「刚刚」而不是三天前")
        self.assertIsNotNone(stamp["delays_ts"])

    def test_delays_stamp_says_nothing_when_it_cannot(self):
        p = TestInject._fake_pool(self)
        p.cache = m.DelayCache()
        p.last_delays = {}
        p.last_delays_ts = None
        self.assertEqual({"delays_ts": None, "delays_age_s": None}, p.delays_stamp(),
                         "不知道时间就是 None：0 = 「刚测的」")


class TestIpqHealth(unittest.TestCase):
    """出口 IP / 纯度这条路失败时要说得出话（item 115）。

    真 ``urllib.request.urlopen`` 桩按 URL 分流（ip-api 批量 / ipapi.is / proxycheck /
    stopforumspam 各走各的），跑的是线上同一份 ``check_ip_quality()``。这一族以前最坏的
    形态是「一个源挂了，整轮都没了」：批量源是四个源里唯一没有 try/except 的，它抛出的
    ``URLError`` 一路穿出 ``check_ip_quality()``，被 ``refresh_delays()`` 的
    ``except Exception`` 吞成一行 traceback——这一轮已经探到的出口 IP 只在内存里，
    ``node_quality`` 一个字节都没更新，面板与 ``status`` 也一个字都不说。
    """

    def _pool(self, nodes=("n1", "n2"), ips=None):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["ipq_enabled"] = 1
        p.settings["auto_test_s"] = 1800
        p._lock = threading.RLock()
        p.node_list = list(nodes)
        p.node_types = {n: "ss" for n in nodes}
        p.last_delays = {n: 100 for n in nodes}
        p.last_delays_ts = time.time()
        p._ipq_cache = {"ips": {}, "node_ip": {}}
        p.node_quality = {}
        p.disabled_nodes = set()
        p.ipq_port = 65534
        p.runtime_ok = True
        p.proc = None
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.controller_addr = "127.0.0.1:9090"
        p.port_entries = []
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.sources = []
        p.state_errors = []
        p.runtime_dir = tempfile.mkdtemp(prefix="mpool-ipq-")
        p.cfg_dir = p.runtime_dir
        p._ipq_path = os.path.join(p.runtime_dir, "ipq.json")
        p.cache = m.DelayCache()
        for name in nodes:
            p.cache.put(name, 100)
        p.ctrl = unittest.mock.Mock()
        p.ctrl.version.return_value = {"version": "vX"}
        p.ctrl.select.return_value = None
        p._core_lost = lambda: None
        p.logs = []
        p.log = p.logs.append
        p._exit_ip_via_probe = lambda node: (ips or {"n1": "1.2.3.4",
                                                     "n2": "1.2.3.5"}).get(node)
        return p

    def _http(self, batch="ok", ipapi="ok", proxycheck="ok", sfs="ok",
              rows=None, calls=None):
        """按 URL 给四个源换桩；每个源可以是 ok / raise / badjson。"""
        calls = calls if calls is not None else []

        class Resp:
            def __init__(self, text):
                self._t = text

            def read(self, *a):
                return self._t.encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, *a, **k):
            url = getattr(req, "full_url", str(req))
            calls.append(url)
            if "ip-api.com" in url:
                if batch == "raise":
                    raise urllib.error.URLError("ip-api 连不上")
                if batch == "badjson":
                    return Resp("<html>502 Bad Gateway</html>")
                wanted = json.loads((getattr(req, "data", b"") or b"null").decode() or "null")
                out = rows if rows is not None else [
                    {"query": ip, "country": "US", "isp": "A", "as": "AS1"}
                    for ip in (wanted or [])]
                return Resp(json.dumps(out))
            if "ipapi.is" in url:
                if ipapi == "raise":
                    raise urllib.error.URLError("down")
                if ipapi == "badjson":
                    return Resp("not json")
                return Resp(json.dumps({"risk_score": 0, "is_vpn": False,
                                        "company": {"name": "Home ISP"},
                                        "asn": {"org": "AS1"}}))
            if "proxycheck.io" in url:
                if proxycheck == "raise":
                    raise urllib.error.URLError("down")
                ip = url.split("/v2/")[1].split("?")[0]
                return Resp(json.dumps({ip: {"type": "residential", "risk": 0,
                                             "isp": "A"}}))
            if "stopforumspam" in url:
                if sfs == "raise":
                    raise urllib.error.URLError("down")
                return Resp(json.dumps({"ip": {"appears": 0}}))
            raise AssertionError("unexpected url " + url)

        patcher = unittest.mock.patch.object(m.urllib.request, "urlopen", fake_urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    # ---- ① 批量源挂了不许带走整轮 ----

    def test_batch_failure_does_not_take_the_round_down(self):
        p = self._pool()
        calls = self._http(batch="raise")
        res = p.check_ip_quality()
        self.assertEqual("fail", res["status"])
        self.assertEqual(0, res["updated"])
        self.assertEqual(2, res["probed"], "这一轮探到的出口 IP 不许丢")
        self.assertTrue(res["ips_saved"], "批量源失败也要把这一轮探到的出口 IP 写盘")
        self.assertFalse(res["quality_updated"])
        self.assertEqual(2, res["sources"]["ip-api"]["failed"])
        self.assertIn("连不上", res["sources"]["ip-api"]["reason"])
        self.assertEqual("ip-api", res["source"])
        self.assertEqual({"1.2.3.4", "1.2.3.5"},
                         {v["ip"] for v in p._ipq_cache["node_ip"].values()})
        # 真落盘（不是只在内存里）：盘上的 ipq.json 里要有这一轮的出口 IP。
        with open(p._ipq_path, encoding="utf-8") as fh:
            written = json.load(fh)
        self.assertEqual(2, len(written["node_ip"]))
        # 批量源一挂就不再拿三个逐 IP 源硬撞（只会再拿回一串超时）。
        self.assertFalse([u for u in calls if "ipapi.is" in u or "proxycheck.io" in u],
                         "批量源失败后不该继续打三个逐 IP 源：%s" % calls)
        health = p.ipq_health_view()
        self.assertEqual(1, health["failures"])
        self.assertEqual("fail", health["last_status"])
        self.assertEqual("ip-api", health["last_fail"]["source"])
        self.assertIn("ip-api", health["last_fail"]["reason"])
        self.assertTrue(health["last_run"]["ips_saved"])
        self.assertFalse(health["last_run"]["quality_updated"])
        # 每次运行一行，不带 traceback（以前整轮只有这一行加四行 traceback）。
        self.assertEqual(1, len(p.logs), "一次运行只留一行日志：%s" % p.logs)
        self.assertNotIn("Traceback", p.logs[0])
        self.assertNotIn("\n", p.logs[0])
        self.assertIn("失败", p.logs[0])
        self.assertIn("ip-api 0/2", p.logs[0])

    def test_source_failure_reasons_say_timeout_http_or_not_json(self):
        # 失败原因要能分清「超时 / HTTP 状态 / 非 JSON」：以前三个细化源一律只
        # return None，这四种情况在回执里完全一样（item 115 第 2 条）。
        class Resp:
            def __init__(self, text):
                self._t = text

            def read(self, *a):
                return self._t.encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, *a, **k):
            url = getattr(req, "full_url", str(req))
            if "ip-api.com" in url:
                wanted = json.loads((getattr(req, "data", b"") or b"null").decode() or "null")
                return Resp(json.dumps([{"query": ip, "isp": "A"} for ip in (wanted or [])]))
            if "ipapi.is" in url:
                raise urllib.error.URLError(socket.timeout("timed out"))
            if "proxycheck.io" in url:
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            if "stopforumspam" in url:
                raise urllib.error.URLError("connection refused")
            raise AssertionError("unexpected url " + url)

        patcher = unittest.mock.patch.object(m.urllib.request, "urlopen", fake_urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)
        p = self._pool()
        res = p.check_ip_quality()
        self.assertEqual("超时", res["sources"]["ipapi.is"]["reason"])
        self.assertEqual("HTTP 403", res["sources"]["proxycheck"]["reason"])
        self.assertIn("连不上", res["sources"]["stopforumspam"]["reason"])
        # 批量源回了东西但只有 ip-api 这一个 part：分数照算、覆盖度照写。
        self.assertEqual(1, p.node_quality["n1"]["score_parts"])
        # 批量源回的不是 JSON 也只是「一次失败」：出口 IP 照样落盘、整轮不抛。
        def bad_batch(req, *a, **k):
            if "ip-api.com" in getattr(req, "full_url", str(req)):
                return Resp("<html>502 Bad Gateway</html>")
            return Resp(json.dumps({}))

        p2 = self._pool()
        patcher2 = unittest.mock.patch.object(m.urllib.request, "urlopen", bad_batch)
        patcher2.start()
        self.addCleanup(patcher2.stop)
        res2 = p2.check_ip_quality()
        self.assertEqual("回执不是 JSON", res2["sources"]["ip-api"]["reason"])
        self.assertEqual("fail", res2["status"])
        self.assertTrue(res2["ips_saved"])
        # 出口 IP 照样落盘、整轮不抛。
        self.assertTrue(res["ips_saved"])
        self.assertEqual(2, res["updated"])
        self.assertEqual("partial", res["status"])

    def test_batch_failure_reuses_cached_intel_within_48h(self):
        # 批量源挂了，但 ips_cache 里有 48 小时内的旧情报：继续用它算分，只把这一次
        # 失败记进 ipq_health；超过 48 小时的旧情报不再当依据（这一轮就没分）。
        p = self._pool()
        now = time.time()
        p._ipq_cache["ips"]["1.2.3.4"] = {
            "query": "1.2.3.4", "isp": "Home ISP", "risk_score": 10,
            "ts": now - 3600}
        p._ipq_cache["ips"]["1.2.3.5"] = {
            "query": "1.2.3.5", "isp": "Old", "ts": now - 3 * 86400}
        self._http(batch="raise")
        res = p.check_ip_quality()
        self.assertEqual("partial", res["status"])
        self.assertTrue(res["quality_updated"])
        self.assertIn("沿用 1 个 IP 的 48 小时内旧情报", res["reason"])
        self.assertIn("n1", p.node_quality)
        self.assertNotIn("n2", p.node_quality, "超过 48 小时的旧情报不许当这一轮的依据")
        self.assertAlmostEqual(now - 3600, p.node_quality["n1"]["info_ts"], delta=30,
                               msg="沿用旧情报时，info_ts 要报它真正的查询时刻")
        self.assertEqual(2, p.node_quality["n1"]["score_parts"])
        self.assertEqual(["ip-api", "ipapi.is"], p.node_quality["n1"]["sources"])
        self.assertTrue(p.ipq_health_view()["last_run"]["ips_saved"])
        self.assertEqual(1, p.ipq_health_view()["failures"])

    # ---- ② 三个细化源全挂：分数照算，但带覆盖度 ----

    def test_per_ip_sources_failing_still_scores_with_coverage(self):
        p = self._pool()
        self._http(ipapi="raise", proxycheck="raise", sfs="raise")
        res = p.check_ip_quality()
        self.assertEqual("partial", res["status"])
        self.assertEqual(2, res["updated"])
        self.assertEqual(2, res["sources"]["ip-api"]["answered"])
        self.assertEqual(2, res["sources"]["ipapi.is"]["failed"])
        self.assertIn("连不上", res["sources"]["ipapi.is"]["reason"])
        for name in ("proxycheck", "stopforumspam"):
            self.assertEqual(2, res["sources"][name]["failed"])
        for node in ("n1", "n2"):
            rec = p.node_quality[node]
            self.assertEqual(100, rec["score"], "1 个源的分数照算，算法不动")
            self.assertEqual(1, rec["score_parts"], "1/4 源算出来的 100 要带覆盖度")
            self.assertEqual(["ip-api"], rec["sources"])
        # 面板行里也要给出去（与记录同源，不另算一遍）。
        row = {r["name"]: r for r in p.nodes_view()}["n1"]
        self.assertEqual(1, row["score_parts"])
        self.assertEqual(["ip-api"], row["quality_sources"])
        # 失败源与原因都在回执与健康视图里，各源分开记。
        health = p.ipq_health_view()
        self.assertEqual(2, health["sources"]["ipapi.is"]["failed"])
        self.assertEqual(2, health["sources"]["proxycheck"]["failed"])
        self.assertEqual(2, health["sources"]["stopforumspam"]["failed"])
        self.assertEqual(0, health["sources"]["ip-api"]["failed"])
        self.assertEqual("partial", health["last_status"])
        self.assertEqual(1, health["failures"])
        self.assertIsNone(health["last_ok_ts"], "这一轮没全绿，不许推进 last_ok_ts")

    # ---- ③ 预算截断 ----

    def test_budget_truncation_is_counted_in_receipt(self):
        p = self._pool(nodes=("n1", "n2"))
        self._http()
        with unittest.mock.patch.object(m, "IPQ_BUDGET_S", 0):
            res = p.check_ip_quality()
        self.assertEqual(2, res["skipped_budget"], "预算到点没轮到探测的节点数要报出来")
        self.assertEqual(0, res["probed"])
        self.assertEqual(2, p.ipq_health_view()["skipped_budget"])
        self.assertIn("预算截掉 2 个节点", p.logs[0])

    # ---- ④ IPQ_MAX_IPS 截断 ----

    def test_cap_truncation_is_counted_in_receipt(self):
        p = self._pool(nodes=("n1", "n2", "n3"),
                       ips={"n1": "1.1.1.1", "n2": "2.2.2.2", "n3": "3.3.3.3"})
        asked = []

        def fake_batch(ips):
            asked.extend(ips)
            return ({ip: {"query": ip, "isp": "A"} for ip in ips}, None)

        p._ipq_query = fake_batch
        p._ipq_query_ipapi = lambda ip: (None, None)
        p._ipq_query_proxycheck = lambda ip: (None, None)
        p._ipq_query_sfs = lambda ip: (None, None)
        with unittest.mock.patch.object(m, "IPQ_MAX_IPS", 1):
            res = p.check_ip_quality()
        self.assertEqual(2, res["skipped_cap"], "IPQ_MAX_IPS 截掉的 IP 数要报出来")
        self.assertEqual(1, len(asked), "截断之后只查上限内的 IP")
        self.assertEqual(1, res["new"])
        self.assertEqual(2, p.ipq_health_view()["skipped_cap"])
        self.assertIn("上限截掉 2 个 IP", p.logs[0])

    # ---- ⑤ 关掉了：enabled=false，不是「没有数据」 ----

    def test_disabled_is_off_not_missing(self):
        p = self._pool()
        p.settings["ipq_enabled"] = 0
        # item 206：纯度开关关掉只影响四源评分，出口 IP / 地理子路径照常跑。
        p._ipq_query = lambda ips: ({
            ip: {"query": ip, "country": "US", "city": "New York",
                 "lat": 40.7, "lon": -74.0} for ip in ips}, None)
        res = p.check_ip_quality()
        self.assertFalse(res["enabled"], "enabled 仍表示纯度开关")
        self.assertTrue(res["geo_enabled"])
        self.assertFalse(res["quality_updated"])
        self.assertEqual(2, res["probed"])
        self.assertEqual("US", p.node_quality["n1"]["country"])
        self.assertIsNone(p.node_quality["n1"]["score"],
                          "纯度关闭时不算不写纯度分")
        health = p.ipq_health_view()
        self.assertFalse(health["enabled"])
        self.assertTrue(health["geo_enabled"])
        self.assertEqual("ok", health["geo"]["last_status"])
        self.assertIsNotNone(health["geo"]["last_run_ts"])
        self.assertEqual(0, health["geo"]["failures"])
        st = p.status()
        self.assertFalse(st["ipq_health"]["enabled"])
        self.assertTrue(st["ipq_health"]["geo_enabled"])
        self.assertEqual("ok", st["ipq_health"]["geo"]["last_status"])

    # ---- ⑥ 全成功：score_parts=4、last_ok_ts 前进 ----

    def test_all_sources_ok_records_full_coverage(self):
        p = self._pool()
        self._http()
        res = p.check_ip_quality()
        self.assertEqual("ok", res["status"])
        self.assertEqual(2, res["updated"], "updated 数的是更新了几条节点记录")
        for node in ("n1", "n2"):
            rec = p.node_quality[node]
            self.assertEqual(4, rec["score_parts"])
            self.assertEqual(list(m.IPQ_SOURCES), rec["sources"])
        health = p.ipq_health_view()
        self.assertEqual(0, health["failures"])
        self.assertIsNotNone(health["last_ok_ts"])
        self.assertIsNotNone(health["last_ok_age_s"])
        self.assertLessEqual(health["last_ok_age_s"], 5)
        self.assertIsNotNone(health["last_run_age_s"])
        self.assertEqual("ok", health["last_status"])
        # 一次全绿之后失败一次：last_ok_ts 留在那一刻，连续失败从 0 变 1。
        ok_ts = health["last_ok_ts"]
        p._ipq_cache["node_ip"] = {}
        p._ipq_cache["ips"] = {}
        self._http(batch="raise")
        p.check_ip_quality()
        health = p.ipq_health_view()
        self.assertEqual(1, health["failures"])
        self.assertEqual(ok_ts, health["last_ok_ts"], "失败不许抹掉上一次全绿的时刻")

    def test_status_exposes_every_ipq_health_field(self):
        p = self._pool()
        # 从没跑过：时点全是 None（不是 0），计数是 0。
        st = p.status()["ipq_health"]
        for key in ("last_run_ts", "last_run_age_s", "last_ok_ts", "last_ok_age_s"):
            self.assertIn(key, st)
            self.assertIsNone(st[key], "%s 给不出时点要写 null，不许写 0" % key)
        self.assertEqual(0, st["failures"])
        self.assertEqual({"ts": None, "age_s": None, "reason": "", "source": ""},
                         {k: st["last_fail"][k] for k in ("ts", "age_s", "reason", "source")})
        self.assertEqual(0, st["skipped_budget"])
        self.assertEqual(0, st["skipped_cap"])
        self.assertTrue(st["enabled"])
        self.assertFalse(st["has_data"])
        self.assertEqual(set(m.IPQ_SOURCES), set(st["sources"]))
        self._http(batch="raise")
        p.check_ip_quality()
        st = p.status()["ipq_health"]
        self.assertEqual(1, st["failures"])
        self.assertIsNotNone(st["last_run_ts"])
        self.assertIsNotNone(st["last_run_age_s"])
        self.assertEqual("fail", st["last_status"])
        self.assertEqual("ip-api", st["last_fail"]["source"])
        self.assertTrue(st["last_run"]["ips_saved"])
        self.assertFalse(st["last_run"]["quality_updated"])

    def test_refresh_delays_keeps_the_ipq_receipt_without_polluting_delays(self):
        # refresh_delays() 的回执本体仍是 {节点: 延迟}；ipq 挂在 .ipq 上。把它塞进
        # 映射就会被当成一个叫 "ipq" 的节点（「测速完成 302 个」、delays 多一个键）。
        p = self._pool()
        receipt = {"checked": 1, "status": "ok"}
        p.check_ip_quality = lambda: receipt
        p.ctrl.group_delay.return_value = {"n1": 100, "n2": "x"}
        res = p.refresh_delays()
        self.assertEqual({"n1": 100, "n2": "x"}, dict(res))
        self.assertEqual(2, len(res))
        self.assertNotIn("ipq", res)
        self.assertEqual(receipt, res.ipq)
        self.assertIn('"n1"', json.dumps(res), "回执仍然是一份可以直接 JSON 的映射")
        # item 206：纯度关掉时测速仍触发地理分析，.ipq 是这一轮地理回执（不是 None）。
        p.settings["ipq_enabled"] = 0
        self.assertEqual(receipt, p.refresh_delays().ipq)

    def test_old_cache_records_get_their_coverage_backfilled(self):
        # 上一版写下的 ipq.json 没有 score_parts/sources：字段本身还在（risk/pc_risk/
        # sfs_appears 各是一路源才写得出的），所以按同一套判据补标注，而不是留空。
        p = self._pool()
        now = time.time()
        with open(p._ipq_path, "w", encoding="utf-8") as fh:
            json.dump({"nodes": {
                "legacy-batch": {"ip": "1.1.1.1", "score": 100, "ts": now},
                "legacy-full": {"ip": "2.2.2.2", "score": 90, "ts": now,
                                "risk": 10, "pc_risk": 20, "sfs_appears": 0},
            }, "ips": {}, "node_ip": {}}, fh)
        p._load_ipq()
        self.assertEqual((1, ["ip-api"]),
                         (p.node_quality["legacy-batch"]["score_parts"],
                          p.node_quality["legacy-batch"]["sources"]))
        self.assertEqual((4, list(m.IPQ_SOURCES)),
                         (p.node_quality["legacy-full"]["score_parts"],
                          p.node_quality["legacy-full"]["sources"]))
        # 旧记录没有 info_ts，但来源标注不能因此编成 4。
        self.assertNotEqual(4, p.node_quality["legacy-batch"]["score_parts"])

    def test_internal_error_is_a_failure_not_a_log_only(self):
        # 内部 bug 也不许把这轮测速带走、更不许只在 service.log 留一行。
        p = self._pool()

        def boom(node):
            raise RuntimeError("探测自己坏了")

        p._exit_ip_via_probe = boom
        p.check_ip_quality = m.Pool.check_ip_quality.__get__(p, m.Pool)
        res = p.check_ip_quality()
        self.assertEqual("fail", res["status"])
        self.assertIn("内部错误", res["source"])
        self.assertIn("探测自己坏了", res["reason"])
        health = p.ipq_health_view()
        self.assertEqual(1, health["failures"])
        self.assertIn("内部错误", health["last_fail"]["source"])
        self.assertEqual(1, len(p.logs))
        self.assertNotIn("Traceback", p.logs[0])


class TestNodeGeoDecoupled(unittest.TestCase):
    """item 206：出口 IP / 地理 / 经纬度从纯度开关解耦（ipq_enabled 只管四源评分）。

    有整数延迟的节点在测速（自动/手动）与启动/重载首轮必须拿到真实出口 IP、
    国家/城市、lat/lon，落 ipq.json 与 /api/v1/nodes，重启保留；同一出口 IP
    共用一份情报并各自保留 ip_ts/info_ts；失败/超时/预算/上限/零结果不编造、
    保留旧情报且原因可见；无延迟/已删节点不请求也不残留。
    """

    def _pool(self, nodes=("n1", "n2"), ips=None, ipq_enabled=0):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["ipq_enabled"] = ipq_enabled
        p.settings["auto_test_s"] = 1800
        p._lock = threading.RLock()
        p.node_list = list(nodes)
        p.node_types = {n: "ss" for n in nodes}
        p.last_delays = {n: 100 for n in nodes}
        p.last_delays_ts = time.time()
        p._ipq_cache = {"ips": {}, "node_ip": {}}
        p.node_quality = {}
        p.disabled_nodes = set()
        p.ipq_port = 65534
        p.runtime_ok = True
        p.proc = None
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.controller_addr = "127.0.0.1:9090"
        p.port_entries = []
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.sources = []
        p.state_errors = []
        p.runtime_dir = tempfile.mkdtemp(prefix="mpool-geo-")
        self.addCleanup(shutil.rmtree, p.runtime_dir, True)
        p.cfg_dir = p.runtime_dir
        p._ipq_path = os.path.join(p.runtime_dir, "ipq.json")
        p.cache = m.DelayCache()
        for name in nodes:
            p.cache.put(name, 100)
        p.ctrl = unittest.mock.Mock()
        p.ctrl.version.return_value = {"version": "vX"}
        p.ctrl.select.return_value = None
        p._core_lost = lambda: None
        p.logs = []
        p.log = p.logs.append
        p._exit_ip_via_probe = lambda node: (ips or {
            "n1": "1.2.3.4", "n2": "1.2.3.5"}).get(node)
        return p

    def _batch(self, p, rows=None, err=None, calls=None):
        calls = calls if calls is not None else []

        def fake(ips):
            calls.append(list(ips))
            if err is not None:
                return {}, err
            if rows is not None:
                return {ip: rows[ip] for ip in ips if ip in rows}, None
            return ({ip: {"query": ip, "country": "US", "city": "Los Angeles",
                          "lat": 34.0522, "lon": -118.2437, "isp": "Home ISP",
                          "as": "AS1", "proxy": False, "hosting": False,
                          "mobile": False} for ip in ips}, None)

        p._ipq_query = fake

        def must_not_ask(ip):
            raise AssertionError("纯度四源在 ipq_enabled=0 时不许被调用")

        p._ipq_query_ipapi = must_not_ask
        p._ipq_query_proxycheck = must_not_ask
        p._ipq_query_sfs = must_not_ask
        return calls

    def test_geo_runs_with_purity_off_persists_and_serves_nodes(self):
        p = self._pool()
        calls = self._batch(p)
        res = p.check_ip_quality()
        self.assertFalse(res["enabled"])
        self.assertTrue(res["geo_enabled"])
        self.assertEqual("ok", res["status"])
        for name, ip in (("n1", "1.2.3.4"), ("n2", "1.2.3.5")):
            rec = p.node_quality[name]
            self.assertEqual(ip, rec["ip"])
            self.assertEqual("US", rec["country"])
            self.assertEqual("Los Angeles", rec["city"])
            self.assertAlmostEqual(34.0522, rec["lat"], places=4)
            self.assertAlmostEqual(-118.2437, rec["lon"], places=4)
            self.assertIsNone(rec["score"], "纯度关闭时不写纯度分")
            self.assertEqual(0, rec["score_parts"])
            self.assertEqual([], rec["sources"])
        self.assertEqual(1, len(calls), "两个不同 IP 合在一轮批量里查一次")
        self.assertEqual(sorted(calls[0]), ["1.2.3.4", "1.2.3.5"])
        with open(p._ipq_path, encoding="utf-8") as fh:
            written = json.load(fh)
        self.assertEqual({"nodes", "ips", "node_ip"}, set(written))
        self.assertEqual("1.2.3.4", written["nodes"]["n1"]["ip"])
        self.assertAlmostEqual(34.0522, written["nodes"]["n1"]["lat"], places=4)
        # 重启：从同一份 ipq.json 读回，节点视图与地理仍在。
        p2 = self._pool()
        p2._ipq_path = p._ipq_path
        p2._ipq_cache = {"ips": {}, "node_ip": {}}
        p2.node_quality = {}
        p2._load_ipq()
        self.assertEqual("1.2.3.4", p2.node_quality["n1"]["ip"])
        self.assertAlmostEqual(34.0522, p2.node_quality["n1"]["lat"], places=4)
        rows = {r["name"]: r for r in p2.nodes_view(dedupe=False)}
        self.assertEqual("1.2.3.4", rows["n1"]["ip"])
        self.assertEqual("US", rows["n1"]["country"])
        self.assertEqual("Los Angeles", rows["n1"]["city"])
        self.assertAlmostEqual(34.0522, rows["n1"]["lat"], places=4)
        self.assertAlmostEqual(-118.2437, rows["n1"]["lon"], places=4)
        self.assertEqual("measured", rows["n1"]["geo_source"])
        self.assertIsInstance(rows["n1"]["ip_ts"], float)
        self.assertIsInstance(rows["n1"]["info_ts"], float)
        health = p2.ipq_health_view()
        self.assertTrue(health["geo_enabled"])
        self.assertIn("geo", health)
        self.assertTrue(health["geo"]["has_data"], "重启后地理位置记录仍在")
        self.assertEqual(2, health["geo"]["records"])
        self.assertEqual("ok", p.ipq_health_view()["geo"]["last_status"])

    def test_same_ip_reuses_one_query_and_keeps_each_timestamp(self):
        p = self._pool(nodes=("a", "b"), ips={"a": "1.1.1.1", "b": "1.1.1.1"})
        calls = self._batch(p, calls=[])
        probed = []
        p._exit_ip_via_probe = lambda node: probed.append(node) or "1.1.1.1"
        p.check_ip_quality()
        self.assertEqual(["a", "b"], sorted(probed))
        self.assertEqual([["1.1.1.1"]], calls, "同 IP 两个节点只查一次批量")
        first_ip_ts = p.node_quality["a"]["ip_ts"]
        first_info_ts = p.node_quality["a"]["info_ts"]
        # 第二轮：IP 6h 内、情报 48h 内都命中缓存 → 不发外部请求，时刻不变。
        probed.clear()
        p.check_ip_quality()
        self.assertEqual([], probed, "6h 内复用的出口 IP 不重探")
        self.assertEqual(1, len(calls), "48h 内复用的 IP 情报不重查")
        self.assertEqual(first_ip_ts, p.node_quality["a"]["ip_ts"])
        self.assertEqual(first_info_ts, p.node_quality["a"]["info_ts"])
        # 出口 IP 缓存过期（6h）但 IP 情报仍新鲜：只重探该节点，不重查情报。
        p._ipq_cache["node_ip"]["a"]["ts"] = time.time() - m.NODE_IP_TTL - 60
        p.check_ip_quality()
        self.assertEqual(["a"], probed)
        self.assertEqual(1, len(calls), "换新出口 IP 之前的同一 IP 情报仍复用")
        self.assertGreater(p.node_quality["a"]["ip_ts"], first_ip_ts)
        self.assertEqual(first_info_ts, p.node_quality["a"]["info_ts"],
                         "复用旧情报不得把 info_ts 写成刚刚")
        # IP 情报过期（48h）：才重新查批量。
        p._ipq_cache["ips"]["1.1.1.1"]["geo_ts"] = time.time() - m.IPQ_TTL - 60
        p._ipq_cache["ips"]["1.1.1.1"]["ts"] = p._ipq_cache["ips"]["1.1.1.1"]["geo_ts"]
        p.check_ip_quality()
        self.assertEqual(2, len(calls))

    def test_failures_do_not_fabricate_and_keep_old_intel_visible(self):
        p = self._pool(nodes=("n1",))
        calls = self._batch(p, calls=[])
        p.check_ip_quality()
        before = dict(p.node_quality["n1"])
        # 出口 IP 缓存过期，这一轮重探失败：不编造新 IP/坐标，旧记录原样保留。
        p._ipq_cache["node_ip"]["n1"]["ts"] = time.time() - m.NODE_IP_TTL - 60
        p._exit_ip_via_probe = lambda node: None
        res = p.check_ip_quality()
        self.assertEqual("fail", res["status"])
        self.assertEqual(before, p.node_quality["n1"])
        health = p.ipq_health_view()
        self.assertEqual("fail", health["geo"]["last_status"])
        self.assertTrue(health["geo"]["last_fail"]["reason"])
        # 出口 IP 仍有效，但 IP 情报过期且批量源失败：保留旧情报与旧 info_ts，失败可见。
        p._exit_ip_via_probe = lambda node: "1.2.3.4"
        old = p._ipq_cache["ips"]["1.2.3.4"]
        old["geo_ts"] = time.time() - m.IPQ_TTL - 60
        old["ts"] = old["geo_ts"]
        info_before = old["geo_ts"]
        self._batch(p, err="超时", calls=calls)
        res = p.check_ip_quality()
        self.assertIn(res["status"], ("fail", "partial"))
        self.assertEqual("US", p.node_quality["n1"]["country"])
        self.assertAlmostEqual(34.0522, p.node_quality["n1"]["lat"], places=4)
        self.assertEqual(info_before, p.node_quality["n1"]["info_ts"],
                         "失败沿用旧情报不改写成 now")
        health = p.ipq_health_view()
        self.assertIn("超时", health["geo"]["last_fail"]["reason"])
        # 批量源回了空结果：不编造坐标，旧情报保留，原因可见。
        self._batch(p, rows={}, calls=calls)
        p.check_ip_quality()
        self.assertAlmostEqual(34.0522, p.node_quality["n1"]["lat"], places=4)
        self.assertIn("没有", p.ipq_health_view()["geo"]["last_fail"]["reason"] +
                      p.ipq_health_view()["geo"]["last_run"]["reason"])

    def test_budget_and_cap_truncation_are_counted_not_fabricated(self):
        p = self._pool(nodes=("n1", "n2", "n3"),
                       ips={"n1": "1.1.1.1", "n2": "2.2.2.2", "n3": "3.3.3.3"})
        self._batch(p, calls=[])
        with unittest.mock.patch.object(m, "IPQ_BUDGET_S", 0):
            res = p.check_ip_quality()
        self.assertEqual(3, res["skipped_budget"])
        self.assertEqual(0, res["probed"])
        self.assertEqual({}, p.node_quality, "预算截断不编造任何记录")
        self.assertEqual(3, p.ipq_health_view()["geo"]["skipped_budget"])
        with unittest.mock.patch.object(m, "IPQ_MAX_IPS", 1):
            res = p.check_ip_quality()
        self.assertEqual(2, res["skipped_cap"])
        self.assertEqual(1, len([r for r in p.node_quality.values() if r.get("lat") is not None]),
                         "上限只允许 1 个 IP 查到情报")
        self.assertEqual(2, p.ipq_health_view()["geo"]["skipped_cap"])

    def test_no_delay_and_deleted_nodes_are_not_probed_or_left_behind(self):
        p = self._pool(nodes=("live", "slow"))
        p.last_delays = {"live": 80, "slow": "x"}
        p._ipq_cache["node_ip"]["gone"] = {"ip": "9.9.9.9", "ts": time.time()}
        p.node_quality["gone"] = {"ip": "9.9.9.9", "lat": 1.0, "lon": 2.0,
                                  "ts": time.time()}
        probed = []
        p._exit_ip_via_probe = lambda node: probed.append(node) or "4.4.4.4"
        batch = self._batch(p, calls=[])
        p.check_ip_quality()
        self.assertEqual(["live"], probed, "无延迟节点不探测")
        self.assertNotIn("slow", p.node_quality, "无延迟节点不新建记录")
        self.assertNotIn("gone", p.node_quality, "已删节点不残留")
        self.assertNotIn("gone", p._ipq_cache["node_ip"], "已删节点的 IP 缓存清理")
        with open(p._ipq_path, encoding="utf-8") as fh:
            written = json.load(fh)
        self.assertEqual(["live"], list(written["nodes"]))
        self.assertEqual(["live"], list(written["node_ip"]))
        self.assertEqual([["4.4.4.4"]], batch, "只对 live 的出口 IP 外呼")

    def test_old_ipq_json_without_geo_ts_reads_and_reuses(self):
        p = self._pool(nodes=("old",))
        now = time.time()
        with open(p._ipq_path, "w", encoding="utf-8") as fh:
            json.dump({
                "nodes": {"old": {"ip": "5.5.5.5", "score": 88, "kind": "住宅",
                                  "country": "DE", "city": "Berlin",
                                  "lat": 52.52, "lon": 13.405, "ts": now,
                                  "ip_ts": now, "info_ts": now}},
                "ips": {"5.5.5.5": {"query": "5.5.5.5", "country": "DE",
                                    "city": "Berlin", "lat": 52.52, "lon": 13.405,
                                    "isp": "Old ISP", "ts": now}},
                "node_ip": {"old": {"ip": "5.5.5.5", "ts": now}},
            }, fh)
        p._load_ipq()
        calls = self._batch(p, calls=[])
        p.check_ip_quality()
        self.assertEqual([], calls, "旧格式 ips.ts 仍在 48h 内 → 不重复外呼")
        rec = p.node_quality["old"]
        self.assertEqual("DE", rec["country"])
        self.assertEqual(52.52, rec["lat"])
        self.assertEqual(88, p._qscore("old"), "纯度记录与分数口径保留")
        self.assertIsInstance(rec["info_ts"], float)
        # 旧 ipq.json 里只有国家/城市、lat/lon 是 null 的记录：即使 ts 在 48h 内
        # 也不算地理缓存命中，必须补查一次拿到真实经纬度（生产升级后补得齐）。
        p._load_ipq()
        p._ipq_cache["ips"]["5.5.5.5"]["lat"] = None
        p._ipq_cache["ips"]["5.5.5.5"]["lon"] = None
        p.node_quality["old"]["lat"] = None
        p.node_quality["old"]["lon"] = None
        calls = self._batch(p, calls=[])
        p.check_ip_quality()
        self.assertEqual([["5.5.5.5"]], calls,
                         "缺经纬度的旧情报要被重新查询，不能一直复用 null")
        self.assertIsInstance(p.node_quality["old"]["lat"], float)

    def test_refresh_delays_runs_geo_even_when_purity_off(self):
        p = self._pool()
        p.ctrl.group_delay.return_value = {"n1": 100, "n2": "x"}
        calls = self._batch(p)
        out = p.refresh_delays()
        self.assertIsNotNone(out.ipq, "纯度关掉时 refresh_delays 仍要触发地理分析")
        self.assertTrue(out.ipq["geo_enabled"])
        self.assertEqual(1, len(calls))
        self.assertEqual("1.2.3.4", p.node_quality["n1"]["ip"])
        self.assertNotIn("n2", p.node_quality)

    def test_geo_refresh_keeps_old_purity_freshness(self):
        # 退回修复（第 2 问）：纯度关闭时地理刷新只更新位置，不许把旧纯度记录的
        # info_ts 改成 geo_ts=now，否则 _qscore 会把过期分当新鲜的（3 天前的 95
        # 分会从 60 变回 95）；旧格式缺 info_ts 的按 ts 语义保留。
        p = self._pool(nodes=("expired", "legacy", "fresh"))
        p.settings["ipq_enabled"] = 0
        now = time.time()
        old_info = now - 3 * 86400
        fresh_info = now - 3600
        common = {"kind": "住宅", "country": "DE", "city": "Berlin",
                  "lat": 52.52, "lon": 13.405}
        p.node_quality = {
            "expired": dict(common, ip="5.5.5.5", score=95,
                            ts=old_info, ip_ts=old_info, info_ts=old_info),
            "legacy": dict(common, ip="6.6.6.6", score=95,
                           ts=old_info, ip_ts=old_info),
            "fresh": dict(common, ip="7.7.7.7", score=95,
                          ts=fresh_info, ip_ts=fresh_info, info_ts=fresh_info),
        }
        p._ipq_cache["ips"] = {
            "5.5.5.5": {"query": "5.5.5.5", "country": "DE", "city": "Berlin",
                        "lat": 52.52, "lon": 13.405, "isp": "Old", "ts": old_info},
            "6.6.6.6": {"query": "6.6.6.6", "country": "DE", "city": "Berlin",
                        "lat": 52.52, "lon": 13.405, "isp": "Old", "ts": old_info},
            # 有国家/城市但缺经纬度的旧情报：即使 ts 在 48h 内也强制补查地理。
            "7.7.7.7": {"query": "7.7.7.7", "country": "DE", "city": "Berlin",
                        "lat": None, "lon": None, "isp": "Old", "ts": fresh_info},
        }
        p._ipq_cache["node_ip"] = {
            "expired": {"ip": "5.5.5.5", "ts": old_info},
            "legacy": {"ip": "6.6.6.6", "ts": old_info},
            "fresh": {"ip": "7.7.7.7", "ts": fresh_info},
        }
        p._exit_ip_via_probe = lambda node: {
            "expired": "5.5.5.5", "legacy": "6.6.6.6", "fresh": "7.7.7.7"}[node]
        calls = self._batch(p, calls=[])
        res = p.check_ip_quality()
        self.assertEqual("ok", res["status"])
        self.assertEqual(1, len(calls), "三个过期 IP 合在一轮批量里查一次")
        self.assertEqual(["5.5.5.5", "6.6.6.6", "7.7.7.7"], sorted(calls[0]),
                         "过期/缺经纬度的地理情报这一轮都要补查")
        # 过期的 95 分仍然过期（60），没被地理刷新救活；info_ts 原样不动。
        self.assertEqual(60, p._qscore("expired"))
        self.assertEqual(old_info, p.node_quality["expired"]["info_ts"])
        self.assertEqual(95, p.node_quality["expired"]["score"],
                         "纯度分与纯度字段原样保留")
        self.assertEqual("US", p.node_quality["expired"]["country"],
                         "地理/位置照常刷新")
        self.assertAlmostEqual(34.0522, p.node_quality["expired"]["lat"], places=4)
        # 旧格式没有 info_ts：按旧语义（ts）保留新鲜度，不能被改成 now。
        self.assertEqual(60, p._qscore("legacy"))
        self.assertEqual(old_info, p.node_quality["legacy"]["info_ts"])
        # 48h 内仍新鲜的 95 分保持 95，info_ts 不被改成 geo_ts=now。
        self.assertEqual(95, p._qscore("fresh"))
        self.assertEqual(fresh_info, p.node_quality["fresh"]["info_ts"])
        self.assertAlmostEqual(34.0522, p.node_quality["fresh"]["lat"], places=4)

    def test_analyze_delays_scope_keeps_purity_ledger_and_old_info_ts_when_off(self):
        # item 221：测速后按需 analyze_delays(scope) 只分析传入节点；ipq_enabled=0 时
        # 地理刷新不得推进纯度账本，也不得把旧纯度记录的 info_ts 改成现在。
        p = self._pool(nodes=("n1",))
        p.settings["ipq_enabled"] = 0
        now = time.time()
        old_info = now - 3 * 86400
        p.node_quality = {"n1": {
            "ip": "1.2.3.4", "kind": "住宅", "score": 95,
            "country": "DE", "city": "Berlin", "lat": 52.52, "lon": 13.405,
            "ts": old_info, "ip_ts": old_info, "info_ts": old_info}}
        p._ipq_cache["ips"] = {"1.2.3.4": {
            "query": "1.2.3.4", "country": "DE", "city": "Berlin",
            "lat": 52.52, "lon": 13.405, "isp": "Old", "ts": old_info}}
        p._ipq_cache["node_ip"] = {"n1": {"ip": "1.2.3.4", "ts": now - 60}}
        old_run = now - 7200
        old_ok = now - 3 * 86400
        p.ipq_health = {
            "last_run_ts": old_run,
            "last_ok_ts": old_ok,
            "failures": 2,
            "last_fail": {"ts": old_run, "reason": "旧失败原因", "source": "ip-api"},
            "last_status": "fail",
            "last_run": {"ts": old_run, "status": "fail", "probed": 1,
                         "quality_updated": False, "reason": "旧失败原因"},
            "last_skip": {"ts": old_run, "reason": "旧跳过原因"},
            "sources": {"ip-api": {"ok": False, "asked": 1, "answered": 0,
                                   "failed": 1, "reason": "旧失败原因"}},
            "skipped_budget": 5,
            "skipped_cap": 4,
        }
        ledger_before = {k: json.loads(json.dumps(v)) for k, v in
                         p.ipq_health.items() if k != "geo"}
        calls = self._batch(p, calls=[])
        res = p.analyze_delays(["n1"])
        self.assertIn(res.get("status"), ("ok", "skip", "partial"))
        self.assertEqual(old_info, p.node_quality["n1"]["info_ts"],
                         "ipq_enabled=0 地理刷新不得改写旧纯度 info_ts")
        self.assertEqual(95, p.node_quality["n1"]["score"],
                         "ipq_enabled=0 不得改写纯度分")
        for k, v in ledger_before.items():
            if k == "sources":
                continue  # 四个源计数是这一轮调用的证据，与纯度账本时间线分开
            self.assertEqual(v, p.ipq_health.get(k),
                             "ipq_enabled=0 不得改写纯度 health 账本字段 %s" % k)

    def test_geo_refresh_does_not_touch_purity_health_ledger(self):
        # 退回修复（第 2 问）：纯度关闭时地理运行只写 ipq_health.geo，不改顶层
        # 纯度账本（last_ok_ts / failures / last_run / last_fail / last_skip…）。
        p = self._pool(nodes=("n1",))
        p.settings["ipq_enabled"] = 0
        now = time.time()
        old_run = now - 7200
        old_ok = now - 3 * 86400
        p.ipq_health = {
            "last_run_ts": old_run,
            "last_ok_ts": old_ok,
            "failures": 2,
            "last_fail": {"ts": old_run, "reason": "旧失败原因", "source": "ip-api"},
            "last_status": "fail",
            "last_run": {"ts": old_run, "status": "fail", "probed": 1,
                         "quality_updated": False, "reason": "旧失败原因"},
            "last_skip": {"ts": old_run, "reason": "旧跳过原因"},
            "sources": {"ip-api": {"ok": False, "asked": 1, "answered": 0,
                                   "failed": 1, "reason": "旧失败原因"}},
            "skipped_budget": 5,
            "skipped_cap": 4,
        }
        top_before = json.loads(json.dumps(p.ipq_health))
        self._batch(p, calls=[])
        res = p.check_ip_quality()
        self.assertEqual("ok", res["status"])
        top = p.ipq_health
        for key, val in top_before.items():
            self.assertEqual(val, top[key], "纯度关闭下地理成功不改顶层 %s" % key)
        g = top["geo"]
        self.assertEqual("ok", g["last_status"])
        self.assertEqual(0, g["failures"])
        self.assertIsNotNone(g["last_ok_ts"])
        self.assertGreater(g["last_run_ts"], old_run)
        view = p.ipq_health_view()
        self.assertEqual(2, view["failures"], "视图顶层仍是旧纯度失败数")
        self.assertEqual(old_ok, view["last_ok_ts"], "视图顶层 last_ok_ts 不前进")
        self.assertEqual("ok", view["geo"]["last_status"])
        # 地理失败：只累 geo.failures，顶层 failures/last_fail/last_status 都不动。
        p._ipq_cache["node_ip"] = {}
        p._exit_ip_via_probe = lambda node: None
        res = p.check_ip_quality()
        self.assertEqual("fail", res["status"])
        top = p.ipq_health
        for key, val in top_before.items():
            self.assertEqual(val, top[key], "纯度关闭下地理失败不改顶层 %s" % key)
        self.assertEqual(1, top["geo"]["failures"])
        self.assertIn("没有探到", top["geo"]["last_fail"]["reason"])
        # 地理 skip（没有可测节点）：也只进 geo.last_skip，不动顶层 last_skip。
        p.last_delays = {}
        res = p.check_ip_quality()
        self.assertEqual("skip", res["status"])
        top = p.ipq_health
        for key, val in top_before.items():
            self.assertEqual(val, top[key], "纯度关闭下地理 skip 不改顶层 %s" % key)
        self.assertTrue(top["geo"]["last_skip"] is not None)
        self.assertIn("没有测出延迟", top["geo"]["last_skip"]["reason"])

    def test_startup_reload_pending_geo_runs_on_next_auto_tick(self):
        # reload() 置的 _geo_pending：自动测速线程下一拍先跑一次地理分析，
        # 不需要人工点测速；auto_test_s=0 也覆盖（有盘上旧延迟就能补位置）。
        p = self._pool()
        p.settings["auto_test_s"] = 0
        p._geo_pending = True
        p._supervise = lambda: None
        called = []
        p.check_ip_quality = lambda: called.append("geo") or {"status": "ok"}
        ticks = []

        class Stop:
            def wait(self, _timeout):
                ticks.append(1)
                return len(ticks) > 1

        p._auto_stop = Stop()
        p._next_auto = 0.0
        p._auto_fail = 0
        p._auto_loop()
        self.assertEqual(["geo"], called)
        self.assertFalse(p._geo_pending)


class TestSlowExitIpFallback(unittest.TestCase):
    """item 206 追加修复：慢/超时节点出口 IP 探测健壮化。

    生产 2 个 1199/1219ms 节点（availability=timeout）因 `_exit_ip_via_port` 只试
    单一 `http://api.ipify.org` + 一次 8s，拿不到出口 IP。这里锁定：多端点回退并且
    拒绝非 IP、慢节点自适应超时且不被 max_ms 排除、全失败不编造且原因可见可重试、
    每节点尝试有上限且失败不挤光全局预算（skipped_budget 与探了没探到分开）。
    """

    class _Resp:
        def __init__(self, body):
            self._body = body if isinstance(body, bytes) else str(body).encode()

        def read(self, *args):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _pool(self, nodes=("n1",), delays=None, ipq_enabled=0):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["ipq_enabled"] = ipq_enabled
        p.settings["auto_test_s"] = 1800
        p.settings["max_ms"] = 500
        p._lock = threading.RLock()
        p.node_list = list(nodes)
        p.node_types = {n: "ss" for n in nodes}
        p.last_delays = dict(delays or {n: 100 for n in nodes})
        p.last_delays_ts = time.time()
        p._ipq_cache = {"ips": {}, "node_ip": {}}
        p.node_quality = {}
        p.disabled_nodes = set()
        p.ipq_port = 65534
        p.runtime_ok = True
        p.proc = None
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.controller_addr = "127.0.0.1:9090"
        p.port_entries = []
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.sources = []
        p.state_errors = []
        p.runtime_dir = tempfile.mkdtemp(prefix="mpool-slow-geo-")
        self.addCleanup(shutil.rmtree, p.runtime_dir, True)
        p.cfg_dir = p.runtime_dir
        p._ipq_path = os.path.join(p.runtime_dir, "ipq.json")
        p.cache = m.DelayCache()
        for name in nodes:
            d = p.last_delays.get(name)
            p.cache.put(name, d if isinstance(d, int) else 100)
        p.ctrl = unittest.mock.Mock()
        p.ctrl.version.return_value = {"version": "vX"}
        p.ctrl.select.return_value = None
        p._core_lost = lambda: None
        p.logs = []
        p.log = p.logs.append
        p._ipq_query = lambda ips: (
            {ip: {"query": ip, "country": "US", "city": "Los Angeles",
                  "lat": 34.0522, "lon": -118.2437, "isp": "Home ISP",
                  "as": "AS1", "proxy": False, "hosting": False,
                  "mobile": False} for ip in ips}, None)
        return p

    def _opener(self, handler):
        calls = []

        class Opener:
            def __init__(self):
                self.addheaders = []

            def open(self, req, timeout=None):
                url = getattr(req, "full_url", str(req))
                calls.append({"url": url, "timeout": timeout})
                return handler(url, timeout, calls)

        patcher = unittest.mock.patch.object(
            m.urllib.request, "build_opener", lambda *a, **k: Opener())
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_first_endpoint_failure_falls_back_to_second_valid_ip(self):
        p = self._pool(nodes=("twslow",), delays={"twslow": 1219})

        def handler(url, timeout, calls):
            if url == m.EXIT_IP_ENDPOINTS[0]:
                raise socket.timeout("timed out")
            if url == m.EXIT_IP_ENDPOINTS[1]:
                return self._Resp("203.0.113.7\n")
            raise AssertionError("第二个端点已成功，不该再问后面的：%s" % url)

        calls = self._opener(handler)
        ip = p._exit_ip_via_probe("twslow")
        self.assertEqual("203.0.113.7", ip)
        self.assertEqual([m.EXIT_IP_ENDPOINTS[0], m.EXIT_IP_ENDPOINTS[1]],
                         [c["url"] for c in calls],
                         "按顺序回退且每个端点各请求一次")
        self.assertTrue(all(c["timeout"] >= m.EXIT_IP_MIN_TIMEOUT_S
                            for c in calls), calls)
        p.ctrl.select.assert_called_once_with(m.GROUP_PROBE, "twslow")

    def test_html_and_empty_responses_are_rejected_and_move_on(self):
        p = self._pool()
        responses = {
            m.EXIT_IP_ENDPOINTS[0]: "<html><body>blocked</body></html>",
            m.EXIT_IP_ENDPOINTS[1]: "   \n",
            m.EXIT_IP_ENDPOINTS[2]: "2001:db8::1",
        }

        def handler(url, timeout, calls):
            if url in responses:
                return self._Resp(responses[url])
            raise AssertionError("第三个端点已返回有效 IP，不该再问后面的：%s" % url)

        calls = self._opener(handler)
        ip = p._exit_ip_via_probe("n1")
        self.assertEqual("2001:db8::1", ip, "HTML/空回执不能当 IP，IPv6 要认")
        self.assertEqual(list(m.EXIT_IP_ENDPOINTS[:3]),
                         [c["url"] for c in calls])

    def test_slow_nodes_stay_candidates_and_get_adaptive_timeout(self):
        p = self._pool(nodes=("slow", "veryslow"),
                       delays={"slow": 1219, "veryslow": 4000})

        def handler(url, timeout, calls):
            return self._Resp("198.51.100.7")

        calls = self._opener(handler)
        res = p.check_ip_quality()
        self.assertEqual("ok", res["status"])
        self.assertEqual(2, res["probed"])
        self.assertEqual(2, res["candidates"])
        self.assertEqual([8.0, 12.0],
                         [float(c["timeout"]) for c in calls],
                         "自适应超时：不低于 8s，按 3×已知延迟放宽（上限 15s）")
        rows = {r["name"]: r for r in p.nodes_view(dedupe=False)}
        self.assertEqual("timeout", rows["slow"]["availability"],
                         "1219ms > max_ms(500) 是超门限，但仍是有延迟节点")
        self.assertEqual("measured", rows["slow"]["geo_source"],
                         "慢/超门限节点也要拿到实测出口 IP 与地理")
        self.assertEqual("198.51.100.7", rows["slow"]["ip"])
        self.assertAlmostEqual(34.0522, rows["slow"]["lat"], places=4)
        self.assertAlmostEqual(-118.2437, rows["slow"]["lon"], places=4)
        self.assertIsInstance(rows["slow"]["ip_ts"], float)
        self.assertIsInstance(rows["slow"]["info_ts"], float)
        self.assertEqual({}, p.ipq_health_view()["geo"]["node_failures"])

    def test_all_endpoints_fail_keeps_old_record_and_retries_next_round(self):
        p = self._pool(nodes=("old", "fresh"))
        now = time.time()
        old_rec = {
            "ip": "198.51.100.1", "country": "US", "city": "Los Angeles",
            "lat": 34.0522, "lon": -118.2437, "isp": "Home ISP", "as": "AS1",
            "proxy": False, "hosting": False, "mobile": False,
            "ts": now - 3600, "ip_ts": now - 3600, "info_ts": now - 60,
            "score": None, "kind": "", "score_parts": 0, "sources": [],
        }
        p.node_quality["old"] = dict(old_rec)
        p._ipq_cache["node_ip"]["old"] = {
            "ip": "198.51.100.1", "ts": now - m.NODE_IP_TTL - 60}
        p._ipq_cache["ips"]["198.51.100.1"] = {
            "query": "198.51.100.1", "country": "US", "city": "Los Angeles",
            "lat": 34.0522, "lon": -118.2437, "isp": "Home ISP", "as": "AS1",
            "geo_ts": now - 60, "ts": now - 60}
        old_ip_cache = dict(p._ipq_cache["node_ip"]["old"])

        def fail_handler(url, timeout, calls):
            if url == m.EXIT_IP_ENDPOINTS[0]:
                raise socket.timeout("timed out")
            return self._Resp("<html>challenge</html>")

        calls = self._opener(fail_handler)
        res = p.check_ip_quality()
        self.assertEqual("fail", res["status"])
        self.assertEqual(0, res["probed"])
        self.assertEqual(0, res["skipped_budget"],
                         "两个节点都启动了探测，只是都没探到；不是预算跳过")
        self.assertEqual(old_rec, p.node_quality["old"],
                         "全失败不覆盖同节点旧记录（ip_ts/info_ts/坐标都不改写成 now）")
        self.assertNotIn("fresh", p.node_quality, "全失败不编造新记录")
        self.assertEqual(old_ip_cache, p._ipq_cache["node_ip"]["old"])
        self.assertNotIn("fresh", p._ipq_cache["node_ip"],
                         "失败节点不写成功缓存，下一轮仍会重试")
        self.assertEqual(now - 60, p._ipq_cache["ips"]["198.51.100.1"]["geo_ts"],
                         "旧 IP 情报保留不改写成 now")
        self.assertEqual({"198.51.100.1"}, set(p._ipq_cache["ips"]),
                         "全失败不新增 IP 情报缓存")

        health = p.ipq_health_view()
        geo = health["geo"]
        self.assertEqual({"old", "fresh"}, set(geo["node_failures"]))
        why = geo["node_failures"]["old"]
        self.assertIn("出口 IP 探测失败", why["reason"])
        self.assertIn("超时", why["reason"])
        self.assertIn("回执不是 IP", why["reason"])
        self.assertEqual(list(m.EXIT_IP_ENDPOINTS),
                         [t["endpoint"] for t in why["tried"]],
                         "失败原因记录尝试过的每个端点")
        self.assertEqual("超时", why["tried"][0]["error"])
        self.assertEqual("回执不是 IP", why["tried"][1]["error"])
        self.assertIn("没有探到", geo["last_fail"]["reason"])
        self.assertNotIn("预算", geo["last_fail"]["reason"],
                         "没被预算截断时不许把失败说成没轮到")
        self.assertIsInstance(why["ts"], float)
        self.assertIsInstance(why["age_s"], (int, float))

        # 下一轮（缓存已过期/没有缓存）仍然重试，并且成功后清掉失败原因。
        first_fail_ts = why["ts"]
        success_calls = []
        resp_cls = self._Resp

        class OkOpener:
            addheaders = []

            def open(self, req, timeout=None):
                url = getattr(req, "full_url", str(req))
                success_calls.append(url)
                return resp_cls("198.51.100.2")

        with unittest.mock.patch.object(
                m.urllib.request, "build_opener", lambda *a, **k: OkOpener()):
            res2 = p.check_ip_quality()
        self.assertEqual("ok", res2["status"])
        self.assertEqual(2, res2["probed"])
        self.assertGreater(len(success_calls), 0)
        self.assertEqual({"old", "fresh"}, set(p.node_quality))
        self.assertEqual("198.51.100.2", p.node_quality["old"]["ip"])
        self.assertGreater(p.node_quality["old"]["ip_ts"], old_rec["ip_ts"])
        self.assertGreaterEqual(p.node_quality["old"]["ts"], first_fail_ts)
        self.assertEqual({}, p.ipq_health_view()["geo"]["node_failures"],
                         "成功后清掉该节点的失败原因（不残留旧失败）")

    def test_failed_slow_node_is_bounded_and_does_not_starve_other_nodes(self):
        p = self._pool(nodes=("dead", "a", "b", "c"),
                       delays={"dead": 1219, "a": 100, "b": 100, "c": 100})
        clock = [1_700_000_000.0]
        current = {"node": ""}

        def fake_time():
            return clock[0]

        def select(group, node):
            current["node"] = node

        p.ctrl.select.side_effect = select
        events = []

        def handler(url, timeout, calls):
            events.append((current["node"], url, timeout))
            if current["node"] == "dead":
                clock[0] += float(timeout)
                raise socket.timeout("timed out")
            return self._Resp("198.51.100.%d" % (10 + ord(current["node"][0]) % 20))

        self._opener(handler)
        with unittest.mock.patch.object(m.time, "time", fake_time):
            res = p.check_ip_quality()
        dead = [e for e in events if e[0] == "dead"]
        self.assertEqual(list(m.EXIT_IP_ENDPOINTS[:2]),
                         [e[1] for e in dead],
                         "慢/失败节点在每节点总尝试上限内最多试两个 8s 端点")
        self.assertLessEqual(clock[0] - 1_700_000_000.0,
                             m.IPQ_NODE_ATTEMPT_BUDGET_S + 0.01,
                             "单节点消耗不超过每节点尝试上限")
        self.assertEqual(3, res["probed"], "失败节点之后其余节点仍被探测")
        self.assertEqual(0, res["skipped_budget"],
                         "一个慢/全失败节点不使其余节点被跳过")
        self.assertEqual("partial", res["status"])
        health = p.ipq_health_view()["geo"]
        self.assertEqual({"dead"}, set(health["node_failures"]))
        self.assertIn("超时", health["node_failures"]["dead"]["reason"])
        self.assertIn("没有探到", health["last_fail"]["reason"])
        self.assertNotIn("预算", health["last_fail"]["reason"])
        self.assertEqual({"a", "b", "c"},
                         set(p.node_quality) - {"dead"},
                         "其余节点都拿到了实测记录")
        self.assertNotIn("dead", p.node_quality, "失败节点不写成功缓存")

    def test_budget_exhaustion_counts_skipped_separately_from_failure(self):
        p = self._pool(nodes=("dead", "x", "y", "z"),
                       delays={"dead": 1219, "x": 100, "y": 100, "z": 100})
        clock = [1_700_000_000.0]
        current = {"node": ""}

        def fake_time():
            return clock[0]

        def select(group, node):
            current["node"] = node

        p.ctrl.select.side_effect = select

        def handler(url, timeout, calls):
            if current["node"] == "dead":
                clock[0] += float(timeout)
                raise socket.timeout("timed out")
            return self._Resp("198.51.100.9")

        self._opener(handler)
        with unittest.mock.patch.object(m, "IPQ_BUDGET_S", 20), \
                unittest.mock.patch.object(m.time, "time", fake_time):
            res = p.check_ip_quality()
        self.assertEqual(0, res["probed"])
        self.assertEqual(3, res["skipped_budget"],
                         "剩余预算不足 8s 时不再启动新节点，如实记 skipped_budget")
        self.assertIn("没有探到", res["reason"])
        self.assertIn("预算", res["reason"],
                      "预算跳过与「探了没探到」分开说：%s" % res["reason"])
        health = p.ipq_health_view()["geo"]
        self.assertEqual(3, health["skipped_budget"])
        self.assertEqual({"dead"}, set(health["node_failures"]),
                         "只把真正探过且失败的节点列入失败原因")
        self.assertEqual({}, p.node_quality, "失败/预算跳过都不编造记录")
        self.assertNotIn("x", p._ipq_cache["node_ip"])
        self.assertIn("dead", res.get("node_failures", {}))


class TestBrokenStateFilesAreNotSilentlyEmpty(unittest.TestCase):
    """状态文件读不出来 ≠ 没有状态（2026-12-13，item 91）。

    runtime/ 与 configs/ 下这几个 JSON 是这台机器上唯一的记录：端口条目、设置、订阅
    索引、本地节点身份、禁用的节点。它们的读法长期是 `except (OSError, ValueError): return []`
    ——于是「文件半截」和「第一次跑」长得一模一样，而第一次保存就把坏文件整份盖掉。

    实测（本文件就是那三条的形状）：
      · 半截的 port_entries.json → 面板「0 条端口条目」，下一次重载把 listener 全拆掉；
      · 半截的 local.json → 悄悄换一套 uuid/path 并**立刻覆盖**，之前粘进客户端的地址失效；
      · 半截的 settings.json → 出厂值启动（分区开关、门限都回到默认）。
    """

    def _root(self):
        d = tempfile.mkdtemp(prefix="mpool-state-")
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def _pool(self, root):
        p = m.Pool(root, os.path.join(root, "mihomo"), "127.0.0.1:9090")
        p.log = lambda msg: None
        return p

    def _runtime(self, root):
        return os.path.join(root, "runtime")

    def _write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def _half(self, s):
        """半截 JSON：写到第 n 个字符时进程被 kill 的形状。"""
        return s[:max(1, len(s) * 2 // 3)]

    def _evidence(self, root, name):
        """找出 <name>.broken-<ts> 这份证据：port_entries/local 在 runtime/，sources 在 configs/。"""
        hits = []
        for d in (self._runtime(root), os.path.join(root, "configs")):
            if not os.path.isdir(d):
                continue
            hits += [os.path.join(d, f) for f in os.listdir(d) if f.startswith(name + ".broken-")]
        self.assertEqual(1, len(hits), "%s 的原文件应该整份留在旁边：%s" % (name, hits))
        with open(hits[0], encoding="utf-8") as fh:
            return os.path.basename(hits[0]), fh.read()

    # ── 三个「丢了就等于白配一次」的文件 ──

    def test_half_written_port_entries_is_reported_not_treated_as_empty(self):
        root = self._root()
        raw = json.dumps({"entries": [
            {"port": 22001, "mode": "random", "members": ["a"]},
            {"port": 22002, "mode": "chain", "members": ["b"], "via": "c"},
        ]}, ensure_ascii=False)
        path = os.path.join(self._runtime(root), "port_entries.json")
        self._write(path, self._half(raw))

        p = self._pool(root)
        self.assertEqual([], p.port_entries, "读不出来时只能按没有条目启动")
        self.assertEqual(["port_entries.json"], [e["file"] for e in p.state_errors],
                         "必须说出是哪份文件读不出来")
        err = p.state_errors[0]
        self.assertIn("listener", err["consequence"],
                      "要说清代价：这一次重载会把 listener 全拆掉 → " + err["consequence"])
        self.assertTrue(err["kept_moved"])
        kept, text = self._evidence(root, "port_entries.json")
        # 证据是**原文件**，不是空文件：从这里还能手工救回 22001/22002。
        self.assertEqual(self._half(raw), text)
        self.assertIn("22002", text)
        self.assertFalse(os.path.exists(path), "坏文件挪走之后原位要空出来，后面才写得进新文件")

    def test_half_written_local_json_keeps_the_old_identity_as_evidence(self):
        root = self._root()
        old = {"uuid": "11111111-2222-3333-4444-555555555555", "path": "/ws-aaaaaaaa",
               "cf_base": "monkeycode-ai.live"}
        path = os.path.join(self._runtime(root), "local.json")
        self._write(path, self._half(json.dumps(old)))

        p = self._pool(root)
        self.assertNotEqual(old["uuid"], p.local["uuid"],
                            "读不出来只能新生成一套——但要留证据、要说出来")
        self.assertEqual(["local.json"], [e["file"] for e in p.state_errors])
        self.assertIn("客户端", p.state_errors[0]["consequence"],
                      "代价要写清楚：客户端里粘好的地址会连不上")
        _kept, text = self._evidence(root, "local.json")
        self.assertIn(old["uuid"], text, "旧 uuid 必须还在证据里，否则救不回来")
        # 新身份要真的落盘：重启不能又换一套（否则每次重启客户端都失效一次）。
        again = self._pool(root)
        self.assertEqual(p.local["uuid"], again.local["uuid"])
        self.assertEqual([], again.state_errors)
        _errs, hist = again.state_reports()
        self.assertEqual([_kept], [h["file"] for h in hist],
                         "重启后本次错误没了，但盘上的证据要一直报着")
        self.assertTrue(hist[0]["age_text"].endswith("前"),
                        "历史证据要说清是多久以前的 → %r" % (hist[0]["age_text"],))

    def test_half_written_settings_is_reported_not_treated_as_first_run(self):
        root = self._root()
        path = os.path.join(self._runtime(root), "settings.json")
        self._write(path, self._half(json.dumps(
            {"max_ms": 1200, "country_zones": 1, "country_threshold_ms": 900})))
        p = self._pool(root)
        self.assertEqual(500, p.settings["max_ms"], "读不出来只能按出厂值启动")
        self.assertEqual(["settings.json"], [e["file"] for e in p.state_errors])
        self.assertIn("分区", p.state_errors[0]["consequence"])
        _kept, text = self._evidence(root, "settings.json")
        self.assertIn("1200", text)

    def test_half_written_sources_index_is_reported(self):
        root = self._root()
        path = os.path.join(root, "configs", "sources.json")
        self._write(path, self._half(json.dumps(
            [{"id": "main", "name": "主订阅", "kind": "url"}], ensure_ascii=False)))
        p = self._pool(root)
        self.assertEqual([], p.sources)
        self.assertEqual(["sources.json"], [e["file"] for e in p.state_errors])
        _kept, text = self._evidence(root, "sources.json")
        self.assertIn("主订阅", text, "订阅的地址/名字还在证据里，能人工找回")

    def test_empty_secret_is_reported_instead_of_looking_like_a_dead_core(self):
        root = self._root()
        self._write(os.path.join(self._runtime(root), "secret"), "")
        p = self._pool(root)
        self.assertTrue(p.secret, "空密钥等于控制口不设防，必须换一个")
        self.assertEqual(["secret"], [e["file"] for e in p.state_errors],
                         "不然「内核连不上控制口」会被当成内核挂了")
        again = self._pool(root)
        self.assertEqual(p.secret, again.secret, "新密钥要落盘，重启不能又换一次")
        self.assertEqual([], again.state_errors)

    # ── 不许有假阳性 ──

    def test_a_fresh_install_says_nothing(self):
        p = self._pool(self._root())
        self.assertEqual([], p.state_errors, "文件不存在 = 第一次跑，不是坏状态")
        _errs, hist = p.state_reports()
        self.assertEqual([], hist)

    def test_healthy_files_are_read_normally_and_say_nothing(self):
        root = self._root()
        rt = self._runtime(root)
        os.makedirs(rt, exist_ok=True)
        self._write(os.path.join(rt, "port_entries.json"), json.dumps(
            {"entries": [{"port": 22001, "mode": "random", "members": ["a"]}]}))
        self._write(os.path.join(rt, "settings.json"), json.dumps(
            {"max_ms": 1200, "country_zones": 1}))
        self._write(os.path.join(root, "configs", "sources.json"), json.dumps(
            [{"id": "main", "name": "主订阅", "kind": "url"}]))
        p = self._pool(root)
        self.assertEqual([], p.state_errors, "好文件不许报故障")
        self.assertEqual([22001], [e["port"] for e in p.port_entries])
        self.assertEqual(1200, p.settings["max_ms"])
        self.assertEqual(["main"], [s["id"] for s in p.sources])

    # ── status 是面板唯一的入口：这里没有的，面板就说不出 ──

    def test_status_carries_what_went_wrong(self):
        root = self._root()
        path = os.path.join(self._runtime(root), "port_entries.json")
        self._write(path, self._half(json.dumps({"entries": [{"port": 22001}]})))
        p = self._pool(root)
        p.ctrl = unittest.mock.Mock()
        p.ctrl.version.side_effect = m.ControllerError("down")
        st = p.status()
        self.assertEqual(["port_entries.json"], [e["file"] for e in st["state_errors"]])
        self.assertEqual([], st["state_history"])

    # ── 写盘：失败的那一次不许伤到上一份 ──

    def _savers(self, p):
        return [
            ("port_entries", lambda: p._save_port_entries(),
             p._entries_path, json.dumps({"entries": [{"port": 22001}]})),
            ("settings", lambda: p.save_settings(),
             p.settings_path, json.dumps({"max_ms": 1200})),
            ("sources", lambda: p._save_sources(),
             p.sources_index_path, json.dumps([{"id": "main"}])),
            ("disabled", lambda: p._save_disabled(),
             p._disabled_path, json.dumps(["a"])),
            ("ipq", lambda: p._save_ipq(),
             p._ipq_path, json.dumps({"nodes": {}})),
            ("last_delays", lambda: p._save_last_delays({"a": 100}),
             p._last_delays_path(), json.dumps({"a": 100})),
        ]

    def test_a_failed_save_leaves_the_previous_file_intact(self):
        # 这正是「半截文件」的来源之一：写的时候进程/系统出错。先写 .tmp 再 rename
        # 的话，失败只毁掉 .tmp，盘上那份还是完整的。
        p = self._pool(self._root())
        for name, save, path, previous in self._savers(p):
            with self.subTest(saver=name):
                self._write(path, previous)
                os.makedirs(path + ".tmp")      # 让 .tmp 写不进去
                try:
                    save()
                except OSError:
                    pass                        # 有的吞掉、有的抛出来，都不许改原文件
                finally:
                    shutil.rmtree(path + ".tmp", True)
                with open(path, encoding="utf-8") as fh:
                    self.assertEqual(previous, fh.read(),
                                     "%s 失败时把上一份内容写坏了" % name)

    def test_writes_land_atomically(self):
        # 判据不是「代码里出现了 os.replace」，而是**盘上真的先有 .tmp 再有目标文件**：
        # 把目标文件改名成目录（写不进去），原文件必须原样还在（见上一条）；这一条
        # 反过来钉住正常路径确实走的是 tmp + replace。
        p = self._pool(self._root())
        with unittest.mock.patch.object(m.os, "replace", wraps=os.replace) as rep:
            p._save_port_entries()
        self.assertTrue(any(str(c.args[0]).endswith(".tmp") for c in rep.call_args_list),
                        "写盘必须经过 <path>.tmp + os.replace：%r" % (rep.call_args_list,))


# ── item 117：来源那行的时间来自落盘记录或文件 mtime，不是重启那一刻 ──────────
# 「文件现在长什么样」与「这份东西什么时候进来的」是两件事：内容随时能重算
# （sha/size），时间只能从写它的那一刻拿。以前 `_source_meta()` 用
# `datetime.datetime.now()` 现编一个，于是每次重启（每次上线都会重启）面板都写
# 「导入于 <重启那一刻>」、名字从「合并 N 个来源」退回 `source.yaml`——同一页上
# 多来源表（sources.json 里导入时算好的 imported_at）与合并后那行两个说法。
class TestSourceMetaTellsWhenItCameIn(unittest.TestCase):
    """落盘记录 → 原样读回；没有记录 → 文件 mtime；都给不出 → null（绝不写 0）。"""

    def _root(self):
        d = tempfile.mkdtemp(prefix="mpool-source-meta-")
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def _pool(self, root):
        """真实 Pool：同一 root 再建一个就是「重启」（runtime/ 目录不变）。"""
        p = m.Pool(root, os.path.join(root, "mihomo"), "127.0.0.1:9090")
        p.logs = []
        p.log = p.logs.append
        return p

    @staticmethod
    def _cfg(*names, prefix="hk"):
        return ("proxies:\n" + "".join(
            "  - {name: %s, type: ss, server: %s.example.com, port: 443,"
            " cipher: aes-128-gcm, password: p}\n" % (n, prefix + str(i))
            for i, n in enumerate(names)
        ) + "rules:\n  - MATCH,DIRECT\n").encode()

    @staticmethod
    def _alive_ctrl(p):
        p.ctrl = type("C", (), {
            "version": lambda self, timeout=None: {"version": "1.19.0"},
        })()

    def _record_path(self, root):
        return os.path.join(root, "runtime", "source_meta.json")

    def _write_record(self, root, text):
        os.makedirs(os.path.dirname(self._record_path(root)), exist_ok=True)
        with open(self._record_path(root), "w", encoding="utf-8") as fh:
            fh.write(text)

    @staticmethod
    def _age_of_three_hours_ago():
        return time.time() - 3 * 3600

    @staticmethod
    def _stamp(ts):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))

    def test_restart_reads_name_and_imported_ts_back_from_the_record(self):
        root = self._root()
        p = self._pool(root)
        p.add_source(self._cfg("a-01", prefix="a"), "机场A.yaml")
        p.add_source(self._cfg("b-01", prefix="b"), "机场B.yaml")
        imported = dict(p.source_meta)
        self.assertEqual("合并 2 个来源", imported["name"])
        self.assertEqual("record", imported["ts_source"], "导入那一刻的时间是记录下来的")
        self.assertIsInstance(imported["imported_ts"], float)
        self.assertTrue(os.path.exists(self._record_path(root)), "导入后必须落盘")

        # 重启（同一 runtime 目录）：名字与导入时刻必须原样回来
        again = self._pool(root)
        self.assertEqual(imported["name"], again.source_meta["name"],
                         "重启后名字不许退回 os.path.basename(source.yaml)")
        self.assertEqual(imported["imported_ts"], again.source_meta["imported_ts"],
                         "重启后 imported_ts 不许变成重启那一刻")
        self.assertEqual(imported["imported_at"], again.source_meta["imported_at"])
        self.assertEqual("record", again.source_meta["ts_source"])
        self.assertEqual([], again.state_errors, "读得回来就不是坏状态")

    def test_record_decides_the_time_not_the_process_start_time(self):
        # 把记录改成 3 小时前（一次更早的导入），重启后仍按记录说时间：
        # 这一条与「imported_ts 相等」一起，排除「两次 now() 恰好同秒」的巧合。
        root = self._root()
        p = self._pool(root)
        with open(p.source_path, "wb") as fh:
            fh.write(self._cfg("a-01"))
        old = self._age_of_three_hours_ago()
        self._write_record(root, json.dumps(
            {"name": "合并 3 个来源", "imported_ts": old, "imported_at": self._stamp(old),
             "ts_source": "record"}, ensure_ascii=False))

        again = self._pool(root)
        self.assertEqual("合并 3 个来源", again.source_meta["name"])
        self.assertEqual(old, again.source_meta["imported_ts"])
        self.assertEqual(self._stamp(old), again.source_meta["imported_at"])
        self.assertEqual("record", again.source_meta["ts_source"])
        self.assertAlmostEqual(10800, again.source_meta["imported_age_s"], delta=10,
                               msg="年龄由记录里的时刻算，不是从 0 开始")

    def test_missing_record_falls_back_to_the_file_mtime(self):
        root = self._root()
        p = self._pool(root)
        self.assertFalse(os.path.exists(self._record_path(root)), "这一路还没写过记录")
        with open(p.source_path, "wb") as fh:
            fh.write(self._cfg("a-01"))
        old = self._age_of_three_hours_ago()
        os.utime(p.source_path, (old, old))  # 这份 source.yaml 是 3 小时前写下的

        again = self._pool(root)
        meta = again.source_meta
        self.assertEqual("file", meta["ts_source"], "没有记录时退回文件 mtime，并标明来源")
        self.assertEqual("source.yaml", meta["name"], "没有记录就照实是文件名")
        self.assertAlmostEqual(10800, meta["imported_age_s"], delta=10)
        self.assertEqual(self._stamp(old), meta["imported_at"], "字符串由 mtime 换算")
        self.assertEqual(int(old), int(meta["imported_ts"]))

    def test_unreadable_mtime_is_null_and_never_zero(self):
        root = self._root()
        p = self._pool(root)
        with open(p.source_path, "wb") as fh:
            fh.write(self._cfg("a-01"))
        # 文件在、时间读不出来：只能说不明——0 会被读成「刚导入的」。
        with unittest.mock.patch.object(m.os.path, "getmtime",
                                        side_effect=OSError(errno.EACCES, "Permission denied")):
            again = self._pool(root)
        meta = again.source_meta
        self.assertIsNone(meta["imported_ts"], "给不出时刻就是 None")
        self.assertIsNone(meta["imported_age_s"], "绝不写 0（0 = 刚导入的）")
        self.assertIsNone(meta["imported_at"], "给不出时刻就不给一个看起来精确的字符串")
        self.assertIsNone(meta["ts_source"], "连时间来源都谈不上")
        self.assertEqual(len(meta["sha256"]), 16, "内容照样能算：sha 不受时间影响")

        self._alive_ctrl(again)
        st = again.status()["source"]
        self.assertIsNone(st["imported_ts"])
        self.assertIsNone(st["imported_age_s"], "status 这一层也不许把 null 变成 0")
        self.assertIsNone(st["ts_source"])

    def test_half_written_record_is_kept_as_evidence_and_falls_back_to_mtime(self):
        root = self._root()
        p = self._pool(root)
        with open(p.source_path, "wb") as fh:
            fh.write(self._cfg("a-01"))
        old = self._age_of_three_hours_ago()
        os.utime(p.source_path, (old, old))
        # 写到一半被 kill 的形状（item 91 的规矩：整份挪走留证据，绝不就地覆盖）
        self._write_record(root, '{"name": "合并 2 个来源", "imported_ts": 17971')

        again = self._pool(root)
        self.assertEqual(["source_meta.json"], [e["file"] for e in again.state_errors],
                         "读不出来必须说清是哪份文件")
        err = again.state_errors[0]
        self.assertIn("导入时间", err["consequence"], "代价要说清：丢的是时间与名字")
        self.assertTrue(err["kept_moved"])
        self.assertTrue(err["kept"].startswith("source_meta.json.broken-"))
        kept = os.path.join(root, "runtime", err["kept"])
        with open(kept, encoding="utf-8") as fh:
            self.assertIn("合并 2 个来源", fh.read(), "坏文件要整份留在旁边，还能手工救")
        self.assertEqual("file", again.source_meta["ts_source"], "记录坏了退回 mtime，不是退回 now")
        self.assertAlmostEqual(10800, again.source_meta["imported_age_s"], delta=10)

    def test_record_write_failure_is_reported_once_and_never_becomes_now(self):
        root = self._root()
        p = self._pool(root)
        real = m.Pool._write_state_json

        def fake(path, data, **kw):
            if os.path.basename(path) == "source_meta.json":
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(path, data, **kw)

        with unittest.mock.patch.object(m.Pool, "_write_state_json", side_effect=fake):
            p.add_source(self._cfg("a-01"), "a.yaml")
        self.assertFalse(os.path.exists(self._record_path(root)), "写不进去就别留下半份记录")
        view = p.state_write_view()
        self.assertEqual(1, view["failures"])
        self.assertEqual("source_meta.json", view["last"]["file"])
        self.assertIn("导入时间", view["last"]["consequence"],
                      "写侧要说清代价：下次启动只能按文件 mtime 说时间")
        self.assertTrue(any("state write failed" in line and "source_meta.json" in line
                            for line in p.logs), "写盘失败必须在 service.log 留一行")

        # 重启：没有记录 → 如实按文件时间说，并标明来源
        again = self._pool(root)
        self.assertEqual("file", again.source_meta["ts_source"])
        self.assertIsNotNone(again.source_meta["imported_ts"])
        self.assertLessEqual(again.source_meta["imported_age_s"], 60)

    def test_two_status_calls_in_one_boot_report_the_same_imported_ts(self):
        root = self._root()
        p = self._pool(root)
        p.add_source(self._cfg("a-01"), "a.yaml")
        self._alive_ctrl(p)
        first = p.status()["source"]
        # 把时钟往后拨一小时再读一次：imported_ts 是启动时从盘上读到的，不许现算；
        # 跟着变长的只能是 age。
        real_time = time.time
        with unittest.mock.patch.object(m.time, "time", lambda: real_time() + 3600):
            second = p.status()["source"]
        self.assertEqual(first["imported_ts"], second["imported_ts"],
                         "同一次启动内读两次 status，imported_ts 必须是同一个数")
        self.assertEqual(first["imported_at"], second["imported_at"])
        self.assertGreaterEqual(second["imported_age_s"], first["imported_age_s"] + 3599,
                                "年龄由那个固定的时刻算出来，所以会随时间变长")
        self.assertEqual("record", first["ts_source"])


# ── item 97：内核日志只增不减 ───────────────────────────────────────────────
# runtime/mihomo.log 是内核 stdout/stderr，ensure_running() 只 open(..., "ab")，
# 全仓库没有轮转/截断/上限，而 runtime/ 是持久卷。写满之后**第一件坏的事是所有
# 状态写盘**（端口条目、设置、订阅索引都存不进去），而 _mihomo_log_tail() 为了最后
# 800 字节把整份文件读进内存、读不出来时返回 ""（=「日志是空的」）。
class TestCoreLogRotation(unittest.TestCase):
    """内核日志：有上限、轮转是 copytruncate、失败不静默、尾读只读尾部。"""

    def _root(self):
        d = tempfile.mkdtemp(prefix="mpool-log-")
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def _pool(self, root):
        p = m.Pool(root, os.path.join(root, "mihomo"), "127.0.0.1:9090")
        p.log = lambda msg: None
        return p

    @staticmethod
    def _fill(path, at_least, line=b"kernel-log-line-0000\n"):
        """按整行写满至少 at_least 字节：行首对齐，方便断言 .1 从行首开始。"""
        width = len(line)
        repeats = int(at_least) // width + 1
        with open(path, "wb") as fh:
            fh.write(line * repeats)
        return os.path.getsize(path)

    def test_the_caps_are_module_level_constants(self):
        # 「有上限」是这一条的全部意义：数字写死在别处、或者没有常量，下一个人就不知道
        # 上限是多少，也没法一眼看出 KEEP < MAX。
        self.assertEqual(8 * 1024 * 1024, m.CORE_LOG_MAX_BYTES)
        self.assertEqual(1 * 1024 * 1024, m.CORE_LOG_KEEP_BYTES)
        self.assertEqual(16 * 1024, m.CORE_LOG_TAIL_BYTES)
        self.assertLess(m.CORE_LOG_KEEP_BYTES, m.CORE_LOG_MAX_BYTES)

    def test_a_log_at_or_below_the_cap_is_not_touched_at_all(self):
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        size = self._fill(path, m.CORE_LOG_MAX_BYTES - 100)   # 没超上限
        with open(path, "rb") as fh:
            before = fh.read()
        res = p.rotate_core_log()
        self.assertFalse(res["rotated"])
        with open(path, "rb") as fh:
            self.assertEqual(before, fh.read(), "没超上限时一个字节都不许动")
        self.assertEqual(size, os.path.getsize(path))
        self.assertFalse(os.path.exists(p._core_log_prev_path()), "没超上限不许生成 .1")
        self.assertEqual(0, p.logs_view()["mihomo"]["rotations"])

    def test_over_the_cap_rotates_by_copytruncate_keeping_whole_lines(self):
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        prev = p._core_log_prev_path()
        size = self._fill(path, m.CORE_LOG_MAX_BYTES + 3000)
        with open(path, "rb") as fh:
            raw = fh.read()
        # 用例自己算一遍「最后 1 MB、丢掉截断点上那半行」，与服务端逐字节对齐。
        start = len(raw) - m.CORE_LOG_KEEP_BYTES
        cut = raw.index(b"\n", start)
        expect = raw[cut + 1:]
        self.assertGreater(len(expect), 0)

        res = p.rotate_core_log()

        self.assertTrue(res["rotated"])
        with open(prev, "rb") as fh:
            kept = fh.read()
        self.assertEqual(expect, kept, ".1 里只留最后 1 MB 的完整行")
        self.assertTrue(kept.startswith(b"kernel-log-line-0000\n"),
                        "截断点上那半行必须丢掉，.1 要从行首开始")
        # 保留段的第一个字节前一字节是换行：证明这是行边界。
        self.assertEqual(b"\n", raw[len(raw) - len(kept) - 1:len(raw) - len(kept)])
        self.assertLessEqual(len(kept), m.CORE_LOG_KEEP_BYTES)
        self.assertGreater(len(kept), m.CORE_LOG_KEEP_BYTES // 2)
        self.assertEqual(0, os.path.getsize(path), "os.replace 成功之后才截断原文件")
        self.assertFalse(os.path.exists(prev + ".tmp"), "tmp 不许留在盘上")

        h = p.logs_view()["mihomo"]
        self.assertEqual(1, h["rotations"])
        self.assertEqual(size, h["truncated_bytes"],
                         "truncated_bytes = 截断那一刻 mihomo.log 的大小（这一次从它上面截掉的量）")
        self.assertGreater(h["truncated_bytes"], len(kept),
                           "留在 .1 里的那段也算在「截掉」里：截掉的字节数不是从盘上消失的字节数")
        self.assertIsNotNone(h["last_rotate_ts"])
        self.assertEqual("process", h["last_rotate_source"])
        self.assertEqual(len(kept), h["rotated_file"]["bytes"])
        self.assertEqual("mihomo.log.1", h["rotated_file"]["name"])
        self.assertEqual("", h["error"])
        self.assertLess(abs(h["last_rotate_age_s"]), 5)

    def test_truncated_bytes_is_the_size_at_truncate_not_the_excess(self):
        # copytruncate 的账：读尾部之后、截断之前内核又写进来的字节也会被截掉。
        # truncated_bytes 记的是**截断那一刻的大小**——它包含留在 .1 里的那段，
        # 既不是「超过上限多少」，也不是「从盘上消失了多少」。
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        size = self._fill(path, m.CORE_LOG_MAX_BYTES + 1000)
        late = b"LATE-BYTES-FROM-KERNEL\n"
        orig = p._core_log_keep_tail

        def racing(limit=m.CORE_LOG_KEEP_BYTES):
            data = orig(limit)
            with open(path, "ab") as fh:     # 内核在轮转中途又写了一行
                fh.write(late)
            return data

        p._core_log_keep_tail = racing
        res = p.rotate_core_log()
        self.assertTrue(res["rotated"])
        self.assertEqual(size + len(late), res["truncated"],
                         "记的是截断那一刻的真实大小，不假装字节守恒")
        h = p.logs_view()["mihomo"]
        self.assertEqual(size + len(late), h["truncated_bytes"])
        self.assertGreater(h["truncated_bytes"], h["rotated_file"]["bytes"],
                           "留下来的那段也在截掉的字节里")

    def test_a_tail_starting_at_a_line_boundary_does_not_drop_a_whole_line(self):
        # 截断点正好落在行首时没有「半行」可丢：把第一整行也丢掉就是白丢一行。
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        line = b"0123456789abcde\n"
        count = (m.CORE_LOG_MAX_BYTES + len(line)) // len(line)
        with open(path, "wb") as fh:
            fh.write(line * count)
        raw = line * count
        start = len(raw) - m.CORE_LOG_KEEP_BYTES
        self.assertEqual(0, start % len(line), "用例要正好造出「截断点在行首」")
        p.rotate_core_log()
        with open(p._core_log_prev_path(), "rb") as fh:
            kept = fh.read()
        self.assertEqual(raw[start:], kept, "行首开始就整段保留，不许丢第一行")
        self.assertEqual(m.CORE_LOG_KEEP_BYTES, len(kept))

    def test_the_keep_tail_read_is_capped_when_the_writer_races(self):
        # 写者可能在「取完 size」与「read」之间继续写：不封顶就会把窗口读大，
        # 甚至（写者很快时）一路读到当时的 EOF。.1 的大小必须始终 ≤ KEEP。
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        self._fill(path, m.CORE_LOG_MAX_BYTES + 500)
        wanted = os.path.abspath(path)
        real_open = open

        class Racing:
            def __init__(self, fh):
                self._fh = fh

            def __enter__(self):
                self._fh.__enter__()
                return self

            def __exit__(self, *exc):
                return self._fh.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self._fh, name)

            def read(self, n=-1):
                with real_open(wanted, "ab") as w:   # 读之前写者又写了 40 KB
                    w.write(b"RACE-APPEND\n" * 4000)
                return self._fh.read(n)

        def spy_open(file, mode="r", *a, **kw):
            fh = real_open(file, mode, *a, **kw)
            if "b" in str(mode) and os.path.abspath(str(file)) == wanted:
                return Racing(fh)
            return fh

        with unittest.mock.patch("builtins.open", spy_open):
            kept = p._core_log_keep_tail()
        self.assertLessEqual(len(kept), m.CORE_LOG_KEEP_BYTES,
                             "写者边写边轮转时，保留量也不许超过 KEEP")
        self.assertGreater(len(kept), 0)

    def test_a_second_rotation_replaces_the_first_tail_instead_of_appending(self):
        # .1 每次轮转都被 os.replace 覆盖：第二轮之后能查到的只有第二次的尾部，
        # 更早那轮的尾部已经不在了。rotated_file 的大小与年龄跟着第二次走。
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        prev = p._core_log_prev_path()
        first_line = b"first-generation-line\n"
        second_line = b"second-generation-line\n"
        first_raw = first_line * ((m.CORE_LOG_MAX_BYTES + 1000) // len(first_line) + 3)
        second_raw = second_line * ((m.CORE_LOG_MAX_BYTES + 2000) // len(second_line) + 3)

        with open(path, "wb") as fh:
            fh.write(first_raw)
        r1 = p.rotate_core_log()
        with open(prev, "rb") as fh:
            first_kept = fh.read()
        self.assertTrue(first_kept.startswith(first_line))
        os.utime(prev, (time.time() - 3600, time.time() - 3600))

        with open(path, "wb") as fh:
            fh.write(second_raw)
        r2 = p.rotate_core_log()
        with open(prev, "rb") as fh:
            second_kept = fh.read()

        start = len(second_raw) - m.CORE_LOG_KEEP_BYTES
        expect = second_raw[second_raw.index(b"\n", start) + 1:]
        self.assertEqual(expect, second_kept, ".1 是第二次轮转的尾部")
        self.assertTrue(second_kept.startswith(second_line))
        self.assertNotIn(b"first-generation-line", second_kept,
                         "不是拼接：第一次轮转的尾部不许还在 .1 里")
        self.assertNotEqual(first_kept, second_kept)
        h = p.logs_view()["mihomo"]
        self.assertEqual(2, h["rotations"])
        self.assertEqual(r1["truncated"] + r2["truncated"], h["truncated_bytes"])
        self.assertEqual(len(second_kept), h["rotated_file"]["bytes"])
        self.assertLess(h["rotated_file"]["age_s"], 5,
                        "rotated_file 的年龄要跟着第二次轮转，不是第一轮留下的 mtime")

    def test_status_exposes_truncated_bytes_and_no_dropped_alias(self):
        # 只改一半字段名（status 里还发 dropped_bytes）会让两份数各说各的：
        # 契约里必须只有新名字，也不许留别名。
        root = self._root()
        p = self._pool(root)
        p.ctrl.version = lambda timeout=None: {"version": "1.19.0"}
        h = p.status()["logs"]["mihomo"]
        self.assertIn("truncated_bytes", h)
        self.assertIn("truncated_text", h)
        self.assertNotIn("dropped_bytes", h, "旧字段名不许再出现（半改 = 两份不一致的数）")
        self.assertNotIn("dropped_text", h)

    def test_size_text_promotes_units(self):
        self.assertEqual("0 B", m.size_text(0))
        self.assertEqual("1023 B", m.size_text(1023))
        self.assertEqual("1.0 KB", m.size_text(1024))
        self.assertEqual("8.0 MB", m.size_text(m.CORE_LOG_MAX_BYTES))
        self.assertEqual("1.0 MB", m.size_text(m.CORE_LOG_KEEP_BYTES - 1),
                         "差一个字节也不许印成 1024.0 KB")
        self.assertEqual("1.0 MB", m.size_text(m.CORE_LOG_KEEP_BYTES))
        self.assertEqual("1.0 GB", m.size_text(1024 ** 3))

    def test_a_failed_rotation_leaves_the_original_alone_and_is_reported(self):
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        prev = p._core_log_prev_path()
        size = self._fill(path, m.CORE_LOG_MAX_BYTES + 2000)
        with open(path, "rb") as fh:
            before = fh.read()
        os.makedirs(prev + ".tmp")          # .1 的 tmp 写不进去（权限/盘满的形状）

        res = p.rotate_core_log()           # 不许抛异常

        self.assertFalse(res["rotated"])
        with open(path, "rb") as fh:
            self.assertEqual(before, fh.read(), "轮转失败时原文件一个字节都不许动")
        self.assertFalse(os.path.exists(prev), "失败的轮转不许留下半个 .1")
        h = p.logs_view()["mihomo"]
        self.assertEqual(0, h["rotations"])
        self.assertEqual(size, h["size_bytes"], "原文件还在，大小照实报")
        self.assertEqual(1, h["rotate_failures"])
        self.assertTrue(h["error"], "轮转失败必须说出来，不许静默")
        self.assertIn("原文件没动", h["error"])
        self.assertNotIn("0 B", h["error"])

    def test_a_later_success_is_not_reported_as_still_failing(self):
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        prev = p._core_log_prev_path()
        self._fill(path, m.CORE_LOG_MAX_BYTES + 500)
        os.makedirs(prev + ".tmp")
        p.rotate_core_log()
        self.assertTrue(p.logs_view()["mihomo"]["error"])
        shutil.rmtree(prev + ".tmp")
        p.rotate_core_log()
        h = p.logs_view()["mihomo"]
        self.assertEqual("", h["error"], "失败之后又成功轮转过，就不该继续标红")
        self.assertEqual(1, h["rotate_failures"], "但「失败过一次」这件事还留在记录里")
        self.assertEqual(1, h["rotations"])

    def test_log_tail_reads_only_the_tail(self):
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        with open(path, "wb") as fh:
            fh.write(b"OLDEST-MARKER\n")
            fh.write(b"x" * (4 * 1024 * 1024))
            fh.write(b"\nTAIL-MARKER\n")
        seen = []
        real_open = open
        wanted = os.path.abspath(path)

        class Spy:
            """记录 read() 实际取回多少字节：只读尾部才可能 ≤ CORE_LOG_TAIL_BYTES。"""

            def __init__(self, fh):
                self._fh = fh

            def __enter__(self):
                self._fh.__enter__()
                return self

            def __exit__(self, *exc):
                return self._fh.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self._fh, name)

            def read(self, n=-1):
                data = self._fh.read(n)
                seen.append(len(data))
                return data

        def spy_open(file, mode="r", *a, **kw):
            fh = real_open(file, mode, *a, **kw)
            if "b" in str(mode) and os.path.abspath(str(file)) == wanted:
                return Spy(fh)
            return fh

        with unittest.mock.patch("builtins.open", spy_open):
            tail = p._mihomo_log_tail()
        self.assertLessEqual(sum(seen), m.CORE_LOG_TAIL_BYTES,
                             "尾读必须从文件尾 seek，不许把整份日志读进内存")
        self.assertIn("TAIL-MARKER", tail, "最后 800 字节要真的拿到")
        self.assertNotIn("OLDEST-MARKER", tail)
        self.assertNotIn("\n", tail, "换行仍按既有语义变成「 | 」")

    def test_log_tail_says_missing_empty_and_unreadable_differently(self):
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        # 1. 文件不存在：内核没起过 / 还没写
        missing = p._mihomo_log_tail()
        self.assertIn("不存在", missing)
        self.assertIn(path, missing, "说清是哪份文件不存在")
        # 2. 文件在、0 字节：起来了但一个字都没写
        open(path, "wb").close()
        empty = p._mihomo_log_tail()
        self.assertIn("空的", empty)
        self.assertNotIn("不存在", empty)
        # 3. 读不出来：原因要写出来，而且不许抛异常（调用方正在拼异常信息）
        with unittest.mock.patch("builtins.open",
                                 side_effect=PermissionError(13, "Permission denied")):
            bad = p._mihomo_log_tail()
        self.assertIn("读不出来", bad)
        self.assertIn("Permission denied", bad)
        self.assertTrue(missing and empty and bad, "三句话都必须非空：空串读起来就是「日志是空的」")
        self.assertEqual(3, len({missing, empty, bad}), "「不存在 / 空的 / 读不出来」必须是三句不同的话")

    def test_a_previous_process_rotation_is_still_evidence(self):
        # 「证据不因重启消失」：本进程 rotations=0，但盘上有 .1 —— 上一次进程轮转过，
        # 面板不许说「还没轮转过」。时点取 .1 的 mtime，并标明来源是 file。
        root = self._root()
        p = self._pool(root)
        self._fill(p._core_log_path(), 4096)
        prev = p._core_log_prev_path()
        with open(prev, "wb") as fh:
            fh.write(b"old line\n" * 50)
        old = time.time() - 1800
        os.utime(prev, (old, old))
        h = p.logs_view()["mihomo"]
        self.assertEqual(0, h["rotations"], "本进程确实没轮转过")
        self.assertEqual(0, h["truncated_bytes"], "本进程确实没从日志文件上截掉过字节")
        self.assertEqual("file", h["last_rotate_source"])
        self.assertAlmostEqual(1800, h["last_rotate_age_s"], delta=5)
        self.assertEqual("mihomo.log.1", h["rotated_file"]["name"])
        self.assertEqual(450, h["rotated_file"]["bytes"])

    def test_a_fresh_pool_gives_null_not_zero_for_unknown_times(self):
        h = self._pool(self._root()).logs_view()["mihomo"]
        self.assertFalse(h["exists"])
        self.assertEqual(0, h["size_bytes"], "没有文件就是 0 字节，不是「读不出来」")
        self.assertIsNone(h["last_rotate_ts"])
        self.assertIsNone(h["last_rotate_age_s"], "没轮转过不许写 0 秒（=「刚刚」）")
        self.assertEqual("", h["last_rotate_source"])
        self.assertIsNone(h["rotated_file"])
        self.assertEqual("", h["error"])
        self.assertEqual(m.CORE_LOG_MAX_BYTES, h["cap_bytes"])
        self.assertEqual(m.CORE_LOG_KEEP_BYTES, h["keep_bytes"])

    def test_a_pool_without_the_bookkeeping_dict_still_answers(self):
        # 用例里的 `Pool.__new__` 池子没有 log_health，也没有 runtime 目录：不许
        # AttributeError（status 500 会让整页连别的数都看不到），按「没有记录」答。
        p = m.Pool.__new__(m.Pool)
        p.log = lambda msg: None
        p.runtime_dir = self._root()
        h = p.logs_view()["mihomo"]
        self.assertEqual(0, h["rotations"])
        self.assertEqual(0, h["truncated_bytes"])
        self.assertIsNone(h["last_rotate_age_s"])
        self.assertEqual("", h["last_rotate_source"])
        bare = m.Pool.__new__(m.Pool)
        h = bare.logs_view()["mihomo"]
        self.assertFalse(h["exists"], "没有 runtime 目录就是「还没有」，不许去 stat 当前目录")
        self.assertEqual("", h["path"])

    def test_status_reports_logs_and_never_rotates(self):
        # GET 只读：status 取一次数就把超上限的日志轮转掉，等于「打开面板」就改盘。
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        size = self._fill(path, m.CORE_LOG_MAX_BYTES + 1000)
        p.ctrl.version = lambda timeout=None: {"version": "1.19.0"}
        for _ in range(3):
            st = p.status()
            self.assertIn("logs", st, "status 必须给出日志这条路的证据")
            self.assertEqual(size, st["logs"]["mihomo"]["size_bytes"])
        self.assertEqual(size, os.path.getsize(path))
        self.assertFalse(os.path.exists(p._core_log_prev_path()), "status 绝不许轮转")
        self.assertEqual(0, p.logs_view()["mihomo"]["rotations"])

    def test_supervise_checks_the_log_even_when_the_core_is_alive(self):
        # 陷阱：_supervise() 在 core_alive() 为真时直接 return，而「内核好好跑着、
        # 日志一直涨」正是最需要限流的场景。检查必须放在那几个 early return 之前。
        root = self._root()
        p = self._pool(root)
        p._ever_ok = True
        p.runtime_ok = True
        p.ctrl.version = lambda timeout=None: {"version": "1.19.0"}
        p._next_supervise = 0.0
        path = p._core_log_path()
        self._fill(path, m.CORE_LOG_MAX_BYTES + 500)

        p._supervise()

        self.assertTrue(os.path.exists(p._core_log_prev_path()),
                        "内核活着时也必须看日志")
        self.assertEqual(0, os.path.getsize(path))
        self.assertEqual(1, p.logs_view()["mihomo"]["rotations"])

    def test_supervise_checks_the_log_at_most_once_a_minute(self):
        root = self._root()
        p = self._pool(root)
        p._ever_ok = True
        p.runtime_ok = True
        p.ctrl.version = lambda timeout=None: {"version": "1.19.0"}
        path = p._core_log_path()
        self._fill(path, m.CORE_LOG_MAX_BYTES + 500)
        p._next_supervise = 0.0
        p._supervise()
        self.assertEqual(1, p.logs_view()["mihomo"]["rotations"])
        again = self._fill(path, m.CORE_LOG_MAX_BYTES + 500)
        p._next_supervise = 0.0          # 绕开 5 秒探活限频
        p._supervise()
        self.assertEqual(again, os.path.getsize(path), "60 秒内不许再动文件")
        self.assertEqual(1, p.logs_view()["mihomo"]["rotations"])
        p._next_log_check = 0.0          # 限频到期
        p._next_supervise = 0.0
        p._supervise()
        self.assertEqual(2, p.logs_view()["mihomo"]["rotations"])

    def test_a_broken_rotation_cannot_kill_the_supervisor(self):
        root = self._root()
        p = self._pool(root)
        logs = []
        p.log = logs.append
        p.ctrl.version = lambda timeout=None: (_ for _ in ()).throw(
            m.ControllerError("controller GET /version 失败"))
        p._next_supervise = 0.0

        def boom():
            raise RuntimeError("rotate exploded")

        p.rotate_core_log = boom
        p._supervise()                   # 不许抛出来
        self.assertTrue(any("core log" in str(line) for line in logs),
                        "看护里的日志检查出错要说一声，别静默吞掉：%r" % (logs,))

    def test_ensure_running_rotates_before_it_opens_the_log(self):
        root = self._root()
        p = self._pool(root)
        path = p._core_log_path()
        self._fill(path, m.CORE_LOG_MAX_BYTES + 500)
        with open(p.bin_path, "wb") as fh:       # 二进制存在性检查
            fh.write(b"#!/bin/sh\n")
        order = []
        orig = p.rotate_core_log

        def spy_rotate():
            order.append("rotate")
            return orig()

        p.rotate_core_log = spy_rotate
        p._controller_alive = lambda: False
        real_open = open

        def spy_open(file, mode="r", *a, **kw):
            if "b" in str(mode) and os.path.abspath(str(file)) == os.path.abspath(path):
                order.append("open")
            return real_open(file, mode, *a, **kw)

        class DeadProc:
            pid = 4242
            returncode = 1

            def poll(self):
                return 1

        with unittest.mock.patch("builtins.open", spy_open), \
                unittest.mock.patch.object(m.subprocess, "Popen",
                                           lambda *a, **kw: DeadProc()):
            with self.assertRaises(m.ControllerError):
                p.ensure_running()
        self.assertEqual(["rotate", "open"], order[:2],
                         "必须先轮转、再 open(..., \"ab\")：那时没有写者，最安全")
        self.assertEqual(0, os.path.getsize(path))
        self.assertTrue(os.path.exists(p._core_log_prev_path()))


class TestHistoryGrowth(unittest.TestCase):
    """`configs/history/` 只增不减（看板 item 98）。

    这个目录每导入一次就多一份完整副本，而全仓库没有上限、没有删除、面板也不说
    它占了多少。生产上它是持久卷：盘满之后先坏的是所有状态写盘，不是留档本身。
    本轮把它收进条数 / 可选字节上限，并把「占多少、上限多少、上次清理删了什么」
    交给同一个从盘上重算的视图。
    """

    def _pool(self, d):
        # 与 TestMultiSource 同一套最小假池子：add_source / history_usage 都只需要这些。
        p = m.Pool.__new__(m.Pool)
        p.root = d
        p.cfg_dir = os.path.join(d, "configs")
        p.hist_dir = os.path.join(p.cfg_dir, "history")
        p.sources_dir = os.path.join(p.cfg_dir, "sources")
        p.sources_index_path = os.path.join(p.cfg_dir, "sources.json")
        p.source_path = os.path.join(p.cfg_dir, "source.yaml")
        p.disabled_nodes = set()
        p._disabled_path = os.path.join(d, "disabled.json")
        p.source_meta = None
        p.source_groups = []
        p.node_list = []
        p.sources = []
        p.log = lambda s: None
        for x in (p.cfg_dir, p.hist_dir, p.sources_dir):
            os.makedirs(x, exist_ok=True)
        return p

    @staticmethod
    def _cfg(*names, prefix="hk"):
        return ("proxies:\n" + "".join(
            "  - {name: %s, type: ss, server: %s.example.com, port: 443,"
            " cipher: aes-128-gcm, password: p}\n" % (n, prefix + str(i))
            for i, n in enumerate(names)
        ) + "rules:\n  - MATCH,DIRECT\n").encode()

    @staticmethod
    def _archive(p, name, data=b"x", age_s=0):
        fp = os.path.join(p.hist_dir, name)
        with open(fp, "wb") as fh:
            fh.write(data)
        ts = time.time() - age_s
        os.utime(fp, (ts, ts))
        return fp

    @staticmethod
    def _archives(p):
        """目录里真正的留档（排除 `.prune-state.json` 这类点文件）。"""
        return sorted(n for n in os.listdir(p.hist_dir) if not n.startswith("."))

    def test_count_cap_deletes_oldest_and_keeps_the_new_archive(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.history_max_files = 3
            oldest = self._archive(p, "20240101-000000-oldest.yaml", b"a" * 10, age_s=300)
            self._archive(p, "20240102-000000-middle.yaml", b"b" * 20, age_s=200)
            self._archive(p, "20240103-000000-newer.yaml", b"c" * 30, age_s=100)
            lines = []
            p.log = lines.append
            r = p.add_source(self._cfg("hk-01"), "sub.yaml", merge=False)
            h = r["history"]
            self.assertTrue(h["written"], "留档应该写成了 → %r" % h)
            self.assertEqual(3, h["kept"], "kept 是清理后目录里剩几份 → %r" % h)
            self.assertEqual(1, h["pruned"])
            self.assertEqual(10, h["pruned_bytes"], "只删最老那一份的字节")
            self.assertEqual([os.path.basename(oldest)], h["pruned_files"])
            self.assertEqual(0, h["failed"])
            self.assertEqual("", h["reason"])
            self.assertFalse(os.path.exists(oldest), "最老的那份应该被删掉")
            self.assertTrue(os.path.exists(os.path.join(p.hist_dir, h["file"])),
                            "刚写的那一份绝不能被删")
            self.assertEqual(3, len(self._archives(p)))
            line = next(x for x in lines if x.startswith("history:"))
            for bit in ("kept=3", "pruned=1", "pruned_bytes=10", "failed=0", "reason="):
                self.assertIn(bit, line, "日志里五个字段都要有 → %r" % line)

    def test_default_count_limit_is_fifty(self):
        # 没设环境变量时默认 50：50 份旧档 + 新写一份 = 51 → 删一份。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            for i in range(50):
                self._archive(p, "202401%02d-000000-old-%02d.yaml" % (i % 28 + 1, i),
                              b"x", age_s=1000 - i)
            with unittest.mock.patch.dict(os.environ,
                                          {"MPOOL_HISTORY_MAX_FILES": "",
                                           "MPOOL_HISTORY_MAX_BYTES": ""}):
                r = p.add_source(self._cfg("hk-01"), "sub.yaml", merge=False)
            self.assertEqual(50, r["history"]["kept"])
            self.assertEqual(1, r["history"]["pruned"])
            self.assertEqual(50, len(self._archives(p)))

    def test_byte_cap_prunes_until_under_the_limit(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.history_max_files = 50
            p.history_max_bytes = 1000
            self._archive(p, "20240101-000000-a.yaml", b"a" * 450, age_s=300)
            self._archive(p, "20240102-000000-b.yaml", b"b" * 450, age_s=200)
            self._archive(p, "20240103-000000-c.yaml", b"c" * 450, age_s=100)
            r = p.add_source(self._cfg("hk-01"), "sub.yaml", merge=False)
            h = r["history"]
            self.assertGreaterEqual(h["pruned"], 2, "450×3 + 新档 > 1000，至少要删两份 → %r" % h)
            u = p.history_usage()
            self.assertLessEqual(u["bytes"], 1000, "清完总字节要在上限内 → %r" % u)
            self.assertTrue(os.path.exists(os.path.join(p.hist_dir, h["file"])))
            self.assertEqual("", h["reason"])
            self.assertEqual(0, h["failed"])

    def test_new_archive_over_byte_cap_is_kept_and_reported(self):
        # 新档自己就比上限大：不许删它，也不许假装清理成功。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.history_max_files = 50
            p.history_max_bytes = 10
            r = p.add_source(self._cfg("hk-01"), "sub.yaml", merge=False)
            h = r["history"]
            self.assertTrue(os.path.exists(os.path.join(p.hist_dir, h["file"])),
                            "刚写的那一份绝不能被删")
            self.assertEqual(0, h["pruned"])
            self.assertGreaterEqual(h["failed"], 1, "上限没达到要算一次失败 → %r" % h)
            self.assertIn("超过总字节上限", h["reason"])
            self.assertIn("不能删", h["reason"])

    def test_delete_failure_is_counted_and_reported_not_swallowed(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.history_max_files = 3
            blocked = self._archive(p, "20240101-000000-blocked.yaml", b"a" * 10, age_s=300)
            self._archive(p, "20240102-000000-b.yaml", b"b" * 20, age_s=200)
            self._archive(p, "20240103-000000-c.yaml", b"c" * 30, age_s=100)
            real_unlink = os.unlink
            lines = []
            p.log = lines.append

            def fake_unlink(path):
                if os.path.basename(path) == os.path.basename(blocked):
                    raise PermissionError(13, "Permission denied", path)
                return real_unlink(path)

            with unittest.mock.patch.object(m.os, "unlink", side_effect=fake_unlink):
                r = p.add_source(self._cfg("hk-01"), "sub.yaml", merge=False)
            h = r["history"]
            self.assertTrue(os.path.exists(blocked), "删不动的文件必须原样留着")
            self.assertEqual(1, h["failed"], "删不掉一次就要报一次 → %r" % h)
            self.assertIn(os.path.basename(blocked), h["reason"])
            self.assertIn("Permission denied", h["reason"])
            self.assertEqual(1, h["pruned"], "删不动最老的，继续删下一份把数量收进上限")
            line = next(x for x in lines if x.startswith("history:"))
            self.assertIn("failed=1", line)
            self.assertIn("reason=", line)

    def test_archive_write_failure_does_not_fail_the_import(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            real_open = open

            def fake_open(path, *args, **kwargs):
                if str(path).startswith(p.hist_dir):
                    raise PermissionError(13, "Permission denied", str(path))
                return real_open(path, *args, **kwargs)

            with unittest.mock.patch("builtins.open", side_effect=fake_open):
                r = p.add_source(self._cfg("hk-01"), "sub.yaml", merge=False)
            h = r["history"]
            self.assertFalse(h["written"], "留档写失败要照实说 → %r" % h)
            self.assertIn("Permission denied", h["write_error"])
            self.assertGreaterEqual(h["failed"], 1)
            self.assertIn("留档没写成", h["reason"])
            self.assertEqual("added", r["action"], "留档失败不把导入判成失败")
            self.assertEqual(1, len(os.listdir(p.sources_dir)), "来源本体照常写盘")
            self.assertTrue(os.path.exists(p.sources_index_path))

    def test_unreadable_dir_is_not_reported_as_zero(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            # 空目录：查过、确实是空。
            empty = p.history_usage()
            self.assertEqual(0, empty["count"])
            self.assertEqual(0, empty["bytes"])
            self.assertIsNone(empty["oldest_ts"])
            self.assertEqual("", empty["error"])
            # 目录不在了：没查成，不许报 0 条。
            os.rmdir(p.hist_dir)
            gone = p.history_usage()
            self.assertIsNone(gone["count"], "读不出来时 count 必须是 null，不是 0")
            self.assertIsNone(gone["bytes"])
            self.assertIsNone(gone["oldest_ts"])
            self.assertIsNone(gone["oldest_age_s"])
            self.assertTrue(gone["error"], "读不出来必须带原因")
            self.assertNotIn("0 条", gone["error"])

    def test_oldest_age_text_comes_from_the_same_scan(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            fp = self._archive(p, "20240101-000000-old.yaml", b"x" * 5, age_s=7200)
            self._archive(p, "20240102-000000-new.yaml", b"y" * 7, age_s=60)
            u = p.history_usage()
            self.assertEqual(2, u["count"])
            self.assertEqual(12, u["bytes"])
            self.assertEqual("20240101-000000-old.yaml", u["oldest_file"])
            self.assertAlmostEqual(os.path.getmtime(fp), u["oldest_ts"], places=3)
            self.assertTrue(7100 <= u["oldest_age_s"] <= 7300, u)
            self.assertEqual(m.Pool._age_text(u["oldest_age_s"]), u["oldest_age_text"])
            self.assertTrue(u["oldest_age_text"].endswith("前"))
            self.assertEqual("20240101-000000-old.yaml", u["oldest_file"])
            # 给不出时点的时点写 null，不是 0。
            empty = self._pool(os.path.join(d, "other"))
            self.assertIsNone(empty.history_usage()["oldest_age_s"])

    def test_usage_is_recomputed_from_disk_not_from_memory(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            a = self._archive(p, "20240101-000000-a.yaml", b"a" * 10, age_s=300)
            self._archive(p, "20240102-000000-b.yaml", b"b" * 20, age_s=200)
            first = p.history_usage()
            self.assertEqual(2, first["count"])
            self.assertEqual(30, first["bytes"])
            os.unlink(a)
            second = p.history_usage()
            self.assertEqual(1, second["count"], "盘上少了一份就要少报一份（不靠内存计数）")
            self.assertEqual(20, second["bytes"])
            # 「重启」= 新对象、同一块盘：数字必须一样。
            p2 = self._pool(d)
            third = p2.history_usage()
            self.assertEqual(second["count"], third["count"])
            self.assertEqual(second["bytes"], third["bytes"])
            self.assertEqual(second["oldest_ts"], third["oldest_ts"])

    def test_last_prune_survives_restart_and_unknown_is_null(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            fresh = p.history_usage()
            self.assertIsNone(fresh["last_prune"], "还没清理过时 last_prune 是 null，不是 0")
            p.history_max_files = 2
            self._archive(p, "20240101-000000-a.yaml", b"a" * 10, age_s=300)
            self._archive(p, "20240102-000000-b.yaml", b"b" * 20, age_s=200)
            r = p.add_source(self._cfg("hk-01"), "sub.yaml", merge=False)
            self.assertEqual(1, r["history"]["pruned"])
            used = p.history_usage()["last_prune"]
            self.assertIsNotNone(used)
            self.assertEqual(1, used["pruned"])
            self.assertEqual(10, used["pruned_bytes"])
            self.assertIsInstance(used["ts"], float)
            self.assertIsInstance(used["age_s"], int)
            self.assertTrue(used["age_text"].endswith("前"))
            # 重启后从盘上的记录里读回来，内存里那份没有也要有。
            p2 = self._pool(d)
            again = p2.history_usage()["last_prune"]
            self.assertEqual(used["ts"], again["ts"])
            self.assertEqual(1, again["pruned"])
            self.assertEqual(10, again["pruned_bytes"])

    def test_config_payload_lists_newest_first_and_carries_usage(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self._archive(p, "20240101-000000-a.yaml", b"a" * 10, age_s=300)
            self._archive(p, "20240102-000000-b.yaml", b"b" * 20, age_s=200)
            self._archive(p, "20240103-000000-c.yaml", b"c" * 30, age_s=100)
            payload = p.history_payload(limit=2)
            self.assertEqual(["20240103-000000-c.yaml", "20240102-000000-b.yaml"],
                             [x["file"] for x in payload["files"]],
                             "表里给最新的在前（与原接口一致）")
            self.assertEqual([30, 20], [x["size"] for x in payload["files"]])
            usage = payload["usage"]
            self.assertEqual(3, usage["count"])
            self.assertEqual(60, usage["bytes"])
            self.assertEqual(2, usage["list_limit"])
            self.assertEqual(50, usage["max_files"])
            self.assertIn("oldest_age_text", usage)

    def test_import_source_also_prunes(self):
        # 同一目录还有一条老写入路径 import_source；上限必须对它也生效，
        # 否则留档目录仍能从另一条路长起来。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.history_max_files = 1
            self._archive(p, "20240101-000000-old.yaml", b"x" * 5, age_s=300)
            p.import_source(self._cfg("hk-01"), "sub.yaml")
            self.assertEqual(1, len(self._archives(p)))
            self.assertFalse(os.path.exists(os.path.join(p.hist_dir,
                                                        "20240101-000000-old.yaml")))

    def test_env_overrides_limits(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with unittest.mock.patch.dict(os.environ,
                                          {"MPOOL_HISTORY_MAX_FILES": "7",
                                           "MPOOL_HISTORY_MAX_BYTES": "1234"}):
                self.assertEqual((7, 1234), p.history_limits())
            with unittest.mock.patch.dict(os.environ,
                                          {"MPOOL_HISTORY_MAX_FILES": "",
                                           "MPOOL_HISTORY_MAX_BYTES": ""}):
                self.assertEqual((50, 0), p.history_limits(),
                                 "没配时条数默认 50、字节默认不限")

    def test_corrupt_prune_record_is_reported_not_treated_as_none(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self._archive(p, "20240101-000000-a.yaml", b"a", age_s=10)
            with open(p._history_state_path(), "w", encoding="utf-8") as fh:
                fh.write("{半截")
            u = p.history_usage()
            self.assertEqual(1, u["count"], "清理记录坏了不影响留档本身的条数")
            self.assertIsNone(u["last_prune"])
            self.assertTrue(u["last_prune_error"], "记录读不出来要说出来，不能当没有")

    def test_write_and_prune_run_under_the_pool_lock(self):
        # 服务是 ThreadingHTTPServer：两条导入可以同时进来。要是「写 + 清理」不串行，
        # A 的清理会把 B 刚写的那份删掉、B 的清理再删掉 A 的，两边回执都写 kept=1，
        # 盘上却可能一份不剩。这里用一把间谍锁钉住：进锁/出锁各一次，而且出锁时
        # 清理已经跑完（上限 1 份时盘上只剩刚写的那一份）。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.history_max_files = 1
            self._archive(p, "20240101-000000-old.yaml", b"x" * 5, age_s=300)
            events, at_release = [], []
            hist_dir = p.hist_dir

            class SpyLock:
                def __enter__(self):
                    events.append("acquire")
                    return self

                def __exit__(self, *exc):
                    events.append("release")
                    at_release.append(sorted(n for n in os.listdir(hist_dir)
                                             if not n.startswith(".")))
                    return False

            p._lock = SpyLock()
            r = p._write_history(b"y" * 7, "sub.yaml")
            self.assertEqual(["acquire", "release"], events,
                             "「写 + 清理」必须在 Pool._lock 里跑")
            self.assertTrue(r["written"])
            self.assertEqual(1, r["kept"])
            self.assertEqual(1, len(at_release), "出锁时清理应该已经跑完")
            self.assertEqual([r["file"]], at_release[0],
                             "上限 1 份：出锁时盘上只剩刚写的那一份")

    def test_concurrent_writes_with_cap_one_leave_exactly_one_archive(self):
        # 两个线程同时导入、上限 1：每轮结束后目录里必须正好 1 份，且两份回执
        # 报的 kept 都要对得上（不能出现「回执说留下 1 份、盘上一份没有」）。
        # 不用 sleep 凑时序：Barrier 让两个线程同时出发。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.history_max_files = 1
            p._lock = threading.RLock()
            for round_no in range(30):
                barrier = threading.Barrier(2)
                receipts, errors = [], []

                def worker(i):
                    try:
                        barrier.wait(timeout=10)
                        rec = p._write_history(
                            ("proxies: []\n# %d-%d\n" % (round_no, i)).encode(),
                            "concurrent-%d-%d.yaml" % (round_no, i))
                        receipts.append(rec)
                    except BaseException as exc:  # noqa: BLE001 - 线程里的异常要带回主线程
                        errors.append(exc)

                threads = [threading.Thread(target=worker, args=(i,)) for i in (0, 1)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                self.assertEqual([], errors, "第 %d 轮线程异常：%r" % (round_no, errors))
                self.assertEqual(2, len(receipts))
                self.assertTrue(all(r["written"] for r in receipts))
                self.assertEqual(1, len(self._archives(p)),
                                 "第 %d 轮结束后盘上必须正好 1 份 → %r"
                                 % (round_no, self._archives(p)))
                for r in receipts:
                    self.assertEqual(1, r["kept"],
                                     "第 %d 轮回执说留下的份数要和上限一致 → %r"
                                     % (round_no, r))

    def test_same_second_writes_get_distinct_names_and_both_files(self):
        # 文件名只到秒：同一秒内同名导入两次，第二份以前会直接盖掉第一份，回执照样
        # written:true / file:<同名>。加 -2 / -3 后缀，前缀 YYYYmmdd-HHMMSS 不变。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p._lock = threading.RLock()
            with unittest.mock.patch.object(m.time, "strftime",
                                            return_value="20240101-000000"):
                r1 = p._write_history(b"first", "sub.yaml")
                r2 = p._write_history(b"second", "sub.yaml")
            self.assertTrue(r1["written"] and r2["written"])
            self.assertNotEqual(r1["file"], r2["file"], "同一秒的两份留档不能互相覆盖")
            self.assertEqual(2, len(self._archives(p)))
            for rec, payload in ((r1, b"first"), (r2, b"second")):
                self.assertTrue(rec["file"].startswith("20240101-000000-"),
                                "时间戳前缀形状不变 → %r" % rec["file"])
                with open(os.path.join(p.hist_dir, rec["file"]), "rb") as fh:
                    self.assertEqual(payload, fh.read(), "两份内容都要还在")

    def test_status_carries_history_usage_and_never_prunes(self):
        import shutil
        d = tempfile.mkdtemp(prefix="mpool-history-status-")
        self.addCleanup(shutil.rmtree, d, True)
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090")
        p.log = lambda s: None
        p.ctrl.version = lambda timeout=None: {"version": "1.19.0"}
        p.runtime_ok = True
        # 上限调到 1、盘上放 2 份：status 是 GET，只许读，不许因为超上限就删文件。
        p.history_max_files = 1
        for i, name in enumerate(("20240101-000000-old.yaml", "20240102-000000-new.yaml")):
            with open(os.path.join(p.hist_dir, name), "wb") as fh:
                fh.write(b"x" * (7 + i))
        st = p.status()
        u = st["history_usage"]
        self.assertEqual(2, u["count"])
        self.assertEqual(15, u["bytes"])
        self.assertEqual(1, u["max_files"])
        self.assertTrue(u["oldest_age_text"].endswith("前"))
        self.assertEqual(2, len(self._archives(p)), "GET /status 绝不删留档")
        self.assertIn("history_usage", st)


class TestStateWriteFailures(unittest.TestCase):
    """写盘失败要有真话（item 101）。

    以前两类地方各缺一半：吞掉 OSError 的照样回「已保存」，抛出去的只回 500 而没有
    「内存改了、盘没改」这一半；status 也答不出「上一次写盘是什么时候失败的」。
    这里真跑 Pool 的方法，把 `_write_state_json` 按路径注入 ENOSPC，逐条钉回执。
    """

    def _pool(self):
        d = tempfile.mkdtemp(prefix="mpool-state-write-")
        self.addCleanup(shutil.rmtree, d, True)
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9090",
                   mixed_port=7893, ipq_port=7894)
        p.logs = []
        p.log = p.logs.append
        return p

    def _fail_writes(self, *names):
        real = m.Pool._write_state_json

        def fake(path, data, **kw):
            if os.path.basename(path) in names:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(path, data, **kw)

        return unittest.mock.patch.object(m.Pool, "_write_state_json", side_effect=fake)

    @staticmethod
    def _alive_ctrl(p):
        p.ctrl = type("C", (), {
            "version": lambda self, timeout=None: {"version": "1.19.0"},
        })()

    def test_disabled_save_failure_is_in_the_receipt_not_swallowed(self):
        p = self._pool()
        p.node_list = ["a", "b"]
        with self._fail_writes("disabled_nodes.json"):
            rep = p.set_node_disabled_with_report("b", True)
        # 既有语义不变：内存里的改动算数；但回执必须说清它活不过重启。
        self.assertTrue(rep["disabled"])
        self.assertIn("b", p.disabled_nodes)
        self.assertFalse(rep["saved"])
        self.assertEqual(rep["write"]["file"], "disabled_nodes.json")
        self.assertIn("No space left", rep["write"]["reason"])
        self.assertTrue(rep["write"]["consequence"])
        view = p.state_write_view()
        self.assertEqual(view["failures"], 1)
        self.assertEqual(view["last"]["file"], "disabled_nodes.json")
        self.assertIsNotNone(view["last"]["age_s"])
        self.assertTrue(any("state write failed" in line for line in p.logs),
                        "写盘失败必须往 service.log 打一行")

    def test_port_entry_save_failure_is_memory_only(self):
        p = self._pool()
        p.node_list = ["a"]
        port = portpool.free_port()
        with unittest.mock.patch.object(m, "host_port_busy", lambda port: False), \
                self._fail_writes("port_entries.json"):
            res = p.save_port_entry({"port": port, "name": "测试", "members": ["a"]})
        self.assertFalse(res["saved"])
        self.assertEqual(res["write"]["file"], "port_entries.json")
        self.assertEqual([e["port"] for e in p.port_entries], [port],
                         "写盘失败不等于回滚内存：条目已经生效，只是活不过重启")
        self.assertEqual(p.state_write_view()["last"]["file"], "port_entries.json")

    def test_settings_save_failure_keeps_memory_and_says_memory_only(self):
        p = self._pool()
        with self._fail_writes("settings.json"):
            rep = p.update_settings_with_report({"max_ms": 321})
        self.assertEqual(rep["settings"]["max_ms"], 321)
        self.assertEqual(p.settings["max_ms"], 321)
        self.assertFalse(rep["saved"])
        self.assertEqual(rep["write"]["file"], "settings.json")
        self.assertEqual(rep["write"]["consequence"], m.Pool.MEMORY_ONLY_CONSEQUENCE)

    def test_three_throwing_savers_share_one_wording(self):
        p = self._pool()
        p.node_list = ["a"]
        p.sources = [{"id": "s1", "name": "s1", "enabled": True}]
        p.rebuild_source = lambda candidate=None: {"sources": 1, "nodes": 1}
        port = portpool.free_port()
        with unittest.mock.patch.object(m, "host_port_busy", lambda port: False), \
                self._fail_writes("port_entries.json", "settings.json", "sources.json"):
            entries = p.save_port_entry({"port": port, "members": ["a"]})
            settings = p.update_settings_with_report({"keywords": "香港"})
            source = p.set_source_enabled("s1", False)
        for rep in (entries, settings, source):
            self.assertFalse(rep["saved"])
            self.assertEqual(rep["write"]["consequence"],
                             m.Pool.MEMORY_ONLY_CONSEQUENCE,
                             "条目/设置/来源三处必须是同一段文案，不是各写一份")

    def test_remove_source_reports_index_and_file_separately(self):
        p = self._pool()
        p.sources = [{"id": "s1", "name": "s1", "url": "", "enabled": True, "order": 0}]
        os.makedirs(p.sources_dir, exist_ok=True)
        source_file = p._source_file("s1")
        with open(source_file, "wb") as fh:
            fh.write(b"proxies: []\n")
        p.rebuild_source = lambda: {"sources": 0, "nodes": 0}
        with self._fail_writes("sources.json"), \
                unittest.mock.patch.object(m.os, "remove",
                                           side_effect=OSError(errno.EACCES, "Permission denied")):
            res = p.remove_source("s1")
        self.assertEqual(res["removed"], "s1")
        self.assertFalse(res["saved"])
        self.assertEqual(res["write"]["file"], "sources.json")
        self.assertFalse(res["file_removed"])
        self.assertIn("Permission denied", res["file_reason"])
        self.assertTrue(os.path.exists(source_file), "删不掉的来源文件必须还在盘上")
        # 两次失败都进了同一本账（最后一次是索引），孤儿文件的后果也在记录里。
        self.assertGreaterEqual(p.state_write_view()["failures"], 2)
        self.assertTrue(any("sources/s1.yaml" in line for line in p.logs))

    def test_last_delays_save_failure_is_recorded_without_raising(self):
        p = self._pool()
        with self._fail_writes("last_delays.json"):
            p._save_last_delays({"a": 123})
        view = p.state_write_view()
        self.assertEqual(view["last"]["file"], "last_delays.json")
        self.assertEqual(view["last"]["consequence"],
                         m.Pool.STATE_WRITE_CONSEQUENCE["last_delays.json"])
        self.assertFalse(os.path.exists(p._last_delays_path()))

    def test_text_primitive_failure_is_recorded_too(self):
        # 门禁也可以在 _write_state_text 这一层注入：learn_cf_base 走的就是它。
        p = self._pool()
        boom = OSError(errno.ENOSPC, "No space left on device")
        with unittest.mock.patch.object(m.Pool, "_write_state_text", side_effect=boom):
            self.assertTrue(p.learn_cf_base("8443-abc.example.live"))
        view = p.state_write_view()
        self.assertEqual(view["last"]["file"], "local.json")
        self.assertEqual(view["last"]["consequence"],
                         m.Pool.STATE_WRITE_CONSEQUENCE["local.json"])
        self.assertEqual(p.local["cf_base"], "abc.example.live",
                         "内存里学到了；写盘失败只是活不过重启")

    def test_success_path_has_no_false_alarm(self):
        p = self._pool()
        p.node_list = ["a"]
        rep = p.set_node_disabled_with_report("a", True)
        self.assertTrue(rep["saved"])
        self.assertIsNone(rep["write"])
        port = portpool.free_port()
        with unittest.mock.patch.object(m, "host_port_busy", lambda port: False):
            entry = p.save_port_entry({"port": port, "members": ["a"]})
        self.assertTrue(entry["saved"])
        self.assertIsNone(entry["write"])
        settings = p.update_settings_with_report({"keywords": "香港"})
        self.assertTrue(settings["saved"])
        self.assertIsNone(settings["write"])
        self.assertEqual(p.state_write_view(), {"failures": 0, "last": None})

    def test_age_is_null_when_the_timestamp_is_unknown(self):
        p = self._pool()
        p.state_write_last = {"file": "settings.json", "reason": "OSError: x",
                              "ts": None, "consequence": "只在内存里生效"}
        self.assertIsNone(p.state_write_view()["last"]["age_s"])
        p.state_write_last = {"file": "settings.json", "reason": "OSError: x",
                              "consequence": "只在内存里生效"}
        self.assertIsNone(p.state_write_view()["last"]["age_s"],
                          "没有 ts 时必须说不知道，不许编 0")

    def test_never_failed_and_unknown_are_different(self):
        p = self._pool()
        self.assertEqual(p.state_write_view(), {"failures": 0, "last": None})
        bare = m.Pool.__new__(m.Pool)
        self.assertEqual(bare.state_write_view(), {"failures": None, "last": None},
                         "没有这本账的对象是「不知道」，不是「一次都没失败过」")

    def test_every_state_saver_goes_through_the_one_record_point(self):
        p = self._pool()
        with self._fail_writes("last_delays.json", "disabled_nodes.json",
                               "settings.json", "sources.json", "port_entries.json",
                               "ipq.json"):
            p._save_last_delays({"a": 1})
            p._save_disabled()
            p.save_settings()
            p._save_sources()
            p._save_port_entries()
            p._save_ipq()
        view = p.state_write_view()
        self.assertEqual(view["failures"], 6)
        lines = [line for line in p.logs if "state write failed" in line]
        self.assertEqual(len(lines), 6, "每次失败都要在 service.log 留一行")
        for name in ("last_delays.json", "disabled_nodes.json", "settings.json",
                     "sources.json", "port_entries.json", "ipq.json"):
            self.assertTrue(any(name in line for line in lines), name)

    def test_status_carries_the_write_side_record(self):
        p = self._pool()
        p.node_list = ["a"]
        self._alive_ctrl(p)
        with self._fail_writes("disabled_nodes.json"):
            p.set_node_disabled_with_report("a", True)
        st = p.status()
        self.assertEqual(st["state_write"]["failures"], 1)
        self.assertEqual(st["state_write"]["last"]["file"], "disabled_nodes.json")
        self.assertIsInstance(st["state_write"]["last"]["age_s"], int)


# ── item 209：订阅 cron 定时刷新 + 节点 diff 增量分析/缓存清理 ────────────────
class TestCronExpression(unittest.TestCase):
    """cron 解析/校验/next_run：stdlib 5 段、本地时区、非法可读、0/7 周日。"""

    def test_parse_valid_forms_and_normalize(self):
        for expr in ("* * * * *", "*/5 * * * *", "1-10/2 0 1,15 * 1-5",
                     "0,30 9-17 * * 0", "0 0 * * 7", "5/10 * * * *"):
            spec = m.parse_cron(expr)
            self.assertEqual(expr.split(), spec["expr"].split(), expr)
        self.assertEqual("*/5 * * * *", m.normalize_cron("  */5   * * * * "))
        self.assertEqual("", m.normalize_cron(""))
        self.assertEqual("", m.normalize_cron(None))
        spec = m.parse_cron("0 0 * * 7")
        self.assertEqual({0}, spec["weekdays"], "周几 7 归一为周日 0")
        self.assertEqual({0}, m.parse_cron("0 0 * * 0")["weekdays"])

    def test_parse_invalid_reasons_are_readable(self):
        cases = {
            "* * *": "5 段",
            "* * * * * *": "5 段",
            "61 * * * *": "超出范围",
            "* 24 * * *": "超出范围",
            "* * 0 * *": "超出范围",
            "* * * 13 *": "超出范围",
            "* * * * 8": "超出范围",
            "*/0 * * * *": "大于 0",
            "*/x * * * *": "正整数",
            "1,,2 * * * *": "空的列表项",
            "MON * * * *": "不支持",
            "@daily": "快捷语法",
            "5-1 * * * *": "起点大于终点",
            "1/ * * * *": "步长写法",
        }
        for expr, needle in cases.items():
            with self.subTest(expr=expr):
                with self.assertRaises(ValueError) as ctx:
                    m.normalize_cron(expr)
                self.assertIn(needle, str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            m.parse_cron("")
        self.assertIn("不能为空", str(ctx.exception))

    def test_next_run_boundaries_and_local_time(self):
        # 当前分钟匹配也不立刻补跑：严格晚于 after_ts 的下一分钟/下一窗口。
        noon = time.mktime((2026, 12, 31, 12, 0, 0, 0, 0, -1))
        self.assertEqual(
            time.mktime((2027, 1, 1, 12, 0, 0, 0, 0, -1)),
            m.cron_next_run("0 12 * * *", noon),
            "12:00:00 整点匹配也要等下一次")
        self.assertEqual(
            noon,
            m.cron_next_run("0 12 * * *", noon - 1))
        # 跨年/跨月 + 步长
        nxt = m.cron_next_run("*/5 * * * *", noon + 59)
        self.assertEqual((2026, 12, 31, 12, 5, 0),
                         tuple(time.localtime(nxt)[:6]))
        nxt2 = m.cron_next_run("0 0 1 1 *", noon)
        self.assertEqual((2027, 1, 1, 0, 0, 0),
                         tuple(time.localtime(nxt2)[:6]))
        # 周几 0/7 等价；用本地时间构造一个已知周日。
        import datetime
        sunday = datetime.date(2026, 12, 20)
        self.assertEqual(6, sunday.weekday(), "2026-12-20 是周日（Python 周一=0）")
        base = time.mktime((sunday.year, sunday.month, sunday.day,
                            10, 0, 0, 0, 0, -1))
        a = m.cron_next_run("30 9 * * 0", base)
        b = m.cron_next_run("30 9 * * 7", base)
        self.assertEqual(a, b)
        # 周日 10:00 之后下一次是下周日 9:30
        expected_day = sunday + datetime.timedelta(days=7)
        self.assertEqual((expected_day.year, expected_day.month,
                          expected_day.day, 9, 30, 0),
                         tuple(time.localtime(a)[:6]))

    def test_impossible_date_raises(self):
        with self.assertRaises(ValueError) as ctx:
            m.cron_next_run("0 0 31 2 *", time.time())
        self.assertIn("没有匹配时刻", str(ctx.exception))
        # 其他永不匹配表达式同样在调度边界被拒绝；normalize 只做语法规范化，
        # 能否调度由 cron_next_run 判定（导入/保存/接口路径都会走到这一步）。
        for expr in ("0 0 30 2 *", "0 0 31 4 *", "0 0 31 2,4 *"):
            with self.subTest(expr=expr):
                norm = m.normalize_cron(expr)
                with self.assertRaises(ValueError) as ctx:
                    m.cron_next_run(norm, time.time())
                self.assertIn("没有匹配时刻", str(ctx.exception))

    def test_weekday_and_dom_or_semantics(self):
        # 日与周都受限按 Vixie cron 取或：每月 1 号或每周一 00:00 都匹配。
        import datetime
        base = time.mktime((2026, 12, 20, 10, 0, 0, 0, 0, -1))  # 周日
        nxt = m.cron_next_run("0 0 1 * 1", base)
        dt = datetime.date(*time.localtime(nxt)[:3])
        self.assertTrue(dt.day == 1 or dt.weekday() == 0,
                        "2026-12-21 是周一，应命中；%s" % dt)


class TestSourceScheduleAndScheduler(unittest.TestCase):
    """来源 cron 字段持久化、重启恢复、调度触发、失败保留旧内容、single-flight。"""

    @staticmethod
    def _cfg(*names, prefix="s"):
        return ("proxies:\n" + "".join(
            "  - {name: %s, type: ss, server: %s.example.com, port: 443,"
            " cipher: aes-128-gcm, password: p}\n" % (n, prefix + str(i))
            for i, n in enumerate(names)
        ) + "rules:\n  - MATCH,DIRECT\n").encode()

    def _pool(self, d, delays=None):
        logs = []
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9095",
                   log=logs.append)
        p.logs = logs
        p.settings["auto_test_s"] = 0
        p.settings["ipq_enabled"] = 0
        p._ensure_autotest = lambda: None
        p._listeners_report = lambda ports: []
        p.ctrl = _NodeChainKernel([], delays=delays or {})
        p._fetch_calls = []
        p._probe_calls = []
        p._batch_calls = []
        p._geo = {}
        p._exit_ip_via_probe = lambda node: (
            p._probe_calls.append(node) or p._geo.get(node))

        def fake_batch(ips):
            p._batch_calls.append(list(ips))
            return ({ip: {"query": ip, "country": "US", "city": "LA",
                          "lat": 34.0, "lon": -118.0, "isp": "Home",
                          "as": "AS1"} for ip in ips}, None)

        p._ipq_query = fake_batch
        return p

    def _source(self, p, names, name="sub.yaml", url="https://sub.example/sub",
                prefix="s"):
        r = p.add_source(self._cfg(*names, prefix=prefix), name, url=url)
        p.reload()
        return p._find_source(r["source"]["id"])

    def test_old_sources_file_missing_schedule_fields_is_tolerated(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            os.makedirs(os.path.dirname(p.sources_index_path), exist_ok=True)
            with open(p.sources_index_path, "w", encoding="utf-8") as fh:
                json.dump([{"id": "old", "name": "old", "url": "https://x/sub",
                            "enabled": True, "order": 0, "nodes": 0}], fh)
            p.sources = p._load_sources()
            view = p.sources_view()
            self.assertEqual("", view["sources"][0]["cron"])
            self.assertIsNone(view["sources"][0]["next_run"])
            self.assertIsNone(view["sources"][0]["next_run_at"])
            self.assertIsNone(view["sources"][0]["last_attempt"])
            self.assertIsNone(view["sources"][0]["last_run"])
            self.assertEqual("never", view["sources"][0]["last_status"])
            self.assertEqual("", view["sources"][0]["last_error"])
            self.assertIsNone(view["sources"][0]["last_diff"])
            self.assertIn("服务器本地时区", view["timezone"])

    def test_set_clear_invalid_cron_and_write_failure_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self._source(p, ["a"])
            sid = p.sources[0]["id"]
            now = 2_000_000_000.0
            p._now_fn = lambda: now
            res = p.set_source_cron(sid, "*/5 * * * *")
            self.assertTrue(res["saved"])
            self.assertEqual("*/5 * * * *", res["cron"])
            self.assertEqual(m.cron_next_run("*/5 * * * *", now), res["next_run"])
            self.assertGreater(res["next_run"], now)
            with open(p.sources_index_path, encoding="utf-8") as fh:
                disk = json.load(fh)
            self.assertEqual("*/5 * * * *", disk[0]["cron"])
            self.assertEqual(res["next_run"], disk[0]["next_run"])
            # 非法：400 可读、不落盘、不改原配置
            before = open(p.sources_index_path, "rb").read()
            with self.assertRaises(ValueError) as ctx:
                p.set_source_cron(sid, "61 * * * *")
            self.assertIn("超出范围", str(ctx.exception))
            self.assertEqual(before, open(p.sources_index_path, "rb").read())
            self.assertEqual("*/5 * * * *", p.sources[0]["cron"])
            # 清空 = 不定时，next_run 变 null（保留最近记录事实）
            cleared = p.set_source_cron(sid, "")
            self.assertEqual("", cleared["cron"])
            self.assertIsNone(cleared["next_run"])
            self.assertIsNone(p.sources_view()["sources"][0]["next_run"])
            # 写盘失败：回滚内存并带 saved:false/write
            real = m.Pool._write_state_json

            def fail(path, data, **kw):
                if os.path.basename(path) == "sources.json":
                    raise OSError(errno.ENOSPC, "No space left")
                return real(path, data, **kw)

            with unittest.mock.patch.object(m.Pool, "_write_state_json",
                                           side_effect=fail):
                bad = p.set_source_cron(sid, "0 * * * *")
            self.assertFalse(bad["saved"])
            self.assertEqual(bad["write"]["file"], "sources.json")
            self.assertEqual("", p.sources[0]["cron"], "写盘失败回滚内存")
            self.assertIn("sources.json", p.state_write_view()["last"]["file"])

    def test_set_source_cron_rejects_never_matching_without_disk_change(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            src = self._source(p, ["a"])
            sid = src["id"]
            p.set_source_cron(sid, "*/5 * * * *")
            with open(p.sources_index_path, "rb") as fh:
                before_disk = fh.read()
            before_mem = (
                p.sources[0]["cron"], p.sources[0]["next_run"],
                p.sources[0]["last_status"], p.sources[0]["last_error"],
            )
            for expr in ("0 0 31 2 *", "0 0 30 2 *", "0 0 31 4 *"):
                with self.subTest(expr=expr):
                    with self.assertRaises(ValueError) as ctx:
                        p.set_source_cron(sid, expr)
                    self.assertIn("没有匹配时刻", str(ctx.exception))
                    self.assertEqual(
                        (p.sources[0]["cron"], p.sources[0]["next_run"],
                         p.sources[0]["last_status"], p.sources[0]["last_error"]),
                        before_mem, "永不匹配的 cron 不得改原内存 cron/next_run")
                    with open(p.sources_index_path, "rb") as fh:
                        self.assertEqual(before_disk, fh.read(),
                                         "永不匹配的 cron 不得落盘")

    def test_local_source_and_unknown_source_cron_are_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("a"), "local.yaml")
            local_id = p.sources[0]["id"]
            with self.assertRaises(m.PoolError) as ctx:
                p.set_source_cron(local_id, "* * * * *")
            self.assertIn("只有 URL 订阅来源", str(ctx.exception))
            with self.assertRaises(m.PoolError):
                p.set_source_cron("nope", "* * * * *")

    def test_restart_resume_skips_missed_window_and_no_catchup(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            src = self._source(p, ["keep"])
            sid = src["id"]
            # 持久化一个过去窗口 + 上次进程停在 running
            src["cron"] = "* * * * *"
            src["next_run"] = 1_000_000_000.0
            src["last_status"] = "running"
            src["last_error"] = ""
            p._save_sources()
            # 新进程：加载后 next_run 被重算到 now 之后；resume 落盘
            p2 = self._pool(d)
            fixed_now = 2_000_000_030.0
            p2._now_fn = lambda: fixed_now
            p2.sources = p2._load_sources()
            src2 = p2.sources[0]
            self.assertNotEqual("running", src2["last_status"])
            self.assertEqual("failed", src2["last_status"])
            self.assertTrue(src2["last_error"])
            self.assertGreater(src2["next_run"], fixed_now)
            self.assertLessEqual(src2["next_run"], fixed_now + 60)
            self.assertEqual(m.cron_next_run("* * * * *", fixed_now),
                             src2["next_run"])
            resumed = p2.resume_cron_schedules(now=fixed_now)
            self.assertTrue(resumed["changed"])
            calls = []
            p2.source_fetcher = lambda url: calls.append(url) or {"data": self._cfg("keep")}
            # 到点前不触发：错过的那一窗不补跑
            tick = p2.scheduler_tick(now=fixed_now)
            self.assertEqual([], tick["triggered"])
            self.assertEqual([], calls)
            with open(p2.sources_index_path, encoding="utf-8") as fh:
                disk = json.load(fh)
            self.assertEqual(src2["next_run"], disk[0]["next_run"])

    def test_scheduler_triggers_at_due_and_advances_next_run(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            src = self._source(p, ["a"])
            sid = src["id"]
            t0 = 2_000_000_000.0
            p._now_fn = lambda: t0
            p.set_source_cron(sid, "* * * * *")
            due = p.sources[0]["next_run"]
            p.source_fetcher = lambda url: (
                p._fetch_calls.append(url) or {"data": self._cfg("a")})
            self.assertEqual([], p.scheduler_tick(now=due - 1)["triggered"],
                             "未到点不执行")
            tick = p.scheduler_tick(now=due)
            self.assertEqual([sid], tick["triggered"])
            self.assertEqual(1, len(p._fetch_calls))
            self.assertEqual("ok", p.sources[0]["last_status"])
            self.assertEqual(due, p.sources[0]["last_attempt"])
            self.assertEqual(due, p.sources[0]["last_run"])
            self.assertEqual("", p.sources[0]["last_error"])
            self.assertGreater(p.sources[0]["next_run"], due)
            self.assertEqual(m.cron_next_run("* * * * *", due),
                             p.sources[0]["next_run"])
            # 回执/视图字段齐
            r = tick["results"][0]
            for key in ("cron", "next_run", "last_attempt", "last_run",
                        "last_status", "last_error", "diff"):
                self.assertIn(key, r)
            self.assertEqual("ok", r["last_status"])

    def test_scheduler_failure_keeps_old_content_and_advances(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            src = self._source(p, ["a"])
            sid = src["id"]
            t0 = 2_000_000_000.0
            p._now_fn = lambda: t0
            p.set_source_cron(sid, "* * * * *")
            due = p.sources[0]["next_run"]
            old_file = open(p._source_file(sid), "rb").read()
            old_merged = open(p.source_path, "rb").read()
            p.source_fetcher = lambda url: (_ for _ in ()).throw(
                RuntimeError("connection refused"))
            tick = p.scheduler_tick(now=due)
            self.assertEqual([sid], tick["triggered"])
            self.assertEqual(old_file, open(p._source_file(sid), "rb").read(),
                             "失败保留上次成功来源文件")
            self.assertEqual(old_merged, open(p.source_path, "rb").read(),
                             "失败保留上次合并内容")
            self.assertEqual("failed", p.sources[0]["last_status"])
            self.assertIn("connection refused", p.sources[0]["last_error"])
            self.assertEqual(due, p.sources[0]["last_attempt"])
            self.assertIsNone(p.sources[0]["last_run"])
            self.assertIsNone(p.sources[0]["last_diff"])
            self.assertEqual(m.cron_next_run("* * * * *", due),
                             p.sources[0]["next_run"],
                             "失败后 next_run 推进到下一次")
            # 下一次窗口之前不重试风暴
            before = len(p._fetch_calls)
            self.assertEqual([], p.scheduler_tick(now=due + 1)["triggered"])
            self.assertEqual(before, len(p._fetch_calls))
            # 恢复成功
            p.source_fetcher = lambda url: (p._fetch_calls.append(url)
                                            or {"data": self._cfg("a")})
            ok_tick = p.scheduler_tick(now=p.sources[0]["next_run"])
            self.assertEqual([sid], ok_tick["triggered"])
            self.assertEqual("ok", p.sources[0]["last_status"])
            self.assertEqual("", p.sources[0]["last_error"])
            self.assertEqual(p.sources[0]["next_run"] - 60,
                             p.sources[0]["last_run"])

    def test_source_refresh_auto_analysis_keeps_purity_ledger_when_ipq_disabled(self):
        # 来源刷新增量分析也走 check_ip_quality(scope=...)：纯度关闭时只给新节点
        # 写 geo/ip，不得改写旧节点纯度 info_ts、顶层 last_ok_ts/纯度 health 账本。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            src = self._source(p, ["keep"], prefix="a")
            now = time.time()
            p._now_fn = lambda: now
            old_info = now - 3 * 86400
            old_ok = now - 2 * 86400
            p.node_quality["keep"] = {
                "ip": "9.9.9.9", "country": "DE", "city": "Berlin",
                "lat": 52.52, "lon": 13.405, "score": 95, "kind": "住宅",
                "score_parts": 4, "sources": ["ip-api"],
                "ts": old_info, "ip_ts": old_info, "info_ts": old_info,
            }
            p.ipq_health = {
                "last_run_ts": old_ok,
                "last_ok_ts": old_ok,
                "failures": 2,
                "last_fail": {"ts": old_ok, "reason": "旧失败原因",
                              "source": "ip-api"},
                "last_status": "fail",
                "last_run": {"ts": old_ok, "status": "fail", "probed": 1,
                             "quality_updated": False, "reason": "旧失败原因"},
                "last_skip": {"ts": old_ok, "reason": "旧跳过原因"},
                "sources": {"ip-api": {"ok": False, "asked": 1, "answered": 0,
                                       "failed": 1, "reason": "旧失败原因"}},
                "skipped_budget": 5,
                "skipped_cap": 4,
            }
            top_before = json.loads(json.dumps(p.ipq_health))
            p._geo["new-1"] = "1.1.1.1"
            p.source_fetcher = lambda url: {
                "data": self._cfg("keep", "new-1", prefix="a")}
            res = p.refresh_url_sources(src["id"], trigger="manual", now=now)
            self.assertTrue(res["ok"], res)
            self.assertEqual(1, res["results"][0]["diff"]["analysis"]["analyzed"])
            # 旧节点：纯度分、info_ts 原样不动，过期分不被地理刷新救活。
            keep = p.node_quality["keep"]
            self.assertEqual(old_info, keep["info_ts"])
            self.assertEqual(95, keep["score"])
            self.assertEqual(60, p._qscore("keep"))
            # 新节点：拿到 geo/ip；纯度关闭不写纯度分。
            fresh = p.node_quality["new-1"]
            self.assertEqual("1.1.1.1", fresh["ip"])
            self.assertEqual("US", fresh["country"])
            self.assertIsNone(fresh["score"])
            self.assertEqual(0, fresh["score_parts"])
            self.assertEqual([], fresh["sources"])
            # 顶层纯度账本原样保留；只有 geo 账本前进。
            for key, val in top_before.items():
                self.assertEqual(val, p.ipq_health[key],
                                 "来源刷新自动分析不改纯度顶层 %s" % key)
            g = p.ipq_health["geo"]
            self.assertEqual("ok", g["last_status"])
            self.assertEqual(0, g["failures"])
            self.assertIsNotNone(g["last_ok_ts"])

    def test_same_source_single_flight_shares_one_fetch(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            src = self._source(p, ["a"])
            sid = src["id"]
            entered = threading.Event()
            release = threading.Event()

            def slow_fetch(url):
                p._fetch_calls.append(url)
                entered.set()
                release.wait(timeout=5)
                return {"data": self._cfg("a")}

            p.source_fetcher = slow_fetch
            out = []
            errors = []

            def worker():
                try:
                    out.append(p.refresh_url_sources(sid, trigger="manual"))
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            t1 = threading.Thread(target=worker)
            t1.start()
            self.assertTrue(entered.wait(timeout=5))
            self.assertEqual("running", p.sources[0]["last_status"],
                             "拉取期间 last_status 如实标进行中")
            with open(p.sources_index_path, encoding="utf-8") as fh:
                self.assertEqual("running", json.load(fh)[0]["last_status"])
            t2 = threading.Thread(target=worker)
            t2.start()
            time.sleep(0.1)
            release.set()
            t1.join(timeout=10)
            t2.join(timeout=10)
            self.assertEqual([], errors)
            self.assertEqual(1, len(p._fetch_calls), "同一来源并发只拉取一次")
            self.assertEqual(2, len(out))
            self.assertTrue(all(r["results"][0]["ok"] for r in out))

    def test_refresh_merges_and_reloads_once_and_does_not_block_other_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            self._source(p, ["a"])
            p.source_fetcher = lambda url: {"data": self._cfg("a", "b")}
            with unittest.mock.patch.object(p, "rebuild_source",
                                            wraps=p.rebuild_source) as rb, \
                    unittest.mock.patch.object(p, "reload",
                                               wraps=p.reload) as rl:
                res = p.refresh_url_sources(trigger="manual")
            self.assertTrue(res["ok"])
            self.assertEqual(1, rb.call_count, "每轮刷新只合并一次")
            self.assertEqual(1, rl.call_count, "每轮刷新只 reload 一次")
            self.assertEqual(1, len(res["results"]))
            self.assertEqual(1, res["results"][0]["diff"]["added_count"])

    def test_diff_analyzes_only_new_purges_removed_and_keeps_other_sources(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={})
            # 来源 A 初始 keep/drop；来源 B 初始 other
            src_a = self._source(p, ["keep", "drop"], prefix="a")
            src_b = self._source(p, ["other"], name="other.yaml",
                                 url="https://sub.example/other", prefix="b")
            self.assertEqual({"keep", "drop", "other"}, set(p.node_list))
            # 预置缓存：keep/drop/other 都有出口 IP 与地理位置，drop 还有延迟/禁用/链式
            now = 2_000_000_000.0
            p._now_fn = lambda: now
            p._geo.update({"keep": "1.1.1.1", "drop": "2.2.2.2",
                           "other": "3.3.3.3"})
            p.last_delays = {"keep": 100, "drop": 120, "other": 150}
            p.last_delays_ts = now
            p._save_last_delays(dict(p.last_delays))
            p._ipq_cache["node_ip"] = {
                "keep": {"ip": "1.1.1.1", "ts": now},
                "drop": {"ip": "2.2.2.2", "ts": now},
                "other": {"ip": "3.3.3.3", "ts": now},
            }
            p._ipq_cache["ips"] = {
                ip: {"query": ip, "country": "US", "city": "LA",
                     "lat": 34.0, "lon": -118.0, "geo_ts": now, "ts": now}
                for ip in ("1.1.1.1", "2.2.2.2", "3.3.3.3")}
            p.node_quality = {
                name: {"ip": ip, "country": "US", "city": "LA",
                       "lat": 34.0, "lon": -118.0, "ts": now,
                       "ip_ts": now, "info_ts": now}
                for name, ip in (("keep", "1.1.1.1"), ("drop", "2.2.2.2"),
                                 ("other", "3.3.3.3"))}
            p._save_ipq()
            p.disabled_nodes = {"drop"}
            p._save_disabled()
            p.node_chains = {"drop": {"via": "keep", "updated_ts": now},
                             "keep": {"via": "other", "updated_ts": now}}
            p._save_node_chains()
            p.port_entries = [{"port": 22001, "name": "条目", "mode": "random",
                               "members": ["drop", "keep"], "users": {},
                               "via": "drop", "note": "", "enabled": True,
                               "auto_country": ""}]
            p._save_port_entries()
            entries_before = open(p._entries_path, "rb").read()
            # 新节点 new1 暂无延迟、new2 与 keep 同 IP 复用；drop 删除，keep 未变
            p._geo["new1"] = "1.1.1.1"
            p._geo["new2"] = "4.4.4.4"
            p.source_fetcher = lambda url: {
                "data": self._cfg("keep", "new1", "new2", prefix="a")}
            # 重置延迟记录：new1/new2 没有延迟，验证无延迟也能分析
            res = p.refresh_url_sources(src_a["id"], trigger="manual", now=now)
            self.assertTrue(res["ok"], res)
            one = res["results"][0]
            self.assertTrue(one["ok"], one)
            self.assertEqual(["new1", "new2"], one["diff"]["added"])
            self.assertEqual(["drop"], one["diff"]["removed"])
            self.assertEqual(1, one["diff"]["unchanged"])
            self.assertEqual(2, one["diff"]["analysis"]["requested"])
            self.assertEqual(2, one["diff"]["analysis"]["analyzed"])
            self.assertEqual(0, one["diff"]["analysis"]["failed"])
            self.assertEqual(["new1", "new2"], sorted(p._probe_calls),
                             "只探测新增节点；未变的 keep/other 与已删 drop 不重探")
            # new1 与 keep 同 IP 应复用已缓存情报；new2 新 IP 才批量查一次
            self.assertEqual([["4.4.4.4"]], p._batch_calls)
            self.assertEqual("1.1.1.1", p.node_quality["new1"]["ip"])
            self.assertEqual("4.4.4.4", p.node_quality["new2"]["ip"])
            # 合并配置进新节点，不含 drop；其他来源 other 仍在
            with open(p.source_path, encoding="utf-8") as fh:
                doc = __import__("yaml").safe_load(fh)
            names = {x["name"] for x in doc["proxies"]}
            self.assertIn("new1", names)
            self.assertIn("new2", names)
            self.assertIn("other", names)
            self.assertNotIn("drop", names)
            # 落盘文件不含 drop；keep 的链接配置保留；其他来源 other 的缓存保留
            with open(p._ipq_path, encoding="utf-8") as fh:
                ipq = json.load(fh)
            self.assertNotIn("drop", ipq["nodes"])
            self.assertNotIn("drop", ipq["node_ip"])
            self.assertNotIn("2.2.2.2", ipq["ips"])
            self.assertIn("other", ipq["nodes"])
            self.assertIn("3.3.3.3", ipq["ips"])
            with open(p._last_delays_path(), encoding="utf-8") as fh:
                delays_disk = json.load(fh)
            self.assertNotIn("drop", delays_disk)
            self.assertIn("keep", delays_disk)
            self.assertIn("other", delays_disk)
            with open(p._disabled_path, encoding="utf-8") as fh:
                self.assertNotIn("drop", json.load(fh))
            with open(p._node_chains_path, encoding="utf-8") as fh:
                chains = json.load(fh)["chains"]
            self.assertNotIn("drop", chains)
            self.assertIn("keep", chains)
            self.assertEqual(entries_before, open(p._entries_path, "rb").read(),
                             "端口条目不受影响（不重写 members/via）")
            self.assertNotIn("drop", p.node_list)

    def test_removed_node_still_in_other_source_keeps_cache(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={})
            src_a = self._source(p, ["shared", "onlya"], prefix="a")
            self._source(p, ["shared"], name="b.yaml",
                         url="https://sub.example/b", prefix="shared")
            now = 2_000_000_000.0
            p._now_fn = lambda: now
            p._ipq_cache["node_ip"] = {
                "shared": {"ip": "5.5.5.5", "ts": now},
                "onlya": {"ip": "6.6.6.6", "ts": now}}
            p._ipq_cache["ips"] = {
                "5.5.5.5": {"query": "5.5.5.5", "geo_ts": now, "ts": now},
                "6.6.6.6": {"query": "6.6.6.6", "geo_ts": now, "ts": now}}
            p.node_quality = {"shared": {"ip": "5.5.5.5"},
                              "onlya": {"ip": "6.6.6.6"}}
            p._save_ipq()
            p.source_fetcher = lambda url: {"data": self._cfg("fresh", prefix="a")}
            res = p.refresh_url_sources(src_a["id"], trigger="manual", now=now)
            self.assertTrue(res["results"][0]["ok"])
            with open(p._ipq_path, encoding="utf-8") as fh:
                ipq = json.load(fh)
            self.assertIn("shared", ipq["nodes"], "仍在其他来源的节点不清")
            self.assertNotIn("onlya", ipq["nodes"])
            self.assertIn("5.5.5.5", ipq["ips"])
            self.assertNotIn("6.6.6.6", ipq["ips"])

    def test_same_content_refresh_does_not_analyze_or_probe(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={})
            src = self._source(p, ["keep"], prefix="a")
            now = 2_000_000_000.0
            p._now_fn = lambda: now
            p.source_fetcher = lambda url: {
                "data": self._cfg("keep", prefix="a")}
            res = p.refresh_url_sources(src["id"], trigger="manual", now=now)
            one = res["results"][0]
            self.assertTrue(one["same_content"])
            self.assertEqual(0, one["diff"]["added_count"])
            self.assertEqual(0, one["diff"]["removed_count"])
            self.assertEqual(1, one["diff"]["unchanged_count"])
            self.assertEqual(0, one["diff"]["analysis"]["requested"])
            self.assertEqual([], p._probe_calls)
            self.assertEqual([], p._batch_calls)
            self.assertEqual("none", one["diff"]["analysis"]["status"])

    def test_new_node_analysis_failure_is_visible_not_fabricated(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={})
            src = self._source(p, ["keep"], prefix="a")
            now = 2_000_000_000.0
            p._now_fn = lambda: now
            p._exit_ip_via_probe = lambda node: None
            p.source_fetcher = lambda url: {
                "data": self._cfg("keep", "new", prefix="a")}
            res = p.refresh_url_sources(src["id"], trigger="manual", now=now)
            self.assertTrue(res["ok"])
            one = res["results"][0]
            self.assertTrue(one["ok"], "分析失败不阻塞来源刷新")
            self.assertEqual(1, one["diff"]["analysis"]["requested"])
            self.assertEqual(0, one["diff"]["analysis"]["analyzed"])
            self.assertEqual(1, one["diff"]["analysis"]["failed"])
            self.assertNotIn("new", p.node_quality)

    def test_multi_source_refresh_analysis_is_per_source_and_top_is_aggregate(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={})
            src_a = self._source(p, ["a-keep"], name="a.yaml",
                                 url="https://sub.example/a", prefix="a")
            src_b = self._source(p, ["b-keep"], name="b.yaml",
                                 url="https://sub.example/b", prefix="b")
            src_c = self._source(p, ["c-keep"], name="c.yaml",
                                 url="https://sub.example/c", prefix="c")
            now = 2_000_000_000.0
            p._now_fn = lambda: now
            p._geo.update({"a-new": "1.1.1.1", "b-new": "2.2.2.2"})
            updates = {
                src_a["url"]: self._cfg("a-keep", "a-new", prefix="a"),
                src_b["url"]: self._cfg("b-keep", "b-new", prefix="b"),
                src_c["url"]: self._cfg("c-keep", prefix="c"),
            }
            p.source_fetcher = lambda url: {"data": updates[url]}
            res = p.refresh_url_sources(trigger="manual", now=now)
            self.assertTrue(res["ok"], res)
            by_id = {r["id"]: r for r in res["results"]}
            a = by_id[src_a["id"]]["diff"]
            b = by_id[src_b["id"]]["diff"]
            c = by_id[src_c["id"]]["diff"]
            self.assertEqual(1, a["added_count"])
            self.assertEqual(1, a["analysis"]["requested"])
            self.assertEqual(1, a["analysis"]["analyzed"])
            self.assertEqual(0, a["analysis"]["failed"])
            self.assertEqual("ok", a["analysis"]["status"])
            self.assertEqual(1, b["added_count"])
            self.assertEqual(1, b["analysis"]["requested"])
            self.assertEqual(1, b["analysis"]["analyzed"])
            self.assertEqual(0, b["analysis"]["failed"])
            self.assertEqual("ok", b["analysis"]["status"])
            self.assertEqual(0, c["added_count"])
            self.assertEqual(0, c["analysis"]["requested"])
            self.assertEqual(0, c["analysis"]["analyzed"])
            self.assertEqual(0, c["analysis"]["failed"])
            self.assertEqual("none", c["analysis"]["status"])
            self.assertEqual("", c["analysis"]["reason"])
            # 顶层保持整批聚合。
            self.assertEqual(2, res["diff"]["added_count"])
            self.assertEqual(2, res["diff"]["analysis"]["requested"])
            self.assertEqual(2, res["diff"]["analysis"]["analyzed"])
            self.assertEqual(0, res["diff"]["analysis"]["failed"])
            # last_diff 也按来源持久化，未变来源不是整批的 2/2。
            self.assertEqual(1, p._find_source(src_a["id"])["last_diff"]["analysis"]["requested"])
            self.assertEqual(1, p._find_source(src_b["id"])["last_diff"]["analysis"]["requested"])
            self.assertEqual(0, p._find_source(src_c["id"])["last_diff"]["analysis"]["requested"])
            # 来源视图与刷新回执同源：每来源 last_diff.analysis 归属不变，
            # 运行时节点数与合并合计一致（3 个来源各 2 个节点）。
            view = p.sources_view()
            rows = {r["id"]: r for r in view["sources"]}
            self.assertEqual(1, rows[src_a["id"]]["last_diff"]["analysis"]["requested"])
            self.assertEqual(1, rows[src_a["id"]]["last_diff"]["analysis"]["analyzed"])
            self.assertEqual(1, rows[src_b["id"]]["last_diff"]["analysis"]["requested"])
            self.assertEqual(1, rows[src_b["id"]]["last_diff"]["analysis"]["analyzed"])
            self.assertEqual(0, rows[src_c["id"]]["last_diff"]["analysis"]["requested"])
            self.assertEqual("none", rows[src_c["id"]]["last_diff"]["analysis"]["status"])
            self.assertEqual(5, view["runtime_node_count"])
            self.assertEqual(5, view["merged_total"])
            self.assertEqual(0, view["count_diff"])

    def test_multi_source_partial_analysis_failure_is_attributed_per_source(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={})
            src_a = self._source(p, ["a-keep"], name="a.yaml",
                                 url="https://sub.example/a", prefix="a")
            src_b = self._source(p, ["b-keep"], name="b.yaml",
                                 url="https://sub.example/b", prefix="b")
            now = 2_000_000_000.0
            p._now_fn = lambda: now
            p._geo.update({"a-new": "1.1.1.1"})  # b-new 探测失败
            updates = {
                src_a["url"]: self._cfg("a-keep", "a-new", prefix="a"),
                src_b["url"]: self._cfg("b-keep", "b-new", prefix="b"),
            }
            p.source_fetcher = lambda url: {"data": updates[url]}
            res = p.refresh_url_sources(trigger="manual", now=now)
            self.assertTrue(res["ok"], res)
            by_id = {r["id"]: r for r in res["results"]}
            a = by_id[src_a["id"]]["diff"]["analysis"]
            b = by_id[src_b["id"]]["diff"]["analysis"]
            self.assertEqual((1, 1, 0, "ok"),
                             (a["requested"], a["analyzed"], a["failed"], a["status"]))
            self.assertEqual((1, 0, 1, "fail"),
                             (b["requested"], b["analyzed"], b["failed"], b["status"]))
            self.assertTrue(b["reason"])
            top = res["diff"]["analysis"]
            self.assertEqual((2, 1, 1),
                             (top["requested"], top["analyzed"], top["failed"]))
            self.assertEqual("partial", top["status"])

    def test_add_source_rejects_unschedulable_cron_without_side_effect(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            with self.assertRaises(ValueError) as ctx:
                p.add_source(self._cfg("a"), "sub.yaml",
                             url="https://sub.example/sub", cron="0 0 31 2 *")
            self.assertIn("没有匹配时刻", str(ctx.exception))
            self.assertEqual([], p.sources, "永不匹配的 cron 不新增来源")
            yaml_files = ([f for f in os.listdir(p.sources_dir) if f.endswith(".yaml")]
                          if os.path.isdir(p.sources_dir) else [])
            self.assertEqual([], yaml_files)


class TestSourceConsistency(unittest.TestCase):
    """item 210 退回修复：启动自愈 / 导入事务回滚 / 刷新回滚磁盘一致。"""

    @staticmethod
    def _cfg(*names, prefix="s", servers=None):
        lines = []
        for i, name in enumerate(names):
            server = (servers[i] if servers else "%s%d.example.com" % (prefix, i))
            lines.append(
                "  - {name: %s, type: ss, server: %s, port: 443,"
                " cipher: aes-128-gcm, password: p}\n" % (name, server))
        return ("proxies:\n" + "".join(lines) +
                "rules:\n  - MATCH,DIRECT\n").encode()

    def _pool(self, d, logs=None):
        logs = logs if logs is not None else []
        p = m.Pool(d, os.path.join(d, "mihomo"), "127.0.0.1:9095",
                   log=logs.append)
        p.logs = logs
        p.settings["auto_test_s"] = 0
        p._ensure_autotest = lambda: None
        p._listeners_report = lambda ports: []
        p.resume_cron_schedules = lambda *a, **k: {}
        p.ensure_source_scheduler = lambda *a, **k: None
        p.ctrl = _NodeChainKernel([], delays={})
        return p

    @staticmethod
    def _read(path):
        with open(path, "rb") as fh:
            return fh.read()

    def _write_old_subset(self, p, names, servers):
        """模拟生产：旧 source.yaml 只含一个来源的子集，meta 是旧时刻。"""
        import yaml
        doc = {
            "allow-lan": True, "mode": "rule", "log-level": "info",
            "proxies": [
                {"name": n, "type": "ss", "server": s, "port": 443,
                 "cipher": "aes-128-gcm", "password": "p"}
                for n, s in zip(names, servers)
            ],
            "proxy-groups": [
                {"name": "汇总出口", "type": "select",
                 "proxies": list(names) + ["DIRECT"]}],
            "rules": ["MATCH,汇总出口"],
        }
        text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False,
                              default_flow_style=False)
        p._write_state_text(p.source_path, text)
        old_ts = 1700000000.0
        meta = p._source_meta(
            text.encode("utf-8"), "合并 1 个来源",
            record={"name": "合并 1 个来源", "imported_ts": old_ts,
                    "imported_at": "2023-11-14 22:13:20"})
        p.source_meta = meta
        p._save_source_meta(meta)
        return meta

    def _two_sources(self, p):
        """两个启用来源：A 12 个节点；B 2 个新节点 + 2 个与 A 内容重复。"""
        a_names = ["a-%02d" % i for i in range(1, 13)]
        a_servers = ["a%d.example.com" % i for i in range(1, 13)]
        b_names = ["b-01", "b-02", "b-dup-01", "b-dup-02"]
        b_servers = ["b1.example.com", "b2.example.com",
                     a_servers[0], a_servers[1]]
        p.add_source(self._cfg(*a_names, servers=a_servers), "clash",
                     url="https://sub.example/clash", merge=False)
        p.add_source(self._cfg(*b_names, servers=b_servers), "clash-577ed6",
                     url="https://sub.example/other", merge=False)
        return a_names, ["b-01", "b-02"]

    def test_startup_rebuilds_stale_source_yaml_and_runtime_matches_sources(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            a_names, b_names = self._two_sources(p)
            self._write_old_subset(p, b_names, ["b1.example.com", "b2.example.com"])
            q = self._pool(d)
            q.startup()
            import yaml
            doc = yaml.safe_load(open(q.source_path, encoding="utf-8"))
            merged_names = [x["name"] for x in doc["proxies"]]
            self.assertEqual(14, len(merged_names),
                             "两个来源去重后应全部进入 source.yaml")
            for n in a_names + b_names:
                self.assertIn(n, merged_names)
            self.assertEqual(sorted(merged_names), sorted(q.node_list),
                             "启动自愈后运行时节点表 = source.yaml 合并结果")
            self.assertEqual(len(q.node_list), q.status()["node_count"])
            view = q.sources_view()
            rows = {r["id"]: r for r in view["sources"]}
            self.assertEqual((12, 12), (rows["clash"]["merged_count"],
                                        rows["clash"]["loaded_count"]))
            self.assertEqual((2, 2), (rows["clash-577ed6"]["merged_count"],
                                      rows["clash-577ed6"]["loaded_count"]))
            self.assertEqual(14, view["merged_total"])
            self.assertEqual(14, view["runtime_node_count"])
            self.assertEqual(0, view["count_diff"])
            self.assertEqual("合并 2 个来源", q.source_meta["name"])

    def test_startup_does_not_rewrite_when_consistent_or_when_source_unreadable(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            a_names, b_names = self._two_sources(p)
            p.rebuild_source()
            p.reload()
            q = self._pool(d)
            before_yaml = self._read(q.source_path)
            before_meta = copy.deepcopy(q.source_meta)
            writes = []
            orig_write = m.Pool._write_state_text

            def spy(path, text):
                writes.append(path)
                return orig_write(path, text)

            with unittest.mock.patch.object(m.Pool, "_write_state_text", side_effect=spy):
                q.startup()
            self.assertNotIn(q.source_path, writes, "一致时不得重写 source.yaml")
            meta_path = q._source_meta_path()
            self.assertNotIn(meta_path, writes, "一致时不得改写 source_meta")
            self.assertEqual(before_yaml, self._read(q.source_path))
            self.assertEqual(before_meta["imported_ts"], q.source_meta["imported_ts"])
            self.assertEqual(sorted(a_names + b_names), sorted(q.node_list))

        for state in ("missing", "unreadable"):
            with tempfile.TemporaryDirectory() as d:
                p = self._pool(d)
                a_names, b_names = self._two_sources(p)
                self._write_old_subset(p, b_names, ["b1.example.com", "b2.example.com"])
                a_file = p._source_file("clash")
                if state == "missing":
                    os.remove(a_file)
                else:
                    with open(a_file, "w", encoding="utf-8") as fh:
                        fh.write("proxies: [broken\n")
                before_yaml = self._read(p.source_path)
                before_meta_ts = p.source_meta["imported_ts"]
                logs = []
                q = self._pool(d, logs=logs)
                q.startup()
                self.assertEqual(before_yaml, self._read(q.source_path),
                                 "启用来源 %s 时不得用残缺合并覆盖旧 source.yaml" % state)
                self.assertEqual(before_meta_ts, q.source_meta["imported_ts"])
                self.assertEqual(sorted(b_names), sorted(q.node_list),
                                 "旧 source.yaml 仍应可加载并继续服务")
                self.assertTrue(any("保留现有" in line for line in logs), logs)

    def test_startup_merge_or_reload_failure_rolls_back_old_config(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            a_names, b_names = self._two_sources(p)
            self._write_old_subset(p, b_names, ["b1.example.com", "b2.example.com"])
            logs = []
            q = self._pool(d, logs=logs)
            q.reload()
            old_yaml = self._read(q.source_path)
            old_runtime = self._read(q.runtime_path)
            old_meta_ts = q.source_meta["imported_ts"]
            old_meta_bytes = self._read(q._source_meta_path())
            calls = []
            orig_reload = q.reload

            def flaky():
                calls.append(1)
                if len(calls) == 1:
                    # 模拟 reload 写了一半运行配置后失败
                    with open(q.runtime_path, "w", encoding="utf-8") as fh:
                        fh.write("mixed-port: 1\n")
                    raise m.ConfigError("new merged config reload failed")
                return orig_reload()

            q.reload = flaky
            q.startup()
            self.assertGreaterEqual(len(calls), 2,
                                    "新合并 reload 失败后要用旧配置再 reload 一次")
            self.assertEqual(old_yaml, self._read(q.source_path),
                             "旧 source.yaml 必须恢复")
            self.assertEqual(old_meta_ts, q.source_meta["imported_ts"])
            self.assertEqual(old_meta_bytes, self._read(q._source_meta_path()),
                             "盘上 source_meta 也要恢复")
            self.assertEqual(old_runtime, self._read(q.runtime_path),
                             "旧运行配置必须恢复")
            self.assertEqual(sorted(b_names), sorted(q.node_list),
                             "旧配置仍可加载并继续服务")
            self.assertTrue(any("回滚旧配置" in line for line in logs), logs)

        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            a_names, b_names = self._two_sources(p)
            self._write_old_subset(p, b_names, ["b1.example.com", "b2.example.com"])
            logs = []
            q = self._pool(d, logs=logs)
            old_yaml = self._read(q.source_path)
            old_meta_ts = q.source_meta["imported_ts"]

            def boom(*a, **k):
                raise RuntimeError("merge boom")

            q._compose_merged_source = boom
            q.startup()
            self.assertEqual(old_yaml, self._read(q.source_path),
                             "合并失败不得覆盖旧 source.yaml")
            self.assertEqual(old_meta_ts, q.source_meta["imported_ts"])
            self.assertEqual(sorted(b_names), sorted(q.node_list))
            self.assertTrue(any("source reconcile merge failed" in line
                                for line in logs), logs)

    def test_add_source_rebuild_failure_rolls_back_new_and_update(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("a-01", "a-02", prefix="a"), "a.yaml",
                         url="https://sub.example/a")
            snap = {
                "sources": copy.deepcopy(p.sources),
                "source_meta": copy.deepcopy(p.source_meta),
                "sources_json": self._read(p.sources_index_path),
                "source_yaml": self._read(p.source_path),
                "source_meta_file": self._read(p._source_meta_path()),
                "source_files": sorted(os.listdir(p.sources_dir)),
            }
            with unittest.mock.patch.object(
                    p, "rebuild_source", side_effect=RuntimeError("merge boom")):
                with self.assertRaises(RuntimeError):
                    p.add_source(self._cfg("b-01", prefix="b"), "b.yaml")
            self.assertEqual(snap["sources"], p.sources, "新增失败不得残留来源记录")
            self.assertEqual(snap["source_meta"], p.source_meta)
            self.assertEqual(snap["sources_json"], self._read(p.sources_index_path))
            self.assertEqual(snap["source_yaml"], self._read(p.source_path))
            self.assertEqual(snap["source_meta_file"], self._read(p._source_meta_path()))
            self.assertEqual(snap["source_files"], sorted(os.listdir(p.sources_dir)),
                             "新增失败不得残留来源文件")
            # 失败后重试能正常导入
            p.add_source(self._cfg("b-01", prefix="b"), "b.yaml")
            self.assertEqual(2, len(p.sources))
            import yaml
            doc = yaml.safe_load(open(p.source_path, encoding="utf-8"))
            self.assertIn("b-01", [x["name"] for x in doc["proxies"]])

            # 更新来源失败：旧记录/旧文件/合并产物都要恢复
            old_rec = copy.deepcopy(p.sources[0])
            old_file = self._read(p._source_file(old_rec["id"]))
            snap2 = {
                "sources_json": self._read(p.sources_index_path),
                "source_yaml": self._read(p.source_path),
                "source_meta_file": self._read(p._source_meta_path()),
            }
            with unittest.mock.patch.object(
                    p, "rebuild_source", side_effect=RuntimeError("merge boom")):
                with self.assertRaises(RuntimeError):
                    p.add_source(self._cfg("a-01", "a-03", prefix="a"), "renamed.yaml",
                                 source_id=old_rec["id"])
            self.assertEqual(old_rec, p._find_source(old_rec["id"]),
                             "更新失败要恢复旧字段")
            self.assertEqual(old_file, self._read(p._source_file(old_rec["id"])))
            self.assertEqual(snap2["sources_json"], self._read(p.sources_index_path))
            self.assertEqual(snap2["source_yaml"], self._read(p.source_path))
            self.assertEqual(snap2["source_meta_file"], self._read(p._source_meta_path()))
            p.add_source(self._cfg("a-01", "a-03", prefix="a"), "renamed.yaml",
                         source_id=old_rec["id"])
            self.assertIn("a-03", [x["name"] for x in yaml.safe_load(
                open(p.source_path, encoding="utf-8"))["proxies"]])

    def test_refresh_reload_failure_keeps_disk_and_memory_consistent(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d)
            p.add_source(self._cfg("a-01", "a-02", prefix="a"), "a.yaml",
                         url="https://sub.example/a")
            p.reload()
            sid = p.sources[0]["id"]
            old_file = self._read(p._source_file(sid))
            old_yaml = self._read(p.source_path)
            old_meta = copy.deepcopy(p.source_meta)
            old_meta_file = self._read(p._source_meta_path())
            old_runtime = self._read(p.runtime_path)
            old_sha = p.sources[0]["sha256"]
            p.source_fetcher = lambda url: {
                "data": self._cfg("a-01", "a-02", "a-03", prefix="a")}
            with unittest.mock.patch.object(
                    p, "reload", side_effect=m.ConfigError("reload boom")):
                res = p.refresh_url_sources(trigger="manual")
            self.assertFalse(res["ok"], res)
            self.assertEqual(old_file, self._read(p._source_file(sid)),
                             "刷新失败要恢复来源文件")
            self.assertEqual(old_yaml, self._read(p.source_path),
                             "刷新失败要恢复 source.yaml")
            self.assertEqual(old_meta, p.source_meta)
            self.assertEqual(old_meta_file, self._read(p._source_meta_path()),
                             "刷新失败要恢复盘上 source_meta")
            self.assertEqual(old_runtime, self._read(p.runtime_path),
                             "刷新失败要恢复旧运行配置")
            disk = json.load(open(p.sources_index_path, encoding="utf-8"))
            self.assertEqual(disk, p.sources,
                             "失败回滚后磁盘 sources.json 必须与内存一致")
            self.assertEqual(old_sha, p.sources[0]["sha256"])
            self.assertEqual("failed", p.sources[0]["last_status"])
            self.assertIn("刷新后重载失败", p.sources[0]["last_error"])
            # 正常刷新路径仍工作
            p.source_fetcher = lambda url: {
                "data": self._cfg("a-01", "a-02", "a-03", prefix="a")}
            res2 = p.refresh_url_sources(trigger="manual")
            self.assertTrue(res2["ok"], res2)
            self.assertIn("a-03", p.node_list)


if __name__ == "__main__":
    unittest.main()


class _SlowProbeKernel(_NodeChainKernel):
    """按并行测速用例的假内核：记录同时在途的 /proxies/<name>/delay 数。"""

    def __init__(self, nodes, delays=None, sleep_s=0.08, gate=None):
        super().__init__(nodes, delays=delays)
        self.sleep_s = sleep_s
        self.gate = gate
        self.active = 0
        self.max_active = 0
        self._active_lock = threading.Lock()
        self._started = threading.Event()

    def proxy_delay_detail(self, name, url, timeout_ms):
        with self._active_lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.proxy_calls.append(name)
        self._started.set()
        try:
            if self.gate is not None:
                self.gate.wait(timeout=10)
            else:
                time.sleep(self.sleep_s)
            val = self.delays.get(name)
            if isinstance(val, int):
                return {"delay": val, "error": ""}
            return {"delay": None, "error": "timeout"}
        finally:
            with self._active_lock:
                self.active -= 1


class TestNodeTestConcurrency(unittest.TestCase):
    """item 221：scoped 测速按 test_parallel 真实受控并发（N=1 串行），冲突语义清晰。"""

    def _pool(self, d, nodes=("a", "b", "c", "d", "e"), parallel=2):
        p = TestNodeChains._make_runtime_pool(
            d, nodes=nodes, delays={n: 100 + i for i, n in enumerate(nodes)})
        p.settings["test_parallel"] = parallel
        p.settings["test_url"] = "https://probe.test/generate_204"
        p._save_last_delays = lambda mapping: None
        return p

    def test_scoped_measures_run_concurrently_up_to_test_parallel(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, parallel=2)
            p.ctrl = _SlowProbeKernel(("a", "b", "c", "d", "e"),
                                      delays={"a": 100, "b": 101, "c": 102, "d": 103, "e": 104},
                                      sleep_s=0.06)

            def one(name):
                try:
                    p.refresh_delays(nodes=[name])
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            errors = []
            threads = [threading.Thread(target=one, args=(n,))
                       for n in ("a", "b", "c", "d", "e")]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            self.assertEqual([], errors)
            self.assertEqual(2, p.ctrl.max_active,
                             "并行上限 test_parallel=2 时同时最多 2 个，实际 %s"
                             % p.ctrl.max_active)
            self.assertEqual(5, len(p.ctrl.proxy_calls))
            for i, n in enumerate(("a", "b", "c", "d", "e")):
                self.assertEqual(100 + i, p.last_delays[n])

    def test_test_parallel_one_is_strictly_serial(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, parallel=1)
            p.ctrl = _SlowProbeKernel(("a", "b", "c"), sleep_s=0.05)
            errors = []

            def one(name):
                try:
                    p.refresh_delays(nodes=[name])
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=one, args=(n,)) for n in ("a", "b", "c")]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            self.assertEqual([], errors)
            self.assertEqual(1, p.ctrl.max_active, "N=1 必须严格串行")

    def test_scoped_conflicts_and_recovery_are_clear(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b"), parallel=2)
            gate = threading.Event()
            p.ctrl = _SlowProbeKernel(("a", "b"), delays={"a": 100, "b": 101}, gate=gate)
            errors = []

            def run_scoped():
                try:
                    p.refresh_delays(nodes=["a"])
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            t1 = threading.Thread(target=run_scoped)
            t1.start()
            self.assertTrue(p.ctrl._started.wait(timeout=5))
            # 全量测速与 scoped 互斥：明确 409 语义（PoolError 文案可读）
            with self.assertRaises(m.PoolError) as ctx:
                p.refresh_delays()
            self.assertIn("正在进行中", str(ctx.exception))
            with self.assertRaises(m.PoolError) as ctx:
                p.set_node_chain("a", "b")
            self.assertIn("正在进行中", str(ctx.exception))
            # 另一个 scoped 节点可在上限内并发（N=2），不会 409
            p.ctrl.gate = None
            p.ctrl.sleep_s = 0.01
            out = p.refresh_delays(nodes=["b"])
            self.assertEqual(101, out["b"])
            gate.set()
            t1.join(timeout=5)
            self.assertEqual([], errors)
            self.assertEqual({}, p._measure_inflight,
                             "测速结束后在途表必须清空，后续操作可恢复")
            # 结束后可以配置链式与全量测速
            p.set_node_chain("a", "b")
            self.assertEqual("b", p.node_chains["a"]["via"])

    def test_analyze_only_does_not_remeasure_or_touch_purity_ledger(self):
        # 按需分析只针对 scope 内节点调用 check_ip_quality(scope=...)，
        # 不重新测延迟、不改纯度 health 账本（真实实现见 check_ip_quality）。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b"), parallel=2)
            p.ctrl = _SlowProbeKernel(("a", "b"))
            called = []
            p.check_ip_quality = lambda scope=None: called.append(
                None if scope is None else list(scope)) or {
                    "checked": 1, "status": "ok", "geo_enabled": True}
            out = p.analyze_delays(["a"])
            self.assertEqual("ok", out["status"])
            self.assertEqual([["a"]], called,
                             "analyze_only 只分析传入节点，不重测也不全量扫描")
            self.assertEqual([], p.ctrl.proxy_calls, "不得重新测速")


class TestAutoGeoFollowup(unittest.TestCase):
    """item 226：后台自动测速首轮 geo 被预算截断/缺 IP 时有界跟随补齐。

    后台 `_auto_loop` 全量 `refresh_delays()` 之后，如果首轮 geo 非 ok、有
    `skipped_budget`/`skipped_cap` 或仍有延迟节点缺实测 IP/geo，就按 item 221
    的 `analyze_only` 同一语义调用 `check_ip_quality(scope=刚测出的延迟节点)`
    补齐（最多 2 次 follow-up），不重测延迟、不改纯度账本（`ipq_enabled=0`）、
    不并发双跑；真实失败/仍截断如实保留 partial/fail，不伪造 ok。
    """

    def _pool(self, nodes=("a", "b"), ipq_enabled=0):
        p = m.Pool.__new__(m.Pool)
        p.settings = dict(m.DEFAULT_SETTINGS)
        p.settings["ipq_enabled"] = ipq_enabled
        p.settings["auto_test_s"] = 1800
        p.settings["max_ms"] = 500
        p.settings["test_url"] = "https://probe.test/generate_204"
        p._lock = threading.RLock()
        p.node_list = list(nodes)
        p.node_types = {n: "ss" for n in nodes}
        p.last_delays = {n: 100 for n in nodes}
        p.last_delays_ts = time.time()
        p._ipq_cache = {"ips": {}, "node_ip": {}}
        p.node_quality = {}
        p.disabled_nodes = set()
        p.ipq_port = 65534
        p.runtime_ok = True
        p.proc = None
        p.port_range = m.DEFAULT_PORT_RANGE
        p.port_range_source = "default"
        p.controller_addr = "127.0.0.1:9090"
        p.port_entries = []
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.sources = []
        p.state_errors = []
        p.runtime_dir = tempfile.mkdtemp(prefix="mpool-auto-geo-")
        self.addCleanup(shutil.rmtree, p.runtime_dir, True)
        p.cfg_dir = p.runtime_dir
        p._ipq_path = os.path.join(p.runtime_dir, "ipq.json")
        p.cache = m.DelayCache()
        for n in nodes:
            p.cache.put(n, 100)
        p.ctrl = unittest.mock.Mock()
        p.ctrl.version.return_value = {"version": "vX"}
        p.ctrl.select.return_value = None
        p._core_lost = lambda: None
        p.logs = []
        p.log = p.logs.append
        p._auto_fail = 0
        p._next_auto = 0.0
        p._auto_thread = None
        p._geo_pending = False
        p._supervise = lambda: None
        p._ipq_query = lambda ips: (
            {ip: {"query": ip, "country": "US", "city": "Los Angeles",
                  "lat": 34.0522, "lon": -118.2437, "isp": "Home ISP",
                  "as": "AS1", "proxy": False, "hosting": False,
                  "mobile": False} for ip in ips}, None)
        return p

    @staticmethod
    def _measured(ip, ts=None):
        ts = time.time() if ts is None else ts
        return {"ip": ip, "country": "US", "city": "Los Angeles",
                "lat": 34.0522, "lon": -118.2437, "isp": "Home ISP",
                "as": "AS1", "score": None, "score_parts": 0,
                "sources": [], "ts": ts, "ip_ts": ts, "info_ts": ts}

    @staticmethod
    def _rec(status, skipped_budget=0, skipped_cap=0, **kw):
        rec = {
            "ts": time.time(), "enabled": False, "purity_enabled": False,
            "geo_enabled": True, "status": status,
            "candidates": kw.pop("candidates", 0),
            "checked": kw.pop("checked", 0),
            "updated": kw.pop("updated", 0),
            "geo_updated": kw.pop("geo_updated", 0),
            "probed": kw.pop("probed", 0), "new": kw.pop("new", 0),
            "skipped_budget": skipped_budget, "skipped_cap": skipped_cap,
            "sources": {}, "ips_saved": False, "quality_updated": False,
            "reason": kw.pop("reason", ""), "source": kw.pop("source", ""),
            "node_failures": kw.pop("node_failures", {}), "write": None,
        }
        rec.update(kw)
        return rec

    @staticmethod
    def _delays_with_ipq(delays, ipq):
        out = m.DelayRefresh(delays)
        out.ipq = ipq
        return out

    @staticmethod
    def _run_auto_round(p):
        ticks = []

        class Stop:
            def wait(self, _timeout):
                ticks.append(1)
                return len(ticks) > 1

        p._auto_stop = Stop()
        p._auto_loop()

    def test_auto_loop_budget_truncated_first_round_follows_up_to_ok(self):
        nodes = tuple("n%d" % i for i in range(1, 11))
        p = self._pool(nodes=nodes)
        now = time.time()
        for i, n in enumerate(nodes[:9], 1):
            p.node_quality[n] = self._measured("10.0.0.%d" % i, now - 3600)
            p._ipq_cache["node_ip"][n] = {"ip": "10.0.0.%d" % i, "ts": now - 60}
        first = self._rec("partial", skipped_budget=9, skipped_cap=0,
                          candidates=10, checked=9, updated=9, geo_updated=9,
                          probed=1, new=1,
                          reason="另有 9 个节点因时间预算这一轮没轮到",
                          source="探测")
        p._ipq_note_run(first)
        refresh_calls = []

        def fake_refresh(timeout_ms=None):
            refresh_calls.append(timeout_ms)
            return self._delays_with_ipq({n: 100 for n in nodes}, first)

        p.refresh_delays = fake_refresh
        scopes = []

        def fake_check(scope=None):
            scopes.append(None if scope is None else list(scope))
            for i, n in enumerate(nodes, 1):
                if n not in p.node_quality:
                    p.node_quality[n] = self._measured("10.0.0.%d" % i)
                    p._ipq_cache["node_ip"][n] = {
                        "ip": "10.0.0.%d" % i, "ts": now}
            rec = self._rec("ok", candidates=10, checked=10, updated=10,
                            geo_updated=10, probed=1, new=1)
            p._ipq_note_run(rec)
            return rec

        p.check_ip_quality = fake_check
        self._run_auto_round(p)
        self.assertEqual(1, len(refresh_calls),
                         "自动测速只测一次延迟，follow-up 不重测")
        self.assertEqual([list(nodes)], scopes,
                         "首轮 partial+skipped 必须触发一次 scoped follow-up，"
                         "范围是刚测出的有延迟节点")
        health = p.ipq_health_view()["geo"]
        self.assertEqual("ok", health["last_status"])
        self.assertEqual(0, health["failures"])
        self.assertIsNotNone(health["last_ok_ts"])
        self.assertEqual({}, health["node_failures"])
        self.assertEqual(0, health["skipped_budget"])
        self.assertEqual(0, health["skipped_cap"])
        self.assertEqual(0, health["last_run"]["skipped_budget"])
        rows = {r["name"]: r for r in p.nodes_view(dedupe=False)}
        for n in nodes:
            self.assertTrue(rows[n]["ip"], "%s 应有实测出口 IP" % n)
            self.assertEqual("measured", rows[n]["geo_source"])
            self.assertEqual("US", rows[n]["country"])
            self.assertEqual("Los Angeles", rows[n]["city"])
            self.assertIsInstance(rows[n]["lat"], float)
            self.assertIsInstance(rows[n]["lon"], float)
        followups = [line for line in p.logs
                     if line.startswith("auto-geo follow-up")]
        self.assertEqual(1, len(followups), followups)
        self.assertIn("1/2", followups[0])
        self.assertIn("status=partial", followups[0])
        self.assertIn("skipped_budget=9", followups[0])
        self.assertIn("missing=1", followups[0])
        self.assertIn("-> status=ok", followups[0])
        self.assertIn("skipped_budget=0", followups[0])
        self.assertIn("missing=0", followups[0])
        self.assertEqual(10, p.last_auto_test["total"])
        self.assertEqual(10, p.last_auto_test["measured"])

    def test_auto_loop_follows_up_only_when_first_geo_not_ok(self):
        # (A) 首轮已 ok 且所有延迟节点都有实测 IP/geo：不触发 follow-up。
        p = self._pool(nodes=("a", "b"))
        now = time.time()
        p.node_quality = {"a": self._measured("1.1.1.1", now),
                          "b": self._measured("1.1.1.2", now)}
        ok_rec = self._rec("ok", candidates=2, checked=2, updated=2,
                           geo_updated=2, probed=2, new=2)
        p._ipq_note_run(ok_rec)
        p.refresh_delays = lambda timeout_ms=None: self._delays_with_ipq(
            {"a": 100, "b": 100}, ok_rec)
        calls = []
        p.check_ip_quality = lambda scope=None: calls.append(scope) or ok_rec
        self._run_auto_round(p)
        self.assertEqual([], calls, "首轮已 ok 且无缺节点，不触发 follow-up")
        self.assertEqual("ok", p.ipq_health_view()["geo"]["last_status"])
        # (B) 首轮 partial + 缺 1 个节点：触发一次 scoped follow-up 并补齐。
        q = self._pool(nodes=("a", "b"))
        q.node_quality["a"] = self._measured("1.1.1.1", now)
        partial = self._rec("partial", skipped_budget=1,
                            candidates=2, checked=1, updated=1, geo_updated=1,
                            probed=1, new=1,
                            reason="另有 1 个节点因时间预算这一轮没轮到",
                            source="探测")
        q._ipq_note_run(partial)
        q.refresh_delays = lambda timeout_ms=None: self._delays_with_ipq(
            {"a": 100, "b": 100}, partial)
        qcalls = []

        def qcheck(scope=None):
            qcalls.append(None if scope is None else list(scope))
            q.node_quality["b"] = self._measured("1.1.1.2")
            rec = self._rec("ok", candidates=2, checked=2, updated=2,
                            geo_updated=2, probed=1, new=1)
            q._ipq_note_run(rec)
            return rec

        q.check_ip_quality = qcheck
        self._run_auto_round(q)
        self.assertEqual([["a", "b"]], qcalls)
        self.assertEqual("ok", q.ipq_health_view()["geo"]["last_status"])

    def test_auto_loop_real_probe_failure_stays_partial_and_does_not_loop(self):
        p = self._pool(nodes=("a", "b"))
        now = time.time()
        old = now - 3 * 86400
        p.node_quality["a"] = self._measured("1.1.1.1", old)
        p._ipq_cache["node_ip"]["a"] = {"ip": "1.1.1.1", "ts": now - 60}
        p._ipq_cache["ips"]["1.1.1.1"] = {
            "query": "1.1.1.1", "country": "DE", "city": "Berlin",
            "lat": 52.52, "lon": 13.405, "isp": "Old", "ts": old}
        p._exit_ip_via_probe = lambda node: None
        old_run = now - 7200
        p.ipq_health = {
            "last_run_ts": old_run, "last_ok_ts": None, "failures": 0,
            "last_fail": {"ts": old_run, "reason": "", "source": ""},
            "last_status": "none", "last_run": None, "last_skip": None,
            "sources": {}, "skipped_budget": 0, "skipped_cap": 0,
            "geo": {
                "last_run_ts": old_run, "last_ok_ts": None, "failures": 1,
                "last_fail": {"ts": old_run,
                              "reason": "这一轮没有探到 1 个节点的出口 IP",
                              "source": "探测"},
                "last_status": "partial",
                "last_run": {"ts": old_run, "status": "partial",
                             "candidates": 2, "probed": 1, "updated": 1,
                             "geo_updated": 1, "skipped_budget": 0,
                             "skipped_cap": 0,
                             "reason": "这一轮没有探到 1 个节点的出口 IP"},
                "last_skip": None, "skipped_budget": 0, "skipped_cap": 0,
                "node_failures": {}, "sources": {},
            },
        }
        first = self._rec("partial", skipped_budget=0, candidates=2,
                          checked=1, updated=1, geo_updated=1, probed=1,
                          new=1, reason="这一轮没有探到 1 个节点的出口 IP",
                          source="探测")
        p.refresh_delays = lambda timeout_ms=None: self._delays_with_ipq(
            {"a": 100, "b": 100}, first)
        scopes = []
        real_check = p.check_ip_quality

        def spy(scope=None):
            scopes.append(None if scope is None else list(scope))
            return real_check(scope=scope)

        p.check_ip_quality = spy
        self._run_auto_round(p)
        self.assertEqual([["a", "b"]], scopes,
                         "真实探测失败也要尝试 follow-up，然后按无进展停止")
        geo = p.ipq_health_view()["geo"]
        self.assertIn(geo["last_status"], ("partial", "fail"),
                      "探不到出口 IP 不得伪造成 ok")
        self.assertGreaterEqual(geo["failures"], 2,
                                "首轮失败 + follow-up 失败都要如实累计")
        self.assertIn("b", geo["node_failures"])
        self.assertIn("没有探到", geo["last_fail"]["reason"])
        self.assertEqual(0, geo["skipped_budget"])
        self.assertNotIn("b", p.node_quality, "失败节点不得编造 IP/坐标")
        followups = [line for line in p.logs
                     if line.startswith("auto-geo follow-up")]
        self.assertEqual(1, len(followups),
                         "无进展即停，不无限循环：日志只有一遍")

    def test_auto_loop_follows_up_only_when_runtime_ready(self):
        now = time.time()

        def make(ready_during_refresh):
            p = self._pool(nodes=("a", "b"))
            p.node_quality["a"] = self._measured("1.1.1.1", now)
            first = self._rec("partial", skipped_budget=1, candidates=2,
                              checked=1, updated=1, geo_updated=1, probed=1,
                              new=1,
                              reason="另有 1 个节点因时间预算这一轮没轮到",
                              source="探测")
            p._ipq_note_run(first)

            def fake_refresh(timeout_ms=None):
                if ready_during_refresh:
                    p.runtime_ok = False
                return self._delays_with_ipq({"a": 100, "b": 100}, first)

            p.refresh_delays = fake_refresh
            calls = []

            def fake_check(scope=None):
                calls.append(None if scope is None else list(scope))
                p.node_quality["b"] = self._measured("1.1.1.2")
                rec = self._rec("ok", candidates=2, checked=2, updated=2,
                                geo_updated=2, probed=1, new=1)
                p._ipq_note_run(rec)
                return rec

            p.check_ip_quality = fake_check
            return p, calls

        # (A) runtime_ok 在测速后变 false：不触发 follow-up，保留 partial。
        p, calls = make(True)
        self._run_auto_round(p)
        self.assertEqual([], calls, "runtime_ok=False 不触发 follow-up")
        self.assertEqual("partial",
                         p.ipq_health_view()["geo"]["last_status"])
        self.assertNotIn("b", p.node_quality)
        # (B) runtime_ok=true：同样状态触发 follow-up 补齐。
        q, qcalls = make(False)
        self._run_auto_round(q)
        self.assertEqual([["a", "b"]], qcalls)
        self.assertEqual("ok", q.ipq_health_view()["geo"]["last_status"])
        self.assertIn("b", q.node_quality)

    def test_auto_loop_followup_is_bounded_and_stops_on_progress_or_no_progress(self):
        p = self._pool(nodes=("a", "b", "c"))
        now = time.time()
        p.node_quality["a"] = self._measured("1.1.1.1", now)
        first = self._rec("partial", skipped_budget=2, candidates=3,
                          checked=1, updated=1, geo_updated=1, probed=1,
                          new=1, reason="另有 2 个节点因时间预算这一轮没轮到",
                          source="探测")
        p._ipq_note_run(first)
        p.refresh_delays = lambda timeout_ms=None: self._delays_with_ipq(
            {"a": 100, "b": 100, "c": 100}, first)
        scopes = []
        state = {"round": 0}

        def fake_check(scope=None):
            scopes.append(None if scope is None else list(scope))
            state["round"] += 1
            if state["round"] == 1:
                # 第 1 遍有进展：补上 b，还剩 c 被预算截掉。
                p.node_quality["b"] = self._measured("1.1.1.2")
                rec = self._rec("partial", skipped_budget=1, candidates=3,
                                checked=2, updated=2, geo_updated=2,
                                probed=1, new=1,
                                reason="另有 1 个节点因时间预算这一轮没轮到",
                                source="探测")
            else:
                # 第 2 遍无进展：c 仍被截断。
                rec = self._rec("partial", skipped_budget=1, candidates=3,
                                checked=2, updated=2, geo_updated=2,
                                probed=0, new=0,
                                reason="另有 1 个节点因时间预算这一轮没轮到",
                                source="探测")
            p._ipq_note_run(rec)
            return rec

        p.check_ip_quality = fake_check
        self._run_auto_round(p)
        self.assertEqual([["a", "b", "c"], ["a", "b", "c"]], scopes,
                         "最多 2 次 follow-up（有进展继续、第 2 次无进展即停）")
        geo = p.ipq_health_view()["geo"]
        self.assertEqual("partial", geo["last_status"],
                         "仍截断如实保持 partial")
        self.assertEqual(1, geo["skipped_budget"])
        self.assertNotIn("c", p.node_quality, "被截断节点不伪造记录")
        self.assertEqual("1.1.1.1", p.node_quality["a"]["ip"])
        self.assertEqual("1.1.1.2", p.node_quality["b"]["ip"])
        logs = [l for l in p.logs if l.startswith("auto-geo follow-up")]
        self.assertEqual(2, len(logs), logs)
        self.assertIn("1/2", logs[0])
        self.assertIn("missing=2", logs[0])
        self.assertIn("2/2", logs[1])
        self.assertIn(
            "missing=1 -> status=partial skipped_budget=1 skipped_cap=0 missing=1",
            logs[1])

    def test_auto_loop_followup_keeps_purity_ledger_when_ipq_disabled(self):
        p = self._pool(nodes=("a", "b"), ipq_enabled=0)
        now = time.time()
        old_info = now - 3 * 86400
        old_ok = now - 5 * 86400
        old_run = now - 7200
        p.node_quality = {"a": {
            "ip": "1.1.1.1", "kind": "住宅", "score": 95,
            "score_parts": 4,
            "sources": ["ip-api", "ipapi.is", "proxycheck", "stopforumspam"],
            "country": "DE", "city": "Berlin", "lat": 52.52, "lon": 13.405,
            "isp": "Old ISP", "as": "AS1", "proxy": False, "hosting": False,
            "mobile": False, "ts": old_info, "ip_ts": old_info,
            "info_ts": old_info}}
        p._ipq_cache["node_ip"] = {"a": {"ip": "1.1.1.1", "ts": now - 60}}
        p._ipq_cache["ips"] = {"1.1.1.1": {
            "query": "1.1.1.1", "country": "DE", "city": "Berlin",
            "lat": 52.52, "lon": 13.405, "isp": "Old", "ts": old_info}}
        p._exit_ip_via_probe = lambda node: (
            "2.2.2.2" if node == "b" else "1.1.1.1")
        p.ipq_health = {
            "last_run_ts": old_run, "last_ok_ts": old_ok, "failures": 2,
            "last_fail": {"ts": old_run, "reason": "旧失败原因",
                          "source": "ip-api"},
            "last_status": "fail",
            "last_run": {"ts": old_run, "status": "fail", "probed": 1,
                         "quality_updated": False, "reason": "旧失败原因"},
            "last_skip": {"ts": old_run, "reason": "旧跳过原因"},
            "sources": {"ip-api": {"ok": False, "asked": 1, "answered": 0,
                                   "failed": 1, "reason": "旧失败原因"}},
            "skipped_budget": 5, "skipped_cap": 4,
            "geo": {
                "last_run_ts": old_run, "last_ok_ts": None, "failures": 1,
                "last_fail": {"ts": old_run,
                              "reason": "另有 1 个节点因时间预算这一轮没轮到",
                              "source": "探测"},
                "last_status": "partial",
                "last_run": {"ts": old_run, "status": "partial",
                             "candidates": 2, "probed": 1, "updated": 1,
                             "geo_updated": 1, "skipped_budget": 1,
                             "skipped_cap": 0,
                             "reason": "另有 1 个节点因时间预算这一轮没轮到"},
                "last_skip": None, "skipped_budget": 1, "skipped_cap": 0,
                "node_failures": {}, "sources": {},
            },
        }
        top_before = json.loads(json.dumps(
            {k: v for k, v in p.ipq_health.items() if k != "geo"}))
        first = self._rec("partial", skipped_budget=1, candidates=2,
                          checked=1, updated=1, geo_updated=1, probed=1,
                          new=1, reason="另有 1 个节点因时间预算这一轮没轮到",
                          source="探测")
        p.refresh_delays = lambda timeout_ms=None: self._delays_with_ipq(
            {"a": 100, "b": 100}, first)
        scopes = []
        real_check = p.check_ip_quality

        def spy(scope=None):
            scopes.append(None if scope is None else list(scope))
            return real_check(scope=scope)

        p.check_ip_quality = spy
        self._run_auto_round(p)
        self.assertEqual([["a", "b"]], scopes)
        geo = p.ipq_health_view()["geo"]
        self.assertEqual("ok", geo["last_status"])
        self.assertEqual(0, geo["failures"])
        self.assertIsNotNone(geo["last_ok_ts"])
        self.assertEqual(0, geo["skipped_budget"])
        self.assertEqual({}, geo["node_failures"])
        self.assertEqual("2.2.2.2", p.node_quality["b"]["ip"])
        self.assertEqual("US", p.node_quality["b"]["country"])
        self.assertEqual("Los Angeles", p.node_quality["b"]["city"])
        self.assertAlmostEqual(34.0522, p.node_quality["b"]["lat"], places=4)
        self.assertEqual(old_info, p.node_quality["a"]["info_ts"],
                         "ipq_enabled=0 地理补齐不得改写旧纯度 info_ts")
        self.assertEqual(95, p.node_quality["a"]["score"],
                         "ipq_enabled=0 不得改写纯度分")
        self.assertAlmostEqual(34.0522, p.node_quality["a"]["lat"], places=4)
        top_after = {k: v for k, v in p.ipq_health.items() if k != "geo"}
        self.assertEqual(top_before, top_after,
                         "ipq_enabled=0 时 follow-up 不得改动顶层纯度账本")

class TestScopedDelayVisibility(unittest.TestCase):
    """item 228：scoped 测速后其它节点延迟仍可见（last_delays 为底 + cache 覆盖同名）。"""

    @staticmethod
    def _pool(d, nodes=("a", "b", "c"), delays=None, entries=None):
        p = TestNodeChains._make_runtime_pool(
            d, nodes=nodes, delays=delays, entries=entries)
        p.settings["ttl_s"] = 30
        p.settings["test_url"] = "https://probe.test/generate_204"
        p._save_last_delays = lambda mapping: (True, None)
        return p

    def test_scoped_test_keeps_other_nodes_visible_after_ttl(self):
        # 旧全量缓存已过 ttl（600s 前），scoped 只测 a：
        # b/c 仍按旧值显示（已测、可用性不变），a 更新为 222；
        # 端口条目与链式提示读回同一批，不再把 b/c 说成未测。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(
                d, nodes=("a", "b", "c"),
                delays={"a": 222, "b": 50, "c": None},
                entries=[
                    TestNodeChains._entry(20001, "random", ["a", "b"]),
                    TestNodeChains._entry(20004, "chain", ["a"], via="c"),
                ])
            old = time.time() - 600
            p.cache = m.DelayCache()
            p.cache._d.update({
                "a": (old, 100), "b": (old, 50), "c": (old, None)})
            p.last_delays = {"a": 100, "b": 50, "c": "x"}
            p.last_delays_ts = old
            out = p.refresh_delays(nodes=["a"])
            self.assertEqual(222, out["a"])
            rows = {r["name"]: r for r in p.nodes_view(dedupe=False)}
            self.assertEqual((222, True, "ok"),
                             (rows["a"]["delay_ms"], rows["a"]["tested"],
                              rows["a"]["availability"]))
            self.assertEqual((50, True, "ok"),
                             (rows["b"]["delay_ms"], rows["b"]["tested"],
                              rows["b"]["availability"]),
                             "scoped 不能把 ttl 外的 b 变成未测")
            self.assertEqual((None, True, "timeout"),
                             (rows["c"]["delay_ms"], rows["c"]["tested"],
                              rows["c"]["availability"]),
                             "旧 x 仍按已测超时显示")
            p.runtime_ok = False   # 只读视图断言，不真探 listener
            view = p.port_entries_view()
            by_port = {e["port"]: e for e in view["entries"]}
            self.assertEqual(2, by_port[20001]["alive"],
                             "端口条目与节点表同源：a/b 都有数值")
            self.assertIn("via 偏慢：c（测速 timeout",
                          by_port[20004]["warn_reason"])
            self.assertNotIn("未测速", by_port[20004]["warn_reason"],
                             "链式提示不能因为 fresh 子集丢掉 c 就说未测")
            stamp = p.delays_stamp()
            self.assertIsNotNone(stamp["delays_ts"])
            self.assertLessEqual(stamp["delays_age_s"], 5,
                                 "时刻跟正在用的最新一批走")

    def test_scoped_test_after_restart_keeps_last_delays(self):
        # 重启后 cache 为空、last_delays 是上一进程落盘的全量；scoped a 后
        # b/c 必须从 last_delays 保留，不能只剩 a。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={"a": 222, "b": 50, "c": None})
            p.cache = m.DelayCache()
            old = time.time() - 600
            p.last_delays = {"a": 100, "b": 50, "c": "x"}
            p.last_delays_ts = old
            out = p.refresh_delays(nodes=["a"])
            self.assertEqual(222, out["a"])
            rows = {r["name"]: r for r in p.nodes_view(dedupe=False)}
            self.assertEqual((222, True, "ok"),
                             (rows["a"]["delay_ms"], rows["a"]["tested"],
                              rows["a"]["availability"]))
            self.assertEqual((50, True, "ok"),
                             (rows["b"]["delay_ms"], rows["b"]["tested"],
                              rows["b"]["availability"]),
                             "重启 cache 空时 scoped 不能只留目标节点")
            self.assertEqual((None, True, "timeout"),
                             (rows["c"]["delay_ms"], rows["c"]["tested"],
                              rows["c"]["availability"]))

    def test_scoped_timeout_keeps_other_nodes_and_marks_timeout(self):
        # scoped 测出超时要覆盖同名旧整数，且不能连累其它节点。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={"a": 222, "b": 50, "c": None})
            old = time.time() - 600
            p.cache = m.DelayCache()
            p.cache._d.update({
                "a": (old, 100), "b": (old, 50), "c": (old, None)})
            p.last_delays = {"a": 100, "b": 50, "c": "x"}
            p.last_delays_ts = old
            p.ctrl.delays["a"] = None
            out = p.refresh_delays(nodes=["a"])
            self.assertEqual("x", out["a"])
            rows = {r["name"]: r for r in p.nodes_view(dedupe=False)}
            self.assertEqual((None, True, "timeout"),
                             (rows["a"]["delay_ms"], rows["a"]["tested"],
                              rows["a"]["availability"]))
            self.assertEqual((50, True, "ok"),
                             (rows["b"]["delay_ms"], rows["b"]["tested"],
                              rows["b"]["availability"]))
            self.assertEqual((None, True, "timeout"),
                             (rows["c"]["delay_ms"], rows["c"]["tested"],
                              rows["c"]["availability"]))

    def test_full_refresh_replaces_batch_and_scoped_merges(self):
        # 全量必须替换整批（旧 last_delays/旧 cache 节点不残留）；随后 scoped 只合并同名。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, delays={"a": 100, "b": 50, "c": 70})
            p.cache.put("old", 999)
            p.last_delays = {"old": 999, "a": 1}
            p.last_delays_ts = time.time() - 600
            out = p.refresh_delays()
            self.assertEqual({"a", "b", "c"}, set(out))
            seen, _ts = p._visible_delays_with_ts()
            self.assertEqual({"a": 100, "b": 50, "c": 70}, seen,
                             "全量测速替换整批，旧节点不残留")
            p.ctrl.delays["b"] = 55
            p.refresh_delays(nodes=["b"])
            seen2, _ts2 = p._visible_delays_with_ts()
            self.assertEqual({"a": 100, "b": 55, "c": 70}, seen2,
                             "scoped 覆盖同名、其它全量结果保留")

    def test_visible_delays_merges_cache_over_last_delays(self):
        # 纯逻辑边界：空、仅 last、仅 cache、混合新旧、None 覆盖、时刻取最新一批。
        p = TestNodeChains._gen_pool()
        p.cache = m.DelayCache()
        p.last_delays = {}
        p.last_delays_ts = None
        self.assertEqual(({}, None), p._visible_delays_with_ts())
        p.last_delays = {"a": 200, "b": "x"}
        p.last_delays_ts = 1000.0
        self.assertEqual(({"a": 200, "b": "x"}, 1000.0),
                         p._visible_delays_with_ts())
        now = time.time()
        p.cache._d.update({
            "a": (now, None),
            "c": (now - 600, 120),
            "d": (now - 600, 80),
        })
        seen, ts = p._visible_delays_with_ts()
        self.assertEqual({"a": None, "b": "x", "c": 120, "d": 80}, seen,
                         "last_delays 为底 + cache 覆盖同名（含过 ttl 缓存）")
        self.assertEqual(p.cache.newest_ts(), ts,
                         "混合新旧时时刻取 cache 最新一批，不编造")
        p.last_delays = {}
        p.cache = m.DelayCache()
        p.cache.put("only", 45)
        seen3, ts3 = p._visible_delays_with_ts()
        self.assertEqual({"only": 45}, seen3)
        self.assertEqual(p.cache.newest_ts(), ts3)

    def test_delete_disable_and_chain_clear_do_not_resurrect_delays(self):
        # 删除节点、链式清除都要同时从 last_delays 与 cache 消失；
        # 禁用节点仍列出（保留上次延迟、可用性 disabled），不能被重新算成可用。
        with tempfile.TemporaryDirectory() as d:
            p = self._pool(d, nodes=("a", "b", "c"),
                           delays={"a": 100, "b": 200, "c": 300})
            p.last_delays = {"a": 100, "b": 200, "c": 300}
            p.last_delays_ts = time.time()
            p.cache.put("a", 100)
            p.cache.put("b", 200)
            p.cache.put("c", 300)
            p._purge_node_caches(["b"])
            seen, _ts = p._visible_delays_with_ts()
            self.assertNotIn("b", seen, "删除节点不能从 cache/last_delays 复活")
            self.assertEqual({"a": 100, "c": 300}, seen)
            p._clear_chain_measurements_for(["c"])
            seen2, _ts2 = p._visible_delays_with_ts()
            self.assertNotIn("c", seen2, "链式清除必须同时清 cache 与 last_delays")
            self.assertEqual({"a": 100}, seen2)
            p.disabled_nodes.add("a")
            p.node_list = ["a"]
            row = {r["name"]: r for r in p.nodes_view(dedupe=False)}["a"]
            self.assertTrue(row["disabled"])
            self.assertEqual("disabled", row["availability"])
            self.assertEqual(100, row["delay_ms"],
                             "禁用行仍显示它上次测到的数，但不冒充可用")
