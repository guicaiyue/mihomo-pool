"""面板内联脚本的门禁：语法 + 概览卡文案。

2026-12-12 的教训：`await` 写进非 async 的点击委托里，整块 `<script>` 解析失败，
面板所有交互（包括 api()）都不存在，但后端用例与 ui-audit 全绿——因为它们都不跑浏览器。
第一组用例只做一件事：把 index.html 里的 `<script>` 抽出来交给 node --check。

2026-12-13 的教训（item 51）：`--check` 只保证能解析，拦不住「文案把 measured 当可用数」
这种口径错——概览「缓存」卡把 301 个有记录的节点写成可用数，语法照样绿。
第二组用例（`TestPanelCardText`）沿用同一个 node 子进程思路，把 index.html 里
真正跑的文案函数抽出来，喂假数据断言输出。

2026-12-13 的教训（item 52）：同一族误标还在两处——来源页把「有测速结果」的节点数
叫「存活」（线上 307 个节点测出 64 个、门限 500ms 下真可用只有 2），设置页则写
「pick 与端口条目的存活统计只认 ≤ 门限」，而 pick 早就按条目成员选、成员也不看延迟。
第三组用例（`TestSourcePageText`）把来源页行渲染与提示文案抽出来跑假数据，改回旧文案/旧列名就红。

2026-12-13（item 53）：同一族的最后一处——端口条目表把「成员还留在节点名单里的个数」
写成「当前可用/条目成员数」。第四组用例（`TestPortEntriesWording`）真跑 `entryRows`
断言成员格的可见文字与口径 title。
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


# ── item 52：来源页两列与设置页门限提示 ────────────────────────────────────────
# 只断言「不会读成可用」这类口径，不复制面板逻辑：被测函数全部来自 index.html。
SOURCE_DRIVER = DRIVER_HEAD + """
// ── 线上快照：307 个节点、64 个有测速结果、门限 500ms 下真可用 2 ──
const snap = {id: 'clash', name: 'clash', url: 'https://x/sub', node_count: 307,
  alive_count: 64, measured_count: 64, usable_count: 2,
  enabled: true, imported_at: '2026-12-12'};
const cells = sourceDelayCells(snap, 500);
const cellsText = visible({html: cells}).trim();
check(/^64\\s+2$/.test(cellsText), '两个数分开给：测出延迟 64 / 门限内可用 2 → ' + cellsText);
check(!/存活/.test(cellsText), '来源行不出现「存活」');
check(!/可用\\s*64/.test(cellsText), '不把 64 个有测速结果的节点写成「可用 64」 → ' + cellsText);
check(cells.includes('有测速结果') && cells.includes('不是「可用」'),
      '「测出延迟」列自己带 title 说明口径（有测速结果 ≠ 可用）');
check(cells.includes('500ms') && cells.includes('同一判据'),
      '「门限内可用」列 title 写明门限值与「与节点页可用列同一判据」');

// 整行渲染也要一致：节点数 307 与两个计数都在，且没有旧列名的数。
const row = visible({html: sourceRowHtml(snap, 500)});
check(row.includes('307'), '来源行带节点数 307 → ' + row);
check(/\\b64\\b/.test(row) && /\\b2\\b/.test(row), '来源行带测出延迟 64 与门限内可用 2');
check(!/存活/.test(row), '来源整行不出现「存活」');
check(!/可用\\s*64/.test(row), '来源整行不出现「可用 64」');

// 老服务端只给 alive_count（没有 usable_count）：宁可显示「—」，也不能把它挂到可用列。
const legacy = sourceDelayCells({node_count: 307, alive_count: 64}, 500);
const legacyText = visible({html: legacy}).trim();
check(/^64\\s+—$/.test(legacyText), '缺 usable_count 时可用列显示「—」 → ' + legacyText);
check(!/可用\\s*64/.test(legacyText), '缺 usable_count 时不许把 64 写成可用数');

// 来源表 hint：两列各自的口径 + 都写清不是「能不能用」的结论。
const hint = sourcesHint(500);
check(hint.includes('测出延迟') && hint.includes('门限内可用'), '来源表 hint 写清两列 → ' + hint);
check(hint.includes('500ms') && hint.includes('同一判据'), '来源表 hint 带门限值与节点页可用列的关系');
check(!/存活/.test(hint), '来源表 hint 不出现「存活」');

// ── 设置页门限提示：只写门限真正影响的三处 + 不影响的两处 ──
const mh = maxMsHint();
check(mh.includes('可用') && mh.includes('节点页「可用」列'),
      '门限提示写清「可用」判据（节点页可用列） → ' + mh);
check(mh.includes('自动链式取路') && mh.includes('链式推荐'),
      '门限提示写清自动取路与链式推荐默认目标');
check(mh.includes('端口条目') && mh.includes('不看门限'),
      '门限提示写清端口条目成员由你选的节点决定、不看门限');
check(mh.includes('有测速数值') && mh.includes('≠'),
      '门限提示写清「有测速数值」≠「可用」');
