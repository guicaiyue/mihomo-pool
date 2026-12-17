"""item 114：导入订阅「转换不了」必须说清是哪一步，且不许漏订阅 token。

这组用例里的服务都是真 socket：`ThreadingHTTPServer` 起桩、`127.0.0.1` 上刚关掉的
端口模拟连接被拒。被 mock 掉的 urllib 恰恰是 `_convert_or_explain` 的整套判断来源，
mock 它等于把被测代码换掉——所以一条都不 mock 网络层。
"""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mihomo_mgr as m
from mihomo_pool.adapters.sources import fetch as fetch_mod
from mihomo_pool.adapters.web.handler import make_handler
from tests.webfixture import make_app, make_config


SUB_URL = "https://sub.example.test/path?token=SECRET-TOKEN"
# 一段 base64 订阅（解出来是 ss://example.com:443）：导入/刷新路径都该先交给
# subconverter，而不是拿它去 yaml.safe_load。
BASE64_SUB = b"c3M6Ly9leGFtcGxlLmNvbTo0NDM"
CLASH_YAML = (
    b"mixed-port: 7893\n"
    b"proxies:\n"
    b"  - {name: node-a, type: ss, server: 1.2.3.4, port: 443,"
    b" cipher: aes-128-gcm, password: x}\n"
    b"proxy-groups:\n"
    b"  - {name: PROXY, type: select, proxies: [node-a]}\n"
)
HTML_PAGE = (
    b"<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
    b"<body>challenge</body></html>"
)


