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
from mihomo_pool.runtime.server import make_server  # noqa: E402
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


def _contains_call(node):
    return any(isinstance(sub, ast.Call) for sub in ast.walk(node))


def _module_effect_violations(src):
    """Static M1-1 rule: top-level module only defines pure values/functions/classes."""
    tree = ast.parse(src)
    violations = []

    def check_body(body):
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef,
                                 ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if not isinstance(target, ast.Name):
                        violations.append("module-level mutation")
                        continue
                    if isinstance(target, ast.Name) and target.id in FORBIDDEN_MODULE_GLOBALS:
                        violations.append("module global %s" % target.id)
                value = node.value
                if value is not None and _contains_call(value):
                    violations.append("call at module level")
                continue
            if isinstance(node, ast.If):
                test_src = ast.dump(node.test)
                if "__name__" in test_src and "__main__" in test_src:
                    continue
                violations.append("conditional module side effect")
                continue
            violations.append("module-level %s" % type(node).__name__)
    check_body(tree.body)
    return violations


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
        }
        for label, src in bad_sources.items():
            self.assertTrue(_module_effect_violations(src), label)

    def test_import_server_and_package_in_clean_cwd_has_no_side_effects(self):
        script = r'''
import json, os, socket, subprocess, sys, threading, urllib.request
root = sys.argv[1]
cwd = os.getcwd()
before_env = dict(os.environ)
root_runtime = os.path.join(root, "runtime")
before_runtime = sorted(os.listdir(root_runtime)) if os.path.isdir(root_runtime) else None

def boom(*args, **kwargs):
    raise AssertionError("forbidden side effect during import: %r" % (args,))

subprocess.check_output = boom
subprocess.Popen = boom
urllib.request.urlopen = boom
socket.create_connection = boom
sys.path.insert(0, root)
import server
import mihomo_mgr
for dirpath, dirs, names in os.walk(os.path.join(root, "mihomo_pool")):
    dirs.sort()
    for name in sorted(names):
        if name.endswith(".py"):
            rel = os.path.relpath(os.path.join(dirpath, name), root)
            mod = rel[:-3].replace(os.sep, ".")
            if mod.endswith(".__init__"):
                mod = mod[:-len(".__init__")]
            __import__(mod)
for bad in ("POOL", "ENV", "TOKEN", "PANEL_VERSION", "PUBLIC_IP_CACHE"):
    if hasattr(server, bad):
        raise AssertionError("server.py exposes module global %s" % bad)
threads = [t.name for t in threading.enumerate() if t is not threading.main_thread()]
if threads:
    raise AssertionError("import started threads: %r" % threads)
if dict(os.environ) != before_env:
    raise AssertionError("import mutated environment")
after_runtime = sorted(os.listdir(root_runtime)) if os.path.isdir(root_runtime) else None
if after_runtime != before_runtime:
    raise AssertionError("import mutated repo runtime/: %r -> %r" % (before_runtime, after_runtime))
created = sorted(os.listdir(cwd))
if created != [".env"]:
    raise AssertionError("import created files in clean cwd: %r" % created)
print(json.dumps({"ok": True}))
'''
        with tempfile.TemporaryDirectory() as cwd:
            with open(os.path.join(cwd, ".env"), "w", encoding="utf-8") as fh:
                fh.write("MPOOL_TOKEN=must-not-be-loaded\n")
            proc = subprocess.run(
                [sys.executable, "-c", script, ROOT], cwd=cwd,
                capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
            self.assertEqual({"ok": True}, json.loads(proc.stdout.strip()))

    def test_server_help_exits_zero_without_creating_files(self):
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run(
                [sys.executable, os.path.join(ROOT, "server.py"), "--help"],
                cwd=cwd, capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("usage: server.py", proc.stdout)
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
