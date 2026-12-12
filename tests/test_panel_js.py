"""面板内联脚本的门禁：语法 + 概览卡文案。

2026-12-12 的教训：`await` 写进非 async 的点击委托里，整块 `<script>` 解析失败，
面板所有交互（包括 api()）都不存在，但后端用例与 ui-audit 全绿——因为它们都不跑浏览器。
第一组用例只做一件事：把 index.html 里的 `<script>` 抽出来交给 node --check。

2026-12-13 的教训（item 51）：`--check` 只保证能解析，拦不住「文案把 measured 当可用数」
这种口径错——概览「缓存」卡把 301 个有记录的节点写成可用数，语法照样绿。
第二组用例（`TestPanelCardText`）沿用同一个 node 子进程思路，把 index.html 里
真正跑的文案函数抽出来，喂假数据断言输出。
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


def panel_function(html, name):
    """从 index.html 里按函数名抽出整段源码（圆括号/花括号配平，不做正则截断）。

    抽源码而不是重新写一份，是为了让用例断言的就是面板真正在跑的那段代码；
    函数改名/删掉时这里直接报错，用例跟着红。
    """
    found = re.search(r"\bfunction\s+%s\s*\(" % re.escape(name), html)
    if not found:
        raise AssertionError("index.html 里找不到 function %s：用例要断言面板真实源码" % name)
    start = found.start()

    def close_of(idx, opener, closer):
        depth = 0
        for j in range(idx, len(html)):
            if html[j] == opener:
                depth += 1
            elif html[j] == closer:
                depth -= 1
                if depth == 0:
                    return j
        raise AssertionError("index.html 的 function %s 括号不配平" % name)

    paren = html.index("(", found.end() - 1)
    end_paren = close_of(paren, "(", ")")
    brace = html.index("{", end_paren)
    return html[start:close_of(brace, "{", "}") + 1]


# 驱动脚本：只做断言，被测函数全部来自 index.html。
DRIVER_HEAD = """
const problems = [];
function check(ok, msg) { if (ok) { console.log('ok   ' + msg); } else { problems.push(msg); } }
// 卡片正文 = 主行 + 副行（副行在面板里是 <span class="sub">，这里按可见文字拼）。
function visible(t) { return (t.html + (t.sub ? ' ' + t.sub : '')).replace(/<[^>]*>/g, ' '); }
// 「N 可用」不带分母 = 把记录数当可用数（正是这轮修的那句话）。
function bareUsable(text, n) { return new RegExp('(?<![\\\\d/])' + n + ' 可用').test(text); }
"""

DRIVER_BODY = """
// ── 上次测速卡：{total:301, measured:64, usable:2} ──
const at = autoCardText({ts: 0, total: 301, measured: 64, usable: 2});
const atText = visible(at);
check(atText.includes('2/301 可用'), '上次测速卡 正文含「2/301 可用」 → ' + atText);
check(atText.includes('64 个测出数值'), '上次测速卡 副行含「64 个测出数值」');
check(!atText.includes('64/301 可用'), '上次测速卡 不许把 measured 当可用数（64/301 可用）');

// ── 缓存卡：{cache_usable:2, cache_measured:301, node_count:301} ──
const cache = cacheCardText({cache_usable: 2, cache_measured: 301, cache_fresh: 301, node_count: 301});
const cacheText = visible(cache);
check(cacheText.includes('2/301 可用'), '缓存卡 正文含「2/301 可用」 → ' + cacheText);
check(!bareUsable(cacheText, 301), '缓存卡 不许把 301 个有记录的节点当可用数（301 可用）');
check(/缓存/.test(cacheText), '缓存卡 文案写明是缓存口径（「缓存」落在副行，390 窄屏主行放不下）');
check(cache.html === '2/301 可用', '缓存卡 主行只放可用数（再塞限定词 390 会横向溢出） → ' + cache.html);
check(!!cache.title && cache.title.includes('可能已过期') && cache.title.includes('立即测速'),
      '缓存卡 title 写明缓存可能过期 + 点立即测速刷新 → ' + (cache.title || ''));

// ── 缓存卡：线上快照（301 个记录、64 个有数值、2 个 ≤ 门限）──
const real = cacheCardText({cache_usable: 2, cache_measured: 64, cache_fresh: 301, node_count: 301});
const realText = visible(real);
check(realText.includes('2/301 可用'), '缓存卡（线上快照）正文含「2/301 可用」 → ' + realText);
check(real.sub.includes('64 个有测速记录'), '缓存卡（线上快照）副行带 64 个有数值的记录 → ' + real.sub);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('panel card text: all checks passed');
"""


class TestPanelCardText(unittest.TestCase):
    """概览两张卡的文案：真跑 index.html 里的函数，喂假数据断言。"""

    def test_cards_do_not_confuse_measured_with_usable(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过面板文案断言")
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "cardLine", "autoCardText", "cacheCardText"))
        script = funcs + DRIVER_HEAD + DRIVER_BODY
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "面板文案断言失败：\n%s\n%s" % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_refresh_wires_the_cache_card(self):
        # 函数写对了但没人调用，是这类改动最容易漏的一步。
        # 用 assertTrue 而不是 assertIn：失败时别把整份 index.html 倒进日志。
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertTrue("renderCacheCard(s)" in html, "概览刷新要调 renderCacheCard")
        self.assertFalse("$('#c-fresh').textContent=s.cache_fresh" in html,
                         "缓存卡不许再直接写 cache_fresh（那是有记录数，不是可用数）")
