"""M0-2：路由/状态文件守卫与未来包架构测试骨架。

当前可立即生效的只读约束：
- `server.py` 路由清单 = 35 唯一路径 / 36 method+path（13 GET + 23 POST，item 209 新增
  `POST /api/v1/sources/cron`），
  与契约快照和 `docs/API_CONTRACT.md` §3 逐项一致；
- 状态/内容/派生文件名常量与快照一致，文档迁移矩阵包含全部名字；
- `pipeline.conf` 的 gate 仍是三条命令且未放宽；
- `tests/run_all.py` 仍把 SKIP 当失败；既有测试模块一个不少。

未来 `mihomo_pool/` 包存在时自动生效（当前不存在则通过，不使用 skip）：
- 模块 ≤1000 行、新函数 ≤80 行（例外登记在快照 `scale_exceptions`）；
- `domain` 无 I/O/环境/直接时钟；依赖方向只允许 web/adapters -> app -> domain；
- import 无模块级副作用（顶层只允许定义、常量、纯函数式构造）。

旧 `mihomo_mgr.py` 等大文件只作为基线快照记录，不冻结成永久上限。
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "server.py")
PIPELINE = os.path.join(ROOT, "pipeline.conf")
RUN_ALL = os.path.join(ROOT, "tests", "run_all.py")
API_DOC = os.path.join(ROOT, "docs", "API_CONTRACT.md")
MATRIX_DOC = os.path.join(ROOT, "docs", "STATE_MIGRATION_MATRIX.md")
ARCH_SNAPSHOT = os.path.join(ROOT, "tests", "fixtures",
                             "state_files_snapshot.json")
CONTRACT_SNAPSHOT = os.path.join(ROOT, "tests", "fixtures",
                                 "api_contract_snapshot.json")

STATE_NAME_RE = re.compile(
    r"^\.?[A-Za-z][A-Za-z0-9_-]*\.(?:json|yaml|yml|conf|log|db|sqlite3|"
    r"metadb|dat|tmp|lock)$|^secret$"
)
PURE_CALLS = {
    "set", "frozenset", "tuple", "dict", "list", "str", "int", "float",
    "bool", "len", "range", "enumerate", "sorted", "min", "max",
}
PURE_ATTR_CALLS = {"re.compile", "re.escape", "re.fullmatch", "re.match"}
FORBIDDEN_DOMAIN_IMPORTS = {
    "os", "io", "pathlib", "socket", "threading", "subprocess", "urllib",
    "urllib3", "http", "sqlite3", "tempfile", "shutil", "glob", "ssl",
    "multiprocessing", "concurrent", "asyncio", "requests", "yaml",
}
FORBIDDEN_DOMAIN_CALLS = {
    "open", "time.time", "time.monotonic", "time.perf_counter", "time.sleep",
    "time.localtime", "time.gmtime", "datetime.now", "datetime.utcnow",
    "datetime.today", "datetime.datetime.now", "datetime.datetime.utcnow",
    "datetime.datetime.today", "os.getenv", "os.environ.get", "os.listdir",
    "os.walk", "os.remove", "os.unlink", "os.makedirs", "os.mkdir",
    "os.open", "os.stat", "os.path.exists", "os.path.isfile",
    "os.path.isdir", "socket.socket",
}
LAYER_ALLOWED_INTERNAL = {
    "domain": {"domain"},
    "app": {"domain", "app"},
    "adapters": {"domain", "app", "adapters"},
    "web": {"domain", "app", "web"},
    "runtime": {"domain", "app", "adapters", "web", "runtime"},
}


def _load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def collect_routes():
    """AST 解析 server.py + mihomo_pool/**：返回 (唯一路径集合, {method: set(paths)})。"""
    trees = []
    for path in [SERVER] + _future_package_files():
        with open(path, encoding="utf-8") as fh:
            trees.append(ast.parse(fh.read(), filename=path))

    def paths_in(func_names):
        found = set()
        for tree in trees:
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if node.name not in func_names:
                    continue
                for sub in ast.walk(node):
                    if not isinstance(sub, ast.Compare):
                        continue
                    if not (isinstance(sub.left, ast.Name) and sub.left.id == "path"):
                        continue
                    for comp in sub.comparators:
                        if (isinstance(comp, ast.Constant)
                                and isinstance(comp.value, str)
                                and re.fullmatch(r"/api/v1/[A-Za-z0-9/_-]+",
                                                 comp.value)):
                            found.add(comp.value)
        return found

    get_paths = paths_in({"do_GET", "_route_get"})
    post_paths = paths_in({"do_POST", "_route_post"})
    return get_paths | post_paths, {"GET": get_paths, "POST": post_paths}


def _fmt_diff(expected, actual):
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    parts = []
    if missing:
        parts.append("缺少: %s" % ", ".join(missing))
    if extra:
        parts.append("多出: %s" % ", ".join(extra))
    return "；".join(parts)


def _production_python_files():
    files = []
    for name in sorted(os.listdir(ROOT)):
        if name.endswith(".py") and os.path.isfile(os.path.join(ROOT, name)):
            files.append(os.path.join(ROOT, name))
    pkg = os.path.join(ROOT, "mihomo_pool")
    if os.path.isdir(pkg):
        for dirpath, _dirs, names in os.walk(pkg):
            for name in sorted(names):
                if name.endswith(".py"):
                    files.append(os.path.join(dirpath, name))
    return files


def _code_filename_constants():
    found = set()
    for path in _production_python_files():
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=path)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and STATE_NAME_RE.match(node.value)):
                found.add(node.value)
    return found


def _future_package_files():
    pkg = os.path.join(ROOT, "mihomo_pool")
    if not os.path.isdir(pkg):
        return []
    out = []
    for dirpath, dirs, names in os.walk(pkg):
        dirs.sort()
        for name in sorted(names):
            if name.endswith(".py"):
                out.append(os.path.join(dirpath, name))
    return out


def _tree_snapshot(root):
    if not os.path.isdir(root):
        return {}
    out = {}
    for dirpath, dirs, names in os.walk(root):
        dirs.sort()
        for name in sorted(names):
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full)
                out[os.path.relpath(full, root)] = (st.st_size, st.st_mtime_ns)
            except OSError:
                out[os.path.relpath(full, root)] = None
    return out


def _dotted_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        return "%s.%s" % (base, node.attr) if base else node.attr
    return ""


def _is_pure_expr(node):
    if isinstance(node, (ast.Constant, ast.Name)):
        return True
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_pure_expr(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all((k is None or _is_pure_expr(k)) and _is_pure_expr(v)
                   for k, v in zip(node.keys, node.values))
    if isinstance(node, ast.BinOp):
        return _is_pure_expr(node.left) and _is_pure_expr(node.right)
    if isinstance(node, ast.UnaryOp):
        return _is_pure_expr(node.operand)
    if isinstance(node, ast.BoolOp):
        return all(_is_pure_expr(v) for v in node.values)
    if isinstance(node, ast.Compare):
        return _is_pure_expr(node.left) and all(
            _is_pure_expr(c) for c in node.comparators)
    if isinstance(node, ast.Subscript):
        return _is_pure_expr(node.value) and _is_pure_expr(node.slice)
    if isinstance(node, ast.Call):
        name = _dotted_name(node.func)
        if name in PURE_CALLS or name in PURE_ATTR_CALLS:
            return all(_is_pure_expr(a) for a in node.args) and all(
                _is_pure_expr(kw.value) for kw in node.keywords)
        return False
    return False


def _is_docstring_stmt(stmt):
    return (isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str))


def _module_level_side_effects(tree):
    """返回在 import 时会执行的模块级可疑语句行号列表。"""
    bad = []

    def check_stmts(stmts, scope):
        for stmt in stmts:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if isinstance(stmt, ast.ClassDef):
                check_stmts(stmt.body, "class")
                continue
            if _is_docstring_stmt(stmt):
                continue
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                values = []
                if isinstance(stmt, ast.Assign):
                    values = [stmt.value]
                elif stmt.value is not None:
                    values = [stmt.value]
                for value in values:
                    if not _is_pure_expr(value):
                        bad.append((stmt.lineno, ast.dump(value)[:120]))
                continue
            if isinstance(stmt, ast.If):
                test_name = _dotted_name(stmt.test)
                if "TYPE_CHECKING" in test_name or "version_info" in test_name:
                    check_stmts(stmt.body, scope)
                    check_stmts(stmt.orelse, scope)
                    continue
                bad.append((stmt.lineno, "top-level if"))
                continue
            if isinstance(stmt, ast.Try):
                check_stmts(stmt.body, scope)
                check_stmts(stmt.orelse, scope)
                check_stmts(stmt.finalbody, scope)
                for handler in stmt.handlers:
                    check_stmts(handler.body, scope)
                continue
            bad.append((stmt.lineno, type(stmt).__name__))

    check_stmts(tree.body, "module")
    return bad


class TestRouteManifestGuard(unittest.TestCase):
    def test_route_counts_are_frozen(self):
        all_paths, by_method = collect_routes()
        get_paths = by_method["GET"]
        post_paths = by_method["POST"]
        self.assertEqual(35, len(all_paths),
                         "唯一 /api/v1 路径数变了：%s" % ", ".join(sorted(all_paths)))
        self.assertEqual(36, len(get_paths) + len(post_paths),
                         "method+path 数变了：GET=%d POST=%d" % (len(get_paths), len(post_paths)))
        self.assertEqual(13, len(get_paths),
                         "GET 路由数变了：%s" % ", ".join(sorted(get_paths)))
        self.assertEqual(23, len(post_paths),
                         "POST 路由数变了：%s" % ", ".join(sorted(post_paths)))
        self.assertEqual({"/api/v1/settings"}, get_paths & post_paths,
                         "共用路径应只有 /api/v1/settings")

    def test_route_list_matches_snapshot_and_fails_with_endpoint_name(self):
        _all_paths, by_method = collect_routes()
        actual = {"%s %s" % (method, path)
                  for method, paths in by_method.items() for path in paths}
        snap = _load_json(CONTRACT_SNAPSHOT)
        expected = set(snap["routes"].keys())
        if actual != expected:
            self.fail("server.py 路由与 M0-2 契约快照不一致（新增/删除路由需显式更新 "
                      "tests/fixtures/api_contract_snapshot.json）：%s"
                      % _fmt_diff(expected, actual))

    def test_route_list_matches_api_contract_doc(self):
        _all_paths, by_method = collect_routes()
        actual = {"%s %s" % (method, path)
                  for method, paths in by_method.items() for path in paths}
        with open(API_DOC, encoding="utf-8") as fh:
            doc = fh.read()
        section = doc.split("## 3.", 1)[1].split("## 4.", 1)[0]
        documented = {
            "%s %s" % (m.group(1), m.group(2))
            for m in re.finditer(r"`(GET|POST) (/api/v1/[A-Za-z0-9/_-]+)`", section)
        }
        if actual != documented:
            self.fail("server.py 路由与 docs/API_CONTRACT.md §3 不一致：%s"
                      % _fmt_diff(documented, actual))


class TestStateFileManifestGuard(unittest.TestCase):
    def test_code_filename_constants_match_snapshot(self):
        snap = _load_json(ARCH_SNAPSHOT)
        expected = set(snap["code_filename_constants"])
        actual = _code_filename_constants()
        if actual != expected:
            extra = sorted(actual - expected)
            missing = sorted(expected - actual)
            parts = []
            if extra:
                parts.append("代码里新增了文件名常量: %s（若为状态/内容/派生/遗留文件，"
                             "请同步更新 docs/STATE_MIGRATION_MATRIX.md 与此快照）"
                             % ", ".join(extra))
            if missing:
                parts.append("快照里的状态文件名常量已不在代码中: %s（若已迁移/删除，"
                             "请同步更新矩阵与此快照）" % ", ".join(missing))
            self.fail("；".join(parts))

    def test_required_code_state_names_present(self):
        snap = _load_json(ARCH_SNAPSHOT)
        actual = _code_filename_constants()
        missing = sorted(set(snap["required_code_state_names"]) - actual)
        self.assertEqual([], missing,
                         "这些旧状态/内容/派生文件名不再出现在生产代码常量里：%s"
                         % ", ".join(missing))

    def test_matrix_doc_mentions_all_required_names(self):
        snap = _load_json(ARCH_SNAPSHOT)
        with open(MATRIX_DOC, encoding="utf-8") as fh:
            doc = fh.read()
        missing = [name for name in snap["matrix_required_names"]
                   if name not in doc]
        self.assertEqual([], missing,
                         "docs/STATE_MIGRATION_MATRIX.md 缺少这些文件名：%s"
                         % ", ".join(missing))

    def test_sources_schedule_fields_are_documented_and_code_backed(self):
        snap = _load_json(ARCH_SNAPSHOT)
        fields = snap.get("sources_json_schedule_fields")
        self.assertIsInstance(fields, list)
        self.assertEqual(
            {"cron", "next_run", "last_attempt", "last_run",
             "last_status", "last_error", "last_diff"},
            set(fields),
            "configs/sources.json 的 item 209 调度字段快照被改动")
        with open(MATRIX_DOC, encoding="utf-8") as fh:
            doc = fh.read()
        with open(os.path.join(ROOT, "mihomo_mgr.py"), encoding="utf-8") as fh:
            code = fh.read()
        for field in fields:
            self.assertIn(field, doc,
                          "STATE_MIGRATION_MATRIX 未记录 sources.json 字段 %s" % field)
            self.assertIn('"%s"' % field, code,
                          "mihomo_mgr.py 代码里找不到 sources.json 字段 %s" % field)

    def test_planned_m2_files_are_documented_not_required_on_disk(self):
        snap = _load_json(ARCH_SNAPSHOT)
        with open(MATRIX_DOC, encoding="utf-8") as fh:
            doc = fh.read()
        for name in snap["planned_m2_files"]:
            self.assertIn(name, doc, "M2 计划文件未进矩阵: %s" % name)
            self.assertIn(name, snap["matrix_required_names"],
                          "M2 计划文件未进矩阵守卫快照: %s" % name)
        # 守卫本身不依赖本机 runtime 文件存在：只查名字/常量/文档。

    def test_old_file_baseline_recorded_without_freezing_limit(self):
        snap = _load_json(ARCH_SNAPSHOT)
        base = snap["old_file_baseline"]
        self.assertGreater(base["mihomo_mgr_py_lines"], 1000)
        self.assertGreater(base["server_py_lines"], 0)
        self.assertGreater(base["index_html_lines"], 0)
        # 旧文件不在未来包的规模预算扫描范围内（预算只对新包生效）。
        pkg_files = _future_package_files()
        for path in pkg_files:
            self.assertNotEqual("mihomo_mgr.py", os.path.basename(path))


class TestPipelineGateGuard(unittest.TestCase):
    def _conf_fields(self):
        fields = {}
        with open(PIPELINE, encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, _, value = stripped.partition("=")
                fields[key.strip()] = value.strip()
        return fields

    def test_gate_is_still_three_commands_and_not_relaxed(self):
        fields = self._conf_fields()
        gate = fields.get("gate", "")
        expected = [
            ".venv/bin/python tests/run_all.py",
            "node tools/ui-audit.mjs",
            "node tools/contrast-check.mjs",
        ]
        commands = [part.strip() for part in gate.split("&&")]
        self.assertEqual(expected, commands,
                         "pipeline.conf 的 gate 被改动/放宽了：%r" % gate)
        for bad in ("||", "|| true", "exit 0", "; true", " ; "):
            self.assertNotIn(bad, gate, "gate 里出现放宽写法 %r" % bad)
        self.assertIn("gate_base", fields, "pipeline.conf 缺 gate_base 判据说明")
        self.assertIn("exit 0", fields["gate_base"])
        for rel in ("tools/ui-audit.mjs", "tools/contrast-check.mjs",
                    "tests/run_all.py"):
            self.assertTrue(os.path.isfile(os.path.join(ROOT, rel)),
                            "gate 命令引用的文件不存在: %s" % rel)

    def test_run_all_still_fails_on_skip_and_loads_original_suites(self):
        with open(RUN_ALL, encoding="utf-8") as fh:
            src = fh.read()
        tree = ast.parse(src)
        self.assertIn("MPOOL_ALLOW_SKIP", src)
        self.assertIn("if skipped:", src)
        self.assertRegex(src, r"sys\.exit\(1 if failed else 0\)")
        # 原 11 个模块一个不能少，且仍由 modules 列表顺序加载。
        modules = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "modules":
                        if isinstance(node.value, (ast.List, ast.Tuple)):
                            modules = [e.value for e in node.value.elts
                                       if isinstance(e, ast.Constant)]
        self.assertIsNotNone(modules, "tests/run_all.py 找不到 modules 列表")
        for name in ("test_mgr", "test_api", "test_import_convert",
                     "test_controller", "test_systemd", "test_docs", "test_env",
                     "test_docker", "test_panel_js", "test_listeners_watch",
                     "test_portpool"):
            self.assertIn(name, modules, "原测试模块被删: %s" % name)
        self.assertIn("test_contract", modules, "M0-2 契约测试未接入 run_all")
        self.assertIn("test_architecture", modules, "M0-2 架构测试未接入 run_all")
        # skipped 分支里必须调用 sys.exit(1)（不能把 SKIP 改成通过）。
        skip_exit = False
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and isinstance(node.test, ast.Name) \
                    and node.test.id == "skipped":
                for sub in ast.walk(node):
                    if (isinstance(sub, ast.Call)
                            and _dotted_name(sub.func) == "sys.exit"
                            and sub.args
                            and isinstance(sub.args[0], ast.Constant)
                            and sub.args[0].value == 1):
                        skip_exit = True
        self.assertTrue(skip_exit, "run_all.py 的 SKIP 分支不再 sys.exit(1)")


class TestFuturePackageArchitectureSkeleton(unittest.TestCase):
    """未来 mihomo_pool/ 包一出现就生效；当前不存在时通过（不使用 skip）。"""

    def setUp(self):
        self.snap = _load_json(ARCH_SNAPSHOT)
        self.pkg = os.path.join(ROOT, "mihomo_pool")
        self.pkg_files = _future_package_files()

    def test_package_presence_is_explicit(self):
        if not os.path.exists(self.pkg):
            # 明确断言点：当前包尚不存在；测试通过但 M1 包一出现上面的守卫立即生效。
            self.assertFalse(self.pkg_files,
                             "mihomo_pool/ 不存在时不该扫到任何模块")
            return
        self.assertTrue(os.path.isdir(self.pkg),
                        "mihomo_pool 已存在但不是目录")
        self.assertTrue(self.pkg_files,
                        "mihomo_pool/ 包已出现但没有 .py 模块")
        self.assertTrue(os.path.isfile(os.path.join(self.pkg, "__init__.py")),
                        "mihomo_pool/ 缺 __init__.py")

    def test_scale_budget_modules_and_functions(self):
        if not self.pkg_files:
            return
        exceptions = self.snap.get("scale_exceptions", {})
        for path in self.pkg_files:
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            lines = len(src.splitlines())
            if lines > 1000 and rel not in exceptions:
                self.fail("模块 %s 超过 1000 行预算（%d 行）；拆模块或登记例外"
                          % (rel, lines))
            tree = ast.parse(src, filename=path)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    span = node.end_lineno - node.lineno + 1
                    key = "%s:%s" % (rel, node.name)
                    if span > 80 and key not in exceptions:
                        self.fail("函数 %s 超过 80 行预算（%d 行）；拆分或登记例外"
                                  % (key, span))

    def test_dependency_direction(self):
        if not self.pkg_files:
            return
        for path in self.pkg_files:
            rel = os.path.relpath(path, self.pkg).replace(os.sep, "/")
            if "/" not in rel:
                # 包根 __init__.py 等顶层文件不属于某一层。
                continue
            layer = rel.split("/", 1)[0]
            if layer not in LAYER_ALLOWED_INTERNAL:
                self.fail("未知分层目录 %s（%s）；目标分层为 domain/app/adapters/web/runtime"
                          % (layer, rel))
            allowed = LAYER_ALLOWED_INTERNAL[layer]
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                targets = []
                relative = isinstance(node, ast.ImportFrom) and node.level > 0
                if isinstance(node, ast.Import):
                    targets = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        targets = [node.module]
                    elif relative:
                        targets = [node.module or ""]
                for target in targets:
                    if not target:
                        continue
                    parts = target.split(".")
                    if parts[0] == "mihomo_pool":
                        if len(parts) < 2:
                            self.fail("%s 不能直接从包根 import 内部层：%s"
                                      % (rel, target))
                        dest = parts[1]
                    elif relative:
                        # 相对 import 解析到所在包的子级；通常是同层/下层。
                        dest = parts[0] if parts[0] else layer
                    else:
                        continue
                    if dest in LAYER_ALLOWED_INTERNAL and dest not in allowed:
                        self.fail("%s（%s 层）不能依赖 %s 层：%s"
                                  % (rel, layer, dest, target))

    def test_domain_has_no_io_env_or_direct_clock(self):
        if not self.pkg_files:
            return
        domain_dir = os.path.join(self.pkg, "domain")
        if not os.path.isdir(domain_dir):
            return
        for path in self.pkg_files:
            if not os.path.abspath(path).startswith(os.path.abspath(domain_dir) + os.sep):
                continue
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        self.assertNotIn(root, FORBIDDEN_DOMAIN_IMPORTS,
                                         "%s domain 层不得 import %s" % (rel, alias.name))
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    root = mod.split(".")[0]
                    self.assertNotIn(root, FORBIDDEN_DOMAIN_IMPORTS,
                                     "%s domain 层不得 from %s import" % (rel, mod or "."))
                    if mod.startswith("mihomo_pool.") and mod.split(".")[1] != "domain":
                        self.fail("%s domain 层不得反向依赖 %s" % (rel, mod))
                elif isinstance(node, ast.Call):
                    name = _dotted_name(node.func)
                    self.assertNotIn(name, FORBIDDEN_DOMAIN_CALLS,
                                     "%s domain 层不得直接调用 %s（I/O/环境/时钟要注入）"
                                     % (rel, name))
                elif isinstance(node, ast.Attribute) and node.attr == "environ":
                    self.fail("%s domain 层不得读取 os.environ" % rel)

    def test_import_has_no_module_level_side_effects(self):
        if not self.pkg_files:
            return
        for path in self.pkg_files:
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            bad = _module_level_side_effects(tree)
            if bad:
                self.fail("%s 存在模块级副作用/单例（import 会执行）：%r"
                          % (rel, bad[:5]))

    def test_import_all_modules_creates_no_threads_or_runtime_writes(self):
        """包存在时真在子进程 import 全部模块：不新建线程、不改 runtime/configs。"""
        if not self.pkg_files:
            return
        modules = []
        for path in self.pkg_files:
            rel = os.path.relpath(path, self.pkg).replace(os.sep, "/")
            if rel.endswith("/__init__.py"):
                rel = rel[:-len("/__init__.py")]
            elif rel == "__init__.py":
                rel = ""
            elif rel.endswith(".py"):
                rel = rel[:-3]
            name = "mihomo_pool" + ("." + rel.replace("/", ".") if rel else "")
            modules.append(name)
        before_runtime = _tree_snapshot(os.path.join(ROOT, "runtime"))
        before_configs = _tree_snapshot(os.path.join(ROOT, "configs"))
        code = (
            "import importlib, sys, threading\n"
            "sys.path.insert(0, %r)\n"
            "for name in %r:\n"
            "    importlib.import_module(name)\n"
            "assert len(threading.enumerate()) == 1, threading.enumerate()\n"
        ) % (ROOT, modules)
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        with tempfile.TemporaryDirectory() as workdir:
            proc = subprocess.run(
                [sys.executable, "-c", code], cwd=workdir, env=env,
                capture_output=True, text=True, timeout=15)
        self.assertEqual(0, proc.returncode,
                         "import mihomo_pool 模块失败/起了线程：\n%s\n%s"
                         % (proc.stdout[-1000:], proc.stderr[-1000:]))
        self.assertEqual(before_runtime,
                         _tree_snapshot(os.path.join(ROOT, "runtime")),
                         "import mihomo_pool 改写了 runtime/")
        self.assertEqual(before_configs,
                         _tree_snapshot(os.path.join(ROOT, "configs")),
                         "import mihomo_pool 改写了 configs/")


if __name__ == "__main__":
    unittest.main(verbosity=1)
