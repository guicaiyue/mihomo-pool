"""文档与代码对齐的门禁：server.py 里的每条 /api/v1 路由都要在 README 里露名字。

2026-12-11 线上教训：`/api/v1/portentries/probe` 的 docstring 声称能传 user/password，
代码里其实没有——文档说的事要能被门禁撞一下，否则只能等使用者报错。
路由速查表同理：加接口忘了写 README，下一个读文档的人（或下一轮的我）会以为它不存在。

判据刻意简单：路由字符串以完整路径出现在 README 里，且后面不再接路径字符。
这样 `import_url | import_path` 这种简写不算数——速查表就该能直接复制。
"""
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "server.py")
README = os.path.join(ROOT, "README.md")
TOOLS = os.path.join(ROOT, "tools", "baseline_stats.py")
ARCHITECTURE = os.path.join(ROOT, "docs", "ARCHITECTURE.md")
REFACTOR_DOCS = (
    "docs/ARCHITECTURE.md",
    "docs/adr/0001-state-authority.md",
    "docs/adr/0002-module-boundaries.md",
    "docs/adr/0003-command-effect-sqlite.md",
    "docs/adr/0004-migration-rollback.md",
    "docs/adr/0005-control-plane.md",
    "docs/adr/0006-frontend-esm.md",
    "docs/STATE_MIGRATION_MATRIX.md",
    "docs/API_CONTRACT.md",
    "docs/APPROVAL_MATRIX.md",
    "docs/INTELLIGENCE_DEFAULTS.md",
    "docs/TEST_PLAN.md",
    "docs/PR_PLAN.md",
)


def _production_sources():
    paths = [SERVER]
    pkg = os.path.join(ROOT, "mihomo_pool")
    if os.path.isdir(pkg):
        for dirpath, dirs, names in os.walk(pkg):
            dirs.sort()
            for name in sorted(names):
                if name.endswith(".py"):
                    paths.append(os.path.join(dirpath, name))
    return paths


def _routes():
    src = ""
    for path in _production_sources():
        with open(path, encoding="utf-8") as fh:
            src += fh.read() + "\n"
    return sorted(set(re.findall(r'"(/api/v1/[A-Za-z0-9/_-]+)"', src)))


class TestReadmeCoversRoutes(unittest.TestCase):
    def test_every_route_named_in_readme(self):
        with open(README, encoding="utf-8") as fh:
            readme = fh.read()
        missing = [r for r in _routes()
                   if not re.search(re.escape(r) + r"(?![\w/-])", readme)]
        self.assertEqual([], missing,
                         "README 里没写这些路由：%s（速查表要能直接复制，别用简写）" % ", ".join(missing))

    def test_route_scan_is_not_empty(self):
        # 正则写坏了会得到空列表，上面那条就会假绿；先钉住扫描本身有效。
        routes = _routes()
        self.assertGreater(len(routes), 15)
        self.assertIn("/api/v1/status", routes)


