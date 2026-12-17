#!/usr/bin/env python3
"""M0-1 只读基线复算脚本（零依赖、确定性输出）。

从当前 checkout 的源码/AST 复算 RFC v2.1 里用到的基线数字：

- ``mihomo_mgr.py``：总行数、``Pool`` 方法数、模块级函数数、>=100 行的 ``Pool`` 方法数
- ``server.py``：总行数、``/api/v1`` 唯一路径数、GET/POST method+path 数
- ``index.html``：总行数、``<script>`` 标签数、内联 ``on*=`` 属性数
- ``tests/test_*.py``：各文件 ``def test_`` 数（含缩进的方法）与总数
- ``tests/run_all.py``：顺序加载的测试模块数

脚本只读，不写任何文件，不联网。同一个 checkout 上重复运行输出逐字节一致。
用法：``python3 tools/baseline_stats.py``
"""
import ast
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def _line_count(text):
    return len(text.splitlines())


def _mgr_stats():
    src = _read("mihomo_mgr.py")
    tree = ast.parse(src)
    pool_methods = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Pool":
            pool_methods = [
                n for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
    module_funcs = [
        n for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    long_methods = [
        n.name for n in pool_methods if (n.end_lineno - n.lineno + 1) >= 100
    ]
    return {
        "lines": _line_count(src),
        "pool_methods": len(pool_methods),
        "module_functions": len(module_funcs),
        "long_pool_methods": len(long_methods),
    }


def _route_sets():
    """按 handler 里的 ``path == "..."`` 判断把 /api/v1 路由分到 GET / POST。"""
    paths = [os.path.join(ROOT, "server.py")]
    pkg = os.path.join(ROOT, "mihomo_pool")
    if os.path.isdir(pkg):
        for dirpath, dirs, names in os.walk(pkg):
            dirs.sort()
            for name in sorted(names):
                if name.endswith(".py"):
                    paths.append(os.path.join(dirpath, name))
    src = ""
    trees = []
    for path in paths:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        src += text + "\n"
        trees.append(ast.parse(text, filename=path))
    all_paths = sorted(set(re.findall(r'"(/api/v1/[A-Za-z0-9/_-]+)"', src)))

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
                    left_is_path = isinstance(sub.left, ast.Name) and sub.left.id == "path"
                    if not left_is_path:
                        continue
                    for comp in sub.comparators:
                        if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                            if re.fullmatch(r"/api/v1/[A-Za-z0-9/_-]+", comp.value):
                                found.add(comp.value)
        return found

    get_paths = paths_in({"do_GET", "_route_get"})
    post_paths = paths_in({"do_POST", "_route_post"})
    return all_paths, get_paths, post_paths


def _server_stats():
    src = _read("server.py")
    all_paths, get_paths, post_paths = _route_sets()
    return {
        "lines": _line_count(src),
        "paths": len(all_paths),
        "get": len(get_paths),
        "post": len(post_paths),
        "method_paths": len(get_paths) + len(post_paths),
        "shared_paths": sorted(get_paths & post_paths),
    }


def _index_stats():
    src = _read("index.html")
    return {
        "lines": _line_count(src),
        "scripts": len(re.findall(r"<script\b", src)),
        "inline_on": len(re.findall(r"\bon[a-z]+\s*=", src)),
    }


def _test_stats():
    counts = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "tests", "test_*.py"))):
        name = os.path.basename(path)
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        counts[name] = len(re.findall(r"^\s*def test_", src, re.M))
    return counts, sum(counts.values())


def _run_all_modules():
    src = _read("tests/run_all.py")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "modules":
                    if isinstance(node.value, (ast.List, ast.Tuple)):
                        return [elt.value for elt in node.value.elts
                                if isinstance(elt, ast.Constant)]
    return []


def main():
    mgr = _mgr_stats()
    srv = _server_stats()
    idx = _index_stats()
    counts, total = _test_stats()
    modules = _run_all_modules()
    out = []
    out.append("[mihomo_mgr.py]")
    out.append("lines: %d" % mgr["lines"])
    out.append("Pool methods: %d" % mgr["pool_methods"])
    out.append("module functions: %d" % mgr["module_functions"])
    out.append("Pool methods >=100 lines: %d" % mgr["long_pool_methods"])
    out.append("[server.py]")
    out.append("lines: %d" % srv["lines"])
    out.append("unique /api/v1 paths: %d" % srv["paths"])
    out.append("GET /api/v1 paths: %d" % srv["get"])
    out.append("POST /api/v1 paths: %d" % srv["post"])
    out.append("method+path: %d" % srv["method_paths"])
    out.append("shared paths: %s" % ", ".join(srv["shared_paths"]))
    out.append("[index.html]")
    out.append("lines: %d" % idx["lines"])
    out.append("<script> tags: %d" % idx["scripts"])
    out.append("inline on*= attributes: %d" % idx["inline_on"])
    out.append("[tests]")
    for name in sorted(counts):
        out.append("%s: %d" % (name, counts[name]))
    out.append("total def test_: %d" % total)
    out.append("[tests/run_all.py]")
    out.append("modules: %d" % len(modules))
    out.append("module list: %s" % ", ".join(modules))
    sys.stdout.write("\n".join(out) + "\n")


if __name__ == "__main__":
    main()
