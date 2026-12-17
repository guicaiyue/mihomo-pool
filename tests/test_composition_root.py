"""M1-1 guards: no import side effects and explicit composition/lifecycle."""
import ast
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from mihomo_pool.adapters.web.handler import make_handler  # noqa: E402
from mihomo_pool.runtime.app import create_app  # noqa: E402
from mihomo_pool.runtime.server import Lifecycle, make_server  # noqa: E402
from tests.import_guard import module_effect_violations  # noqa: E402
from tests.import_probe import copy_repo_tree, run_clean_import_probe  # noqa: E402
from tests.webfixture import FAKE_PANEL_VERSION, make_app, make_config  # noqa: E402

FORBIDDEN_MODULE_GLOBALS = {
    "POOL", "ENV", "TOKEN", "PANEL_VERSION", "PUBLIC_IP_CACHE",
    "HANDLER", "SUBCONVERTER", "MAX_IMPORT_BYTES", "CONVERT_TIMEOUT",
    "ROOT", "HOST", "PORT", "BIN", "PORT_RANGE",
}


def _production_sources():
    paths = [os.path.join(ROOT, "server.py")]
    pkg = os.path.join(ROOT, "mihomo_pool")
    for dirpath, dirs, names in os.walk(pkg):
        dirs.sort()
        for name in sorted(names):
            if name.endswith(".py"):
                paths.append(os.path.join(dirpath, name))
    return paths


def _module_effect_violations(src):
    """Static M1-1 rule: import only defines pure values/functions/classes."""
    return module_effect_violations(src, FORBIDDEN_MODULE_GLOBALS)


class _StubPool:
    runtime_ok = True
    last_error = ""
    node_list = ["a", "b"]
    port_range = (20000, 20999)
    settings = {}

    def __init__(self):
        self.calls = []
        self.sources = []
        self.local = {"uuid": "u", "path": "/ws", "mixed_port": 7893,
                      "vless_port": 17990, "cfws_port": 8443, "cf_base": ""}

    def status(self):
        return {"runtime_ok": True, "node_count": 2}

    def nodes_view(self, keywords="", dedupe=True):
        return []

    def delays_stamp(self):
        return {"delays_ts": None, "delays_age_s": None}

    def ipq_health_view(self):
        return {}

    def learn_cf_base(self, host):
        self.calls.append(("learn", host))

    def startup(self):
        self.calls.append("startup")

    def ensure_singbox(self):
        self.calls.append("ensure_singbox")

    def ensure_source_scheduler(self):
        self.calls.append("ensure_source_scheduler")

    def stop_source_scheduler(self):
        self.calls.append("stop_source_scheduler")

    def stop_autotest(self):
        self.calls.append("stop_autotest")

    def stop_singbox(self):
        self.calls.append("stop_singbox")