def _panel_source():
    """面板源码：index.html 壳 + static/js/**/*.js（M4-1 后模板/文案都在模块里）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parts = []
    with open(os.path.join(root, "index.html"), encoding="utf-8") as fh:
        parts.append(fh.read())
    js_root = os.path.join(root, "static", "js")
    for base, dirs, files in os.walk(js_root):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".js"):
                with open(os.path.join(base, name), encoding="utf-8") as fh:
                    parts.append(fh.read())
    return "\n".join(parts)


class TestZoneTableColumns(unittest.TestCase):
    """390 窄屏不许裁列：国家分区表的四列（国家/节点/阈值/端口）必须都留着。

    只做结构断言：列头是这四列、且 CSS 里没有把 zones 表某一列 display:none 的规则
    （上一轮端口表就是靠窄屏隐列才不用横滚，这张表列少，隐了列反而看不见端口）。
    """

    HEAD = "<thead><tr><th>国家</th><th>节点</th><th>阈值</th><th>端口</th></tr></thead>"

    def test_zone_table_keeps_all_four_columns(self):
        html = _panel_source()
        self.assertIn(self.HEAD, html)
        with open(os.path.join(ROOT, "static", "app.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertNotRegex(css, r"zones[^{]*\{[^}]*display:\s*none")


class TestEntryStatusBadge(unittest.TestCase):
    """390 窄屏不裁列：条目状态里的原因可能很长（chain 的「落点不可用…；via 不可用…」）。

    只做结构断言：状态列的原因徽标必须限宽省略（全文在 title 里），既不许把表撑出
    屏幕，也不许靠换行解决拥挤——本表的规矩是行高始终 44。
    """

    def test_long_skip_reason_is_clipped_not_wrapped(self):
        with open(os.path.join(ROOT, "static", "app.css"), encoding="utf-8") as fh:
            css = fh.read()
        rule = re.search(r"\.tbl \.badge\.clip\{([^}]*)\}", css)
        self.assertIsNotNone(rule, "缺 .tbl .badge.clip：长原因没有限宽")
        body = rule.group(1)
        self.assertIn("max-width:", body)
        self.assertIn("text-overflow:ellipsis", body)
        self.assertIn("white-space:nowrap", body)
        html = _panel_source()
        self.assertIn('class="badge warn clip"', html,
                      "条目状态没走限宽徽标：长原因会把表撑出屏幕")
        self.assertIn('title="\'+esc(e.skip_reason)+\'"', html,
                      "限宽徽标要带 title，否则全文看不到了")


class TestPickContractInPanelSnippet(unittest.TestCase):
    """面板「API 用法」卡片里的 curl 是照抄就能跑的，不能比后端多承诺。

    `pick` 在「这个口上不是本池内核」时会 409、不给地址（别人的服务占着时以前会
    回 200 加一个能用的地址，等于让调用方把流量交给对方）。面板那段示例是
    **教用户怎么用**的地方：只写「-> 200 + proxy_url」就是在承诺后端做不到的事。
    """

    def test_snippet_tells_the_user_pick_can_refuse(self):
        html = _panel_source()
        self.assertIn("/api/v1/pick", html)
        self.assertIn("这条会 409", html,
                      "面板的 curl 示例没提 pick 会拒绝：用户会以为任何条目都能拿到地址")
        with open(README, encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("不给 `proxy_url`", readme,
                      "README 没写 pick 会拒绝时的行为（不给地址）")


class TestRefactorDocs(unittest.TestCase):
    """M0-1（RFC v2.1）：文档基线要齐全、可发现，且基线脚本只读可复算。

    只做轻量守卫：文档存在且从 ARCHITECTURE 能点进去；markdown 相对链接都能解析；
    基线脚本退出 0 且两次输出一致。基线数字本身不写死在测试里（以当轮脚本输出为准）。
    """

    def test_required_docs_exist_and_are_indexed(self):
        with open(ARCHITECTURE, encoding="utf-8") as fh:
            architecture = fh.read()
        missing = []
        for rel in REFACTOR_DOCS:
            if not os.path.isfile(os.path.join(ROOT, rel)):
                missing.append(rel)
                continue
            if rel == "docs/ARCHITECTURE.md":
                continue
            target = rel[len("docs/"):]
            if target not in architecture and rel not in architecture:
                missing.append("%s（ARCHITECTURE 未索引）" % rel)
        self.assertEqual([], missing, "M0-1 文档缺失或未在 ARCHITECTURE 索引：%s"
                         % ", ".join(missing))

    def test_baseline_script_is_deterministic(self):
        cmd = [sys.executable, TOOLS]
        first = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, first.returncode, first.stderr)
        second = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, second.returncode, second.stderr)
        self.assertEqual(first.stdout, second.stdout, "基线脚本输出不确定")
        for label in ("lines:", "unique /api/v1 paths:", "method+path:",
                      "total def test_:", "modules:"):
            self.assertIn(label, first.stdout)

    def test_markdown_relative_links_resolve(self):
        broken = []
        for rel in REFACTOR_DOCS:
            path = os.path.join(ROOT, rel)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for link in re.findall(r"\]\(([^)\s]+)\)", text):
                if link.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target = link.split("#", 1)[0]
                if not target:
                    continue
                resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
                if not os.path.exists(resolved):
                    broken.append("%s -> %s" % (rel, link))
        self.assertEqual([], broken, "文档里有解析不到的相对链接：%s" % ", ".join(broken))


if __name__ == "__main__":
    unittest.main()
