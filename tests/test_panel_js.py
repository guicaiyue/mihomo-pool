"""面板内联脚本的语法门禁。

2026-12-12 的教训：`await` 写进非 async 的点击委托里，整块 `<script>` 解析失败，
面板所有交互（包括 api()）都不存在，但后端用例与 ui-audit 全绿——因为它们都不跑浏览器。
这个用例只做一件事：把 index.html 里的 `<script>` 抽出来交给 node --check。
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestPanelScript(unittest.TestCase):
    def test_inline_scripts_parse(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过内联脚本语法检查")
        html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        blocks = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(blocks), 2)
        for i, body in enumerate(blocks):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
                fh.write(body)
                path = fh.name
            try:
                proc = subprocess.run([node, "--check", path], capture_output=True, text=True)
            finally:
                os.unlink(path)
            self.assertEqual(proc.returncode, 0,
                             "index.html 第 %d 块 <script> 语法错误：\n%s" % (i + 1, proc.stderr[:800]))