check(!/pick/.test(mh), '门限提示不再说 pick 认门限 → ' + mh);
check(!/存活统计/.test(mh), '门限提示不再说「存活统计」');
check(!/只认\\s*≤\\s*该值/.test(mh), '门限提示不再说「只认 ≤ 该值的节点」');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('panel source page text: all checks passed');
"""


# ── item 53：端口条目表的「成员」列是多少个成员还在名单里，不是「可用」 ──────────
# 两个数字（members_active / members）原本的抬头写「当前可用/条目成员数」，读者会当成
# 「3 个成员里 2 个能用」；而接口的 alive（成员里有测速数值的个数）跟门限内可用又是另外
# 两回事。用例断言面板真跑的那段渲染，改回旧话术或删掉口径 title 都要红。
ENTRY_ROWS_DRIVER = DRIVER_HEAD + """
const rows = entryRows([{port: 20001, name: 'random3', mode: 'random', enabled: true,
  listener_ok: true, skip_reason: '', state: '', state_label: '', warn_reason: '',
  members: ['A', 'B', 'C'], members_active: ['A', 'B'], dropped_members: ['C'], note: ''}], false, '');
const text = rows.replace(/<[^>]*>/g, ' ');
check(/2\\/3/.test(text), '成员列仍给「生效成员/条目成员」两个数（2/3） → ' + text.trim());
check(!/当前可用/.test(text), '条目表不许把成员数叫「当前可用」 → ' + text.trim());
check(!/可用/.test(rows.replace(/<[^>]*title="[^"]*"[^>]*>/g, '')),
      '成员格的可见文字里不出现「可用」（口径只进 title）');
check(/title="[^"]*生效成员[^"]*"/.test(rows), '成员格 title 写明「生效成员」口径 → ' + rows);
check(/不是「可用性」/.test(rows), '成员格 title 明写不是「可用性」 → ' + rows);
check(/dropped_members/.test(rows), '成员格 title 说清被删掉的节点记在 dropped_members');

// 停用的条目也要带同样的口径（别只在启用的那条上写 title）。
const off = entryRows([{port: 20002, name: 's', mode: 'sticky', enabled: false,
  listener_ok: false, skip_reason: '', state: '', members: ['A'], members_active: [], note: ''}], false, '');
check(/title="[^"]*生效成员[^"]*"/.test(off), '停用条目的成员格也带口径 title → ' + off);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('entry rows wording: all checks passed');
"""


class TestPortEntriesWording(unittest.TestCase):
    """条目表「成员」列的口径：真跑 entryRows，喂假条目断言（item 53）。"""

    def _index(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as fh:
            return fh.read()

    def test_entry_rows_call_members_what_they_are(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过条目表文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "modeText", "entryState", "entryRows"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + ENTRY_ROWS_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "条目表文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_hint_does_not_say_current_usable(self):
        # 静态断言：hint 是直接拼进 _.textContent 的字符串，改回旧话术必须红。
        html = self._index()
        self.assertFalse("当前可用/条目成员数" in html,
                         '条目表 hint 不许再把成员列叫「当前可用/条目成员数」')
        self.assertTrue("生效成员数/条目成员数" in html,
                        "条目表 hint 要写「生效成员数/条目成员数」")
        self.assertTrue("不是「可用性」" in html,
                        "条目表 hint 要明写成员数不是可用性")


class TestSourcePageText(unittest.TestCase):
    """来源页两列的文案与设置页门限提示：真跑 index.html 里的函数，喂假数据断言。"""

    def _index(self):
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as fh:
            return fh.read()

    def test_source_columns_and_threshold_hint(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过来源页文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "maxMsHint", "sourceDelayCells",
                                       "sourceRowHtml", "sourcesHint"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + SOURCE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "来源页/门限文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_sources_table_header_names_the_two_counts(self):
        # 列头在静态 HTML 里，用例直读：改回「存活」直接红。
        html = self._index()
        head = re.search(r"<thead><tr>(?:(?!</tr>).)*?测出延迟.*?</tr></thead>", html, re.S)
        self.assertIsNotNone(head, "来源表表头找不到「测出延迟」列")
        # <thead> 自己也以 <th 开头，所以只从 <tr> 之后开始扫 <th>，别把 <thead> 当列头。
        row = re.search(r"<tr>(.*?)</tr>", head.group(0), re.S).group(1)
        ths = re.findall(r"<th[^>]*>(.*?)</th>", row, re.S)
        self.assertEqual(["来源", "节点", "测出延迟", "门限内可用", "订阅地址", ""], ths,
                         "来源表列头 = 来源/节点/测出延迟/门限内可用/订阅地址/动作")
        self.assertNotIn("存活", head.group(0), "来源表列头不许再出现「存活」")
        # 列头六列，空态与错误行的 colspan 必须一起改（少一格表格会错位）。
        self.assertIn('id="src-list"><tr><td colspan="6"', html)
        self.assertNotIn('<th>存活</th>', html)

    def test_panel_wires_the_new_texts(self):
        # 函数写对了但没人调用是这类改动最容易漏的一步。
        html = self._index()
        self.assertIn("$('#s-max-hint').textContent=maxMsHint()", html,
                      "刷新设置页时要渲染门限提示")
        self.assertIn("hint.textContent=sourcesHint(maxMs)", html,
                      "来源列表加载时要渲染两列口径的 hint")
        self.assertIn("list.map(s=>sourceRowHtml(s,maxMs))", html,
                      "来源行必须由 sourceRowHtml 渲染（别把两列口径抄回内联模板）")
        # 旧文案留着就算上了新函数也白搭。
        self.assertNotIn("只认 ≤ 该值的节点", html)
        self.assertNotIn("pick 与存活统计都会避开超时节点", html)