class _Stub:
    """真监听一个随机端口的桩服务；body/path 由用例决定。"""

    def __init__(self, body=b"", status=200, ctype="text/plain"):
        self.paths = []
        self.body = body
        self.status = status
        self.ctype = ctype
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                stub.paths.append(self.path)
                self.send_response(stub.status)
                self.send_header("Content-Type", stub.ctype)
                self.send_header("Content-Length", str(len(stub.body)))
                self.end_headers()
                self.wfile.write(stub.body)

            def log_message(self, fmt, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def closed_port():
    """占一个随机口再立刻释放：连接它必然被拒，且不必依赖某个固定端口此刻空闲。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


# ----------------------------------------------------------- 环境里的代理（item 121）
#
# 这组用例里的服务全在 127.0.0.1 上，而 urllib 的默认 opener 会读 http_proxy：门禁
# 进程若是从导出过代理的 shell 里起来的，「连一个刚关掉的口」会被发给代理、由它回
# `HTTP 502`，`Connection refused` 这条真实契约就被开发者 shell 的环境改写了。所以
# 默认把代理变量从本进程环境里删掉；需要证明「谁走代理、谁不走代理」的用例再显式加回。
# 删掉而不是设 `no_proxy=127.0.0.1,localhost`：no_proxy 只覆盖它列出的地址，漏一个就
# 重新被骗（item 110 在子进程环境上做过同样的取舍）。
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def proxy_free_env(extra=None):
    """一份不带代理变量的进程环境；`extra` 用来给「必须走代理」的用例显式加回。"""
    env = {k: v for k, v in os.environ.items() if k.lower() not in PROXY_VARS}
    if extra:
        env.update(extra)
    return env


def forget_default_opener():
    """作废 `urllib.request` 的默认 opener 缓存。

    `urlopen()` 用的是**进程级单例**：进程里第一次调用时按当时的代理环境把 opener
    建好、缓存进 `urllib.request._opener`，之后改环境变量不再生效。所以每条用例都要
    从「环境干净 + 缓存为空」开始；否则一条设过代理的用例会把它的代理留在这个缓存
    里，毒掉后面所有走 `urlopen()` 的用例——实测就是 `TestImportUrlReceipts` 全变成
    `Connection refused`（请求发给了上一条用例已经关掉的假代理）。
    """
    urllib.request._opener = None


class EnvCase(unittest.TestCase):
    """本进程的代理环境由用例自己决定：门禁不该吃开发者 shell 的导出变量（item 121）。"""

    def use_env(self, proxy=None):
        """把代理变量换成用例要的样子（`proxy` 为空 = 一律清掉），并作废 opener 缓存。"""
        forget_default_opener()
        extra = {"http_proxy": proxy, "https_proxy": proxy} if proxy else None
        patcher = mock.patch.dict(os.environ, proxy_free_env(extra), clear=True)
        patcher.start()
        # LIFO：先把环境复原，再作废缓存（留着本用例建的那个 opener，就是留着它的代理）。
        self.addCleanup(forget_default_opener)
        self.addCleanup(patcher.stop)


class _NullPool:
    pass


class ConvertCase(EnvCase):
    def setUp(self):
        self.use_env()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.logs = []
        self.config = make_config(self._tmp.name)
        self.app = make_app(_NullPool(), self.config, log=self.logs.append)

    def set_subconverter(self, base):
        self.config.subconverter = base

    def convert(self):
        return self.app.convert_or_explain(b"not-clash", SUB_URL)

    def assert_one_log(self, reason, ok=False):
        self.assertEqual(1, len(self.logs), "每次尝试应恰好一行日志：%r" % self.logs)
        line = self.logs[0]
        for token in ("host=sub.example.test", "reason=%s" % reason,
                      "elapsed_ms=", "ok=%s" % ("yes" if ok else "no")):
            self.assertIn(token, line, "日志缺 %r：%s" % (token, line))
        self.assertNotIn(SUB_URL, line, "日志里出现了整条订阅 URL")
        self.assertNotIn("SECRET-TOKEN", line, "日志里出现了订阅 token")
        return line

    def assert_reason(self, convert, reason, *detail_bits):
        self.assertIsNotNone(convert)
        self.assertEqual({"attempted": True, "reason": reason, "detail": convert["detail"]},
                         convert)
        for bit in detail_bits:
            self.assertIn(bit, convert["detail"])
        self.assertNotIn(SUB_URL, convert["detail"], "detail 里出现了整条订阅 URL")
        self.assertNotIn("SECRET-TOKEN", convert["detail"], "detail 里出现了订阅 token")


class TestConvertOrExplain(ConvertCase):
    def test_not_configured(self):
        self.set_subconverter("")
        data, convert = self.convert()
        self.assertIsNone(data)
        self.assert_reason(convert, "not_configured", "未设置 MPOOL_SUBCONVERTER")
        hint = fetch_mod.convert_hint(convert)
        self.assertIn("MPOOL_SUBCONVERTER", hint)
        self.assertIn("未配置时请换一个直出 Clash 的订阅地址", hint)
        self.assert_one_log("not_configured")

    def test_connection_refused(self):
        self.set_subconverter("http://127.0.0.1:%d" % closed_port())
        data, convert = self.convert()
        self.assertIsNone(data)
        self.assert_reason(convert, "unreachable", "Connection refused")
        hint = fetch_mod.convert_hint(convert)
        self.assertIn("连不上", hint)
        self.assertIn("Connection refused", hint)
        # item 114：只有 not_configured 才提 MPOOL_SUBCONVERTER；这里不能再说「配一下」。
        self.assertNotIn("MPOOL_SUBCONVERTER", hint)
        self.assert_one_log("unreachable")

    def test_converter_http_500(self):
        stub = _Stub(body=b"internal boom", status=500)
        self.addCleanup(stub.close)
        self.set_subconverter(stub.base)
        data, convert = self.convert()
        self.assertIsNone(data)
        self.assert_reason(convert, "unreachable", "HTTP 500")
        hint = fetch_mod.convert_hint(convert)
        self.assertIn("连不上", hint)
        self.assertIn("HTTP 500", hint)
        self.assertNotIn("MPOOL_SUBCONVERTER", hint)
        self.assert_one_log("unreachable")

    def test_converter_returns_html(self):
        stub = _Stub(body=HTML_PAGE, ctype="text/html")
        self.addCleanup(stub.close)
        self.set_subconverter(stub.base)
        data, convert = self.convert()
        self.assertIsNone(data)
        self.assert_reason(convert, "bad_output", "不是 Clash", "HTML")
        hint = fetch_mod.convert_hint(convert)
        self.assertIn("回了 200", hint)
        self.assertIn("HTML 挑战页", hint)
        self.assertNotIn("MPOOL_SUBCONVERTER", hint)
        self.assert_one_log("bad_output")
        # 转换器真的被请求到了：/sub?target=clash&url=<编码后的订阅地址>。
        self.assertEqual(1, len(stub.paths))
        self.assertIn("target=clash", stub.paths[0])
        self.assertIn(urllib.parse.quote(SUB_URL, safe=""), stub.paths[0])

    def test_output_over_limit_is_too_big(self):
        # 10MB 的桩内容没必要真生成：上限本身就是模块常量，patch 小到 64 字节
        # 就能走到同一条分支；用例只关心「超限被判成 too_big」而不是造 10MB。
        stub = _Stub(body=CLASH_YAML)
        self.addCleanup(stub.close)
        self.set_subconverter(stub.base)
        with mock.patch.object(self.config, "max_import_bytes", 64):
            data, convert = self.convert()
        self.assertIsNone(data)
        self.assert_reason(convert, "too_big", "超过上限")
        hint = fetch_mod.convert_hint(convert)
        self.assertIn("超过 10MB", hint)
        self.assertIn("节点更少", hint)
        self.assertNotIn("MPOOL_SUBCONVERTER", hint)
        self.assert_one_log("too_big")

    def test_invalid_converter_base_does_not_leak_url(self):
        # 地址写错时 urllib 的 ValueError 会把整个请求 URL（含 url= 里的订阅 token）
        # 带出来；detail 必须把订阅地址抹掉。
        self.set_subconverter("not-a-url")
        data, convert = self.convert()
        self.assertIsNone(data)
        self.assertEqual("unreachable", convert["reason"])
        self.assertIn("ValueError", convert["detail"])
        self.assertNotIn("SECRET-TOKEN", convert["detail"])
        self.assertNotIn(SUB_URL, convert["detail"])
        self.assert_one_log("unreachable")

    def test_success_logs_and_returns_none_convert(self):
        stub = _Stub(body=CLASH_YAML)
        self.addCleanup(stub.close)
        self.set_subconverter(stub.base)
        data, convert = self.convert()
        self.assertEqual(CLASH_YAML, data)
        self.assertIsNone(convert)
        self.assert_one_log("ok", ok=True)


class TestEnvProxyRouting(ConvertCase):
    """item 121：本机转换器不读环境代理，远端转换器照旧走代理。

    两条判据分开钉：一条证明「本地地址没被发给代理」，一条证明「远端地址还在走
    代理」——只钉前者，就会有人靠「一刀切不读代理」把远端 `MPOOL_SUBCONVERTER`
    弄坏还全绿。
    """

    def test_loopback_addresses_are_recognized(self):
        for base in (
            "http://127.0.0.1:25500",
            "http://127.0.0.2:25500",
            "http://localhost:25500/sub?target=clash",
            "http://LOCALHOST.:25500",
            "http://[::1]:25500",
            "http://user:pass@127.0.0.1:25500/sub?target=clash&url=x",
        ):
            self.assertTrue(fetch_mod.converter_is_local(base), base)
        for base in (
            "https://subconverter.example.test",
            "http://10.0.0.1:25500",
            "http://127.0.0.1.example.test:25500",
            "",
            "not-a-url",
        ):
            self.assertFalse(fetch_mod.converter_is_local(base), base)

    def test_loopback_converter_does_not_use_env_proxy(self):
        converter = _Stub(body=CLASH_YAML, ctype="text/yaml")
        self.addCleanup(converter.close)
        proxy = _Stub(body=b"proxy was here", ctype="text/plain")
        self.addCleanup(proxy.close)
        self.use_env(proxy.base)
        self.set_subconverter(converter.base)
        data, convert = self.convert()
        self.assertEqual([], proxy.paths, "本机转换器的请求被交给了环境代理")
        self.assertEqual(CLASH_YAML, data)
        self.assertIsNone(convert)
        self.assertEqual(1, len(converter.paths))
        self.assert_one_log("ok", ok=True)

    def test_remote_converter_still_uses_env_proxy(self):
        # `subconverter.invalid` 永远解析不出来：这条能绿只能是因为请求交给了代理
        # （代理桩回了 Clash 配置）。哪天「一刀切不读代理」回来，这里会变成解析失败
        # → unreachable，于是红。
        proxy = _Stub(body=CLASH_YAML, ctype="text/yaml")
        self.addCleanup(proxy.close)
        self.use_env(proxy.base)
        self.set_subconverter("http://subconverter.invalid:25500")
        with mock.patch.object(self.config, "convert_timeout", 10):
            data, convert = self.convert()
        self.assertIsNone(convert)
        self.assertEqual(CLASH_YAML, data)
        self.assertEqual(1, len(proxy.paths), "远端转换器应该走环境代理")
        self.assertIn("subconverter.invalid", proxy.paths[0])
        self.assertIn("target=clash", proxy.paths[0])


class TestConvertHints(unittest.TestCase):
    def test_four_reasons_have_four_next_steps(self):
        cases = {
            "not_configured": ("这份内容不是 Clash 配置", "MPOOL_SUBCONVERTER"),
            "unreachable": ("连不上", "Connection refused"),
            "bad_output": ("回了 200", "HTML 挑战页"),
            "too_big": ("超过 10MB", "节点更少"),
        }
        seen = []
        for reason, bits in cases.items():
            text = fetch_mod.convert_hint(
                {"attempted": True, "reason": reason, "detail": "Connection refused"})
            self.assertNotIn("\n", text, "toast 文案必须一行：%s" % reason)
            self.assertLessEqual(len(text), 130, "toast 文案太长（%d）：%s" % (len(text), reason))
            for bit in bits:
                self.assertIn(bit, text, "%s 的文案缺 %r：%s" % (reason, bit, text))
            if reason != "not_configured":
                self.assertNotIn("MPOOL_SUBCONVERTER", text,
                                 "只有 not_configured 才能提 MPOOL_SUBCONVERTER：%s" % text)
            seen.append(text)
        self.assertEqual(len(seen), len(set(seen)), "四种原因必须有四句不同的话")


class FakePool:
    """端到端用例只关心路由怎么回话，来源合并交给已有的 test_api 假池子同一套形状。"""

    def __init__(self):
        self.added = []
        self.sources = []

    def add_source(self, data, name="upload.yaml", url="", source_id=None, merge=True,
                   cron=None):
        # 照抄真实 add_source 的第一步校验：拿非 Clash 内容进来就该报
        # 「配置根节点必须是映射」。刷新那条用例能变红，靠的就是这条校验。
        if not m.Pool.looks_like_clash(data):
            raise m.ConfigError("配置根节点必须是映射")
        self.added.append({"data": data, "name": name, "url": url,
                           "cron": cron})
        return {"source": {"name": name, "size": len(data), "sha256": "x",
                           "imported_at": "t", "nodes": 2}, "action": "added"}

    def reload(self):
        return {"nodes": 2, "port_entries": 1, "skipped_entries": []}


class TestImportUrlReceipts(EnvCase):
    def setUp(self):
        self.pool = FakePool()
        # 面板桩也在 127.0.0.1 上；本进程若带着 http_proxy，`post()` 会绕道代理。
        self.use_env()
        self.logs = []
        self._tmp = tempfile.TemporaryDirectory()
        self.config = make_config(self._tmp.name, token="")
        self.app = make_app(self.pool, self.config, log=self.logs.append)
        self.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, self.config))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.sub = _Stub(body=HTML_PAGE, ctype="text/html")
        self.addCleanup(self._restore)

    def _restore(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.sub.close()
        self._tmp.cleanup()

    def post(self, path, payload):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path),
            data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def post_import(self, url):
        return self.post("/api/v1/config/import_url", {"url": url})

    def test_unreachable_converter_does_not_say_configure_it(self):
        self.config.subconverter = "http://127.0.0.1:%d" % closed_port()
        code, data = self.post_import(self.sub.base + "/sub.txt?token=SECRET-TOKEN")
        self.assertEqual(400, code)
        self.assertFalse(data["ok"])
        self.assertEqual("unreachable", data["convert"]["reason"])
        self.assertTrue(data["convert"]["attempted"])
        self.assertIn("连不上", data["error"])
        self.assertNotIn("MPOOL_SUBCONVERTER", data["error"])
        self.assertNotIn("SECRET-TOKEN", json.dumps(data, ensure_ascii=False))
        self.assertEqual([], self.pool.added, "转换失败时不该写来源")

    def test_converted_subscription_is_imported(self):
        clash_stub = _Stub(body=CLASH_YAML, ctype="text/yaml")
        self.addCleanup(clash_stub.close)
        self.config.subconverter = clash_stub.base
        code, data = self.post_import(self.sub.base + "/sub.txt?token=SECRET-TOKEN")
        self.assertEqual(200, code)
        self.assertTrue(data["ok"])
        self.assertEqual("added", data["action"])
        self.assertIsNone(data["convert"])
        self.assertEqual(2, data["reload"]["nodes"])
        self.assertEqual(1, len(self.pool.added))
        self.assertEqual(CLASH_YAML, self.pool.added[0]["data"])
        self.assertNotIn("SECRET-TOKEN", json.dumps(data, ensure_ascii=False))
        # 每次尝试一行日志：这里也验证成功那行。
        self.assertEqual(1, len(self.logs))
        self.assertIn("reason=ok", self.logs[0])
        self.assertIn("ok=yes", self.logs[0])
        self.assertNotIn("SECRET-TOKEN", self.logs[0])

    def test_refresh_converts_base64_source_after_import(self):
        """导入能进来的转换型订阅，刷新也必须能进来（追加发现，修前必红）。"""
        base64_stub = _Stub(body=BASE64_SUB, ctype="text/plain")
        self.addCleanup(base64_stub.close)
        clash_stub = _Stub(body=CLASH_YAML, ctype="text/yaml")
        self.addCleanup(clash_stub.close)
        self.config.subconverter = clash_stub.base
        src_url = base64_stub.base + "/sub.txt"

        code, data = self.post_import(src_url)
        self.assertEqual(200, code, data)
        self.assertEqual("added", data["action"])

        self.pool.sources = [{"id": "s1", "name": "sub.txt", "url": src_url}]
        code, data = self.post("/api/v1/sources/refresh", {})
        self.assertEqual(200, code, data)
        one = data["results"][0]
        self.assertTrue(one["ok"], one)
        self.assertIsNone(one["convert"])
        self.assertEqual("added", one["action"])
        self.assertEqual(2, len(self.pool.added), "导入与刷新都该把转换结果交给 add_source")
        self.assertEqual(CLASH_YAML, self.pool.added[1]["data"])

    def test_refresh_reports_unreachable_converter_not_yaml(self):
        """刷新失败时说「转换器连不上」，不许说成 YAML 错误，也不许提 MPOOL_SUBCONVERTER。"""
        self.config.subconverter = "http://127.0.0.1:%d" % closed_port()
        self.pool.sources = [{"id": "s1", "name": "sub.txt",
                              "url": self.sub.base + "/sub.txt?token=SECRET-TOKEN"}]
        code, data = self.post("/api/v1/sources/refresh", {})
        self.assertEqual(200, code, data)
        one = data["results"][0]
        self.assertFalse(one["ok"])
        self.assertIn("连不上", one["error"])
        self.assertNotIn("配置根节点必须是映射", one["error"])
        self.assertNotIn("MPOOL_SUBCONVERTER", one["error"])
        self.assertEqual("unreachable", one["convert"]["reason"])
        self.assertNotIn("SECRET-TOKEN", json.dumps(data, ensure_ascii=False))
        self.assertEqual([], self.pool.added, "转换失败时不该调用 add_source")

    def test_import_url_invalid_cron_is_400_before_fetch(self):
        # 非法 cron 在拉取前就拒绝：不访问网络、不落盘、不覆盖来源。
        code, data = self.post("/api/v1/config/import_url", {
            "url": self.sub.base + "/sub.txt?token=SECRET-TOKEN",
            "cron": "61 * * * *"})
        self.assertEqual(400, code)
        self.assertFalse(data["ok"])
        self.assertIn("cron", data["error"])
        self.assertIn("超出范围", data["error"])
        self.assertEqual([], self.pool.added)

    def test_import_url_impossible_cron_is_400_before_fetch(self):
        # 语法合法但永不匹配（2 月 31 日）也不能落盘成 next_run=null。
        code, data = self.post("/api/v1/config/import_url", {
            "url": self.sub.base + "/sub.txt?token=SECRET-TOKEN",
            "cron": "0 0 31 2 *"})
        self.assertEqual(400, code)
        self.assertFalse(data["ok"])
        self.assertIn("cron", data["error"])
        self.assertIn("没有匹配时刻", data["error"])
        self.assertEqual([], self.pool.added)

    def test_import_url_valid_cron_is_passed_to_add_source(self):
        clash_stub = _Stub(body=CLASH_YAML, ctype="text/yaml")
        self.addCleanup(clash_stub.close)
        self.config.subconverter = ""
        code, data = self.post("/api/v1/config/import_url", {
            "url": clash_stub.base + "/sub.yaml",
            "cron": "*/5 * * * *"})
        self.assertEqual(200, code, data)
        self.assertEqual("*/5 * * * *", self.pool.added[0]["cron"])


if __name__ == "__main__":
    unittest.main()