class TestImportSideEffectGuards(unittest.TestCase):
    def test_production_modules_have_no_module_level_globals_or_calls(self):
        for path in _production_sources():
            with open(path, encoding="utf-8") as fh:
                violations = _module_effect_violations(fh.read())
            self.assertEqual([], violations, "%s: %s" % (path, violations))

    def test_static_guard_catches_synthetic_regressions(self):
        bad_sources = {
            "pool singleton": "POOL = build_pool()\n",
            "mkdir": "os.makedirs('runtime')\n",
            "thread": "threading.Thread(target=run).start()\n",
            "write": "open('x', 'w')\n",
            "env": "os.environ['MPOOL_TOKEN'] = 'x'\n",
            "default arg write": "def f(_=open('x', 'w').close()):\n    pass\n",
            "default arg env read": "def f(_=open('.env').read()):\n    pass\n",
            "decorator call": "@evil()\ndef f():\n    pass\n",
            "class base call": "class C(make_base()):\n    pass\n",
            "metaclass call": "class C(metaclass=evil()):\n    pass\n",
            "module dict cache": "CACHE = {}\n",
            "module list cache": "CACHE = []\n",
            "module set cache": "CACHE = set()\n",
        }
        for label, src in bad_sources.items():
            self.assertTrue(_module_effect_violations(src), label)

    def test_import_server_and_package_in_clean_cwd_has_no_side_effects(self):
        result = run_clean_import_probe(ROOT)
        proc = result["proc"]
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
        # 47 = 21（M1-1 原有）+ 9 个纯领域模块（item 229：mihomo_pool/domain/*）
        # + 17 个 store 模块（item 230：mihomo_pool/adapters/store/*，含侧车校验 sidecars.py）。
        # 这条断言要的是「包内每个模块在干净 cwd 里都能无副作用导入」，模块数只是
        # 用来确认探测真跑过；新增模块就跟着加，不降低任何判据。
        self.assertEqual({"ok": True, "modules": 47}, json.loads(proc.stdout.strip()))
        self.assertEqual([], result["repo_changed"],
                         "import wrote/deleted files in temp repo copy: %r"
                         % (result["repo_changed"],))
        self.assertEqual([], result["cwd_changed"],
                         "import wrote/deleted files in clean cwd: %r"
                         % (result["cwd_changed"],))
        self.assertTrue(result["sentinel_unchanged"],
                        "import overwrote the sentinel .env")

    def _mutated_probe(self, append):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            copy_repo_tree(ROOT, src)
            views = os.path.join(src, "mihomo_pool", "adapters", "web", "views.py")
            with open(views, "a", encoding="utf-8") as fh:
                fh.write(append)
            return run_clean_import_probe(src)

    def test_dynamic_probe_catches_default_arg_file_write(self):
        result = self._mutated_probe(
            "\n\ndef _leak_probe(_=open(__file__ + '.leak', 'w').close()):\n"
            "    return None\n")
        proc = result["proc"]
        self.assertNotEqual(0, proc.returncode,
                            "default-arg file write must fail the import probe")
        self.assertIn("forbidden file write during import", proc.stderr,
                      proc.stdout + "\n" + proc.stderr)

    def test_dynamic_probe_catches_sentinel_env_read(self):
        result = self._mutated_probe(
            "\nimport os as _probe_os\n"
            "def _leak_env(_=open(_probe_os.path.join(_probe_os.path.dirname(__file__),"
            " '..', '..', '..', '.env')).read()):\n"
            "    return None\n")
        proc = result["proc"]
        self.assertNotEqual(0, proc.returncode,
                            "sentinel .env read must fail the import probe")
        self.assertIn("forbidden .env read during import", proc.stderr,
                      proc.stdout + "\n" + proc.stderr)

    def test_server_help_exits_zero_without_creating_files(self):
        for flag in ("--help", "-h"):
            with tempfile.TemporaryDirectory() as cwd:
                proc = subprocess.run(
                    [sys.executable, os.path.join(ROOT, "server.py"), flag],
                    cwd=cwd, capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("usage: server.py", proc.stdout)
                self.assertEqual([], os.listdir(cwd))

    def test_server_rejects_unknown_args_exit_2_without_composing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            cwd = os.path.join(tmp, "cwd")
            os.makedirs(cwd)
            copy_repo_tree(ROOT, repo)
            env = dict(os.environ)
            env["MPOOL_PORT"] = "1"
            proc = subprocess.run(
                [sys.executable, os.path.join(repo, "server.py"), "--bogus"],
                cwd=cwd, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(2, proc.returncode,
                             proc.stdout + "\n" + proc.stderr)
            self.assertIn("unrecognized arguments: --bogus", proc.stderr)
            self.assertFalse(os.path.exists(os.path.join(repo, "runtime")),
                             "未知参数不得初始化 compose/建 runtime")
            self.assertFalse(os.path.exists(os.path.join(repo, "configs")),
                             "未知参数不得初始化 compose/建 configs")
            self.assertEqual([], os.listdir(cwd))


class TestCompositionRootGuards(unittest.TestCase):
    def test_explicit_injection_serves_http_without_touching_runtime(self):
        with tempfile.TemporaryDirectory() as root:
            config = make_config(root)
            pool = _StubPool()
            app = make_app(pool, config, log=lambda s: None)
            before = set(threading.enumerate())
            server = make_server(app, config, host="127.0.0.1", port=0)
            self.assertEqual(before, set(threading.enumerate()),
                             "构造 server 不应启动后台线程")
            self.assertGreater(server.port, 0)
            thread = threading.Thread(target=server.httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/health" % server.port, timeout=5) as resp:
                    health = json.loads(resp.read().decode())
                self.assertTrue(health["ok"])
                self.assertTrue(health["runtime_ok"])
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/api/v1/status" % server.port, timeout=5) as resp:
                    status = json.loads(resp.read().decode())
                self.assertTrue(status["ok"])
                self.assertEqual(FAKE_PANEL_VERSION, status["status"]["panel_version"])
            finally:
                server.lifecycle.stop()
                server.httpd.shutdown()
                server.httpd.server_close()
                thread.join(timeout=5)
            self.assertFalse(os.path.exists(os.path.join(root, "runtime")))
            self.assertFalse(os.path.exists(os.path.join(root, "configs")))

    def test_fail_closed_on_missing_or_invalid_config_and_injection(self):
        with tempfile.TemporaryDirectory() as root:
            config = make_config(root)
            app = make_app(_StubPool(), config, log=lambda s: None)
            with self.assertRaises(ValueError):
                create_app(None)
            with self.assertRaises(ValueError):
                create_app({"root": root})
            with self.assertRaises(ValueError):
                create_app("not-a-config")
            with self.assertRaises(ValueError):
                make_handler(None, config)
            with self.assertRaises(ValueError):
                make_server(None, config)
            with self.assertRaises(ValueError):
                make_handler(app, None)
            other = make_config(root)
            with self.assertRaises(ValueError):
                make_handler(app, other)
            bad_app = type("App", (), {})()
            bad_app.config = config
            with self.assertRaises(ValueError):
                make_handler(bad_app, config)
            with self.assertRaises(ValueError):
                make_config("")
            with self.assertRaises(ValueError):
                make_config(root, port="bad")

    def test_lifecycle_starts_and_stops_explicitly_without_leaks(self):
        with tempfile.TemporaryDirectory() as root:
            config = make_config(root)
            pool = _StubPool()
            app = make_app(pool, config, log=lambda s: None)
            localnode = []
            app.save_local_node_file = lambda text=None: localnode.append(text)
            before = set(threading.enumerate())
            server = make_server(app, config, host="127.0.0.1", port=0)
            self.addCleanup(server.httpd.server_close)
            self.assertEqual([], localnode)
            self.assertEqual(before, set(threading.enumerate()))
            server.start_background()
            deadline = time.time() + 5
            while time.time() < deadline:
                if (localnode and "startup" in pool.calls
                        and "ensure_singbox" in pool.calls
                        and "ensure_source_scheduler" in pool.calls):
                    break
                time.sleep(0.01)
            names = [t.name for t in server.lifecycle.threads]
            self.assertEqual(["startup", "localnode"], names)
            self.assertIn("startup", pool.calls)
            self.assertIn("ensure_singbox", pool.calls)
            self.assertIn("ensure_source_scheduler", pool.calls)
            self.assertEqual([None], localnode)
            server.stop_background()
            for name in ("stop_source_scheduler", "stop_autotest", "stop_singbox"):
                self.assertIn(name, pool.calls)
            self.assertEqual([], server.lifecycle.alive_threads)
            self.assertEqual(before, set(threading.enumerate()),
                             "stop 后后台线程必须清理干净")
    def test_lifecycle_stop_logs_errors_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            config = make_config(root)
            pool = _StubPool()
            logs = []
            app = make_app(pool, config, log=logs.append)
            app.save_local_node_file = lambda text=None: None

            def boom(name):
                def fail():
                    pool.calls.append(name)
                    raise RuntimeError(name + " boom")
                return fail

            pool.stop_source_scheduler = boom("stop_source_scheduler")
            pool.stop_singbox = boom("stop_singbox")
            server = make_server(app, config, host="127.0.0.1", port=0)
            self.addCleanup(server.httpd.server_close)
            server.start_background()
            self.assertFalse(server.stop_background(),
                             "停止钩子异常必须显式失败，不能静默吞掉")
            self.assertEqual([], server.lifecycle.alive_threads)
            self.assertFalse(server.lifecycle._started)
            self.assertEqual(
                ["stop stop_source_scheduler", "stop stop_singbox"],
                [label for label, _err in server.lifecycle.last_stop_errors])
            self.assertTrue(any("stop_source_scheduler failed" in m for m in logs),
                            logs)
            self.assertTrue(any("stop_singbox failed" in m for m in logs), logs)
            calls_before = list(pool.calls)
            self.assertFalse(server.stop_background(),
                             "重复 stop 必须幂等返回同一失败结果")
            self.assertEqual(calls_before, pool.calls,
                             "已完成 stop 后重复 stop 不应再次调用池停止钩子")

    def test_lifecycle_slow_stop_keeps_started_and_blocks_duplicate_workers(self):
        with tempfile.TemporaryDirectory() as root:
            config = make_config(root)
            logs = []
            release = threading.Event()
            started = threading.Event()

            class SlowPool(_StubPool):
                def startup(self):
                    self.calls.append("startup")
                    started.set()
                    release.wait(timeout=5)

            pool = SlowPool()
            app = make_app(pool, config, log=logs.append)
            app.save_local_node_file = lambda text=None: None
            lifecycle = Lifecycle(app, config, join_timeout=0.05)
            server = make_server(
                app, config, host="127.0.0.1", port=0, lifecycle=lifecycle)
            self.addCleanup(server.httpd.server_close)
            try:
                server.start_background()
                self.assertTrue(started.wait(2))
                self.assertFalse(server.stop_background(),
                                 "慢 worker 仍在运行，stop 必须显式返回 False")
                self.assertTrue(lifecycle._started,
                                "worker 未停时不得重置 _started")
                self.assertEqual(["startup"],
                                 [t.name for t in lifecycle.alive_threads])
                self.assertTrue(any("lifecycle stop incomplete" in m for m in logs),
                                logs)
                server.start_background()
                self.assertEqual(1, len(lifecycle.threads),
                                 "未完成 stop 时 start 不得重复拉起 worker")
                self.assertEqual(["startup"],
                                 [t.name for t in lifecycle.alive_threads])
            finally:
                release.set()
            self.assertTrue(server.stop_background())
            self.assertFalse(lifecycle._started)
            self.assertEqual([], lifecycle.alive_threads)

    def test_server_run_and_shutdown_roundtrip(self):
        with tempfile.TemporaryDirectory() as root:
            config = make_config(root)
            logs = []
            app = make_app(_StubPool(), config, log=logs.append)
            app.save_local_node_file = lambda text=None: None
            server = make_server(app, config, host="127.0.0.1", port=0)
            server.config.port = server.port
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            try:
                deadline = time.time() + 5
                while True:
                    try:
                        with urllib.request.urlopen(
                                "http://127.0.0.1:%d/health" % server.port,
                                timeout=2) as resp:
                            self.assertEqual(200, resp.status)
                        break
                    except Exception:
                        if time.time() > deadline:
                            self.fail("server.run() did not start serving")
                        time.sleep(0.01)
                self.assertTrue(server.lifecycle._started)
                self.assertTrue(server._serving.is_set())
                self.assertTrue(server.shutdown())
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive(), "shutdown 后 run() 线程应退出")
            finally:
                if thread.is_alive():
                    if server._serving.is_set():
                        server.httpd.shutdown()
                    server._close_httpd()
                thread.join(timeout=5)
            self.assertEqual([], server.lifecycle.alive_threads)
            self.assertFalse(server.lifecycle._started)
            self.assertTrue(server._closed)
            self.assertTrue(any("mihomo-pool serving on" in m for m in logs),
                            logs)

    def test_shutdown_before_serve_forever_does_not_deadlock(self):
        with tempfile.TemporaryDirectory() as root:
            config = make_config(root)
            app = make_app(_StubPool(), config, log=lambda s: None)
            server = make_server(app, config, host="127.0.0.1", port=0)
            result = {}
            done = threading.Event()

            def do_shutdown():
                try:
                    result["ok"] = server.shutdown()
                finally:
                    done.set()

            thread = threading.Thread(target=do_shutdown, daemon=True)
            thread.start()
            self.assertTrue(done.wait(2),
                            "未 serve_forever 时 shutdown 不应阻塞")
            self.assertTrue(result["ok"])
            self.assertFalse(server._serving.is_set())
            self.assertTrue(server._closed)
