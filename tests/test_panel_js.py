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

2026-12-13（item 59）：国家分区表把「没在跑」的三种原因写成同一句「阈值内没有可用
节点」——关闭开关时 `zones_view` 照样按阈值算出 members/total（只是预算，不建条目），
开关开着但还没同步出条目时阈值内也有节点。第五组用例（`TestZoneRowsWording`）真跑
`zoneRows` 按状态断言 title/行内标记，改回旧话术就红。

2026-12-13（item 84）：上一组删掉的是「可用性判据的第二实现」，「延迟」那一列的绿/红
是同一条规则的第三份实现（`delay_ms<=max`），而且它会在同一行上和服务端打脸——合并行里
最快那个别名已停用时，`delay_ms` 是那个停用别名的旧数、`available` 却要求组里有未停用
且达标的行。本节新增两件：延迟格只照抄 `availability`（`delayCellHtml`），以及一条
「拿服务端真产生的行喂面板真在跑的两个渲染函数、断言同一行不自相矛盾」的跨语言用例。

2026-12-13（item 82）：前几组的判据都在本文件里，而两个真正「跑整页渲染」的脚本
（`tools/panel-*-smoke.mjs`）头注释写着「不属于 gate，交付时手动跑」——手动跑到不了
每一轮，面板改坏了它们红着也能合进 master。最后那组用例（`TestPanelSmokeScripts`）
把两个脚本以子进程真跑，退出码非 0 即红；缺 node 是失败而不是 SKIP（没验 ≠ 通过）。
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def panel_source():
    """面板全部源码：index.html 壳 + static/js/**/*.js（模板与逻辑都在模块里）。

    旧用例从 index.html 抽函数/片段；M4-1 后这些搬进 static/js，所以统一读这份
    合并源码，断言强度不降（找不到函数/片段照样红）。
    """
    return _panel_source()


_PANEL_SOURCE_CACHE = {}


def _panel_source():
    if "v" in _PANEL_SOURCE_CACHE:
        return _PANEL_SOURCE_CACHE["v"]
    parts = [open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()]
    js_root = os.path.join(ROOT, "static", "js")
    for base, dirs, files in os.walk(js_root):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".js"):
                with open(os.path.join(base, name), encoding="utf-8") as fh:
                    parts.append(fh.read())
    _PANEL_SOURCE_CACHE["v"] = "\n".join(parts)
    return _PANEL_SOURCE_CACHE["v"]


class TestPanelScript(unittest.TestCase):
    """M4-1：index.html 壳 + static/js 原生 ESM 的静态合同（语法/依赖图/无内联处理器）。"""

    def _js_files(self):
        js_root = os.path.join(ROOT, "static", "js")
        out = []
        for base, dirs, files in os.walk(js_root):
            dirs.sort()
            for name in sorted(files):
                if name.endswith(".js"):
                    out.append(os.path.join(base, name))
        return out

    def test_inline_scripts_parse(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过内联脚本语法检查")
        shell = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        blocks = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", shell, re.S)
        # 业务脚本全搬进模块后，壳里只剩头部主题 bootstrap 这一小段 classic 内联脚本。
        inline = [b for b in blocks if b.strip()]
        self.assertEqual(len(inline), 1, "index.html 只该保留主题 bootstrap 一段内联脚本")
        self.assertIn("mpool_scheme", inline[0], "主题 bootstrap 不见了（首帧会闪亮色）")
        self.assertIn("data-scheme", inline[0], "主题 bootstrap 没先落 data-scheme")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(inline[0])
            path = fh.name
        try:
            proc = subprocess.run([node, "--check", path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "index.html 内联主题脚本语法错误：\n%s" % proc.stderr[:800])

    def test_esm_modules_parse_and_graph_is_relative(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过 ESM 语法检查")
        files = self._js_files()
        self.assertGreaterEqual(len(files), 18, "static/js 下的 ESM 模块数量明显偏少")
        pkg_path = os.path.join(ROOT, "static", "js", "package.json")
        with open(pkg_path, encoding="utf-8") as fh:
            pkg = json.load(fh)
        self.assertEqual(pkg.get("type"), "module", "static/js/package.json 要声明 type: module")
        self.assertTrue(pkg.get("private"), "static/js/package.json 应为 private 零依赖")
        root_pkg = os.path.join(ROOT, "package.json")
        if os.path.exists(root_pkg):
            with open(root_pkg, encoding="utf-8") as fh:
                self.assertNotEqual(json.load(fh).get("type"), "module",
                                    "根目录不能加 type: module（会影响 classic 的 land.js/globe.js）")
        imports = {}
        for path in files:
            proc = subprocess.run([node, "--check", path], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0,
                             "ESM 语法错误 %s：\n%s" % (os.path.relpath(path, ROOT), proc.stderr[:800]))
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            found = re.findall(r"""^\s*(?:import|export)\s[^\n]*?from\s+['"]([^'"]+)['"]""", src, re.M)
            found += re.findall(r"""^\s*import\s+['"]([^'"]+)['"]""", src, re.M)
            specs = []
            for spec in found:
                self.assertTrue(spec.startswith("./") or spec.startswith("../"),
                                "%s 有裸/外网模块引用：%s" % (os.path.relpath(path, ROOT), spec))
                target = os.path.normpath(os.path.join(os.path.dirname(path), spec))
                self.assertTrue(target.endswith(".js") and os.path.isfile(target),
                                "%s 的 import %s 指不到实际文件" % (os.path.relpath(path, ROOT), spec))
                specs.append(target)
            imports[os.path.normpath(path)] = specs
        main_path = os.path.normpath(os.path.join(ROOT, "static", "js", "main.js"))
        seen = {main_path}
        todo = [main_path]
        while todo:
            cur = todo.pop()
            for nxt in imports.get(cur, []):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        self.assertEqual(seen, set(imports), "有模块没被 main.js 的 import 图引用到（孤儿模块）")

    def test_shell_and_modules_have_no_inline_handlers_and_keep_classic_scripts(self):
        shell = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        self.assertIn('href="/static/app.css?v=2"', shell)
        self.assertIn('<div id="app"></div>', shell)
        self.assertIn('<script type="module" src="/static/js/main.js"></script>', shell)
        self.assertRegex(shell, r'<script\s+defer\s+src="/static/land\.js"></script>')
        self.assertRegex(shell, r'<script\s+defer\s+src="/static/globe\.js"></script>')
        self.assertNotRegex(shell, r"\son[a-z]+\s*=", "index.html 壳里仍有内联 on*= 属性")
        # 模块入口先于 defer 的 classic 地球仪脚本取执行，模板已注入 #app，globe.js 才取得到 DOM。
        self.assertLess(shell.index('/static/js/main.js'), shell.index('/static/land.js'))
        self.assertLess(shell.index('/static/land.js'), shell.index('/static/globe.js'))
        combined = panel_source()
        self.assertNotRegex(combined, r"\son(?:click|change|input|keydown|keyup|submit|load|error)\s*=",
                            "页面模板或 JS 渲染结果里仍残留内联 on*= 处理器")
        self.assertNotRegex(combined, r"onclick=\"[^\"]*\$\{",
                            "渲染字符串里还在拼内联 onclick")
        self.assertIn("SHELL_HTML", combined, "模板模块没导出页面骨架 SHELL_HTML")

    def test_pure_view_modules_do_not_touch_dom_fetch_or_timers(self):
        pure = ("format", "store", "receipts", "sources-view", "nodes-view",
                "ports-view", "ipq", "api-snippets")
        forbidden = re.compile(
            r"\bdocument\.|\bfetch\s*\(|\bset(?:Timeout|Interval)\s*\("
            r"|\bclear(?:Timeout|Interval)\s*\(|\blocalStorage\.|\blocation\.")
        for name in pure:
            path = os.path.join(ROOT, "static", "js", name + ".js")
            self.assertTrue(os.path.exists(path), "缺纯模块 %s.js" % name)
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            self.assertIsNone(forbidden.search(src),
                              "%s.js 是纯 presenter/store，不许直接碰 document/fetch/定时器" % name)
            deps = set(re.findall(r"""from\s+['"]\./([a-z0-9-]+)\.js['"]""", src))
            self.assertLessEqual(deps, set(pure),
                                 "%s.js 依赖了纯模块集合之外的模块：%s" % (name, deps - set(pure)))

    def test_ui_audit_scans_js_modules_not_only_shell(self):
        with open(os.path.join(ROOT, "tools", "ui-audit.mjs"), encoding="utf-8") as fh:
            audit = fh.read()
        self.assertIn("static/js", audit, "ui-audit 必须扫 static/js，否则模板搬走后覆盖变空")
        self.assertIn("readdirSync", audit, "ui-audit 要递归收集 static/js 下的 .js")
        self.assertIn("ent.isDirectory()", audit, "ui-audit 要识别子目录，不能只扫一层")
        self.assertIn("listJs(p)", audit, "ui-audit 要递归进入 static/js 子目录")
        self.assertIn("jsFiles.map", audit, "ui-audit 收集到的全部模块必须进入审计源码")

    def test_every_data_act_and_delegated_id_has_handler(self):
        """MAJOR-2：模板/渲染串里的每个 data-act 必须有 events.js 的 onClick 分支，反向也一样。

        删除任一条委托分支（如 load-nodes / imp-url / hist-restore）或模板里的按钮，
        这里必须红，避免按钮静默失效；同时把 onChange/onInput/onKeydown 的 id 集合
        与模板静态 id 对账。
        """
        src = panel_source()
        with open(os.path.join(ROOT, "static", "js", "events.js"), encoding="utf-8") as fh:
            events = fh.read()
        self.assertEqual([], re.findall(r"data-act=(?!['\"])", src),
                         "data-act 必须是静态字面量，才能做模板 ↔ 委托对账")
        static_acts = set(re.findall(r'data-act="([^"]+)"', src))
        self.assertGreater(len(static_acts), 0, "没有找到任何 data-act 模板/渲染串")
        onclick = events.split("export async function onClick", 1)[1].split("export function onChange", 1)[0]
        handled_acts = set(re.findall(r"act\s*===\s*'([^']+)'", onclick))
        self.assertEqual(static_acts, handled_acts,
                         "data-act 与 onClick 委托分支不一致：未接委托=%s；多余分支=%s"
                         % (sorted(static_acts - handled_acts), sorted(handled_acts - static_acts)))
        template_ids = set(re.findall(r'id="([^"]+)"', src)) | set(re.findall(r"id='([^']+)'", src))
        parts = {
            "onChange": events.split("export function onChange", 1)[1].split("export function onInput", 1)[0],
            "onInput": events.split("export function onInput", 1)[1].split("export function onKeydown", 1)[0],
            "onKeydown": events.split("export function onKeydown", 1)[1].split("export function onNavClick", 1)[0],
        }
        expected = {
            "onChange": {"dedupe", "only-ok", "nc-node", "pe-mode", "pe-members", "s-zone-ms"},
            "onInput": {"pe-filter"},
            "onKeydown": {"login-token", "kw", "pe-filter"},
        }
        for kind, body in parts.items():
            ids = set(re.findall(r"t\.id\s*===\s*'([^']+)'", body))
            self.assertEqual(expected[kind], ids, "%s 委托 id 集合变了：%s" % (kind, sorted(ids)))
            self.assertTrue(ids <= template_ids,
                            "%s 的委托 id 在模板里找不到：%s" % (kind, sorted(ids - template_ids)))

    def test_module_size_budget(self):
        for path in self._js_files():
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().count("\n") + 1
            self.assertLessEqual(lines, 1000,
                                 "%s 有 %d 行，超过单模块 1000 行预算" % (os.path.relpath(path, ROOT), lines))


class TestImportUrlToast(unittest.TestCase):
    """item 114：转换失败的四种原因由服务端 `error` 给出，面板不用改代码。

    只钉一件事：`impUrl` 的 catch 仍然把 `e.message`（= 服务端 error）显示出来。
    如果面板吞掉 e.message、改弹一句自己的话，这四句话就永远到不了用户眼前。
    """

    def test_imp_url_catch_shows_server_error(self):
        html = panel_source()
        body = panel_function(html, "impUrl")
        self.assertIn("catch(e)", body, "impUrl 的失败分支不见了")
        self.assertIn("e.message", body, "impUrl 的失败提示没有用服务端的 error")
        self.assertIn("toast(", body)
        self.assertIn("'导入订阅'", body)
        self.assertNotIn("MPOOL_SUBCONVERTER", body,
                         "面板不该自己写转换器配置提示：四种原因由服务端回执给")


def panel_function(html, name):
    """从 index.html 里按函数名抽出整段源码（圆括号/花括号配平，不做正则截断）。

    抽源码而不是重新写一份，是为了让用例断言的就是面板真正在跑的那段代码；
    函数改名/删掉时这里直接报错，用例跟着红。
    """
    found = re.search(r"\bfunction\s+%s\s*\(" % re.escape(name), html)
    if not found:
        raise AssertionError("index.html 里找不到 function %s：用例要断言面板真实源码" % name)
    start = found.start()
    # async function 的 `async ` 在 function 前面：抽出来的源码要能直接跑，
    # 不能只留 function 让 await 变成语法错误。
    if html[max(0, start - 6):start] == "async ":
        start -= 6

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

// ── 缓存卡：多久以前的测速（cache_age_s）必须写在看得见的地方 ──
// 重启（= 每次上线）之后这批数字是上一个进程写下的；不写时间就等于把它当此刻的事实。
const aged = cacheCardText({cache_usable: 5, cache_measured: 107, node_count: 301, cache_age_s: 3 * 3600});
check(aged.sub.includes('3 小时前'), '缓存卡 副行写明多久以前测的 → ' + aged.sub);
const agedText = visible(aged);
check(agedText.includes('5/301 可用') && !bareUsable(agedText, 107), '缓存卡 带时间时口径不变');

// ── 时间不知道就别编：cache_age_s 不是数字时不许出现「0 秒前」 ──
const noAge = cacheCardText({cache_usable: 5, cache_measured: 107, node_count: 301, cache_age_s: null});
check(!/\\d+ 秒前/.test(noAge.sub), '缓存卡 不知道时间时不许编成「0 秒前」 → ' + noAge.sub);
check(noAge.sub.includes('107 个有测速记录'), '缓存卡 不知道时间也照样给记录数 → ' + noAge.sub);

// ── 一条记录都没有：不许写「0/0 可用」给一个看起来正常的数 ──
const none = cacheCardText({cache_usable: 0, cache_measured: 0, node_count: 0, cache_age_s: null});
check(none.html === '—', '缓存卡 没有测速记录时主行是「—」而不是 0/0 → ' + none.html);
check(none.sub.includes('还没有测速记录'), '缓存卡 没有记录时说清是还没有 → ' + none.sub);

// ── 缓存里留着已不在名单的节点：单独说一句，不混进上面两个数 ──
const stale = cacheCardText({cache_usable: 2, cache_measured: 2, node_count: 2, cache_age_s: 900, cache_stale: 4});
check(stale.sub.includes('另有 4 条已不在名单'), '缓存卡 副行报出不在名单的旧记录 → ' + stale.sub);
check(stale.html === '2/2 可用', '缓存卡 主行只数当前名单（旧记录不算可用） → ' + stale.html);
check(stale.title.includes('不在节点名单'), '缓存卡 title 也说明旧记录不计入 → ' + stale.title);

// ── 上次测速卡：不是今天的那次要给日期，否则「03:41」看着像今早 ──
const longAgo = Math.floor(new Date('2026-01-02T03:41:00').getTime() / 1000);
const old = autoCardText({ts: longAgo, total: 301, measured: 64, usable: 2});
const oldText = visible(old);
check(oldText.includes('1/2'), '上次测速卡 跨天时补上月/日 → ' + oldText);
check(oldText.startsWith('上次 1/2 03:41'), '上次测速卡 跨天时写作「月/日 时:分」 → ' + oldText);
const today = autoCardText({ts: Math.floor(Date.now() / 1000), total: 301, measured: 64, usable: 2});
check(/上次 \\d\\d:\\d\\d ·/.test(visible(today)), '上次测速卡 同一天仍只写时分 → ' + visible(today));

// ── 上次测速卡：失败时「上一次成功的数」与「此后一直在失败」必须分开说 ──
// 以前失败一次，服务端就把 last_auto_test 换成 {ts,error}，面板整块写成「上次出错: …」：
// 上一批数是什么时候测的、测出多少，以及这是第几次失败、多久再试，一起没了。
const nowS = Math.floor(Date.now() / 1000);
const bad = autoCardText({ts: nowS - 1800, total: 301, measured: 64, usable: 2},
                         {failures: 12, last_fail: 'control: connection refused',
                          last_fail_age_s: 180, retry_in_s: 30});
const badText = visible(bad);
check(badText.includes('2/301 可用'), '失败时主行仍写上一次成功的那批数 → ' + badText);
check(badText.includes('64 个测出数值'), '失败时副行仍给「测出数值」口径 → ' + badText);
check(badText.includes('连续失败 12 次'), '失败时副行说清连续失败了几次 → ' + badText);
check(badText.includes('3 分钟前'), '失败时副行说清最近一次失败在多久以前 → ' + badText);
check(badText.includes('30 秒后重试'), '失败时副行说清多久再试 → ' + badText);
check(bad.subBad === true, '「此后一直在失败」那句话要标红，不能只是换个词');
check(!badText.includes('0 秒前'), '时点是 180 秒前，不许写成 0 秒前');
check(!!bad.title && bad.title.includes('上一次成功') && bad.title.includes('connection refused'),
      'title 里带完整原因与「上面那批数是上一次成功的」 → ' + (bad.title || ''));
check(!String(bad.title).includes('**'), 'title 是非 Markdown 去处，不许出现 ** → ' + bad.title);

// 成功过、但时点与退避都不知道：宁可不说，也不许编「0 秒前」「马上重试」
const vague = autoCardText({ts: nowS - 1800, total: 301, measured: 64, usable: 2},
                           {failures: 3, last_fail: '', last_fail_age_s: null, retry_in_s: null});
const vagueText = visible(vague);
check(!/\\d+ 秒前/.test(vagueText), '时点不知道时不许出现「N 秒前」 → ' + vagueText);
check(!/重试/.test(vagueText), '退避不知道时不许提「重试」 → ' + vagueText);
check(vagueText.includes('连续失败 3 次'), '时点不知道也要说清失败次数 → ' + vagueText);

// 没在失败：副行照旧，不许平白标红
const fine = autoCardText({ts: 0, total: 301, measured: 64, usable: 2}, {failures: 0});
check(!fine.subBad, '没失败时副行不许标红 → ' + fine.subBad);
check(visible(fine).includes('64 个测出数值'), '没失败时副行口径不变 → ' + visible(fine));

// 一次都没成功过：写「等待首轮…」是假话——它已经试过很多次了
const never = autoCardEmptyText({failures: 4, last_fail: 'runtime 未就绪',
                                 last_fail_age_s: 60, retry_in_s: 300});
check(never.text.includes('一直没成功过'), '从没成功过要照实说 → ' + never.text);
check(!never.text.includes('等待首轮'), '从没成功过时不许写「等待首轮…」 → ' + never.text);
check(never.text.includes('4 次'), '从没成功过也要说清失败了几次 → ' + never.text);
check(never.text.includes('300 秒后重试'), '从没成功过也要说清多久再试 → ' + never.text);
check(!never.text.includes(')'), '整句里不许混进半角括号（「（…）」） → ' + never.text);
const neverVague = autoCardEmptyText({failures: 2});
check(!/\\d+ 秒前/.test(neverVague.text) && !/重试/.test(neverVague.text),
      '从没成功过、时点也不知道时不许编时间 → ' + neverVague.text);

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
        html = panel_source()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "runClip", "cardLine", "ageText", "clockText",
                                       "autoCardText", "autoCardEmptyText", "cacheCardText"))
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
        html = panel_source()
        self.assertTrue("renderCacheCard(s)" in html, "概览刷新要调 renderCacheCard")
        self.assertFalse("$('#c-fresh').textContent=s.cache_fresh" in html,
                         "缓存卡不许再直接写 cache_fresh（那是有记录数，不是可用数）")


class TestAutoTestCardWiring(unittest.TestCase):
    """自动测速卡的三根线（item 96）：回执 → 渲染函数 → 真的被调用。

    文案本身在 `TestPanelCardText` 里真跑函数验；服务端「失败不覆盖上一次成功」
    在 `tests/test_mgr.py::TestAutoTestMetric` 里真跑 `_auto_loop` 验。这里只钉接线，
    防「函数写对了但没人调用」和「加了类名却没有对应 CSS」这两种最容易漏的形态。
    """

    def test_refresh_hands_auto_health_to_the_card(self):
        html = panel_source()
        self.assertIn("renderAutoCard(at,s.auto_health)", html,
                      "「此后一直在失败」读的就是同一份 status.auto_health")
        self.assertIn("(t.subBad?' err':'')", html,
                      "副行标红由 cardLine 按 subBad 决定，别处不许再拼一份副行")
        self.assertNotIn("'上次出错: '", html,
                         "失败时不许再整块换成一句话：那会把上一次成功的那轮也一起删掉")

    def test_the_red_sub_line_has_a_css_rule(self):
        with open(os.path.join(ROOT, "static", "app.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn(".card .v .sub.err{color:var(--danger-text)}", css,
                      "`.card .v .sub` 的选择器比 `.err` 更重：光加类名那句话还是灰的，必须有自己的规则")


# ── item 52：来源页两列与设置页门限提示 ────────────────────────────────────────
# 只断言「不会读成可用」这类口径，不复制面板逻辑：被测函数全部来自 index.html。
SOURCE_DRIVER = DRIVER_HEAD + """
// ── 线上快照：307 个节点、64 个有测速结果、门限 500ms 下真可用 2 ──
const snap = {id: 'clash', name: 'clash', url: 'https://x/sub', node_count: 307,
  alive_count: 64, measured_count: 64, usable_count: 2,
  enabled: true, imported_at: '2026-12-12'};
const cells = sourceDelayCells(snap, 500, 180);
const cellsText = visible({html: cells}).trim();
check(/^64\\s+2$/.test(cellsText), '两个数分开给：测出延迟 64 / 门限内可用 2 → ' + cellsText);
check(!/存活/.test(cellsText), '来源行不出现「存活」');
check(!/可用\\s*64/.test(cellsText), '不把 64 个有测速结果的节点写成「可用 64」 → ' + cellsText);
check(cells.includes('有测速结果') && cells.includes('不是「可用」'),
      '「测出延迟」列自己带 title 说明口径（有测速结果 ≠ 可用）');
check(cells.includes('500ms') && cells.includes('同一判据'),
      '「门限内可用」列 title 写明门限值与「与节点页可用列同一判据」');

// ── 这两个数是哪一轮测速的（delays_age_s）──
// 线上每次上线都重启：重启后到首轮测速之间用的还是上一个进程落盘的那批数。不说时间
// 就等于把它当此刻的事实；说不出来时要写「不知道」，不许编一句「刚测的」。
check(cells.includes('3 分钟前') && cells.includes('不是此刻的事实'),
      '两个数的 title 都写明是哪一刻测的 → ' + cells);
const noAgeCells = sourceDelayCells(snap, 500, null);
check(noAgeCells.includes('不知道这批数字是哪次测的'),
      '给不出时刻时 title 写「不知道是哪次测的」 → ' + noAgeCells);
check(!/0 秒|刚测/.test(noAgeCells), '给不出时刻时不许编成「0 秒/刚测的」 → ' + noAgeCells);

// 整行渲染也要一致：节点数 307 与两个计数都在，且没有旧列名的数。
const row = visible({html: sourceRowHtml(snap, 500, 180)});
check(row.includes('307'), '来源行带节点数 307 → ' + row);
check(/\\b64\\b/.test(row) && /\\b2\\b/.test(row), '来源行带测出延迟 64 与门限内可用 2');
check(!/存活/.test(row), '来源整行不出现「存活」');
check(!/可用\\s*64/.test(row), '来源整行不出现「可用 64」');

// 老服务端只给 alive_count（没有 usable_count）：宁可显示「—」，也不能把它挂到可用列。
const legacy = sourceDelayCells({node_count: 307, alive_count: 64}, 500, 180);
const legacyText = visible({html: legacy}).trim();
check(/^64\\s+—$/.test(legacyText), '缺 usable_count 时可用列显示「—」 → ' + legacyText);
check(!/可用\\s*64/.test(legacyText), '缺 usable_count 时不许把 64 写成可用数');

// 来源表 hint：两列各自的口径 + 都写清不是「能不能用」的结论 + 是哪一刻的测速。
const hint = sourcesHint(500, 180);
check(hint.includes('测出延迟') && hint.includes('门限内可用'), '来源表 hint 写清两列 → ' + hint);
check(hint.includes('500ms') && hint.includes('同一判据'), '来源表 hint 带门限值与节点页可用列的关系');
check(!/存活/.test(hint), '来源表 hint 不出现「存活」');
check(hint.includes('3 分钟前那次测速') && hint.includes('不是此刻的事实'),
      '来源表 hint（看得见的那一行）写明这批数字是哪一刻测的 → ' + hint);
const noAgeHint = sourcesHint(500, null);
check(noAgeHint.includes('不知道那次是多久以前'),
      '来源表 hint 给不出时刻时明说不知道 → ' + noAgeHint);
check(!/0 秒|刚测/.test(noAgeHint), '来源表 hint 给不出时刻时不许编时间 → ' + noAgeHint);

// ── 设置页门限提示：只写门限真正影响的三处 + 不影响的两处 ──
const mh = maxMsHint();
check(mh.includes('可用') && mh.includes('节点页「状态」列'),
      '门限提示写清「可用」判据（节点页状态列） → ' + mh);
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
        return panel_source()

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


# ── item 152：成员轮换后的面板动作 ─────────────────────────────────────────────
# 成员被订阅轮换掉时，条目表要给出「重挑成员」这个显式动作；但「内核没起来 / 名单没
# 建立」时只能写「判不了」——那只是没加载，不是成员失效，绝不许给重挑按钮。两组状态
# 都真跑 entryRows 断言，改回「unknow 也当失效」或删掉按钮都要红。
ENTRY_REPAIR_DRIVER = DRIVER_HEAD + """
const base = {port: 20001, name: 'x', mode: 'random', enabled: true, note: '',
  state: '', state_label: '', warn_reason: ''};

// 内核没就绪：成员列「判不了」+ 不给动作。
const unknown = entryRows([Object.assign({}, base, {
  listener_ok: false, skip_reason: '内核没就绪，判不了成员是否失效',
  members: ['old-1'], members_active: [], dropped_members: [],
  members_state: 'unknown', members_missing: [], users_stale: [],
  repair_available: false})], true, '', true, {});
const ut = unknown.replace(/<[^>]*>/g, ' ');
check(ut.includes('判不了'), '内核没起来时成员列写「判不了」 → ' + ut);
check(!/pe-repair/.test(unknown), '判不了时不给重挑按钮');

// 成员全灭：给「重挑成员」。
const dead = entryRows([Object.assign({}, base, {
  listener_ok: false, skip_reason: '成员都被禁用或不可用',
  members: ['old-1', 'old-2'], members_active: [], dropped_members: ['old-1', 'old-2'],
  members_state: 'dead', members_missing: ['old-1', 'old-2'], users_stale: [],
  repair_available: true})], true, '', true, {});
check(/data-act="pe-repair"/.test(dead), '成员全灭时出现重挑按钮 → ' + dead);
check(/重挑成员/.test(dead), '全灭的按钮叫「重挑成员」');
check(/说明谁换成了谁|谁换成了谁/.test(dead), '按钮 title 说清回执里会列谁换成了谁');

// 只丢一个：按钮叫「补成员」，成员列仍给 1/2。
const partial = entryRows([Object.assign({}, base, {
  listener_ok: true, skip_reason: '', members: ['a', 'old-1'], members_active: ['a'],
  dropped_members: ['old-1'], members_state: 'partial',
  members_missing: ['old-1'], users_stale: [], repair_available: true})], true, '', true, {});
check(/补成员/.test(partial), '只丢一个的按钮叫「补成员」');
check(/1\\/2/.test(partial.replace(/<[^>]*>/g, ' ')), '成员列仍给 1/2 → ' + partial);

// 成员都在、只有 sticky 账号映射指着池外节点：也要能修，但按钮说清是修映射。
const stale = entryRows([Object.assign({}, base, {
  listener_ok: true, skip_reason: '', mode: 'sticky',
  members: ['a'], members_active: ['a'], dropped_members: [],
  members_state: 'ok', members_missing: [], users_stale: ['acct-x'],
  repair_available: true})], true, '', true, {});
check(/修账号映射/.test(stale), '只有账号映射失效时按钮叫「修账号映射」');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('entry repair ui: all checks passed');
"""


class TestEntryRepairUi(unittest.TestCase):
    """成员轮换的检测/动作在面板上要能看见、且内核没起时不误报（item 152）。"""

    def _index(self):
        return panel_source()

    def test_entry_rows_offer_repair_but_not_when_unjudgeable(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过条目表重挑动作断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in
                          ("esc", "modeText", "entryState", "probeAccount",
                           "probeAccountNote", "probeGate", "probeInline",
                           "entryRows"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + ENTRY_REPAIR_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "条目表重挑动作断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_repair_prompt_says_what_will_change(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过重挑确认文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in
                          ("esc", "modeText", "repairPrompt"))
        driver = DRIVER_HEAD + """
const p = repairPrompt({port: 20001, mode: 'sticky',
  members_missing: ['old-a', 'old-b'], users_stale: ['acct-x']});
check(p.includes('sticky 账号映射指向池外节点：acct-x'), '确认框说出池外账号 → ' + p);
check(p.includes('账号→节点映射会跟着成员改'), '确认框说清 sticky 映射会跟着改');
check(p.includes('谁换成了谁'), '确认框说清回执能看见谁换成了谁');
const r = repairPrompt({port: 20002, mode: 'random', members_missing: ['old-a']});
check(r.includes('成员已不在当前池里：old-a'), '确认框列出失效成员 → ' + r);
const onlyStale = repairPrompt({port: 20003, mode: 'sticky', members_missing: [],
  users_stale: ['acct-x']});
check(onlyStale.includes('成员都还在池里'), '只有账号映射失效时不说「补 0 个成员」 → ' + onlyStale);
if (problems.length) {
  for (const q of problems) console.error('FAIL ' + q);
  process.exit(1);
}
console.log('repair prompt: all checks passed');
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + driver)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "重挑确认文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_repair_is_an_explicit_confirmed_action(self):
        body = panel_function(self._index(), "repairEntry")
        self.assertIn("/api/v1/portentries/repair", body)
        self.assertIn("confirm(", body, "重挑必须先确认：它会改盘并重建 listener")
        self.assertIn("users_changed", body, "回执里的账号映射变化要显示出来")
        self.assertIn("members_before", body, "回执要留下重挑前的成员")


class TestSourcePageText(unittest.TestCase):
    """来源页两列的文案与设置页门限提示：真跑 index.html 里的函数，喂假数据断言。"""

    def _index(self):
        return panel_source()

    def test_source_columns_and_threshold_hint(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过来源页文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "ageText", "delayStampTip", "maxMsHint",
                                       "sourceDelayCells", "maskUrl", "sourceNodeCell",
                                       "sourceMergeCell", "sourceFileNote",
                                       "sourceRowHtml", "sourceCronCell", "sourcesHint"))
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
        self.assertEqual(["来源", "节点", "进配置", "测出延迟", "门限内可用", "定时刷新",
                          "订阅地址", ""], ths,
                         "来源表列头 = 来源/节点/进配置/测出延迟/门限内可用/定时刷新/订阅地址/动作")
        self.assertNotIn("存活", head.group(0), "来源表列头不许再出现「存活」")
        # 列头六列，空态与错误行的 colspan 必须一起改（少一格表格会错位）。
        self.assertIn('id="src-list"><tr><td colspan="8"', html)
        self.assertNotIn('<th>存活</th>', html)

    def test_panel_wires_the_new_texts(self):
        # 函数写对了但没人调用是这类改动最容易漏的一步。
        html = self._index()
        self.assertIn("$('#s-max-hint').textContent=maxMsHint()", html,
                      "刷新设置页时要渲染门限提示")
        self.assertIn("hint.textContent=sourcesHint(maxMs,ageS)", html,
                      "来源列表加载时要渲染两列口径的 hint（连这批数字的年龄）")
        self.assertIn("list.map(s=>sourceRowHtml(s,maxMs,ageS))", html,
                      "来源行必须由 sourceRowHtml 渲染（别把两列口径抄回内联模板）")
        self.assertIn("(typeof d.delays_age_s==='number')?d.delays_age_s:null", html,
                      "年龄要用服务端给的那个（delays_age_s），别按下发时刻现算")
        self.assertNotIn("sourcesHint(maxMs)", html, "hint 不许再退回只传门限的旧写法")
        self.assertNotIn("sourceRowHtml(s,maxMs)", html, "来源行不许再漏掉测量时刻")
        # 旧文案留着就算上了新函数也白搭。
        self.assertNotIn("只认 ≤ 该值的节点", html)
        self.assertNotIn("pick 与存活统计都会避开超时节点", html)


# ── item 56：国家分区关闭时的预算 ──────────────────────────────────────────────
# 「关闭状态下点『立即同步』先看会分几个国家」是假话：sync_country_zones 在关闭时
# wanted 恒空，只会清自动条目并回「0 个国家」。第四句提示改成真话（表已按当前阈值
# 算好，预算用「预览」），预览 toast 的原话也钉在这里——`node --check` 拦不住文案。
ZONES_PREVIEW_DRIVER = DRIVER_HEAD + """
// ── 关闭状态：不许再让人点「立即同步」看预算 ──
const off = zonesHint({zone_enabled: false, zone_threshold_ms: 800}, 0);
check(off.includes('800ms'), '关闭状态提示带当前阈值 → ' + off);
check(off.includes('下表已按这个阈值算好'), '关闭状态提示写明表已按当前阈值算好 → ' + off);
check(off.includes('打开「设置」页的 country_zones 才会真的建条目'),
      '关闭状态提示写明打开开关才会真的建条目 → ' + off);
check(off.includes('只清掉已有自动条目'), '关闭状态提示说清「立即同步」在关闭时只清条目 → ' + off);
check(off.includes('「预览」'), '关闭状态提示指向真正的预览入口 → ' + off);
check(!/立即同步[^。；]*先看会分/.test(off), '关闭状态提示不许再暗示「立即同步」能给预算 → ' + off);
check(!/打开 country_zones（或点上面的/.test(off), '旧假话「（或点上面的『立即同步』…）」不许留');

// ── 开启状态：原有口径不许丢（阈值 + 当前有几个国家有端口）──
const on = zonesHint({zone_enabled: true, zone_threshold_ms: 1000}, 2);
check(on.includes('1000ms'), '开启状态提示仍带阈值 → ' + on);
check(on.includes('当前 2 个国家有端口'), '开启状态提示仍带「当前 N 个国家有端口」 → ' + on);
check(!/预览/.test(on), '开启状态不用再提预览（预算已经建出来了）');

// ── 预览 toast 的原话（验收口径）──
const line = zonePreviewLine({threshold_ms: 800,
  zones: [{code: 'JP'}, {code: 'HK'}, {code: 'US'}]});
check(line === '按阈值 800ms 会分 3 个国家（预览，未写入）', '预览 toast 原话 → ' + line);
const zero = zonePreviewLine({threshold_ms: 500, zones: []});
check(zero === '按阈值 500ms 会分 0 个国家（预览，未写入）', '零国家也要说清是预览 → ' + zero);

// ── 预览明细：每国阈值内/总数 + 预计端口 ──
const rows = zonePreviewRows({threshold_ms: 800, zones: [
  {code: 'JP', label: '日本', members: 2, total: 3, port: 20000},
  {code: 'HK', label: '香港', members: 1, total: 4, port: 0}]});
check(rows.includes('日本（JP） 2/3 个节点 → 端口 20000'), '明细给「阈值内/总数 + 端口」 → ' + rows);
check(rows.includes('香港（HK） 1/4 个节点 → 端口未分配'), '端口为 0 要写「未分配」 → ' + rows);
check(zonePreviewRows({zones: []}).includes('不会建自动条目'),
      '零国家时明细要说清不会建条目');

// ── 设置页同阈值预览：写清关闭时只是预算 ──
const setOff = zoneSettingHint({enabled: false, zones: [{code: 'JP'}, {code: 'HK'}]});
check(setOff.includes('会分 2 个国家'), '设置页提示带同阈值的国家数 → ' + setOff);
check(setOff.includes('只是预算') && setOff.includes('打开才会真的建条目'),
      '设置页提示写清关闭时只是预算 → ' + setOff);
const setOn = zoneSettingHint({enabled: true, zones: [{code: 'JP'}]});
check(setOn.includes('开启中'), '开启时设置页提示写「开启中」 → ' + setOn);
check(!/只是预算/.test(setOn), '开启时不该再说「只是预算」 → ' + setOn);

// ── 这些成员数是按哪一次测速算的：有年龄就说，没年龄就不许编 ──
const aged = {enabled: false, zone_threshold_ms: 1000, zones: [{code: 'JP'}],
              delays_ts: 1700000000, delays_age_s: 2 * 3600};
check(zoneSettingHint(aged).includes('2 小时前'), '设置页提示带测速时间 → ' + zoneSettingHint(aged));
check(zonesHint(aged, 0).includes('2 小时前'), '分区表提示带测速时间 → ' + zonesHint(aged, 0));
check(zonePreviewLine(aged).includes('2 小时前'), '预览 toast 带测速时间 → ' + zonePreviewLine(aged));
const unknown = {enabled: false, zone_threshold_ms: 1000, zones: [{code: 'JP'}], delays_age_s: null};
check(!/前测的|前选|前算/.test(zoneSettingHint(unknown) + zonesHint(unknown, 0) + zonePreviewLine(unknown)),
      '不知道测速时间时不许编一句「刚测的」');
check(!/前测的/.test(zoneSettingHint({enabled: false, zones: []})), '没给 delays_age_s 时同样不编');

// ── 链式推荐：中转按哪批延迟选的 ──
// 90 秒是故意的：服务端 `_age_text` 在 90 秒才换分钟、写的是向下取整的「1 分钟前」，
// 面板以前这里按四舍五入写「2 分钟前」——同一批测速在同一屏上两种年龄（条目徽标写
// 1 分钟前、这句写 2 分钟前）。这个数字以前正是按旧口径写的，等于把漂移钉成了预期。
const chainAged = chainHintText({alive: 64, transits_used: 20, needing: 3, shown: 3,
                                 skipped_no_geo: 0, no_candidates: 0, not_improved: 0,
                                 candidates_min: 3, candidates_max: 3, delays_age_s: 90});
check(chainAged.includes('有测速数值的节点 64 个'), '链式提示说清有数值的节点数（不是中转数） → ' + chainAged);
check(chainAged.includes('取最快的 20 个当中转'), '链式提示说清只有最快 20 个当中转 → ' + chainAged);
check(/1 分钟前的延迟选/.test(chainAged), '链式提示带测速时间（别叠出两个「的」） → ' + chainAged);
check(!/2 分钟前/.test(chainAged), '链式提示的年龄与服务端同口径（90 秒 = 1 分钟前，不是 2 分钟） → ' + chainAged);
check(!/活着的/.test(chainAged), '链式提示不许把 alive 说成「活着的」 → ' + chainAged);
check(!/前选/.test(chainHintText({alive: 64, transits_used: 20, needing: 0, shown: 0,
                                  skipped_no_geo: 0, no_candidates: 0, not_improved: 0,
                                  candidates_min: null, candidates_max: null})),
      '链式提示没有时间就不编');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('zone preview text: all checks passed');
"""


class TestZonePreviewText(unittest.TestCase):
    """关闭状态的预算文案：真跑 index.html 里的函数，喂假数据断言（item 56）。"""

    def _index(self):
        return panel_source()

    def test_zones_hint_and_preview_wording(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过分区预览文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in
                          ("ageText", "delaysStampText", "zonesHint", "zonePreviewLine",
                           "zonePreviewRows", "zoneSettingHint", "chainHintText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + ZONES_PREVIEW_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "分区预览文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_panel_wires_the_zone_preview(self):
        # 文案改对了但没人调用/没有入口，等于没改。
        html = self._index()
        self.assertIn("$('#zones-hint').textContent=zonesHint(d,auto)", html,
                      "端口页分区提示必须由 zonesHint 渲染（别把文案抄回内联三元）")
        self.assertIn('id="zone-preview-ms"', html,
                      "「端口」页要给预览入口一个阈值输入框")
        self.assertIn('id="zone-preview-hint"', html,
                      "预览结果要落在页面上，不能只有 toast")
        self.assertIn('data-act="preview-zones"', html, "预览入口按钮没接上 previewZones")
        onclick = panel_function(html, "onClick")
        self.assertIn("act==='preview-zones'", onclick)
        self.assertIn("previewZones()", onclick)
        self.assertIn("'/api/v1/zones/preview'", html,
                      "预览要走只读路由（别调 zones/sync）")
        self.assertIn("$('#zone-preview-hint').textContent=zonePreviewRows(d)", html,
                      "预览结果要展示逐国明细")
        self.assertIn("previewZoneSettingHint()", html, "刷新设置页时要渲染同阈值预览数")
        self.assertIn('id="s-zone-ms-hint"', html, "设置页分区阈值旁要能显示预览数")
        self.assertNotIn("（或点上面的「立即同步」先看会分几个国家）", html)
        self.assertIn("同步只清掉自动条目", html,
                      "关闭状态同步的 toast 要按实际语义写（只清条目，不是「已同步 0 个国家」）")
        self.assertIn("d.enabled===false", html,
                      "关闭状态要靠 enabled 分支区分文案，别一律报「已同步」")


# ── item 59：国家分区行「为什么没在跑」的三种原因 ──────────────────────────────
# zones_view 不看 country_zones 开关：关闭状态下 members/total 照样按阈值算出来
# （只是预算，不建条目），所以「5/8 + 未分配」不等于「阈值内没有可用节点」。
# 旧代码把三种原因写成同一句，这里真跑 zoneRows 按状态断言，改回去就红。
ZONE_ROWS_DRIVER = DRIVER_HEAD + """
function rowText(html) { return html.replace(/<[^>]*>/g, ' ').replace(/\\s+/g, ' ').trim(); }
function rowTitle(html) { const m = html.match(/title="([^"]*)"/); return m ? m[1] : null; }
const HK = {code: 'HK', label: '香港', members: 5, total: 8, threshold_ms: 800, port: 0, active: false};

// ── 1 开关关闭：members>0 只是预算，行内要看得见「分区关闭」 ──
const off = zoneRows([HK], false);
const offText = rowText(off), offTitle = rowTitle(off);
check(!offText.includes('阈值内没有可用节点'),
      '关闭状态可见文字不许说「阈值内没有可用节点」 → ' + offText);
check(offTitle !== null && !offTitle.includes('阈值内没有可用节点'),
      '关闭状态 title 不许说「阈值内没有可用节点」 → ' + offTitle);
check(/country_zones|开关/.test(offTitle), '关闭状态 title 要点明开关 → ' + offTitle);
check(offTitle.includes('预算'), '关闭状态 title 要说清这只是预算 → ' + offTitle);
check(offTitle.includes('设置'), '关闭状态 title 要指出去「设置」页打开 → ' + offTitle);
check(offText.includes('分区关闭'),
      '关闭状态行内要有可见的「分区关闭」标记（别只藏在 hover 的 title） → ' + offText);
check(offText.includes('未分配'), '关闭状态端口格仍写「未分配」 → ' + offText);
check(off.includes('class="node-disabled"'), '关闭状态行要置灰（node-disabled） → ' + off);

// ── 2 开关已开、还没同步出条目（members>0）：不是「阈值内没有可用节点」 ──
const pending = zoneRows([HK], true);
const pendingText = rowText(pending), pendingTitle = rowTitle(pending);
check(!pendingText.includes('阈值内没有可用节点'),
      '已开启未同步的可见文字不许说「阈值内没有可用节点」 → ' + pendingText);
check(pendingTitle !== null && !pendingTitle.includes('阈值内没有可用节点'),
      '已开启未同步的 title 不许说「阈值内没有可用节点」 → ' + pendingTitle);
check(pendingTitle.includes('立即同步') && pendingTitle.includes('测速'),
      '已开启未同步的 title 要指向下一轮自动测速 / 立即同步 → ' + pendingTitle);
check(!pendingText.includes('分区关闭'),
      '开关开着时不该出现「分区关闭」标记 → ' + pendingText);
check(pending.includes('class="node-disabled"'), '未建条目的行仍要置灰 → ' + pending);

// ── 3 开关已开、阈值内真 0 个：这句话本来是对的，必须保留 ──
const zero = zoneRows([{code: 'JP', label: '日本', members: 0, total: 3,
                        threshold_ms: 800, port: 0, active: false}], true);
const zeroTitle = rowTitle(zero);
check(zeroTitle === '阈值内没有可用节点，这条分区当前不生成 listener',
      '阈值内 0 个节点的理由要保持原话 → ' + zeroTitle);
check(!rowText(zero).includes('分区关闭'), '开关开着时不该出现「分区关闭」标记 → ' + rowText(zero));

// ── 4 active 行：不受影响（不置灰、不带停用理由） ──
const active = zoneRows([{code: 'JP', label: '日本', members: 5, total: 8,
                          threshold_ms: 800, port: 20000, active: true}], true);
const activeText = rowText(active), activeTitle = rowTitle(active);
check(!active.includes('node-disabled'), 'active 行不该带停用样式 → ' + active);
check(activeTitle === '', 'active 行不该带停用理由 → ' + activeTitle);
check(!activeText.includes('分区关闭'), 'active 行不该出现「分区关闭」标记 → ' + activeText);
check(activeText.includes('20000'), 'active 行仍要显示占用端口 → ' + activeText);
check(!/阈值内没有可用节点|立即同步/.test(active), 'active 行不该出现停用理由 → ' + active);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('zone rows wording: all checks passed');
"""


class TestZoneRowsWording(unittest.TestCase):
    """国家分区行「为什么没在跑」：真跑 index.html 的 zoneRows，按状态断言（item 59）。"""

    def _index(self):
        return panel_source()

    def test_zone_rows_explain_each_reason(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过分区行动机文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in ("esc", "zoneRows"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + ZONE_ROWS_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "分区行动机文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_zone_rows_follow_the_real_switch(self):
        # 行文按状态分了，但渲染时把开关写死成 true，关闭状态的行内标记永远不会出现。
        html = self._index()
        self.assertIn("$('#zones-body').innerHTML=zoneRows(ZONES,ZONE_ENABLED)", html,
                      "国家分区表必须用真开关渲染（zoneRows(ZONES,ZONE_ENABLED)）")
        self.assertIn("ZONE_ENABLED=!!d.zone_enabled", html,
                      "ZONE_ENABLED 要从 /api/v1/portentries 的 zone_enabled 取值")
        self.assertNotIn("zoneRows(ZONES,true)", html, "别把开关写死成 true")
        self.assertNotIn("zoneRows(ZONES,false)", html, "别把开关写死成 false")


# ── item 67：分区表的端口格也要带同一份 listener 证据 ─────────────────────────
# 条目表已经照 listener_state 改口了，分区表却只有 active（条目在、启用着、有成员），
# 于是被外人占走的口在分区表里仍是正常一行。这里真跑 zoneRows 断言四态：
# foreign / none 必须在端口格看得见并给出原因；unknown / 没查（null）不报警。
ZONE_LISTEN_DRIVER = DRIVER_HEAD + """
function rowText(html) { return html.replace(/<[^>]*>/g, ' ').replace(/\\s+/g, ' ').trim(); }
function rowTitle(html) { const m = html.match(/title="([^"]*)"/); return m ? m[1] : null; }
function zone(extra) {
  return Object.assign({code: 'JP', label: '\u65e5\u672c', members: 5, total: 8, threshold_ms: 800,
                        port: 22005, active: true, listener_state: null, listen_note: ''}, extra);
}
function render(z, enabled) { return zoneRows([z], enabled === undefined ? true : enabled); }

// \u2500\u2500 1 \u53e3\u4e0a\u662f\u522b\u4eba\u7684\u670d\u52a1\uff1a\u7aef\u53e3\u683c\u770b\u5f97\u89c1\uff0c\u539f\u56e0\u8bf4\u6e05\u300c\u4e0d\u662f\u672c\u6c60\u7684\u51fa\u53e3\u300d \u2500\u2500
const foreign = render(zone({listener_state: 'foreign',
  listen_note: '\u7aef\u53e3 22005 \u4e0a\u662f\u522b\u4eba\u7684\u670d\u52a1\u5728\u5e94\u7b54\u2026\u2026\u73b0\u5728\u8fde\u5230 22005 \u7684\u4e0d\u662f\u672c\u6c60\u7684\u51fa\u53e3'}));
const foreignText = rowText(foreign), foreignTitle = rowTitle(foreign);
check(foreignText.includes('\u7aef\u53e3\u88ab\u522b\u7684\u670d\u52a1\u5360\u7740'),
      'foreign \u884c\u7aef\u53e3\u683c\u8981\u6709\u53ef\u89c1\u7684\u300c\u7aef\u53e3\u88ab\u522b\u7684\u670d\u52a1\u5360\u7740\u300d \u2192 ' + foreignText);
check(foreignTitle && foreignTitle.includes('\u522b\u4eba\u7684\u670d\u52a1'),
      'foreign \u884c\u7684 title \u8981\u8bf4\u660e\u662f\u8c01\u5728\u5e94\u7b54 \u2192 ' + foreignTitle);
check(foreignTitle && foreignTitle.includes('\u4e0d\u662f\u672c\u6c60\u7684\u51fa\u53e3'),
      'foreign \u884c\u7684 title \u8981\u8bf4\u660e\u8fde\u5230\u7684\u4e0d\u662f\u672c\u6c60\u51fa\u53e3 \u2192 ' + foreignTitle);
check(foreignText.includes('22005'), 'foreign \u884c\u4ecd\u8981\u663e\u793a\u7aef\u53e3\u53f7 \u2192 ' + foreignText);

// \u2500\u2500 2 \u6839\u672c\u6ca1\u4eba\u542c\uff08listener \u6ca1\u5efa\u6210\uff09\uff1a\u53e6\u7ed9\u4e00\u53e5 \u2500\u2500
const none = render(zone({listener_state: 'none',
  listen_note: '\u7aef\u53e3 22005 \u4e0a\u6ca1\u6709\u4efb\u4f55\u8fdb\u7a0b\u5728\u76d1\u542c\u2026\u2026\u770b runtime/mihomo.log \u91cc\u7684 listen err'}));
const noneText = rowText(none), noneTitle = rowTitle(none);
check(noneText.includes('\u7aef\u53e3\u6ca1\u5728\u76d1\u542c'), 'none \u884c\u7aef\u53e3\u683c\u8981\u6709\u53ef\u89c1\u7684\u300c\u7aef\u53e3\u6ca1\u5728\u76d1\u542c\u300d \u2192 ' + noneText);
check(!noneText.includes('\u7aef\u53e3\u88ab\u522b\u7684\u670d\u52a1\u5360\u7740'), 'none \u4e0d\u8be5\u8bf4\u6210\u300c\u88ab\u522b\u7684\u670d\u52a1\u5360\u7740\u300d \u2192 ' + noneText);
check(noneTitle && noneTitle.includes('listen err'), 'none \u884c\u7684 title \u8981\u6307\u8def\u5230\u65e5\u5fd7\u91cc\u7684 listen err \u2192 ' + noneTitle);

// \u2500\u2500 3 unknown\uff1a\u5224\u4e0d\u4e86\uff0c\u4e0d\u662f\u6545\u969c \u2500\u2500
const unknown = render(zone({listener_state: 'unknown',
  listen_note: '\u7aef\u53e3 22005 \u6ca1\u95ee\u6e05\u662f\u8c01\u5728\u5e94\u7b54\uff08\u8d85\u65f6\u6216\u56de\u590d\u4e0d\u8ba4\u8bc6\uff09'}));
const unknownText = rowText(unknown), unknownTitle = rowTitle(unknown);
check(!/\u7aef\u53e3\u88ab\u522b\u7684\u670d\u52a1\u5360\u7740|\u7aef\u53e3\u6ca1\u5728\u76d1\u542c/.test(unknownText),
      'unknown \u4e0d\u8bb8\u6302\u6545\u969c\u5fbd\u6807\uff08\u5224\u4e0d\u4e86 \u2260 \u6545\u969c\uff09 \u2192 ' + unknownText);
check(unknownTitle === '', 'unknown \u7684 active \u884c\u4e0d\u8be5\u5e26\u6545\u969c\u7406\u7531 \u2192 ' + unknownTitle);

// \u2500\u2500 4 \u6ca1\u67e5\uff08null\uff09\uff1a\u4ec0\u4e48\u90fd\u4e0d\u8bb8\u8bf4 \u2500\u2500
const notAsked = render(zone({}));
const notAskedText = rowText(notAsked);
check(!/\u7aef\u53e3\u88ab\u522b\u7684\u670d\u52a1\u5360\u7740|\u7aef\u53e3\u6ca1\u5728\u76d1\u542c/.test(notAskedText),
      '\u6ca1\u67e5\u7684\u53e3\u4e0d\u8bb8\u8bf4\u6545\u969c \u2192 ' + notAskedText);
check(rowTitle(notAsked) === '', '\u6ca1\u67e5\u7684 active \u884c title \u8981\u7a7a \u2192 ' + rowTitle(notAsked));
check(notAskedText.includes('22005'), '\u6ca1\u67e5\u4e5f\u7167\u6837\u663e\u793a\u7aef\u53e3\u53f7 \u2192 ' + notAskedText);

// \u2500\u2500 5 \u6545\u969c\u884c\u540c\u65f6\u5f00\u7740\u300c\u5206\u533a\u5173\u95ed\u300d\uff1a\u4e24\u53e5\u90fd\u4e0d\u8bb8\u4e22 \u2500\u2500
const both = render(zone({active: false, listener_state: 'foreign',
  listen_note: '\u7aef\u53e3 22005 \u4e0a\u662f\u522b\u4eba\u7684\u670d\u52a1\u5728\u5e94\u7b54'}), false);
const bothTitle = rowTitle(both);
check(bothTitle && bothTitle.includes('\u522b\u4eba\u7684\u670d\u52a1') && bothTitle.includes('country_zones'),
      '\u5173\u95ed\u72b6\u6001\u4e0e\u6545\u969c\u540c\u65f6\u6210\u7acb\u65f6\uff0c\u4e24\u53e5\u90fd\u8981\u5728 \u2192 ' + bothTitle);
check(rowText(both).includes('\u5206\u533a\u5173\u95ed'), '\u5173\u95ed\u72b6\u6001\u7684\u884c\u5185\u6807\u8bb0\u4e0d\u8be5\u88ab\u6545\u969c\u5fbd\u6807\u9876\u6389 \u2192 ' + rowText(both));

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('zone listener evidence: all checks passed');
"""


class TestZoneRowsListenerEvidence(unittest.TestCase):
    """分区表端口格的 listener 证据：真跑 index.html 的 zoneRows 断言四态（item 67）。"""

    def test_zone_rows_carry_the_listener_evidence(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过分区表 listener 证据断言")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name) for name in ("esc", "zoneRows"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + ZONE_LISTEN_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "分区表 listener 证据断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))


# ── 第三道门：listener_ok 只是「内核收下了配置」，不是「这个口由本池应答」 ──────
# item 61 管「开之前查占用」、item 63 管「停用→启用查占用」，但内核 start / 重建
# listener 的那几秒口是空的：外人占了它，内核 bind 失败只写一行日志、回 204，条目在
# 面板上是绿的。服务端 listener_state（SOCKS5 握手）给出「谁在应答」，面板必须照它改口。
ENTRY_STATE_DRIVER = DRIVER_HEAD + """
function state(e) { return entryState(e).replace(/<[^>]*>/g, ' ').trim(); }
function base(extra) {
  return Object.assign({port: 22005, enabled: true, listener_ok: true, skip_reason: '',
                        state: '', state_label: '', warn_reason: '', listener_state: null,
                        bind_note: ''}, extra);
}

// 口上是别人的服务：绝不许说「运行中」，要点明「不是本池的出口」。
const foreign = base({listener_state: 'foreign',
                      bind_note: '端口 22005 上是别人的服务在应答……现在连到 22005 的不是本池的出口'});
const foreignText = state(foreign);
check(/端口被别的服务占着/.test(foreignText), 'foreign 时状态写「端口被别的服务占着」 → ' + foreignText);
check(!/运行中/.test(foreignText), 'foreign 绝不许说「运行中」 → ' + foreignText);
check(/badge off/.test(entryState(foreign)), 'foreign 仍挂红 badge off → ' + entryState(foreign));
check(/不是本池的出口/.test(entryState(foreign)), 'foreign 的 title 要说明连到的是别人的服务');

// 根本没人听（listener 没建成）：另给一句，别和 foreign 混成一句。
const none = base({listener_state: 'none', bind_note: '端口 22005 上没有任何进程在监听……看 runtime/mihomo.log 里的 listen err'});
const noneText = state(none);
check(/端口没在监听/.test(noneText), 'none 时状态写「端口没在监听」 → ' + noneText);
check(!/运行中/.test(noneText), 'none 绝不许说「运行中」 → ' + noneText);
check(/badge off/.test(entryState(none)), 'none 仍挂红 badge off → ' + entryState(none));
check(/listen err/.test(entryState(none)), 'none 的 title 要指路到日志里的 listen err');

// 本池内核在应答：运行中，title 说清依据（SOCKS5 握手）。
const ok = base({listener_state: 'ok'});
check(/运行中/.test(state(ok)), 'ok 仍是「运行中」 → ' + state(ok));
check(/badge on/.test(entryState(ok)), 'ok 仍用绿色 badge on → ' + entryState(ok));
check(/SOCKS5/.test(entryState(ok)), '「运行中」的 title 要写清依据是 SOCKS5 握手');

// 判不了 / 没查：既不是红故障，也不是绿「运行中」——「unknown 不报警」不等于
// 「unknown 说它在跑」。第三种说法：短徽标 + title 说清「配置被收下、口上没核清」。
// 下一个人别把「不报警」又改回 badge on +「运行中」：那不是不报警，那是一句确认。
function checkUnchecked(label, e) {
  const html = entryState(e), text = state(e);
  check(!/运行中/.test(text), label + ' 绝不许说「运行中」 → ' + text);
  check(!/badge on/.test(html), label + ' 不许用绿色 badge on → ' + html);
  check(!/badge off/.test(html), label + ' 不报警（不用红 badge off）→ ' + html);
  check(/没核清|没问清/.test(html), label + ' 的 title 要说「没核清 / 没问清」→ ' + html);
  check(/收下了配置|配置被收下/.test(html), label + ' 的 title 要说清内核收下了配置 → ' + html);
  check(text.length > 0 && text.length <= 6, label + ' 的徽标要短（≤6 字）→ ' + text);
}
const unknown = base({listener_state: 'unknown', bind_note: '端口 22005 没问清是谁在应答……'});
checkUnchecked('unknown', unknown);
const notChecked = base({listener_state: null});
checkUnchecked('没查（null）', notChecked);
const missing = base({listener_state: undefined});
checkUnchecked('字段缺失', missing);

// 已经停用的条目：先说「已停用」，listener_state 是 unknown 也不许改口。
const off = base({enabled: false, listener_ok: false, listener_state: 'unknown'});
check(/已停用/.test(state(off)), '停用条目照旧写「已停用」 → ' + state(off));

// 没生成（skip_reason）优先于「没核清」，listener_state 是 unknown 也一样。
const skipped = base({listener_ok: false, skip_reason: '成员都被禁用或不可用', listener_state: 'unknown'});
check(/成员都被禁用或不可用/.test(state(skipped)), 'skip_reason 优先 → ' + state(skipped));
const skippedLive = base({listener_state: 'unknown', skip_reason: 'via 节点 TH-Bangkok 不可用'});
check(/via 节点 TH-Bangkok 不可用/.test(state(skippedLive)), '没核清也不许盖过 skip_reason → ' + state(skippedLive));

// 内核根本没应答（!listener_ok）优先于「没核清」：这条压根没生成 listener。
const noCore = base({listener_ok: false, listener_state: 'unknown'});
check(/未生成/.test(state(noCore)), '内核没应答 / 没生成时按原样写「未生成」 → ' + state(noCore));

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('entry state: all checks passed');
"""


class TestEntryStateWording(unittest.TestCase):
    """条目状态徽标：真跑 entryState，喂四种 listener_state 断言（第三道门）。"""

    def _index(self):
        return panel_source()

    def test_entry_state_follows_who_answers_on_the_port(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过条目状态文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in ("esc", "entryState"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + ENTRY_STATE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "条目状态文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))


# ── 第四道「用户的动作」：面板递出去的可粘贴地址也要说清这个口上是谁 ────────────
# 条目表挂了红徽标、测通也会先问一句，但用户真正会照做的是点「连接」把地址粘进客户端。
# 那条链路一旦给出「可粘贴的地址」却不提「口上是别人的服务」，前面的红徽标就白挂了：
# 流量进的是对方的服务（NAS 上 Home Assistant 占着端口那种形态）。
CREDS_DRIVER = DRIVER_HEAD + """
function base(extra) {
  return Object.assign({port: 22007, name: '港-01', mode: 'sticky', enabled: true,
                        credentials: [{user: 'u7', password: 'p7', node: 'HK-01'}],
                        via: '', listener_state: 'ok'}, extra);
}
function warns(e) { return credsWarn(e); }

// 别人的服务占着这个口：警告里必须点名「不是本池的出口」，并且排在那串地址前面。
const foreign = base({listener_state: 'foreign'});
const fw = warns(foreign);
check(/别人的服务在应答/.test(fw), 'foreign 要说「别人的服务在应答」 → ' + fw);
check(/不是本池的出口/.test(fw), 'foreign 要说明流量进的是别人的出口 → ' + fw);
const ftext = credsText(foreign, '127.0.0.1');
check(ftext.indexOf('# \\u26a0') >= 0, '警告要进可复制文本（注释行跟着复制出去）→ ' + ftext.split('\\n')[0]);
check(ftext.indexOf('# \\u26a0') < ftext.indexOf('http://'),
      '警告行排在地址前面（复制出去先看见）+ ' + ftext);
check(/http:\\/\\/u7:p7@127\\.0\\.0\\.1:22007/.test(ftext), 'foreign 也照旧给出带账号的地址 → ' + ftext);

// 根本没人听：另一句话，别和 foreign 混成一句。
const none = base({listener_state: 'none'});
check(/没有任何进程在监听/.test(warns(none)), 'none 要说「没有任何进程在监听」→ ' + warns(none));
check(/listen err/.test(warns(none)), 'none 要指路到日志里的 listen err → ' + warns(none));
check(warns(none) !== warns(foreign), 'none 与 foreign 不许共用一句话');

// 已停用：这个口上根本没有 listener，连接信息必须说清楚（不是「可能连不上」）。
const off = base({enabled: false, listener_state: null});
check(/已停用/.test(warns(off)), '停用条目要说「已停用」→ ' + warns(off));
check(/启用/.test(warns(off)), '停用条目要给出下一步（点启用）→ ' + warns(off));

// 本池在应答 / 判不了 / 没查：不许叫，也不许改地址。
check(warns(base({listener_state: 'ok'})) === '', 'ok 不报警');
check(warns(base({listener_state: 'unknown'})) === '', 'unknown 判不了，不据此报警');
check(warns(base({listener_state: null})) === '', '没查（null）不报警');
// 不报警 ≠ 复制出去的东西可以读起来像已经确认。地址照给，但文本里要留一行
// 「这次没核清 / 没查到」，且是普通注释，不是 ⚠ 报警。
const unknownCopy = credsText(base({listener_state: 'unknown'}), '127.0.0.1');
check(unknownCopy.indexOf('# \\u26a0') < 0, 'unknown 不挂 ⚠ 报警 → ' + unknownCopy);
check(/# .*没核清/.test(unknownCopy), 'unknown 的复制文本要写明这次没核清口上是谁 → ' + unknownCopy);
check(/http:\\/\\/u7:p7@127\\.0\\.0\\.1:22007/.test(unknownCopy), 'unknown 也照给地址 → ' + unknownCopy);
const noLookCopy = credsText(base({listener_state: null}), '127.0.0.1');
check(noLookCopy.indexOf('# \\u26a0') < 0, '没查（null）不挂 ⚠ 报警 → ' + noLookCopy);
check(/# .*没查到/.test(noLookCopy), '没查的复制文本要写明这次没查到 → ' + noLookCopy);
check(/http:\\/\\/u7:p7@127\\.0\\.0\\.1:22007/.test(noLookCopy), '没查也照给地址 → ' + noLookCopy);
const okText = credsText(base({listener_state: 'ok'}), '127.0.0.1');
check(okText.indexOf('\\u26a0') < 0, 'ok 的可复制文本里没有警告行 → ' + okText);
check(/无需认证/.test(credsText(base({listener_state: 'ok', credentials: []}), '127.0.0.1')),
      '没有账号时照旧写「无需认证」');
check(/# via: TH/.test(credsText(base({listener_state: 'ok', via: 'TH-Bangkok'}), '127.0.0.1')),
      'via 行照旧保留');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('creds dialog: all checks passed');
"""


class TestCredsDialogWording(unittest.TestCase):
    """「连接」对话框：真跑 credsWarn / credsText，断言四种口状态（第四道门）。"""

    def test_creds_text_says_who_answers_on_the_port(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过连接信息文案断言")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name)
                           for name in ("modeText", "credsWarn", "credsText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + CREDS_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "连接信息文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))


# ── 重载 toast 只说「成功」，配置层面已经知道有几条没生成 ──────────────────────
RELOAD_TOAST_DRIVER = DRIVER_HEAD + """
// 全部生成：保持原话。
check(/^重载成功：301 节点 \\/ 3 个端口条目$/.test(reloadToastText({nodes: 301, port_entries: 3,
      skipped_entries: [{port: 22001, reason: '已停用'}]})),
      '没有真失败时说「重载成功」（停用不算失败）→ ' +
      reloadToastText({nodes: 301, port_entries: 3, skipped_entries: [{port: 22001, reason: '已停用'}]}));

// 有真失败：条数、端口、原因都要出来，而且不许再说「重载成功」。
const bad = {nodes: 301, port_entries: 2, skipped_entries: [
  {port: 22001, reason: '已停用'},
  {port: 22003, reason: '成员都被禁用或不可用'}]};
const badText = reloadToastText(bad);
check(!/重载成功/.test(badText), '有条目没生成时不许说「重载成功」→ ' + badText);
check(/1 条没生成/.test(badText), '要说几条没生成（停用的不算）→ ' + badText);
check(/22003/.test(badText) && /成员都被禁用或不可用/.test(badText),
      '要带上端口与原因 → ' + badText);
check(changeSkipped(bad).length === 1, 'changeSkipped 只数真失败 → ' + JSON.stringify(changeSkipped(bad)));

// 多条时说明还有别的（toast 一行放不下），且不报错式地吞掉。
const many = {nodes: 10, port_entries: 0, skipped_entries: [
  {port: 22001, reason: 'a'}, {port: 22002, reason: 'b'}]};
check(/2 条没生成/.test(reloadToastText(many)), '多条时数总数 → ' + reloadToastText(many));
check(/等/.test(reloadToastText(many)), '只列第一条，其余用「等」→ ' + reloadToastText(many));

// ── 重载之后逐个端口问过「谁在应答」：证据也要进 toast ──────────────────────
// 生成成功只证明「配置被内核收下了」。回执里带上 listeners 证据之后，一条 listener
// 没建成（别人的服务占着 / 没人听）时 toast 不能再只说「重载成功」。
const okListeners = {nodes: 301, port_entries: 3, skipped_entries: [],
  listeners: [{port: 22001, state: 'ok', note: ''},
              {port: 22002, state: 'ok', note: ''},
              {port: 22003, state: 'ok', note: ''}]};
check(reloadToastText(okListeners) === '重载成功：301 节点 / 3 个端口条目',
      '每个口都是本池在应答时仍是原话 → ' + reloadToastText(okListeners));
check(reloadToastBad(okListeners) === false, '全健康不该标红');

const foreignToast = {nodes: 301, port_entries: 2, skipped_entries: [], listeners: [
  {port: 22001, state: 'ok', note: ''},
  {port: 22002, state: 'foreign', note: '端口 22002 上是别人的服务在应答'}]};
const ft = reloadToastText(foreignToast);
check(!/重载成功/.test(ft), '口上是别人时不许说「重载成功」→ ' + ft);
check(/不是本池在应答/.test(ft), '要说清那几条口不是本池在应答 → ' + ft);
check(/22002/.test(ft) && /别人的服务占着/.test(ft), '要带端口与原因 → ' + ft);
check(reloadToastBad(foreignToast) === true, '有故障要标红');

const noneToast = {nodes: 301, port_entries: 1, skipped_entries: [], listeners: [
  {port: 22003, state: 'none', note: ''}]};
check(/没人在听/.test(reloadToastText(noneToast)), '没人听与「被别人占」分开说 → ' + reloadToastText(noneToast));

// 判不了（unknown）与没查（budget 用完 → null）都不报警：那不是证据。
const quiet = {nodes: 301, port_entries: 2, skipped_entries: [], listeners: [
  {port: 22001, state: 'unknown', note: ''},
  {port: 22002, state: null, note: ''}]};
check(reloadToastText(quiet) === '重载成功：301 节点 / 2 个端口条目',
      'unknown 与没查都不许报警 → ' + reloadToastText(quiet));
check(reloadToastBad(quiet) === false, '拿不准的不标红');

// 两件事同时发生：既没生成、又有一条口是别人在应答，两句话都要在。
const both = {nodes: 301, port_entries: 2, skipped_entries: [{port: 22001, reason: '成员都被禁用或不可用'}],
  listeners: [{port: 22002, state: 'foreign', note: ''}]};
const bt = reloadToastText(both);
check(/1 条没生成/.test(bt) && /不是本池在应答/.test(bt), '两件事都要说 → ' + bt);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('reload toast: all checks passed');
"""


class TestReloadToastText(unittest.TestCase):
    """重载 toast：真跑 reloadToastText，断言「没生成」与「口上不是本池」都不再被藏起来。"""

    def test_reload_toast_reports_skipped_entries(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过重载 toast 文案断言")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name)
                           for name in ("changeSkipped", "changeListenerProblems",
                                        "changeNotApplied", "changeToastText",
                                        "changeToastBad", "reloadToastText",
                                        "reloadToastBad"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + RELOAD_TOAST_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "重载 toast 断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))


# 2026-12-13（item 71）：同一族的最后一处——概览「端口条目」卡只报条数。条目表早就挂了
# listener_state 的红徽标，但概览是主人先看的那一页：一条 listener 被宿主的服务占走时，
# 首页仍然只写「运行中 · 3」。这个驱动真跑 entryCardText，按三种「这条端口不存在」分别断言。
ENTRY_CARD_DRIVER = r"""
const okRows = [
  {port: 22001, enabled: true, listener_state: 'ok', skip_reason: ''},
  {port: 22002, enabled: true, listener_state: 'ok', skip_reason: ''},
  {port: 22003, enabled: true, listener_state: 'ok', skip_reason: ''},
];

// ── 一切正常：卡上就只有条数，不许冒出告警字样（不然天天见的红就没人看了）──
const ok = entryCardText(okRows, 3);
check(ok.html === '3', '全正常时主行只放条数 → ' + ok.html);
check(ok.sub === '', '全正常时没有副行告警 → ' + JSON.stringify(ok.sub));
check(!/⚠/.test(ok.sub), '全正常时不许挂 ⚠');

// ── 口上是别人的服务（NAS 上 HA 占 21063 那种）：卡上要说清楚是哪一条 ──
const foreign = okRows.slice();
foreign[1] = {port: 22002, enabled: true, listener_state: 'foreign', skip_reason: ''};
const f = entryCardText(foreign, 3);
const fText = (f.html + ' ' + f.sub).replace(/<[^>]*>/g, ' ');
check(/1 条口上是别人的服务/.test(fText), '口上是别人时要写明「1 条口上是别人的服务」 → ' + fText);
check(/class="err"/.test(f.sub), '告警副行要用 err 样式（红）→ ' + f.sub);
check(/22002 口上是别人的服务/.test(f.title), 'title 要落到具体端口 → ' + f.title);
check(f.html === '3', '告警时主行仍是条数（390 窄屏主行放不下长句）→ ' + f.html);

// ── 没人听：内核没建成这条 listener，与「被别人占」是两回事，别用同一句话 ──
const none = okRows.slice();
none[2] = {port: 22003, enabled: true, listener_state: 'none', skip_reason: ''};
const nText = (t => (t.html + ' ' + t.sub).replace(/<[^>]*>/g, ' '))(entryCardText(none, 3));
check(/1 条端口没在监听/.test(nText), '没人听时写「端口没在监听」 → ' + nText);
check(!/别人的服务/.test(nText), '没人听不许说成「别人的服务」 → ' + nText);

// ── 没生成（成员没了 / 端口越界）：这条口根本不在内核里，也算条数之外的真话 ──
const skipped = okRows.slice();
skipped[2] = {port: 22003, enabled: true, listener_state: null,
              skip_reason: '成员都被禁用或不可用'};
const sCard = entryCardText(skipped, 3);
const sText = (sCard.html + ' ' + sCard.sub).replace(/<[^>]*>/g, ' ');
check(/1 条没生成/.test(sText), '没生成要单独说 → ' + sText);
check(/22003 没生成（成员都被禁用或不可用）/.test(sCard.title),
      'title 要带端口与后端给的原因 → ' + sCard.title);

// ── 停用条目不是故障：skip_reason 写着「已停用」、listener_state 是 null，一律不许报警 ──
const disabled = okRows.concat([{port: 22004, enabled: false, listener_state: null,
                                 skip_reason: '已停用'}]);
const dCard = entryCardText(disabled, 4);
check(dCard.sub === '', '停用条目不许报警 → ' + JSON.stringify(dCard.sub));
check(dCard.html === '4', '停用条目也算进条数 → ' + dCard.html);

// ── 判不了就不许叫：unknown（超时、回复不认识）与没查（null，内核重建那几秒）──
const unsure = okRows.concat([
  {port: 22005, enabled: true, listener_state: 'unknown', skip_reason: ''},
  {port: 22006, enabled: true, listener_state: null, skip_reason: ''}]);
const uCard = entryCardText(unsure, 5);
check(uCard.sub === '', 'unknown / 没查不许报警（内核重建 listener 那几秒天天有）→ '
      + JSON.stringify(uCard.sub));

// ── 三种一起来：各自说各自的，别合成一句糊话 ──
const mixed = [
  {port: 22001, enabled: true, listener_state: 'ok', skip_reason: ''},
  {port: 22002, enabled: true, listener_state: 'foreign', skip_reason: ''},
  {port: 22003, enabled: true, listener_state: 'none', skip_reason: ''},
  {port: 22004, enabled: true, listener_state: null, skip_reason: '端口超出范围 22000-22999'},
];
const mText = (t => (t.html + ' ' + t.sub).replace(/<[^>]*>/g, ' '))(entryCardText(mixed, 4));
check(/1 条口上是别人的服务/.test(mText) && /1 条端口没在监听/.test(mText)
      && /1 条没生成/.test(mText), '三种故障各自计数 → ' + mText);

// ── 还没拿到 /portentries：退回 /status 的条数，并说清这一页看不出谁在应答 ──
const fb = entryCardText(undefined, 3);
check(fb.html === '3', '兜底路径用 /status 的条数 → ' + fb.html);
check(fb.sub === '', '兜底路径不许瞎告警 → ' + JSON.stringify(fb.sub));
check(/谁在应答/.test(fb.title), '兜底路径的 title 要说明这一页看不出谁在应答 → ' + fb.title);
check(entryCardText(null, 0).html === '0', '没有条目时是 0');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('overview entry card: all checks passed');
"""


# 2026-12-13（item 90）：回执都在，只是没人读。
#
# 每一次「改一下」都会把全部 listener 拆了重建（导入订阅、恢复历史、启停来源、启停节点、
# 存/启停/删条目、分区同步、保存设置、重载），服务端每条回执里都带着重建结果：
#   reload()            → skipped_entries + listeners（每个口上是谁在应答）
#   apply_port_entries() → skipped_entries + applied/reason（这一轮到底下发没下发）
# 可只有「重载」按钮那一句话用了它们，其余 10 处 toast 只说「已启用 / 已保存」。
# 线上会怎么踩：停掉一个来源 → 某条条目的成员全没了 → 这条 listener 不生成 →
# 客户端连那个口直接连不上，而面板只留下「已停用来源」四个字。
# 这组用例真跑渲染器（不是读源码），并按函数逐个断言接线。
CHANGE_RECEIPT_DRIVER = DRIVER_HEAD + """
// ── 这一轮干净：动作那句话原样，不标红 ──────────────────────────────────
const clean = {nodes: 301, port_entries: 3, skipped_entries: [],
               listeners: [{port: 22001, state: 'ok'}, {port: 22002, state: 'ok'}]};
check(changeToastText('已启用来源：301 节点', clean) === '已启用来源：301 节点',
      '干净的回执只留动作自己那句话 → ' + changeToastText('已启用来源：301 节点', clean));
check(changeToastBad(clean) === false, '干净的回执不许标红');

// ── 停用条目是用户的选择，不是失败 ─────────────────────────────────────
const off = {nodes: 301, skipped_entries: [{port: 22001, reason: '已停用'}]};
check(changeToastText('已停用端口 22001', off) === '已停用端口 22001',
      '「已停用」不算失败，不许挂理由 → ' + changeToastText('已停用端口 22001', off));
check(changeToastBad(off) === false, '停用不许标红');

// ── 来源停用 → 成员全没了 → 这一轮根本没生成 listener ────────────────
const gone = {nodes: 0, port_entries: 2,
              skipped_entries: [{port: 22003, reason: '成员都不在节点名单里'}],
              listeners: []};
const gt = changeToastText('已停用来源：0 节点', gone);
check(/没生成/.test(gt), '条目没生成要说出来 → ' + gt);
check(/22003/.test(gt) && /成员都不在节点名单里/.test(gt), '要带端口与服务端给的原因 → ' + gt);
check(changeToastBad(gone) === true, '有条目没生成要标红');

// ── apply_port_entries 回 {applied:false, reason}：条目存下了，但这一轮没下发 ──
const na = {applied: false, reason: '运行时未就绪'};
const nt = changeToastText('已启用端口 22001', na);
check(/没有下发/.test(nt), '没下发不许说成已启用 → ' + nt);
check(/运行时未就绪/.test(nt), '要带服务端给的原因 → ' + nt);
check(/没有 listener/.test(nt), '要说清后果：这个口上没有 listener → ' + nt);
check(changeToastBad(na) === true, '没下发要标红');
// 下发成功但回执里没有 listeners 证据：不许替它下结论（这份回执本来就没有这一项）
check(changeToastBad({applied: true, port_entries: 3, skipped_entries: []}) === false,
      'apply 回执里没有 listeners 时不许瞎报警');

// ── 口上是别人 / 没人听：两句话分开说 ───────────────────────────────
const foreign = {nodes: 301, skipped_entries: [], listeners: [
  {port: 22001, state: 'ok'}, {port: 22002, state: 'foreign'}]};
const ft = changeToastText('已保存端口 22002', foreign);
check(/不是本池在应答/.test(ft) && /别人的服务占着/.test(ft) && /22002/.test(ft),
      'foreign 要说清是别人的服务占着哪个口 → ' + ft);
check(changeToastBad(foreign) === true, 'foreign 要标红');
const none = {nodes: 301, skipped_entries: [], listeners: [{port: 22003, state: 'none'}]};
const net = changeToastText('已启用端口 22003', none);
check(/没人在听/.test(net) && !/别人的服务/.test(net), 'none 与 foreign 分开说 → ' + net);

// ── unknown 与没查（null）不报警：那是「判不了」，不是证据 ─────────────
const unsure = {nodes: 301, skipped_entries: [], listeners: [
  {port: 22001, state: 'unknown'}, {port: 22002, state: null}]};
check(changeToastText('已启用端口 22001', unsure) === '已启用端口 22001',
      'unknown / 没查不许报警 → ' + changeToastText('已启用端口 22001', unsure));
check(changeToastBad(unsure) === false, '拿不准的不标红');

// ── 三件事一起来：各自说各自的，别糊成一句 ───────────────────────────
const mixed = {nodes: 10, skipped_entries: [{port: 22001, reason: '端口超出范围'}],
               listeners: [{port: 22002, state: 'foreign'}], applied: true};
const mt = changeToastText('已保存', mixed);
check(/没生成/.test(mt) && /不是本池在应答/.test(mt), '两件事都要说 → ' + mt);

// ── 重载那一句仍保留自己的口径（节点数 / 条目数）────────────────────
check(reloadToastText({nodes: 301, port_entries: 3, skipped_entries: [],
                       listeners: [{port: 22001, state: 'ok'}]}) === '重载成功：301 节点 / 3 个端口条目',
      '重载全绿时是原话 → ' + reloadToastText({nodes: 301, port_entries: 3, skipped_entries: [],
                                              listeners: [{port: 22001, state: 'ok'}]}));
const rbad = reloadToastText({nodes: 301, port_entries: 2,
                              skipped_entries: [{port: 22003, reason: '成员都被禁用或不可用'}],
                              listeners: []});
check(!/重载成功/.test(rbad) && /没生成/.test(rbad), '重载不干净时不许说「重载成功」→ ' + rbad);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('change receipts: all checks passed');
"""


class TestChangeReceipts(unittest.TestCase):
    """每一次「改一下」的回执都要说这一轮重建 listener 的结果。

    item 90：证据在服务端回执里（skipped_entries / listeners / applied），面板只有
    「重载」那一句读了它——其余十处「已启用 / 已保存」把「有个口现在没有 listener」藏起来。
    第一部分真跑渲染器（`changeToastText` 等）；第二部分按函数逐个断言接线，改回旧的
    一句话 toast 就红。
    """

    FUNCS = ("changeSkipped", "changeListenerProblems", "changeNotApplied",
             "changeToastText", "changeToastBad", "reloadToastText", "reloadToastBad")

    def test_change_receipts_are_rendered_from_the_server_fields(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过改动回执文案断言")
        html = self._html()
        funcs = "\n".join(panel_function(html, name) for name in self.FUNCS)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + CHANGE_RECEIPT_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "改动回执断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_every_mutation_toast_passes_its_receipt(self):
        """每个会重建 listener 的动作都要把回执交给渲染器，而不是各说一句成功。"""
        html = self._html()
        # 这些动作各自拿到 reload 回执或 apply_port_entries 回执，一个都不许漏。
        for name in ("impUrl", "impPath", "restore", "toggleSource",
                     "removeSource", "toggleNode", "syncZones",
                     "savePortEntry", "toggleEntry", "removeEntry", "saveSettings"):
            body = panel_function(html, name)
            self.assertIn("changeToastText(", body,
                          "%s 的 toast 要把这一轮重建 listener 的结果一起说出来" % name)
            self.assertIn("changeToastBad(", body,
                          "%s 要在有故障时标红（toast 的第二个参数）" % name)
        # 重载自己那一句仍在，而且仍是同一份证据（reloadToastText 内部转给 changeToastText）
        self.assertIn("reloadToastText(d)", panel_function(html, "doReload"))
        self.assertIn("changeToastText(",
                      panel_function(html, "reloadToastText"))
        # 订阅刷新与分区同步的回执会带 ok:false（HTTP 仍是 200）：不许渲染成「完成」。
        for name in ("refreshSources", "syncZones"):
            self.assertIn("ok===false", panel_function(html, name),
                          "%s 要看服务端说的 ok:false，不能只读结果数组" % name)
        # 保存设置会当场重算自动条目，回执里带着这件事的结果。
        self.assertIn("zone_sync", panel_function(html, "saveSettings"),
                      "保存设置的 toast 要说分区同步做了什么")
        # 测速：数「成功」的是 measured/usable 两个口径，不是 count（含超时）。
        test_all = panel_function(html, "testAll")
        self.assertIn("measured", test_all)
        self.assertIn("usable", test_all)
        self.assertNotIn("成功", test_all,
                         "「成功 N 个」数的是有键的节点数（超时也算），别再说成功")

    def test_no_mutation_toast_still_claims_success_alone(self):
        """旧写法（只说一句「已保存 / 已启用」）不许留在这些动作里。"""
        html = self._html()
        for stale in ("toast('已启用来源'", "toast('已停用来源'", "toast('已删除来源'",
                      "toast('已删除端口 '", "toast('已保存端口 '", "toast('已恢复："):
            self.assertNotIn(stale, html,
                             "这处 toast 只剩一句成功，回执里的证据又被丢掉了：%s" % stale)
        self.assertNotIn("toast('已保存');refresh()", html, "保存设置只剩一句「已保存」")

    @staticmethod
    def _html():
        return panel_source()


class TestOverviewEntryCard(unittest.TestCase):
    """概览「端口条目」卡：真跑 entryCardText，按 listener 证据断言（item 71）。"""

    def _index(self):
        return panel_source()

    def test_overview_card_speaks_from_listener_evidence(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过概览条目卡断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in ("esc", "entryCardText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + ENTRY_CARD_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "概览条目卡断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_card_is_wired_and_not_overwritten_by_refresh(self):
        # 函数写对了但没人调用是这类改动最容易漏的一步；而 refresh() 若还无条件写
        # textContent，⚠ 副行每次轮询都会被抹掉——这也是故障看不出来的原因。
        html = self._index()
        self.assertTrue("renderEntryCard(PORTENTRIES,PORTENTRIES.length)" in html,
                        "loadPortEntries 要用同一份 listener 证据重画概览卡")
        self.assertTrue("function renderEntryCard(" in html, "缺少 renderEntryCard")
        # 单看子串会被新那行的 `if(...)` 前缀骗过（它包含旧语句），所以按整行比：
        # 旧写法是「无条件」覆盖，会把 ⚠ 副行每次轮询抹掉一次。
        self.assertIsNone(re.search(r"(?m)^\s*\$\('#c-entries'\)\.textContent=s\.port_entries\?\?0;\s*$", html),
                          "refresh 不许无条件覆盖概览条目卡（会把 ⚠ 副行抹掉）")
        self.assertTrue("if(!PORTENTRIES.length)$('#c-entries').textContent=s.port_entries??0;" in html,
                        "refresh 只该在还没拿到 /portentries 时用条数兜底")


NODES_AGE_DRIVER = """
// ── 页头：这一页的数各自是哪一刻的 ──
const full = nodesAgeText({delays_age_s: 180, nodes: [
  {ip: '1.1.1.1', ip_age_s: 3600, quality_age_s: 2 * 3600},
  {ip: '2.2.2.2', ip_age_s: 5 * 3600, quality_age_s: 3 * 3600},
]});
check(full.includes('延迟按 3 分钟前那次测速'), '页头写延迟是哪次测的 → ' + full);
check(full.includes('出口 IP 最旧 5 小时前测得'), '页头报最旧的那一行的出口 IP 年龄（不是平均） → ' + full);
check(full.includes('位置情报最旧 3 小时前查的'), '页头报最旧的位置情报年龄 → ' + full);

// 时间不知道就整句不写：0 秒前 = 「刚测的」，比不说更坏。
const unknown = nodesAgeText({delays_age_s: null, nodes: [{ip: '1.1.1.1'}, {ip: '2.2.2.2'}]});
check(unknown === '2 行不知道出口 IP 是哪次测的', '全不知道时说清「哪次测的」而不编时间 → ' + unknown);
check(!/\\d+ 秒前/.test(unknown), '页头不知道时间时不许出现「N 秒前」 → ' + unknown);
check(!/刚刚|刚测/.test(unknown), '页头不知道时间时不许写「刚刚」');
check(nodesAgeText(null) === '' && nodesAgeText({nodes: []}) === '',
      '什么都没有时页头不写任何话（别留一句看起来像结论的空话）');

// ── 出口 IP 单元格：可见文字只有地址（390 窄屏），测量时点进 title ──
const ipCell = ipCellHtml({ip: '1.2.3.4', ip_age_s: 3600}, 21600);
check(/^<span title="[^"]*">1\\.2\\.3\\.4<\\/span>$/.test(ipCell), '出口 IP 单元格可见文字只放地址 → ' + ipCell);
check(ipCell.includes('1 小时前测得'), '出口 IP 的 title 说清什么时候测的 → ' + ipCell);
check(ipCell.includes('6 小时内复用'), '出口 IP 的 title 说清复用窗口（数字来自服务端） → ' + ipCell);
const ipNoAge = ipCellHtml({ip: '1.2.3.4'});
check(!/\\d+ 秒前/.test(ipNoAge) && !ipNoAge.includes('刚刚'), '没有测量时点时不编时间 → ' + ipNoAge);
check(ipNoAge.includes('不知道'), '没有测量时点时说不知道 → ' + ipNoAge);
check(/^<span class="muted" title="[^"]*">—<\\/span>$/.test(ipCellHtml({})),
      '没有 IP 就是「—」，不是空字符串（title 要说明原因） → ' + ipCellHtml({}));
check(!ipCellHtml({ip: '1.2.3.4', ip_age_s: 3600}, null).includes('复用'),
      '服务端没给窗口时不要凭空写一个窗口数字');

// ── 地理：国家/城市/经纬度也是从那同一份情报来的 ──
const geo = geoCellHtml({country: '美国', city: '洛杉矶', quality_age_s: 7200,
  ip: '5.6.7.8', quality: {lat: 34.0522, lon: -118.2437}}, 172800);
check(geo.includes('美国 · 洛杉矶'), '地理单元格可见文字不变 → ' + geo);
check(geo.includes('34.0522, -118.2437'), '位置列显示经纬度 → ' + geo);
check(geo.includes('出口 IP 5.6.7.8'), '位置列 title 同时给出出口 IP → ' + geo);
check(geo.includes('纬度 34.0522') && geo.includes('经度 -118.2437'),
      '位置列 title 写明纬度/经度 → ' + geo);
check(geo.includes('2 小时前查的'), '地理的 title 说清情报年龄 → ' + geo);
// 缺经纬度字段：如实写「未定位」，不拿国家质心或节点名编一个坐标。
const noCoord = geoCellHtml({country: '美国', city: '洛杉矶', quality_age_s: 7200}, 172800);
check(noCoord.includes('未定位'), '缺经纬度时显示「未定位」 → ' + noCoord);
check(!/\\d+\\.\\d{4},/.test(noCoord.replace(/<[^>]*>/g, ' ')),
      '缺经纬度时不许编造坐标 → ' + noCoord);
const halfCoord = geoCellHtml({country: '美国', city: '洛杉矶',
  quality: {lat: 34.0522}}, 172800);
check(halfCoord.includes('未定位') && !/34\\.0522/.test(halfCoord),
      '只有半个坐标时也按未定位处理，不展示半截坐标 → ' + halfCoord);
const coordOnly = geoCellHtml({quality: {lat: 1.2345, lon: 2.3456}, quality_age_s: 60}, 172800);
check(coordOnly.includes('1.2345, 2.3456') && !coordOnly.includes('未定位'),
      '有经纬度但没有国家/城市时照实显示坐标，不写未定位 → ' + coordOnly);
check(/^<span class="muted" title="[^"]*">—<\\/span>$/.test(geoCellHtml({}, 172800)),
      '没有地理信息就是「—」（title 要说明原因） → ' + geoCellHtml({}, 172800));

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('nodes page numbers: all checks passed');
"""


NODES_COUNT_DRIVER = r"""
const S = sources => ({sources});
const real = sourcesRealNodeTotal(S([
  {enabled: true, file_state: 'ok', merged_count: 3},
  {enabled: false, file_state: 'ok', merged_count: 5},
  {enabled: true, file_state: 'ok', merged_count: 2},
]));
check(real.known === true && real.total === 5,
      '真实节点数 = 启用且可读来源的 merged_count 合计（禁用来源不算） → ' + JSON.stringify(real));
const missing = sourcesRealNodeTotal(S([{enabled: true, file_state: 'ok'}]));
check(missing.known === false, '启用来源缺 merged_count → 未知，不按 0 算');
const unreadable = sourcesRealNodeTotal(S([
  {enabled: true, file_state: 'ok', merged_count: 3},
  {enabled: true, file_state: 'missing', merged_count: 9},
]));
check(unreadable.known === false,
      '有启用来源文件读不到 → 节点数未知，不拿可读来源的和冒充 → ' + JSON.stringify(unreadable));
const noSrc = sourcesRealNodeTotal(S([]));
check(noSrc.known === true && noSrc.total === 0 && noSrc.noSources === true,
      '没有来源 → 明确标记 noSources，而不是拿 0 冒充节点数');
check(sourcesRealNodeTotal(null).known === false, '没有 sources 回执 → 未知');

const nodes = {nodes: [{name: 'a'}, {name: 'b'}], node_count: 2};
check(nodesCountText(nodes, S([{enabled: true, file_state: 'ok', merged_count: 2}]), 2, '')
      === '共 2 行 · 2 个节点',
      '计数 = 行数（合并后）· 运行时实际节点数（与来源页进配置合计一致时只写一个数）');
check(nodesCountText(nodes, S([{enabled: true, file_state: 'ok', merged_count: 2}]), 1, '')
      === '过滤后 1 / 2 行 · 2 个节点',
      '过滤只影响行数，运行时节点数不变');
const mismatch = nodesCountText(nodes,
      S([{enabled: true, file_state: 'ok', merged_count: 5}]), 2, '');
check(mismatch.includes('2 个节点') && mismatch.includes('来源进配置合计 5')
      && mismatch.includes('差异 3') && !/· 5 个节点/.test(mismatch),
      '来源合计与运行时不符：显示运行时数并明确差异，不把来源合计当节点数 → ' + mismatch);
const ghost = nodesCountText({nodes: [{name: 'x'}], node_count: 23},
      S([{enabled: true, file_state: 'ok', merged_count: 298}]), 1, '');
check(ghost.includes('23 个节点') && ghost.includes('来源进配置合计 298')
      && ghost.includes('差异 275') && !/298 个节点/.test(ghost),
      '生产形态 298 vs 23：节点数写 23，298 只作为来源合计与差异出现 → ' + ghost);
const noRuntime = nodesCountText({nodes: [{name: 'a'}]},
      S([{enabled: true, file_state: 'ok', merged_count: 1}]), 1, '');
check(noRuntime.includes('节点数未知') && !/0 个节点/.test(noRuntime),
      '缺运行时 node_count：写未知，不编 0，也不拿来源合计冒充 → ' + noRuntime);
const unknown = nodesCountText(nodes, S([{enabled: true, file_state: 'ok'}]), 2, '');
check(unknown.includes('2 个节点') && unknown.includes('来源进配置数未知')
      && !/0 个节点/.test(unknown),
      '缺 merged_count：运行时数照给，来源合计写未知，不写 0 → ' + unknown);
const srcFail = nodesCountText(nodes, null, 2, '来源挂了');
check(srcFail === '共 2 行 · 2 个节点 · 来源页：节点数没取到：来源挂了',
      '来源回执失败：运行时数照给，来源部分写没取到，不沿用旧数/0 → ' + srcFail);
const empty = nodesCountText({nodes: [], node_count: 0},
      S([{enabled: true, file_state: 'ok', merged_count: 0}]), 0, '');
check(empty === '还没有节点', '空列表且来源确实为 0：写还没有节点 → ' + empty);
const emptyNoSrc = nodesCountText({nodes: [], node_count: 0}, S([]), 0, '');
check(emptyNoSrc.includes('还没有来源'), '没有来源时写还没有来源 → ' + emptyNoSrc);
const emptyWithReal = nodesCountText({nodes: [], node_count: 0},
      S([{enabled: true, file_state: 'ok', merged_count: 5}]), 0, '');
check(emptyWithReal.includes('运行时 0 个节点') && emptyWithReal.includes('差异 5')
      && !/共 0 行/.test(emptyWithReal),
      '行空但来源页有数：运行时 0 与来源合计 5 分开写，不写 0 行 → ' + emptyWithReal);
check(nodesCountText(null, S([]), 0, '').includes('节点列表没取到'),
      '节点回执缺 nodes 数组：照实说没取到');
if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('nodes count: all checks passed');
"""


class TestNodesPageCleanup(unittest.TestCase):
    """item 210：节点页精简（无批量/导出/勾选/来源下拉/旧列）+ 计数与来源页同源。"""

    def _html(self):
        return panel_source()

    def test_removed_controls_and_trimmed_columns(self):
        html = self._html()
        for name in ("exportSelected", "bulkToggle", "clearSelection", "syncSelAll",
                     "toggleSel", "toggleAllNodes"):
            self.assertNotRegex(html, r"\bfunction\s+%s\s*\(" % name,
                                "节点页旧函数 %s 没删干净" % name)
        for needle in ('导出所选配置', '批量禁用', '批量启用', '清空勾选',
                       'src-filter', 'src-filter-info', 'sel-all', 'node-ck'):
            self.assertNotIn(needle, html, "节点页还残留已删控件：%s" % needle)
        self.assertNotRegex(html, r"\bSELECTED\b",
                            "节点页的 SELECTED 集合没删干净（PE_SELECTED 是端口页的，保留）")
        head = re.search(r'<tr id="nodes-head">(.*?)</tr>', html, re.S)
        self.assertIsNotNone(head, "找不到节点表头 #nodes-head")
        ths = re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), re.S)
        self.assertEqual(["序号", "节点", "延迟", "出口 IP", "地理位置", "状态", "操作"], ths,
                         "节点页列 = 序号/节点/延迟/出口 IP/地理位置/状态/操作")
        for old in ("类型", "标签", "最短路径", "纯度", "关键词", "可用"):
            self.assertNotIn(old, ths, "旧列「%s」还没删" % old)
        for cls in ("col-type", "col-tags", "col-path", "col-qscore"):
            self.assertNotIn(cls, html, "旧列 class %s 残留" % cls)
        for name in ("qcell", "qualityCoverageNote", "pathCell", "tagText"):
            self.assertNotRegex(html, r"\bfunction\s+%s\s*\(" % name,
                                "已删列的前端函数 %s 没删干净" % name)
        self.assertNotIn("TAG_TEXT", html)
        self.assertIn("geoCellHtml(n,IPQ_TTL,d.ipq_health)", html,
                      "地理位置列要渲染经纬度（geoCellHtml）")
        self.assertIn("ipCellHtml(n,IP_TTL,d.ipq_health)", html,
                      "出口 IP 列照旧显示地址")
        self.assertIn("availCell(n,max)", html, "状态列照旧只认服务端 availability")
        self.assertIn('data-act="node-toggle"', html, "操作列保留启停入口（单节点/同 IP 组走 bulk）")
        onclick = panel_function(html, "onClick")
        self.assertIn("act==='node-toggle'", onclick)
        self.assertIn("toggleNode(b)", onclick)

    def test_nodes_count_matches_sources_page_and_edges(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，节点数口径没法验（没验不算通过）。")
        html = self._html()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("sourcesRealNodeTotal", "runtimeNodeTotal",
                                       "nodesCountText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + NODES_COUNT_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "节点数口径断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))
        self.assertIn("nodes count: all checks passed", proc.stdout)

    def test_nodes_count_refreshes_on_load_and_source_changes(self):
        html = self._html()
        load_nodes = panel_function(html, "loadNodes")
        self.assertIn("api('/api/v1/sources')", load_nodes,
                      "loadNodes 要拉来源回执，节点数与来源页同源")
        self.assertIn("paintNodesCount(d,src,rows.length,srcErr)", load_nodes,
                      "节点数要用同一份 nodes/sources 回执画出来")
        self.assertIn("节点数没取到：", load_nodes,
                      "首次/刷新失败要写没取到，不能沿用旧数或写 0")
        self.assertIn("const el=$('#nodes-count');", load_nodes)
        self.assertNotIn("/api/v1/nodes/export", load_nodes,
                         "节点页渲染不得再调导出接口")
        self.assertNotIn("/api/v1/nodes/test", load_nodes,
                         "节点页渲染不得触发额外测速/IP 分析")
        load_sources = panel_function(html, "loadSources")
        self.assertIn("paintNodesCount(NODE_PAYLOAD,d,NODE_SHOWN_ROWS,'')", load_sources,
                      "导入/刷新来源后要用新来源回执同步节点页计数")
        self.assertIn("paintNodesCount(NODE_PAYLOAD,null,NODE_SHOWN_ROWS", load_sources,
                      "来源回执失败时计数要写没取到，不沿用旧数")
        self.assertIn('id="nodes-count" class="muted" style="font-size:12px;margin:0 0 8px">正在读取节点数…</div>',
                      html, "首次加载先显示「正在读取节点数…」，不写 0")
        self.assertIn("loadNodes().catch(", html, "进节点页/点刷新要走 loadNodes")
        self.assertIn("loadSources();loadNodes()", html,
                      "导入/启停来源等路径要一起刷新来源与节点列表")
        restore = panel_function(html, "restore")
        self.assertIn("loadHistory();loadSources();loadNodes();refresh()", restore,
                      "恢复历史会改来源与节点数，成功后要刷新历史/来源/节点并重画计数")


class TestNodesPageNumbers(unittest.TestCase):
    """节点页（最常看的一页）每个数都要说明它是哪一刻的（item 78 之后同一族）。

    2026-12-13：出口 IP 6 小时内复用、IP 情报 48 小时内复用——都是该省外部请求的设计，
    但复用来的和刚探的在单元格里长得一模一样：`1.2.3.4 · 92`。而这一页正是拿来挑节点、
    勾进端口条目、判断「这条链出口落在哪」的。所以页头报最旧的那个年龄、单元格 title
    报这一行的年龄，给不出时间就说不知道（不写「0 秒前」= 「刚测的」）。
    """

    def _index(self):
        return panel_source()

    def test_cells_and_header_say_when_the_numbers_were_measured(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过节点页时间断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in
                          ("esc", "ageText", "infoAgeNote", "geoCoords", "geoCoordText",
                           "ipqExportState", "ipqRecoveryText", "ipqRowNote",
                           "nodeProbeFailure", "nodeProbeWhy",
                           "ipCellHtml", "geoCellHtml", "nodesAgeText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + NODES_AGE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "节点页时间断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_the_page_actually_renders_it(self):
        # 函数写对了但没人调用，是这类改动最容易漏的一步。
        html = self._index()
        self.assertIn('<div id="nodes-age"', html, "页面要有放这句话的位置")
        self.assertIn("ageEl.textContent=t;", html, "loadNodes 要把页头那句话写进去")
        self.assertIn("ipCellHtml(n,IP_TTL,d.ipq_health)", html,
                      "行渲染要用带时间的出口 IP 单元格，并拿同一份 ipq_health 说清空的原因")
        self.assertIn("geoCellHtml(n,IPQ_TTL,d.ipq_health)", html,
                      "行渲染要用地埋单元格，并拿同一份 ipq_health 说清空的原因")
        self.assertIn("function geoCoords(", html,
                      "经纬度渲染要走 geoCoords（item 206 接入点）")
        self.assertNotIn("qcell(", html, "节点页不再有纯度列/纯度格")
        self.assertNotIn(">纯度</th>", html, "节点页不再有纯度列")
        self.assertIn("IP_TTL=(typeof d.ip_ttl_s==='number')?d.ip_ttl_s:null;", html,
                      "出口 IP 的复用窗口来自服务端，别在面板里写死")
        self.assertIn("IPQ_TTL=(typeof d.ipq_ttl_s==='number')?d.ipq_ttl_s:null;", html,
                      "情报的复用窗口来自服务端，别在面板里写死")


# ── 出口 IP / 纯度这条路：失败 / 部分源 / 关掉 / 全绿 四种话术 ──
# item 115 的实况：四个源里 ip-api 批量是唯一没有 try/except 的，它一抛错整轮就没了；
# 而 1 个源算出的「纯度 100」与 4 个源的 100 在节点页格子里长得一模一样。服务端现在
# 给 status.ipq_health（时点 / 失败次数 / 每个源答了几个 / 预算与上限截掉多少），
# 面板只照抄：这里真跑 index.html 里的 ipqHealthText 与 qcell，改回「裸分数」或
# 「未知年龄写 0」就红。
IPQ_HEALTH_DRIVER = r"""
IPQ_SRC_TOTAL = 4;
const FULL_SRC = {
  'ip-api': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'ipapi.is': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'proxycheck': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'stopforumspam': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
};
const BASE = {
  enabled: true, has_data: true, failures: 0, last_status: 'ok',
  last_run_ts: 100, last_run_age_s: 300, last_ok_ts: 100, last_ok_age_s: 300,
  last_fail: {ts: null, age_s: null, reason: '', source: ''},
  skipped_budget: 0, skipped_cap: 0, sources: FULL_SRC, auto_test_s: 1800,
  budget_s: 45, max_ips: 40, last_run: {probed: 2, quality_updated: true},
  last_skip: null,
};

// ① 全绿：说清是哪一刻刷的，不许出现「失败」。
let t = ipqHealthText(BASE);
check(t.includes('按 5 分钟前那次刷新'), '全绿：说清这一栏是哪一刻刷的 → ' + t);
check(t.includes('4/4 个源都答上来了'), '全绿：说清四个源都答上来了 → ' + t);
check(!t.includes('失败'), '全绿：不许出现「失败」 → ' + t);
check(!t.includes('只有手动测速'), '全绿：没在失败就不谈重试 → ' + t);

// ①-b 全绿（没有任何源失败）但有一个源「问到了、没拿到情报」：check_ip_quality 里
// ok 只表示这一轮没有源失败；_ipq_query_ipapi 对 bogon 回 (None, None)、
// _ipq_query_proxycheck 在响应缺行时也回 (None, None)，那时是 asked=1 / answered=0 /
// failed=0，last_status 照样是 ok。面板不许把它读成「都答上来了」。
const NO_INTEL_SRC = Object.assign({}, FULL_SRC, {
  'ipapi.is': {ok: true, asked: 1, answered: 0, failed: 0, reason: ''},
});
const OK_NO_INTEL = Object.assign({}, BASE, {sources: NO_INTEL_SRC});
t = ipqHealthText(OK_NO_INTEL);
check(!t.includes('4/4 个源都答上来了'), 'ok·一源零回答：不许再写「4/4 个源都答上来了」 → ' + t);
check(t.includes('3/4 个源答上来'), 'ok·一源零回答：按各源 answered>0 数出 3/4 → ' + t);
check(t.includes('ipapi.is'), 'ok·一源零回答：点名那个源 → ' + t);
check(t.includes('没有可用情报'), 'ok·一源零回答：说清是「问到了但没有可用情报」 → ' + t);
check(!t.includes('没问过'), 'ok·一源零回答：这是问过没情报，不是没问过 → ' + t);
check(!t.includes('失败'), 'ok·一源零回答：没有源失败，就不许说「失败」 → ' + t);

// 零回答的源如果自己带了 reason（proxycheck 缺行等），照抄它，不自己编。
const NO_INTEL_REASON_SRC = Object.assign({}, FULL_SRC, {
  'proxycheck': {ok: true, asked: 2, answered: 0, failed: 0,
                 reason: '响应里没有这个 IP 那一行'},
});
t = ipqHealthText(Object.assign({}, BASE, {sources: NO_INTEL_REASON_SRC}));
check(t.includes('proxycheck') && t.includes('响应里没有这个 IP 那一行'),
      'ok·一源零回答：带上那个源自己的 reason → ' + t);
check(!t.includes('4/4 个源都答上来了'), 'ok·一源零回答（带 reason）：不许写「4/4」 → ' + t);

// ② 部分源：1/4 源答上来，分数照算但不是全量判据。
const PART_SRC = Object.assign({}, FULL_SRC, {
  'ipapi.is': {ok: false, asked: 2, answered: 0, failed: 2, reason: '超时'},
  'proxycheck': {ok: false, asked: 2, answered: 0, failed: 2, reason: 'HTTP 503'},
  'stopforumspam': {ok: false, asked: 2, answered: 0, failed: 2, reason: '回执不是 JSON'},
});
const PARTIAL = Object.assign({}, BASE, {
  last_status: 'partial', failures: 2, sources: PART_SRC,
  last_ok_ts: null, last_ok_age_s: null,
  last_fail: {ts: 1, age_s: 60, reason: 'ipapi.is 超时、proxycheck HTTP 503',
              source: 'ipapi.is'},
});
t = ipqHealthText(PARTIAL);
check(t.includes('只有 1/4 个源答上来'), '部分源：说清这一轮只有几个源答上来 → ' + t);
check(t.includes('ipapi.is') && t.includes('超时'), '部分源：说清是哪个源、为什么 → ' + t);
check(t.includes('不等于全量判据'), '部分源：说明 1/4 源的 100 不是全量判据 → ' + t);
check(t.includes('此后已连续失败 2 次'), '部分源：说清此后连续失败了几次 → ' + t);
check(t.includes('约每 30 分钟一轮自动测速'), '部分源：说清下一轮自动测速会重试 → ' + t);
check(!t.includes('只有手动测速'), '自动测速开着时不许说「只有手动测速」 → ' + t);

// ②-b 部分源里「问过没情报」与「这一轮没问过」是两件事，必须是两句不同的话：
// ipapi.is 问过 1 次、答上来 0 次、没失败（bogon 出口 IP）；stopforumspam 一次都没问
// （批量源挂了就不再打逐 IP 源）；proxycheck 是真失败。
const MIX_SRC = {
  'ip-api': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'ipapi.is': {ok: true, asked: 1, answered: 0, failed: 0, reason: ''},
  'proxycheck': {ok: false, asked: 2, answered: 0, failed: 2, reason: 'HTTP 503'},
  'stopforumspam': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
};
const MIXED = Object.assign({}, BASE, {
  last_status: 'partial', failures: 1, sources: MIX_SRC,
  last_ok_ts: null, last_ok_age_s: null,
  last_fail: {ts: 1, age_s: 60, reason: 'proxycheck HTTP 503', source: 'proxycheck'},
});
t = ipqHealthText(MIXED);
check(t.includes('1/4 个源答上来'), '混合·部分源：只有 answered>0 的源算答上来（1/4） → ' + t);
check(t.includes('proxycheck') && t.includes('HTTP 503'), '混合·部分源：失败的源带原因 → ' + t);
const segNoIntel = t.split('；').filter(s => s.includes('没有可用情报'));
check(segNoIntel.length === 1, '混合·部分源：只有一句「问到但没有可用情报」 → ' + t);
check(!!segNoIntel[0] && segNoIntel[0].includes('ipapi.is'),
      '混合·部分源：点名「问过没情报」的源 → ' + t);
check(!!segNoIntel[0] && !segNoIntel[0].includes('stopforumspam'),
      '混合·部分源：「没问过」的源不许混进「没情报」那句 → ' + t);
const segNever = t.split('；').filter(s => s.includes('没问过'));
check(segNever.length === 1, '混合·部分源：只有一句「这一轮没问过」 → ' + t);
check(!!segNever[0] && segNever[0].includes('stopforumspam'),
      '混合·部分源：「没问过」那句要点名是哪个源 → ' + t);
check(!!segNever[0] && !segNever[0].includes('没有可用情报'),
      '混合·部分源：没问过与没情报是两句不同的话 → ' + t);

// ③ 失败：一次都没成功过、出口 IP 更新了但纯度没更新、自动测速关着。
const FAILED = Object.assign({}, BASE, {
  last_status: 'fail', failures: 3, has_data: false, auto_test_s: 0,
  last_ok_ts: null, last_ok_age_s: null, sources: PART_SRC,
  last_fail: {ts: 1, age_s: 90, reason: 'ip-api 批量失败：超时', source: 'ip-api'},
  last_run: {probed: 2, quality_updated: false, ips_saved: true},
});
t = ipqHealthText(FAILED);
check(t.includes('失败') && t.includes('ip-api 批量失败'), '失败：带上原因与源名 → ' + t);
check(t.includes('已连续失败 3 次'), '失败：说清连续失败了几次 → ' + t);
check(t.includes('还没有成功刷新过'), '失败：一次没成功过就照实说 → ' + t);
check(t.includes('出口 IP 已经写盘，但纯度没有更新'),
      '失败：说清出口 IP 更新了、纯度没更新 → ' + t);
check(t.includes('只有手动测速才会重试'),
      'auto_test_s=0 时必须说「只有手动测速才会重试」 → ' + t);
check(!t.includes('定时'), 'auto_test_s=0 时不许假装有个定时器 → ' + t);
check(!/\d+ 秒前/.test(t), '失败文案里不许出现「N 秒前」的假时间 → ' + t);

// ④ 关掉了：是「关掉了」，不是「没有数据」；现存的分数要说清是关掉前刷的。
const OFF = Object.assign({}, BASE, {enabled: false, last_ok_age_s: 600});
t = ipqHealthText(OFF);
check(t.includes('已关闭'), '关掉：说清开关是关的 → ' + t);
check(t.includes('关掉了') && t.includes('不是没有数据'),
      '关掉：这是「关掉了」，不是「没有数据」 → ' + t);
check(t.includes('最后一次全绿在 10 分钟前'), '关掉：现存分数说清是关掉前刷的 → ' + t);
check(!t.includes('只有手动测速'), '关掉：不谈重试（它本来就不会跑） → ' + t);

// 一次都没刷过：写「还没有刷新过」，不是「0 秒前」。
const NEVER = Object.assign({}, BASE, {
  last_run_ts: null, last_run_age_s: null, last_ok_ts: null, last_ok_age_s: null,
  has_data: false, last_status: 'none', last_run: null,
});
t = ipqHealthText(NEVER);
check(t.includes('还没有刷新过'), '从没刷过：写「还没有刷新过」 → ' + t);
check(!/\d+ 秒前/.test(t) && !/0 秒/.test(t), '从没刷过：绝不写 0 → ' + t);

// 重启后只读回旧记录：知道有数据、但不知道是哪次刷的（绝不写 0）。
const RESTARTED = Object.assign({}, BASE, {
  last_run_ts: null, last_run_age_s: null, last_ok_ts: null, last_ok_age_s: null,
});
// 四种形态都用应用真会产生的回执形状：
// 空回执 {}（STATUS 初值，面板还没取到过 /status）/ 有别的键但没有 process（老服务端）/
// process.started_ts=null / 有起点。
const nowIpq = nowSec();
const P_NO_RECEIPT = {};                 // STATUS 的初值就是 {}，不是 null
const P_MISSING = {port_range: {first: 20000, last: 20999}};
const P_NULL = {process: {started_ts: null, started_age_s: null}};
const P_OK = {process: {started_ts: nowIpq - 7200, started_age_s: 7200}};
t = ipqHealthText(RESTARTED, P_OK);
check(t.includes('不知道是哪次刷的'), '未知年龄：写「不知道是哪次刷的」 → ' + t);
check(!/\d+ 秒前/.test(t) && !/0 秒/.test(t), '未知年龄：绝不写 0 → ' + t);

// 「这个进程启动前」要有落点（item 140 的 status.process），四种形态分开说：
// 空回执 / 回执里没有 process 字段 / started_ts 为 null / 有起点——四句不同，都不编时间。
// 判据是「面板有没有取到过回执」，不能只判 st == null：真界面传的是 STATUS 的初值 {}。
const restartedOk = ipqHealthText(RESTARTED, P_OK);
check(restartedOk.includes('早于 ' + clockText(nowIpq - 7200) + ' 这次启动（2 小时前）刷的'),
      '起点可用：写「早于 <时刻> 这次启动（<年龄>）刷的」 → ' + restartedOk);
check(!restartedOk.includes('是这个进程启动前刷的'),
      '起点可用时不再说没有落点的「这个进程启动前」 → ' + restartedOk);
// 空回执 {} 是「面板还没取到过 /status」——面板自己的缺失，不许说成服务端的毛病。
const restartedNoReceipt = ipqHealthText(RESTARTED, P_NO_RECEIPT);
check(restartedNoReceipt.includes('面板还没取到状态回执')
      && restartedNoReceipt.includes('不知道这次进程是哪一刻起的（刷新后再看）'),
      '空回执 {}：说清面板还没拿到，刷新后再看 → ' + restartedNoReceipt);
check(!restartedNoReceipt.includes('这个服务端没给进程起点'),
      '空回执 {}：不许说成「这个服务端没给进程起点」 → ' + restartedNoReceipt);
check(!/刚启动|刚刚|0 秒前/.test(restartedNoReceipt),
      '空回执 {}：也不许编时间 → ' + restartedNoReceipt);
check(ipqHealthText(RESTARTED, null) === restartedNoReceipt
      && ipqHealthText(RESTARTED, undefined) === restartedNoReceipt,
      '{} / null / undefined 是同一件事（面板还没取到回执）');
// processStart() 的语义不动：空回执对它仍是「这份回执里没有起点」，区别在调用方。
const emptyStart = processStart(P_NO_RECEIPT);
check(emptyStart.known === false && emptyStart.why === 'missing',
      'processStart() 语义不变：空回执仍是 missing，区分在 ipqHealthText 的判据');
const restartedNull = ipqHealthText(RESTARTED, P_NULL);
check(restartedNull.includes('是这个进程启动前刷的')
      && restartedNull.includes('服务端不知道这次进程是哪一刻起的'),
      '起点 null：保留原句 + 说清服务端不知道 → ' + restartedNull);
const restartedMissing = ipqHealthText(RESTARTED, P_MISSING);
check(restartedMissing.includes('是这个进程启动前刷的')
      && restartedMissing.includes('这个服务端没给进程起点'),
      '有别的键但没有 process：保留原句 + 说清这个服务端没给 → ' + restartedMissing);
const fourStates = [restartedOk, restartedNoReceipt, restartedNull, restartedMissing];
check(new Set(fourStates).size === 4, '起点四态必须是四句不同的话');
fourStates.forEach((s, i) => {
  check(!/刚启动|刚刚|0 秒前/.test(s), '第 ' + i + ' 态不许编时间 → ' + s);
});

// 预算与上限截断：正常运营里常常不是 0，要说出来。
const CUT = Object.assign({}, BASE, {skipped_budget: 3, skipped_cap: 2});
t = ipqHealthText(CUT);
check(t.includes('预算截掉 3 个节点') && t.includes('上限截掉 2 个 IP'),
      '说清被预算与上限截掉多少 → ' + t);

// 源清单拿不到（老服务端 / 字段缺失）：退回 4 个但不点名任何源，也不许编「都答上来了」。
t = ipqHealthText(Object.assign({}, BASE, {sources: null}));
check(!t.includes('4/4 个源都答上来了'), '源清单拿不到：不许编「4/4 个源都答上来了」 → ' + t);
check(t.includes('源清单没拿到'), '源清单拿不到：照实说没拿到 → ' + t);
check(!/ipapi\.is|proxycheck|stopforumspam/.test(t), '源清单拿不到：文案里不点名 → ' + t);
t = ipqHealthText(Object.assign({}, BASE, {sources: null, last_status: 'partial'}));
check(!/ipapi\.is|proxycheck|stopforumspam/.test(t), '源清单拿不到（部分源）：文案里也不点名 → ' + t);
check(!/\b0\/4\b/.test(t), '源清单拿不到（部分源）：不许编「0/4 个源答上来」 → ' + t);

// 老服务端没有 ipq_health：说没拿到，不许编一段「一切正常」。
check(ipqHealthText(null).includes('没拿到'), '没有 ipq_health 时说没拿到');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('ipq health text: all checks passed');
"""


class TestIpqHealthText(unittest.TestCase):
    """出口 IP / 纯度这条路的四种话术 + 纯度格覆盖度（真跑面板函数，item 115）。"""

    def _index(self):
        return panel_source()

    def test_health_text_and_coverage(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过 ipq 健康文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in
                          ("esc", "ageText", "clockText", "nowSec", "processStart",
                           "statusReceipt", "infoAgeNote",
                           "ipqRecoveryText", "ipqHealthText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + IPQ_HEALTH_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "ipq 健康文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_refresh_hands_ipq_health_to_the_overview_hint(self):
        # 函数写对了但没人调用，是这类改动最容易漏的一步。
        html = self._index()
        self.assertIn('id="home-ipq-hint"', html, "概览要有放这句话的位置")
        self.assertIn("ipqHint.textContent=ipqHealthText(s.ipq_health,s)", html,
                      "refresh() 要把 status.ipq_health 与同一份 status.process 递给概览提示")

    def test_nodes_page_renders_the_purity_health_line(self):
        html = self._index()
        self.assertIn('<div id="nodes-ipq"', html, "节点页要有放这句话的位置")
        self.assertIn("const t=ipqHealthText(d.ipq_health,STATUS);", html,
                      "loadNodes 要把 /api/v1/nodes 的 ipq_health 与 status.process 的"
                      "来源 STATUS 一起传进去")
        self.assertNotIn("qcell(", html, "纯度列已删，节点页不再渲染纯度格")
        self.assertNotIn("IPQ_SRC_TOTAL", html,
                         "纯度格删掉后不再需要面板侧的源数常量")

    def test_routes_expose_the_ipq_receipt(self):
        with open(os.path.join(ROOT, "mihomo_pool", "adapters", "web", "handler.py"),
                  encoding="utf-8") as fh:
            server = fh.read()
        self.assertIn('"ipq_health": pool.ipq_health_view()', server,
                      "/api/v1/nodes 要带 ipq_health（节点页那句话与行同源）")
        self.assertIn('"ipq": getattr(res, "ipq", None)', server,
                      "手动测速的回执要带这一轮 ipq 的结果，不许再丢掉")


# ── 「偏慢 / timeout」是某一轮测速的结论：徽标自带时刻，页面那行提示说清去哪看 ──
# 端口页那行提示以前只写「测速超门限、timeout、没测过」，读起来像此刻的事实；而同一个
# 结论在换订阅 / 重启 / 几小时不测速之后可能早就不成立。现在服务端把「按 N 分钟前那次
# 测速 / 不知道是哪次测的」写进原因文字（徽标与 title 都是它），这里钉住两件事：
# 提示里不再有「此刻的探测」这种口气，且面板不自己再算一次年龄（两处算 = 迟早打脸）。
PORS_HINT_DRIVER = """
const hint = portsHint({first: 22000, last: 22999, source: 'file'});
check(hint.includes('22000-22999') && hint.includes('文件'), '端口范围与来源照旧写出来 → ' + hint);
check(hint.includes('慢但可用') && hint.includes('实测不通'),
      '三态判据照旧写出来（可用 / 慢但可用 / 实测不通） → ' + hint);
check(hint.includes('某一轮测速') && hint.includes('不是此刻的探测'),
      '说清「偏慢 / timeout」是某一轮测速的结论，不是此刻的探测 → ' + hint);
check(hint.includes('不知道是哪次测的'),
      '说清给不出时刻时服务端会明写「不知道」 → ' + hint);
// 面板不许自己再算一次年龄（两处算 = 迟早互相打脸）：提示里不出现「N 分钟前」。
check(!/\\d+\\s*(秒|分钟|小时|天)前/.test(hint), '提示不自己算年龄 → ' + hint);
const def = portsHint({first: 20000, last: 20999, source: 'default'});
check(def.includes('默认'), '来源缺省时写「默认」 → ' + def);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('ports hint: all checks passed');
"""


class TestPortsHintText(unittest.TestCase):
    """端口页提示：三态判据 + 「这些提示是哪一轮测速的」（改回旧话术就红）。"""

    def _index(self):
        return panel_source()

    def test_ports_hint_explains_the_three_states_and_the_round(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过端口页提示断言")
        html = self._index()
        funcs = panel_function(html, "portsHint")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(DRIVER_HEAD + funcs + PORS_HINT_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "端口页提示断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_the_page_actually_calls_it(self):
        # 函数写对了但接线还是旧的那串内联文字，页面上看不出任何变化。
        html = self._index()
        self.assertIn("$('#ports-hint').textContent=portsHint(PORTMETA);", html,
                      "端口页提示要用 portsHint(PORTMETA)")
        # 旧写法是按整行比：新代码里若还留着旧的字符串拼接，这句话就不该再出现。
        self.assertIsNone(
            re.search(r"(?m)^\s*\+'chain 条目的状态看三态：可用 / 慢但可用（测速超门限、timeout、"
                      r"没测过——出口不变，只写提示）/ 实测不通（「测通」明确失败）；"
                      r"手写的 via 不会被改写。';$", html),
            "旧的整段内联提示要删掉（否则两条说明并存，一条说错）")

# ── item 100：链式推荐的三个数都读起来像「全部」，实际是截断后的一小段 ──────────
# 服务端把「有数值的节点数」/「真当中转的池」/「截断前的待救数」/「这次列了几条」/
# 「猜不出位置几个」分开报（test_mgr.TestChainSuggest 钉），面板必须照着说：
# 一个数都不许冒充全部；有待救节点时空态不许再说「全部在门限内」。
CHAIN_HINT_DRIVER = DRIVER_HEAD + """
// \u2500\u2500 1 \u751f\u4ea7\u5f62\u72b6\uff1a64 \u4e2a\u6709\u6570\u503c\u3001\u771f\u5f53\u4e2d\u8f6c\u53ea\u6709 20 \u4e2a\uff1b\u5f85\u6551 30\u3001\u5217\u51fa 12\u3001\u53e6\u6709 3 \u4e2a\u6ca1\u4f4d\u7f6e \u2500\u2500
const prod = chainHintText({alive: 64, transits_used: 20, needing: 30, shown: 12,
                            skipped_no_geo: 3, no_candidates: 4, not_improved: 6,
                            candidates_min: 2, candidates_max: 3, delays_age_s: 720});
check(prod.includes('\u6709\u6d4b\u901f\u6570\u503c\u7684\u8282\u70b9 64 \u4e2a'), 'N>K\uff1a\u8981\u8bf4\u6e05\u6709\u6570\u503c\u7684\u8282\u70b9\u6570 \u2192 ' + prod);
check(prod.includes('\u53d6\u6700\u5feb\u7684 20 \u4e2a\u5f53\u4e2d\u8f6c'), 'N>K\uff1a\u8981\u8bf4\u6e05\u53ea\u6709\u6700\u5feb\u7684 20 \u4e2a\u5f53\u4e2d\u8f6c \u2192 ' + prod);
check(!prod.includes('\u6709\u6d4b\u901f\u6570\u503c\u7684\u4e2d\u8f6c'), '\u4e0d\u8bb8\u518d\u628a alive \u5199\u6210\u300c\u4e2d\u8f6c\u300d \u2192 ' + prod);
check(prod.includes('\u9700\u8981\u6551\u7684 30 \u4e2a'), 'M>L\uff1a\u8981\u8bf4\u622a\u65ad\u524d\u7684\u5f85\u6551\u6570 \u2192 ' + prod);
check(prod.includes('\u8fd9\u6b21\u5217\u51fa\u524d 12 \u4e2a'), 'M>L\uff1a\u8981\u8bf4\u8fd9\u6b21\u5217\u51fa\u51e0\u6761 \u2192 ' + prod);
check(prod.includes('另有 5 个受 limit 截断，没列出'), '受 limit 截断要按相减算出来 → ' + prod);
check(prod.includes('另有 4 个排不出候选，没法救'), '排不出候选要单独说 → ' + prod);
check(prod.includes('另有 6 个链式只会更慢，没法救'), '链式更慢要单独说 → ' + prod);
check(!prod.includes('另有 18 个没列出'), '不许再把四种原因合成 needing-shown 一个差 → ' + prod);
check(prod.includes('每条给 2–3 个候选'), '候选数要报这次各行的实际 min–max → ' + prod);
check(!prod.includes('每条给 3 个候选'), '池里不足 3 个时不许再写「每条给 3 个」 → ' + prod);
check(prod.includes('\u53e6\u6709 3 \u4e2a\u731c\u4e0d\u51fa\u4f4d\u7f6e\uff0c\u6ca1\u6cd5\u6551'), 'skipped_no_geo>0 \u8981\u5355\u72ec\u8bf4\u4e00\u53e5 \u2192 ' + prod);
check((prod.match(/12 \u5206\u949f\u524d/g) || []).length === 1, '\u65f6\u523b\u6587\u6848\u53ea\u8bf4\u4e00\u6b21 \u2192 ' + prod);

// \u2500\u2500 2 N==K\uff1a\u53ea\u5199\u4e00\u4e2a\u6570\uff1bM==L\uff1a\u4e0d\u5199\u300c\u53e6\u6709 0 \u4e2a\u6ca1\u5217\u51fa\u300d \u2500\u2500
const even = chainHintText({alive: 20, transits_used: 20, needing: 12, shown: 12,
                            skipped_no_geo: 0, no_candidates: 0, not_improved: 0,
                            candidates_min: 3, candidates_max: 3, delays_age_s: 60});
check(even.includes('\u6709\u6d4b\u901f\u6570\u503c\u7684\u8282\u70b9 20 \u4e2a\uff0c\u90fd\u5f53\u4e2d\u8f6c'), 'N==K \u53ea\u5199\u4e00\u4e2a\u6570 \u2192 ' + even);
check(!even.includes('\u53d6\u6700\u5feb\u7684'), 'N==K \u4e0d\u8bb8\u518d\u5199\u4e00\u904d K \u2192 ' + even);
check(!/另有 0 \u4e2a\u6ca1\u5217\u51fa/.test(even), 'M==L \u4e0d\u8bb8\u5199\u300c\u53e6\u6709 0 \u4e2a\u6ca1\u5217\u51fa\u300d \u2192 ' + even);
check(!even.includes('\u6ca1\u5217\u51fa'), 'M==L \u4e0d\u8bb8\u8bf4\u6709\u4eba\u6ca1\u5217\u51fa \u2192 ' + even);
check(even.includes('\u8fd9\u6b21\u5217\u51fa\u524d 12 \u4e2a'), 'M==L \u7167\u6837\u8bf4\u5217\u51fa\u4e86\u591a\u5c11 \u2192 ' + even);
check(even.includes('\u6bcf\u6761\u7ed9 3 \u4e2a\u5019\u9009'), 'M==L \u65f6\u5019\u9009\u6570\u7167\u5b9e\u62a5 3 \u2192 ' + even);

// \u2500\u2500 3 \u771f\u7684\u6ca1\u4e8b\uff1aM==0 \u624d\u80fd\u51fa\u73b0\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2500\u2500
const none = {alive: 64, transits_used: 20, needing: 0, shown: 0, skipped_no_geo: 0,
              no_candidates: 0, not_improved: 0, candidates_min: null,
              candidates_max: null, delays_age_s: 30};
check(chainEmptyText(none).includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u771f\u6ca1\u4e8b\u7684\u7a7a\u6001\u8981\u5199\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + chainEmptyText(none));
check(chainHintText(none).includes('\u9700\u8981\u6551\u7684 0 \u4e2a'), '\u63d0\u793a\u91cc\u7684\u5f85\u6551\u6570\u7167\u5199 0 \u2192 ' + chainHintText(none));
check(!chainHintText(none).includes('\u6ca1\u5217\u51fa'), 'M==0 \u4e0d\u8bb8\u8bf4\u6709\u4eba\u6ca1\u5217\u51fa \u2192 ' + chainHintText(none));
check(!chainHintText(none).includes('\u4e2a\u5019\u9009'), 'M==0 \u65f6\u6ca1\u6709\u884c\uff0c\u4e0d\u8bb8\u7f16\u5019\u9009\u6570 \u2192 ' + chainHintText(none));

// \u2500\u2500 4 \u5168\u662f\u731c\u4e0d\u51fa\u4f4d\u7f6e\u7684\uff1a\u7a7a\u6001\u8981\u6309 skipped_no_geo \u8bf4\u6e05\uff0c\u4e0d\u8bb8\u5199\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2500\u2500
const skipped = chainHintText({alive: 64, transits_used: 20, needing: 12, shown: 0,
                               skipped_no_geo: 12, no_candidates: 0, not_improved: 0,
                               candidates_min: null, candidates_max: null, delays_age_s: 120});
check(skipped.includes('\u9700\u8981\u6551\u7684 12 \u4e2a\uff0c\u8fd9\u6b21\u4e00\u6761\u4e5f\u6ca1\u5217\u51fa'), '\u4e00\u6761\u4e5f\u6ca1\u5217\u51fa\u8981\u7167\u5b9e\u8bf4 \u2192 ' + skipped);
check(skipped.includes('\u53e6\u6709 12 \u4e2a\u731c\u4e0d\u51fa\u4f4d\u7f6e\uff0c\u6ca1\u6cd5\u6551'), '\u73af\u5883\u539f\u56e0\u8981\u5199 skipped_no_geo \u2192 ' + skipped);
const skippedEmpty = chainEmptyText({needing: 12, shown: 0, skipped_no_geo: 12, alive: 64});
check(skippedEmpty.includes('12 \u4e2a\u8d85\u95e8\u9650\u8282\u70b9\u90fd\u731c\u4e0d\u51fa\u4f4d\u7f6e\uff0c\u6ca1\u6cd5\u6551'), '\u5168\u90e8\u88ab\u8df3\u8fc7\u7684\u7a7a\u6001 \u2192 ' + skippedEmpty);
check(!skippedEmpty.includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u6709\u5f85\u6551\u8282\u70b9\u65f6\u7a7a\u6001\u4e0d\u8bb8\u8bf4\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + skippedEmpty);

// \u2500\u2500 5 \u90e8\u5206\u88ab\u8df3\u8fc7\uff1a\u4e0d\u8bb8\u5199\u300c\u90fd\u731c\u4e0d\u51fa\u4f4d\u7f6e\u300d \u2500\u2500
const partial = chainEmptyText({needing: 12, shown: 0, skipped_no_geo: 3, alive: 64,
                                no_candidates: 5, not_improved: 4});
check(partial.includes('\u5176\u4e2d 3 \u4e2a\u731c\u4e0d\u51fa\u4f4d\u7f6e'), '\u90e8\u5206\u88ab\u8df3\u8fc7\u8981\u8bf4\u5177\u4f53\u51e0\u4e2a \u2192 ' + partial);
check(!partial.includes('\u90fd\u731c\u4e0d\u51fa\u4f4d\u7f6e'), '\u90e8\u5206\u88ab\u8df3\u8fc7\u4e0d\u8bb8\u5199\u300c\u90fd\u300d \u2192 ' + partial);
check(!partial.includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u6709\u5f85\u6551\u8282\u70b9\u65f6\u7a7a\u6001\u4e0d\u8bb8\u8bf4\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + partial);
check(partial.includes('5 个排不出候选'), '空态要按 no_candidates 说清 → ' + partial);
check(partial.includes('4 个链式只会更慢'), '空态要按 not_improved 说清 → ' + partial);
check(!partial.includes('其余没算出可用的中转'), '空态不许再把不同原因并成一句 → ' + partial);

// \u2500\u2500 6 \u4e00\u4e2a\u6d4b\u901f\u6570\u503c\u90fd\u6ca1\u6709\uff1a\u8bf4\u51fa\u300c\u51d1\u4e0d\u51fa\u4e2d\u8f6c\u300d\uff0c\u4e5f\u4e0d\u8bb8\u5199\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2500\u2500
const noAlive = {alive: 0, transits_used: 0, needing: 5, shown: 0, skipped_no_geo: 0,
                 no_candidates: 5, not_improved: 0,
                 candidates_min: null, candidates_max: null, delays_age_s: null};
check(chainEmptyText(noAlive).includes('\u6709\u6d4b\u901f\u6570\u503c\u7684\u8282\u70b9 0 \u4e2a\uff0c\u51d1\u4e0d\u51fa\u4e2d\u8f6c'), '\u4e00\u4e2a\u6570\u503c\u90fd\u6ca1\u6709\u8981\u8bf4\u6e05\u695a \u2192 ' + chainEmptyText(noAlive));
check(!chainEmptyText(noAlive).includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u6b64\u65f6\u4e0d\u8bb8\u5199\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + chainEmptyText(noAlive));
check(chainHintText(noAlive).includes('\u6ca1\u6709\u53ef\u7528\u7684\u4e2d\u8f6c'), '\u63d0\u793a\u91cc\u4e0d\u8bb8\u628a 0 \u5199\u6210\u300c\u90fd\u5f53\u4e2d\u8f6c\u300d \u2192 ' + chainHintText(noAlive));
check(!chainHintText(noAlive).includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u63d0\u793a\u91cc\u4e5f\u4e0d\u8bb8\u5199\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + chainHintText(noAlive));

// \u2500\u2500 7 \u6309\u94ae\uff1a\u53ea\u8bf4\u8fd9\u6b21\u4f1a\u5efa\u51e0\u6761\uff0c\u4e0d\u8bb8\u518d\u5199\u300c\u5168\u90e8\u300d \u2500\u2500
const label12 = chainApplyLabel({shown: 12});
check(label12.includes('12') && label12.includes('\u5217\u51fa\u7684'), '\u6309\u94ae\u8981\u5199\u6e05\u8303\u56f4\u4e0e\u6761\u6570 \u2192 ' + label12);
check(!label12.includes('\u5168\u90e8'), '\u6309\u94ae\u4e0d\u8bb8\u518d\u5199\u300c\u5168\u90e8\u300d \u2192 ' + label12);
const label0 = chainApplyLabel({shown: 0});
check(label0.includes('\u5217\u51fa\u7684') && !label0.includes('0'), '\u6ca1\u6709\u884c\u65f6\u4e0d\u8bb8\u5199\u300c0 \u6761\u300d \u2192 ' + label0);

// \u2500\u2500 8 \u7f3a\u5b57\u6bb5\uff08\u8001\u8c03\u7528\u65b9 / \u5c40\u90e8\u5bf9\u8c61\uff09\uff1a\u5b81\u53ef\u5c11\u8bf4\u4e00\u53e5\uff0c\u4e0d\u8bb8\u62ff 0 \u9876\u66ff \u2500\u2500
// needing / shown \u6ca1\u7ed9\u65f6\uff0c\u300c\u9700\u8981\u6551\u7684 0 \u4e2a\uff08\u5168\u90e8\u5728\u95e8\u9650\u5185\uff09\u300d\u5c31\u662f\u7f16\u7684\u6570\u3002
const partOld = chainHintText({alive: 64, delays_age_s: 90});
check(partOld.includes('\u6709\u6d4b\u901f\u6570\u503c\u7684\u8282\u70b9 64 \u4e2a'), '\u7f3a needing \u65f6\u5df2\u77e5\u7684\u6570\u4ecd\u8981\u8bf4 \u2192 ' + partOld);
check(!partOld.includes('\u9700\u8981\u6551\u7684'), '\u7f3a needing \u4e0d\u8bb8\u5199\u300c\u9700\u8981\u6551\u7684 0 \u4e2a\u300d \u2192 ' + partOld);
check(!partOld.includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u7f3a needing \u4e0d\u8bb8\u5199\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + partOld);
check(/1 \u5206\u949f\u524d\u7684\u5ef6\u8fdf\u9009/.test(partOld), '\u7f3a\u5b57\u6bb5\u65f6\u65f6\u523b\u53e3\u5f84\u4e0d\u53d8 \u2192 ' + partOld);
const partShownMissing = chainHintText({needing: 12, delays_age_s: null});
check(partShownMissing.includes('\u9700\u8981\u6551\u7684 12 \u4e2a'), '\u7f3a shown \u65f6\u53ea\u8bf4\u5f85\u6551\u6570 \u2192 ' + partShownMissing);
check(!partShownMissing.includes('\u5217\u51fa\u524d'), '\u7f3a shown \u4e0d\u8bb8\u7f16\u4e00\u4e2a\u5217\u51fa\u6761\u6570 \u2192 ' + partShownMissing);
const partEmpty = chainEmptyText({alive: 64});
check(!partEmpty.includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u7f3a needing \u7684\u7a7a\u6001\u4e0d\u8bb8\u5199\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + partEmpty);
check(partEmpty.includes('\u6ca1\u7ed9\u5f85\u6551\u6570'), '\u7f3a needing \u7684\u7a7a\u6001\u8981\u8bf4\u6e05\u6ca1\u62ff\u5230\u8fd9\u4e2a\u6570 \u2192 ' + partEmpty);
check(chainEmptyText({needing: 0}).includes('\u5168\u90e8\u5728\u95e8\u9650\u5185'), '\u771f\u7ed9\u4e86 needing=0 \u624d\u8bf4\u300c\u5168\u90e8\u5728\u95e8\u9650\u5185\u300d \u2192 ' + chainEmptyText({needing: 0}));

// ── 9 候选数：报这次各行的实际 min/max，不拿常量 3 冒充 ──
const two = chainHintText({alive: 2, transits_used: 2, needing: 1, shown: 1,
                           skipped_no_geo: 0, no_candidates: 0, not_improved: 0,
                           candidates_min: 2, candidates_max: 2, delays_age_s: null});
check(two.includes('每条给 2 个候选'), '池里只有 2 个可用中转时要报 2 个 → ' + two);
check(!two.includes('3 个候选'), '池里只有 2 个时不许报上限 3 → ' + two);
const mixed = chainHintText({alive: 64, transits_used: 20, needing: 12, shown: 12,
                             skipped_no_geo: 0, no_candidates: 0, not_improved: 0,
                             candidates_min: 2, candidates_max: 3, delays_age_s: null});
check(mixed.includes('每条给 2–3 个候选'), '各行候选数不同时报 min–max → ' + mixed);
const noCandCount = chainHintText({alive: 64, transits_used: 20, needing: 12, shown: 12,
                                   skipped_no_geo: 0, no_candidates: 0, not_improved: 0,
                                   delays_age_s: null});
check(!noCandCount.includes('个候选'), '回执没给候选数时宁可少说一句 → ' + noCandCount);

// ── 10 没列出的原因拆开：缺字段时不许把 needing-shown 合成一个数 ──
const cut = chainHintText({alive: 64, transits_used: 20, needing: 30, shown: 12,
                           skipped_no_geo: 5, no_candidates: 4, not_improved: 6,
                           candidates_min: 3, candidates_max: 3, delays_age_s: null});
check(cut.includes('另有 3 个受 limit 截断，没列出'),
      '受 limit 截断 = needing - no_candidates - not_improved - skipped_no_geo - shown → ' + cut);
check(!cut.includes('另有 18 个没列出'), '不许再把四种原因合成一个差 → ' + cut);
const missingReasons = chainHintText({alive: 64, transits_used: 20, needing: 30, shown: 12,
                                      skipped_no_geo: 3, delays_age_s: null});
check(!missingReasons.includes('没列出'), '缺 no_candidates/not_improved 时不许编原因，也不报合计数 → ' + missingReasons);
check(!missingReasons.includes('排不出候选') && !missingReasons.includes('链式只会更慢'),
      '缺字段时不许拿 0 顶替原因 → ' + missingReasons);
const emptyReasons = chainEmptyText({needing: 12, shown: 0, skipped_no_geo: 0,
                                     no_candidates: 5, not_improved: 7, alive: 64});
check(emptyReasons.includes('5 个排不出候选'), '空态按 no_candidates 说清 → ' + emptyReasons);
check(emptyReasons.includes('7 个链式只会更慢'), '空态按 not_improved 说清 → ' + emptyReasons);
check(!emptyReasons.includes('全部在门限内'), '有待救节点时空态不许说全部在门限内 → ' + emptyReasons);
// 缺 skipped_no_geo 时受 limit 截断算不出：不许拿 0 顶替，把差额全推给 limit。
const missingSkipped = chainEmptyText({needing: 12, shown: 0,
                                       no_candidates: 5, not_improved: 4, alive: 64});
check(!missingSkipped.includes('受 limit 截断'), '缺 skipped_no_geo 不许编受 limit 截断 → ' + missingSkipped);
check(missingSkipped.includes('5 个排不出候选'), '缺 skipped_no_geo 时已知原因照说 → ' + missingSkipped);
check(missingSkipped.includes('4 个链式只会更慢'), '缺 skipped_no_geo 时已知原因照说 → ' + missingSkipped);
const fullReasons = chainEmptyText({needing: 12, shown: 0, skipped_no_geo: 3,
                                    no_candidates: 5, not_improved: 4, alive: 64});
check(fullReasons === '需要救的 12 个，其中 3 个猜不出位置，5 个排不出候选，4 个链式只会更慢，没列出',
      'skipped_no_geo 齐全时输出不许变 → ' + fullReasons);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('chain hint: all checks passed');
"""


class TestChainSuggestText(unittest.TestCase):
    """链式推荐提示 / 空态 / 按钮：真跑 index.html 的函数，按可见文字断言（item 100）。"""

    def _index(self):
        return panel_source()

    def test_hint_and_empty_state_say_what_was_truncated(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，链式推荐文案没法验（没验不算通过）。装 node 再跑门禁。")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("ageText", "delaysStampText", "chainHintText",
                                       "chainEmptyText", "chainApplyLabel"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + CHAIN_HINT_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "链式推荐文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_page_wires_the_three_counts_and_the_button(self):
        html = self._index()
        self.assertIn("$('#chain-hint').textContent=chainHintText(d);", html,
                      "提示只读回执（chainHintText(d)），别再拿 CHAIN_SUGGEST.length 当待救数")
        self.assertNotIn("chainHintText(d,CHAIN_SUGGEST.length)", html)
        self.assertIn("chainEmptyText(d)", html, "空态要走 chainEmptyText(d)")
        self.assertIn("$('#chain-apply-all').textContent=chainApplyLabel(d);", html,
                      "按钮文案要跟着这次列出的条数变")
        self.assertNotIn("candidates_per_target", html,
                         "候选数只留 candidates_min/candidates_max 一条真相，旧上限字段要删掉")
        self.assertIn("d.candidates_min", html, "提示要读这次实际的候选数下限")
        self.assertIn("d.candidates_max", html, "提示要读这次实际的候选数上限")
        # 按钮的默认文案也不许再叫「全部」：还没加载时它是页面上唯一的那句话。
        button = re.search(r'<button class="btn" id="chain-apply-all"[^>]*>(.*?)</button>', html)
        self.assertIsNotNone(button, "找不到「自动试建」按钮（id=chain-apply-all）")
        label = button.group(1)
        self.assertNotIn("全部", label, "按钮默认文案不许写「全部」")
        self.assertIn("列出", label, "按钮默认文案要写清范围（列出的条目）")


SMOKE_TOOLS = ("panel-nodes-smoke.mjs", "panel-zones-smoke.mjs", "panel-freshness-smoke.mjs",
               "panel-auth-smoke.mjs", "panel-members-smoke.mjs")


class TestPanelSmokeScripts(unittest.TestCase):
    """两个「交付时手动跑」的面板冒烟脚本进 gate（item 82）。

    它们一直存在，头注释写着「它不属于 gate……交付时手动跑」。手动跑到不了每一轮：
    面板改了、它们红着，PR 照样能合进 master，而且没人会发现——本机全量门禁当时
    只跑 unittest。判据只有子进程退出码一条；缺 node **不算跳过**：没验就是没通过。
    """

    def _run(self, script):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，面板冒烟没法验（没验不算通过）。装 node 再跑门禁。")
        path = os.path.join(ROOT, "tools", script)
        self.assertTrue(os.path.exists(path), "缺 tools/%s" % script)
        proc = subprocess.run([node, path], capture_output=True, text=True,
                              timeout=180, cwd=ROOT)
        self.assertEqual(proc.returncode, 0,
                         "%s 失败（退出码 %d）：\n%s\n%s"
                         % (script, proc.returncode, proc.stdout[-3000:], proc.stderr[-3000:]))
        return proc.stdout

    def test_nodes_page_smoke_passes(self):
        """节点页：列头、合并行、勾选真实节点名、每列的测得时刻。"""
        out = self._run("panel-nodes-smoke.mjs")
        self.assertIn("panel-nodes-smoke: OK", out)
        # 输出里带上它**真渲染出来**的列头与行数：脚本被掏空成一句 OK 就露馅。
        self.assertIn("出口 IP", out)
        self.assertIn("共 2 行 · 3 个节点", out)

    def test_zones_page_smoke_passes(self):
        """端口页：手写条目表 / 国家分区表 / 绑定解析与保存的三个新键。"""
        out = self._run("panel-zones-smoke.mjs")
        self.assertIn("panel-zones-smoke: OK", out)
        self.assertIn("手写 1 行", out)

    def test_freshness_smoke_passes(self):
        """整页的时刻：取数成功 / 这次没取到 / 从没取到过 / Token 失效 四条路。"""
        out = self._run("panel-freshness-smoke.mjs")
        self.assertIn("panel-freshness-smoke: OK", out)
        # 输出里带上它**真画出来**的那行字：脚本被掏空成一句 OK 就露馅。
        self.assertIn("数据取于", out)

    def test_auth_banner_smoke_passes(self):
        """面板鉴权：没 token 不弹登录层、横幅持久；示例值要说；强 token 无横幅；401 回登录层。"""
        out = self._run("panel-auth-smoke.mjs")
        self.assertIn("panel-auth-smoke: OK", out)
        # 输出里带上四条路各自**真跑出来**的结论：脚本被掏空成一句 OK 就露馅。
        self.assertIn("no-token", out)
        self.assertIn("example-token", out)
        self.assertIn("strong-token", out)
        self.assertIn("auth-required", out)

    def test_members_click_smoke_passes(self):
        """端口条目成员多选：鼠标点选/取消同步计数与保存集合、编辑回填、chain via。"""
        out = self._run("panel-members-smoke.mjs")
        self.assertIn("panel-members-smoke: OK", out)
        # 输出里带上真跑出来的结论：脚本被掏空成一句 OK 就露馅。
        self.assertIn("random new members=", out)
        self.assertIn("ok mouse deselect", out)
        self.assertIn("ok chain new via=C", out)
        self.assertIn("ok chain edit members=", out)

    def test_the_smokes_render_the_real_page(self):
        """防「脚本被掏空」：它必须真跑 static/js 里的 ESM 模块，不是另写一份假面板。

        只断言「工具能跑」是不够的——把脚本改成 `process.exit(0)` 也能通过。
        这里钉住它加载真模块入口（main.js）并用共享 runtime 注入浏览器全局，
        不再用 vm 抽 index.html 的旧内联脚本。
        """
        for script in SMOKE_TOOLS:
            with open(os.path.join(ROOT, "tools", script), encoding="utf-8") as fh:
                src = fh.read()
            self.assertIn("panel-runtime.mjs", src, "%s 要用共享的最小 DOM runtime" % script)
            self.assertIn("static/js/main.js", src, "%s 必须加载真模块入口 main.js" % script)
            self.assertIn("__MPOOL_MANUAL_BOOT__", src, "%s 要显式控制模块 boot 时机" % script)
            self.assertNotIn("vm.runInContext", src, "%s 不再用 vm 抽内联脚本" % script)



class TestPortEntryMemberSelectionWiring(unittest.TestCase):
    """item 186：成员多选必须把鼠标点选同步回 PE_SELECTED，而不是只在筛选回车时更新。"""

    def _html(self):
        return panel_source()

    def test_members_select_has_change_handler_syncing_selection(self):
        html = self._html()
        tag = re.search(r'<select[^>]*id="pe-members"[^>]*>', html)
        self.assertIsNotNone(tag, "面板缺 #pe-members 多选框")
        self.assertNotIn('onchange=', tag.group(0), "#pe-members 不应再有内联 onchange")
        bind = panel_function(html, "bindDelegation")
        self.assertIn("addEventListener('change',onChange)", bind,
                      "文档级 change 委托没接上，鼠标点选/取消不会同步")
        on_change = panel_function(html, "onChange")
        self.assertIn("t.id==='pe-members'", on_change)
        self.assertIn("syncMemberSelection()", on_change,
                      "鼠标点选/取消 #pe-members 要触发 syncMemberSelection()")
        body = panel_function(html, "syncMemberSelection")
        self.assertIn("selectedOptions", body,
                      "同步必须从 DOM 的 selectedOptions 读取鼠标点选结果")
        self.assertIn("PE_SELECTED", body,
                      "同步要把 selectedOptions 写回保存用的 PE_SELECTED")
        self.assertIn("renderMemberCount", body,
                      "同步要即时刷新「已选 N 个」计数")
        # 计数渲染与回填/筛选重绘共用同一份逻辑，不能各写一套。
        render = panel_function(html, "renderMemberOptions")
        self.assertIn("renderMemberCount(", render,
                      "筛选/回填重绘要复用同一份计数逻辑")
        self.assertIn("PE_SELECTED.has(n.name)", render,
                      "重绘选项时仍按 PE_SELECTED 标 selected（回填与筛选保留选择）")

    def test_members_change_survives_filter_rerender_and_edit(self):
        """点选后筛选框重绘/编辑回填都按保存集合走，旧版会把这些状态丢掉。"""
        html = self._html()
        for name in ("visiblePortNodes", "renderMemberCount", "renderMemberOptions",
                     "selectVisibleMembers", "syncMemberSelection",
                     "resetMemberSelection", "setMemberSelection"):
            self.assertTrue(panel_function(html, name),
                            "缺少成员选择函数 %s" % name)


class TestPanelDoesNotRejudgeTheServer(unittest.TestCase):
    """面板不许把服务端的判据再写一遍：年龄文案与服务端逐值相等，可用性只认服务端结论。

    2026-12-13（item 83）的教训：同一个年龄在两处各有一份实现——服务端
    `Pool._age_text` 用 `int()` 截断、90 秒才切分钟，面板 `ageText` 用 `Math.round`、
    60 秒切分钟。两边的用例都喂整数分钟，而整数分钟上两种算法相等，所以谁也没红；
    真机上 90 秒那一批延迟让条目徽标写「按 1 分钟前那次测速」、同一屏的分区提示写
    「按 2 分钟前的延迟算的」，5400 秒那一批是「1 小时前」和「2 小时」——同一批数据
    被同一页说成两种年龄。判据：一个数/一句话在两处算，两处必须是**同一个**东西，
    能对齐就对齐到一份实现上，对不齐（跨语言）就用一张边界值表把两份钉在一起。
    """

    # 只喂边界值：整数分钟上两份实现本来就相等，那种表拦不住漂移。
    AGES = [0, 1, 30, 59, 60, 89, 90, 100, 119, 179, 3599, 3600, 5400, 7200,
            86399, 86400, 90000, 172800, 3 * 86400]

    def _run_age_text(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，面板文案没法验（没验不算通过）。装 node 再跑门禁。")
        html = panel_source()
        script = panel_function(html, "ageText") + (
            "\nconsole.log(JSON.stringify(%s.map(s => ageText(s))));\n" % json.dumps(self.AGES))
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False, encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0, "跑 ageText 失败：\n%s" % proc.stderr[:800])
        return json.loads(proc.stdout)

    def test_panel_age_text_equals_server(self):
        """同一个年龄，面板写的字必须与 `Pool._age_text` 一字不差（面板省掉「前」）。"""
        sys.path.insert(0, ROOT)
        from mihomo_mgr import Pool
        panel = self._run_age_text()
        self.assertEqual(len(panel), len(self.AGES))
        for sec, got in zip(self.AGES, panel):
            self.assertEqual(got + "前", Pool._age_text(sec),
                             "年龄 %s 秒：面板写「%s前」，服务端（条目徽标/日志用这份）写「%s」——"
                             "同一批测速不许有两种年龄" % (sec, got, Pool._age_text(sec)))

    def test_panel_never_invents_a_shorter_age(self):
        """边界写死：89 秒还是秒，90 秒才换分钟；向下取整，不四舍五入。"""
        panel = dict(zip(self.AGES, self._run_age_text()))
        for sec, want in ((89, "89 秒"), (90, "1 分钟"), (119, "1 分钟"),
                          (3599, "59 分钟"), (5400, "1 小时"), (86399, "23 小时"),
                          (90000, "1 天")):
            self.assertEqual(panel[sec], want, "%s 秒应写「%s」" % (sec, want))

    def _run_node_script(self, funcs, body):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，面板文案没法验（没验不算通过）。装 node 再跑门禁。")
        html = panel_source()
        script = ("\n".join(panel_function(html, n) for n in funcs) + DRIVER_HEAD + body
                  # check() 只把失败推进 problems：漏了这句的驱动永远全绿（2026-12-13 踩过）。
                  # 放在这里而不是每个 body 末尾——驱动写不出漂绿的机会。
                  + "\nif (problems.length) { for (const p of problems) console.error('FAIL ' + p);"
                    " process.exit(1); }\n")
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False, encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "面板判据断言失败：\n%s\n%s" % (proc.stdout[-2000:], proc.stderr[-2000:]))
        return proc.stdout

    def test_availability_is_the_servers_answer(self):
        """可用列只照抄 `node_availability`：少了判据就说不知道，不许自己判成可用。"""
        out = self._run_node_script(("availCell",), """
const ok = availCell({availability: 'ok', available: true, delay_ms: 100}, 500);
check(ok.includes('可用'), 'availability=ok → 可用');
const untested = availCell({availability: 'untested', available: false}, 500);
check(untested.includes('未测'), 'availability=untested → 未测');
// 回执少了 availability：老写法会拿 available/delay 自己判成「可用」。
// 只看可见文字（title 里那句「这不等于可用」本身就含「可用」两个字）。
const bare = availCell({available: true, delay_ms: 100, tested: true}, 500);
check(!/>可用</.test(bare), '没有 availability 时不许自己判成可用 → ' + bare);
check(/>未判</.test(bare), '没有判据时徽标写「未判」 → ' + bare);
check(bare.includes('这不等于可用'), '没有判据时 title 说明这不等于可用 → ' + bare);
const disabled = availCell({availability: 'disabled'}, 500);
check(disabled.includes('已停用'), 'availability=disabled → 已停用');
console.log('ok availability');
""")
        self.assertIn("ok availability", out)

    def test_usable_filter_does_not_recompute_the_rule(self):
        """「只看可用」不许按 delay_ms ≤ max 重算（那是服务端判据的第三份实现）。"""
        html = panel_source()
        self.assertIn("rows=rows.filter(n=>n.available===true)", html,
                      "「只看可用」必须只用服务端给的 available")
        self.assertIn("${delayCellHtml(n)}", html,
                      "延迟格要真的走 delayCellHtml（换回内联就不会再有判据同源）")
        for old in ("n.delay_ms<=max&&!n.disabled", "n.availability||(n.available?",
                    "n.delay_ms<=max?'d-ok'", "n.delay_ms<=max"):
            # 用 assertFalse 而不是 assertNotIn：后者失败时会把整页 HTML 打出来。
            self.assertFalse(old in html,
                             "面板里不许再有一份可用性判据（%s）：少了字段时会替服务端下结论" % old)

    def test_delay_cell_colour_is_the_servers_verdict(self):
        """延迟格的绿/红也是可用性判断，只照抄 `availability`；数字照给，判不了就不上色。"""
        out = self._run_node_script(("delayCellHtml",), """
// 服务端说超时、而且这一行有数字：数字照给，但颜色必须是红的。
const slow = delayCellHtml({availability: 'timeout', available: false, delay_ms: 900});
check(/d-bad/.test(slow), 'availability=timeout → 延迟格不绿 → ' + slow);
check(slow.includes('900ms'), 'timeout 也照给数字（那是测出来的事实） → ' + slow);
// 回执少了 availability：老写法按 delay_ms<=max 自己判成绿色，正是这轮删掉的第二份实现。
const bare = delayCellHtml({delay_ms: 100, available: true, tested: true});
check(!/d-ok/.test(bare) && !/d-bad/.test(bare), '没有判据时不许上绿/上红 → ' + bare);
check(bare.includes('100ms'), '没有判据时数字照样给 → ' + bare);
check(/未判|不代表可用/.test(bare), '没有判据时说明颜色不代表可用 → ' + bare);
// 四个服务端状态各说各的话。
check(/d-ok/.test(delayCellHtml({availability: 'ok', available: true, delay_ms: 120})),
      'availability=ok → 绿');
check(delayCellHtml({availability: 'timeout', delay_ms: null}).includes('超时'),
      'timeout 且没有数字 → 超时');
check(/muted/.test(delayCellHtml({availability: 'untested', tested: false})), 'untested → 灰');
check(delayCellHtml({availability: 'disabled'}).includes('已禁用'), 'disabled → 已禁用');
console.log('ok delay cell');
""")
        self.assertIn("ok delay cell", out)

    def test_one_row_never_contradicts_itself(self):
        """同一行里「延迟」与「可用」两个格不许互相打脸。

        喂的是服务端**真会产生的**行（`nodes_view()` 的合并逻辑），渲染的是面板
        **真正在跑**的 `delayCellHtml` / `availCell`：一条断言同时钉住两个实现。
        以前合并行会「延迟 100ms 绿着 + 可用列写超时」——组里最快的别名已停用，
        它的旧延迟被算成了整行的延迟。
        """
        sys.path.insert(0, ROOT)
        import mihomo_mgr as m

        def pool(nodes, delays, disabled=(), quality_ip="1.2.3.4"):
            p = m.Pool.__new__(m.Pool)
            p.settings = dict(m.DEFAULT_SETTINGS)
            p.node_list = list(nodes)
            p.node_types = {n: "ss" for n in nodes}
            p.last_delays = {}
            p.node_quality = {n: {"ip": quality_ip, "score": 80, "country": "NL",
                                  "city": "Amsterdam", "isp": "ISP", "as": "AS1"}
                              for n in nodes}
            p.disabled_nodes = set(disabled)
            p.sources = []
            p.cache = m.DelayCache()
            for name, delay in delays.items():
                p.cache.put(name, delay)
            return p

        cases = {
            # 快的别名停用、启用的那个超门限：整行只能报 900ms + 超时。
            "merged-disabled-alias": pool(("fast-off", "slow-on"),
                                          {"fast-off": 100, "slow-on": 900},
                                          disabled=("fast-off",)),
            # 整组停用：延迟是一个数，但判断是「已禁用」。
            "merged-all-disabled": pool(("a", "b"), {"a": 100, "b": 900},
                                        disabled=("a", "b")),
            # 普通单行：三个状态各一。
            "ok": pool(("fast",), {"fast": 120}, quality_ip=""),
            "untested": pool(("new",), {}),
        }
        rows = []
        for label, p in cases.items():
            for row in p.nodes_view(dedupe=label.startswith("merged")):
                rows.append({"case": label, "row": row})
        out = self._run_node_script(("delayCellHtml", "availCell"), """
const cases = %s;
for (const c of cases) {
  const r = c.row;
  const cell = delayCellHtml(r);
  const avail = availCell(r, 500);
  const colour = /d-ok/.test(cell) ? 'ok' : (/d-bad/.test(cell) ? 'bad' : 'plain');
  const a = r.availability;
  const want = {ok: 'ok', timeout: 'bad', untested: 'plain', disabled: 'plain'}[a];
  check(colour === want, c.case + '：延迟格颜色跟着 availability=' + a + ' → ' + colour);
  if (a === 'ok') check(avail.includes('可用'), c.case + '：可用列也说可用');
  if (a === 'timeout') check(avail.includes('超时'), c.case + '：可用列也说超时');
  if (a === 'disabled') check(avail.includes('已停用'), c.case + '：可用列也说已停用');
  // 停用那一格写「已禁用」不给数字：那一列说的是现在能不能用，数字在「上次测到多少」里没有意义。
  if (typeof r.delay_ms === 'number' && a !== 'disabled') check(cell.includes(r.delay_ms + 'ms'),
                                           c.case + '：有的数字照给');
  else check(!/\\d+ms/.test(cell) || a === 'ok', c.case + '：没数字就不编一个');
}
// 合并行里最快那个别名已停用时，本行延迟必须是**启用别名**的 900ms，不是停用别名的 100ms：
// 一个数的来源要与判据的来源是同一批别名（停用节点早就不在测速名单里）。
const merged = cases.find(c => c.case === 'merged-disabled-alias').row;
check(merged.delay_ms === 900, 'merged-disabled-alias：延迟取启用别名的 900ms → ' + merged.delay_ms);
check(merged.name !== 'fast-off', 'merged-disabled-alias：代表名不能是停用别名 → ' + merged.name);
console.log('ok one-row consistency ' + cases.length);
""" % json.dumps(rows, ensure_ascii=False))
        self.assertIn("ok one-row consistency 4", out)


class TestApiSamplesUseServerRows(unittest.TestCase):
    """API 页的示例命令也要问「这个口上是谁在应答」。

    2026-12-13（item 86）的教训：这一族里前面每一处都是「把地址递给别人之前先问一句
    ——那个口上是谁在应答」：`/api/v1/pick` 口上是别人的服务时回 409 不递地址（#72）、
    「连接信息」对话框在可粘贴的地址前插一行 `# ⚠` 注释（#69）、条目表 / 分区表 /
    重载 toast 挂状态。#72 之后的判据是「页面给眼睛看，pick / export / 导出的地址给
    程序看，两批要分开数」——而 API 页那一段 `curl -x http://host:port` 就是给程序
    看的（用户会把它粘进终端或代码里），却一直拿「第一个启用的条目」的端口拼出来，
    不看 `listener_state` / `skip_reason`；没有条目时还退回写死的 20001。

    这一组用例直接吃真 `port_entries_view()` 吐出来的行（不手搓形状——上一轮刚吃过
    「用例喂了应用从不产生的形状」的亏），再喂面板真在跑的那几个函数。
    """

    def _pool(self, entries, delays=None):
        import threading
        sys.path.insert(0, ROOT)
        import mihomo_mgr as m
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = m.Pool.__new__(m.Pool)
        p.secret = "sec"
        p.controller_addr = "127.0.0.1:9090"
        p.port_range = (22000, 22999)
        p.port_range_source = "default"
        p.node_list = ["a", "b"]
        p.node_types = {}
        p.ipq_port = 7894
        p.local = {"uuid": "u-1", "path": "/ws-x", "mixed_port": 7893,
                   "vless_port": 17990, "cfws_port": 8443, "cf_base": ""}
        p.disabled_nodes = set()
        p.port_entries = entries
        p.entry_skips = {}
        p.entry_groups = {}
        p.runtime_ok = True
        p.proc = None
        p.source_meta = None
        p.last_error = ""
        p.last_auto_test = None
        p.last_delays = dict(delays or {})
        p.node_quality = {}
        p.settings = dict(m.DEFAULT_SETTINGS)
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

        class _Ctrl:
            def proxies(self):
                return {}
        p.ctrl = _Ctrl()
        return p, m

    @staticmethod
    def _entry(port, name, members, enabled=True):
        return {"port": port, "name": name, "mode": "random",
                "members": list(members), "enabled": enabled, "users": {}}

    def _rows(self):
        """真跑 `port_entries_view()`：五种口状态各一条，行就是面板真会收到的那些。"""
        from unittest import mock
        entries = [self._entry(22001, "好条目", ["a", "b"]),
                   self._entry(22002, "别人的口", ["a", "b"]),
                   self._entry(22003, "没人听", ["a", "b"]),
                   self._entry(22004, "成员没了", ["zzz"]),
                   self._entry(22005, "停用的", ["a"], enabled=False)]
        p, m = self._pool(entries, delays={"a": 120, "b": 300})
        answers = {22001: m.LISTENER_OK, 22002: m.LISTENER_FOREIGN,
                   22003: m.LISTENER_NONE, 22004: m.LISTENER_OK, 22005: m.LISTENER_OK}

        def answer(port):
            return answers[int(port)]
        with mock.patch.object(m, "listener_answer", side_effect=answer):
            view = p.port_entries_view()
        self.assertEqual([r["listener_state"] for r in view["entries"]],
                         ["ok", "foreign", "none", None, None],
                         "服务端这一轮的口状态不是用例假设的那五种")
        self.assertEqual(view["entries"][3]["skip_reason"], "成员都被禁用或不可用")
        self.assertEqual(view["entries"][4]["skip_reason"], "已停用")
        return view["entries"]

    def test_api_samples_carry_the_port_verdict(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，面板文案没法验（没验不算通过）。装 node 再跑门禁。")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("credsWarn", "apiSampleWarn", "apiSampleEntry",
                                       "apiSampleIntro", "apiSnippetsText"))
        rows = self._rows()
        by_port = {r["port"]: r for r in rows}
        # 行是服务端真产生的，原样喂进去（别手搓形状）。
        rows_json = json.dumps({str(r["port"]): r for r in rows}, ensure_ascii=False)
        driver = DRIVER_HEAD + """
const byPort = __ROWS__;
const ctx = (sample) => ({base: 'http://nas:8006', token: 'tk', ip: '10.0.0.9',
                          host: 'nas', sample: sample});
const text1 = (rows) => apiSnippetsText(ctx(apiSampleEntry(rows, false)));
const beforeCurl = (t, word) => t.indexOf(word) >= 0 && t.indexOf('curl -x http://') > t.indexOf(word);

// ── 口上是本池内核：示例照给，不插 ⚠，并说清示例用的是哪一条 ──
const good = apiSampleEntry([byPort['22001']], false);
check(good.port === 22001 && good.warn === '', '好条目：示例端口就是它，不用预警 → ' + JSON.stringify(good));
const goodText = text1([byPort['22001']]);
check(goodText.includes('示例端口 22001 · 条目「好条目」'), '好条目：示例说清用的是哪条 → ' + goodText.split('\\n').slice(-9).join(' | '));
check(goodText.includes('这个口由本池内核的 listener 应答'), '好条目：说清这个口由本池应答');
check(!goodText.includes('# ⚠'), '好条目：不许插 ⚠（假故障）');
check(goodText.includes('curl -x http://10.0.0.9:22001 https://api.ipify.org'), '好条目：示例地址用的是这条的端口');

// ── 口上是别人的服务：这段话要跟着地址一起被复制出去，所以必须在 curl 之前 ──
const foreignText = text1([byPort['22002']]);
check(foreignText.includes('# ⚠'), 'foreign：要插 ⚠ 注释行');
check(beforeCurl(foreignText, '# ⚠'), 'foreign：⚠ 必须在示例地址之前（复制出去还看得见）');
check(/别人的服务/.test(foreignText) && /22002/.test(foreignText), 'foreign：说清是这个口上是别人的服务 → ' + foreignText.split('\\n').slice(-10).join(' | '));

// ── 没人听：一条 listener 都没建成 ──
const noneText = text1([byPort['22003']]);
check(noneText.includes('# ⚠') && /没有任何进程在监听/.test(noneText), 'none：说清这个口上没人听');
check(beforeCurl(noneText, '# ⚠'), 'none：⚠ 在地址之前');

// ── 这一轮压根没生成（成员没了）：原因照抄服务端给的 ──
const skipText = text1([byPort['22004']]);
check(skipText.includes('# ⚠') && /没生成 listener/.test(skipText), 'skip：说清这条这一轮没生成');
check(/成员都被禁用或不可用/.test(skipText), 'skip：把服务端给的原因带上 → ' + skipText.split('\\n').slice(-10).join(' | '));

// ── 挑一条能跑通的：先 foreign 后 ok 时，示例要用 ok 的那条 ──
const picked = apiSampleEntry([byPort['22002'], byPort['22001']], false);
check(picked.port === 22001 && picked.warn === '', '有能跑通的条目时优先用它 → ' + JSON.stringify(picked));
check(!text1([byPort['22002'], byPort['22001']]).includes('# ⚠'), '挑到 ok 条目时不插 ⚠');
check(apiSampleEntry([byPort['22002'], byPort['22004']], false).port === 22002,
      '全都不可用时退回第一条，并把它的问题说出来');

// ── 没有可用端口时不许编一个端口号（以前是写死的 20001）──
const noEntry = apiSampleEntry([], false);
check(noEntry.port === '<port>', '没有条目时端口是占位符 → ' + noEntry.port);
check(noEntry.warn && /还没有端口条目/.test(noEntry.warn), '没有条目时说清还没有条目 → ' + noEntry.warn);
const noEntryText = text1([]);
check(noEntryText.includes('<port>') && !/20001/.test(noEntryText), '没有条目时不许出现写死的 20001');
check(beforeCurl(noEntryText, '# ⚠'), '没有条目时 ⚠ 也在地址之前');

// ── 都停用了：占位符 + 说明，而不是拿一个停用条目的端口当示例 ──
const allOff = apiSampleEntry([byPort['22005']], false);
check(allOff.port === '<port>' && /都停用了/.test(allOff.warn), '全停用：占位符 + 说明 → ' + JSON.stringify(allOff));

// ── 这次没拿到列表：这是「没查到」，不是「没有条目」──
const failed = apiSampleEntry(null, true);
check(failed.port === '<port>' && /请求失败/.test(failed.warn), '请求失败：说清没拿到列表 → ' + JSON.stringify(failed));

// ── unknown / 没查不报警：内核重建 listener 的那几秒不制造假故障 ──
const unk = JSON.parse(JSON.stringify(byPort['22001']));
unk.listener_state = null;
check(apiSampleEntry([unk], false).warn === '', '没查到谁在应答时不报警');
check(/这次没查到谁在应答/.test(text1([unk])), '没查到的时候也要照实说没查到');
const unkGuess = JSON.parse(JSON.stringify(byPort['22001']));
unkGuess.listener_state = 'unknown';
check(apiSampleEntry([unkGuess], false).warn === '', '判不了（unknown）时不报警');
check(/这次没查到谁在应答|没核清/.test(text1([unkGuess])),
      'unknown 也要照实说这次没查清是谁在应答');
check(!text1([unkGuess]).includes('# ⚠'), 'unknown 不插 ⚠（判不了不是故障）');
if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('ok api samples ' + Object.keys(byPort).length);
""".replace("__ROWS__", rows_json)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + driver)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertNotIn("FAIL ", proc.stdout,
                         "API 示例断言失败：\n%s\n%s" % (proc.stdout[-2500:], proc.stderr[-2500:]))
        self.assertIn("ok api samples 5", proc.stdout,
                      "API 示例断言失败：\n%s\n%s" % (proc.stdout[-2500:], proc.stderr[-2500:]))
        self.assertEqual(proc.returncode, 0, "API 示例断言失败：\n%s" % proc.stdout[-2500:])

    def test_build_api_asks_the_port_before_handing_an_address(self):
        """接线：示例端口必须来自 apiSampleEntry（带 listener 证据），不许再退回写死的端口。"""
        html = panel_source()
        self.assertIn("apiSampleEntry(got?portentries.entries:null,!got)", html,
                      "buildApi 要按 /portentries 的 listener 证据挑示例端口")
        self.assertIn("apiSnippetsText({base:b,token:t,ip:ip,host:location.hostname,sample:sample})", html,
                      "示例正文要由 apiSnippetsText 生成（才能带上 ⚠ 与来源说明）")
        self.assertNotIn("let ip=location.hostname,port=20001", html,
                         "不许再拿写死的 20001 当示例端口")
        self.assertNotIn("const first=(p.entries||[]).find(e=>e.enabled)", html,
                         "挑示例条目要看 listener_state / skip_reason，不能只看 enabled")

    def test_a_refresh_fetches_portentries_once(self):
        """接线：一次 `refresh()` 只许打一次 `/api/v1/portentries`（item 94）。

        `/api/v1/portentries` 是整页最贵的请求：`port_entries_view()` 服务端**逐个端口**
        做一次 SOCKS5 握手（整次 2 秒预算）。以前面板一次 `refresh()` 取两遍——一遍是
        `loadPortEntries()` 画条目表/分区表/概览卡，一遍是 `buildApi()` 自己再 fetch 一遍
        （它只要挑一条示例端口）。每按一次「刷新」就白多打一轮逐口握手。

        这一条按**真实源码**断言（`panel_function` 抽的是页面里那段代码）：
        `buildApi` 自己不许再出现这条请求，`refresh()` 必须把 `loadPortEntries()` 拿到的
        payload 递过去。请求次数的端到端计数在 `tools/panel-freshness-smoke.mjs`（假 fetch
        记每一个路径，也在 gate 里），那条才是「数字」；这里钉的是接线形状。
        """
        html = panel_source()
        build_api = panel_function(html, "buildApi")
        self.assertNotIn("/api/v1/portentries", build_api,
                         "buildApi 不许自己再取一遍 /portentries（那等于多打一轮逐口握手）")
        self.assertIn("portentries", build_api,
                      "buildApi 要收下 loadPortEntries 递来的那份 payload")
        refresh = panel_function(html, "refresh")
        self.assertIn("loadPortEntries().then(d=>buildApi(d))", refresh,
                      "refresh() 要把 loadPortEntries 拿到的那份交给 buildApi（只打一遍）")
        self.assertIn("buildApi(null)", refresh,
                      "取不到条目时也要画示例，并让 buildApi 知道「这次没取到」")
        self.assertIsNone(re.search(r"\bbuildApi\(\s*\)", refresh),
                          "refresh() 不许再有独立的一次 buildApi()（就是它以前自己 fetch 的那遍）")
        load_entries = panel_function(html, "loadPortEntries")
        self.assertIn("return d", load_entries,
                      "loadPortEntries 要把 payload 交回去（调用方转手给 buildApi）")

    def test_a_port_entry_action_fetches_portentries_once(self):
        """一次「改条目」的动作也只许打一次 `/api/v1/portentries`（item 95）。

        存 / 启停 / 删除一条条目都会建、删 listener，三个处理器以前都写成
        `loadPortEntries(); refresh()` —— 而 `refresh()` 自己也会取一遍，于是一次
        「保存」就是两轮逐口 SOCKS5 握手。

        那段写法不是没理由的，所以不能一删了事：`refresh()` 先取 `/status`，失败就
        整段 `return`，只靠它的话控制口抖一下端口表就不重画 —— 而用户刚按完「保存」，
        最想看的恰恰是这张表。`refreshAfterPortsChange()` 把两件事隔开：先取一次并画表
        （/status 成败都画），再让 `refresh({skipPorts:true})` 跳过这条请求。
        """
        html = panel_source()
        helper = panel_function(html, "refreshAfterPortsChange")
        self.assertIn("await loadPortEntries()", helper,
                      "这个入口要自己取一次（不能只靠 refresh，renderTable 会被 /status 的失败掐掉）")
        self.assertIn("buildApi(d)", helper, "取到的那份要转手给 buildApi（示例端口同一份证据）")
        self.assertIn("refresh({skipPorts:true})", helper,
                      "整页刷新要跳过这条请求，否则一次动作还是两遍握手")
        refresh = panel_function(html, "refresh")
        self.assertIn("opts.skipPorts", refresh, "refresh 要认 skipPorts 这个开关")
        for name in ("savePortEntry", "toggleEntry", "removeEntry"):
            body = panel_function(html, name)
            self.assertNotIn("loadPortEntries()", body,
                             "%s 不许再自己取一遍 /portentries（refresh 那条路已经有了）" % name)
            self.assertNotIn("buildApi(", body,
                             "%s 的事都交给 refreshAfterPortsChange，别在这里各拼一套" % name)
            self.assertIn("refreshAfterPortsChange()", body,
                          "%s 要经 refreshAfterPortsChange（一次动作一次握手）" % name)


class TestLocalPageRemoved(unittest.TestCase):
    """item 208：面板的本地节点菜单/页面/前端函数已移除，旧 #local 回落默认页不报错。

    后端边界保留：GET /api/v1/local、/local-node.yaml、/local-merged.yaml、runtime/local.json
    与 save_local_node_file 仍在，相关后端测试在 test_mgr.py / test_api.py / test_contract.py
    里原样保留。这里只钉「面板前端不再有本地节点入口、无死函数/死文案」。
    """

    def _html(self):
        return panel_source()

    def test_menu_page_and_frontend_functions_are_gone(self):
        html = self._html()
        for needle in ('data-p="local"', 'id="p-local"', '本地节点',
                       'id="local-note"', 'id="snip-clash"', 'id="sub-url"',
                       'id="merge-url"', 'saveNodeName()', 'updMerge()'):
            self.assertNotIn(needle, html,
                             "面板里还残留本地节点菜单/页面/文案：%s" % needle)
        for name in ("loadLocal", "localNodeText", "localIpText", "localNoteText",
                     "localRowsOk", "saveNodeName", "updMerge"):
            self.assertNotRegex(html, r"\bfunction\s+%s\s*\(" % name,
                                "本地节点页的前端函数 %s 没删干净" % name)
            self.assertNotIn(name + "(", html,
                             "面板里还有对已删除函数 %s 的调用" % name)

    def test_old_local_hash_falls_back_to_default_page(self):
        """旧链接 /#local：面板没有 hash 路由，默认页仍是 #p-home.act，不白屏不报错。"""
        html = self._html()
        self.assertIn('class="page act" id="p-home"', html,
                      "默认页必须仍是 #p-home.act（旧 #local 要落到这里）")
        self.assertNotIn("p-local", html)
        self.assertNotIn("PAGE_TITLES", html)
        self.assertNotIn("location.hash==='#local'", html)
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，旧 #local 回落没法验（没验不算通过）。")
        driver = r"""
globalThis.__MPOOL_MANUAL_BOOT__ = true;
function el() {
  return { value: '', checked: false, disabled: false, textContent: '', innerHTML: '',
    className: '', title: '', dataset: {}, options: [], selectedOptions: [], style: {},
    classList: { add() {}, remove() {}, toggle() { return false; }, contains() { return false; } },
    addEventListener() {}, appendChild() {}, remove() {}, scrollIntoView() {}, click() {},
    closest() { return null; } };
}
const document = {
  querySelector: () => el(), querySelectorAll: () => [], getElementById: () => el(),
  documentElement: Object.assign(el(), { getAttribute() { return 'auto'; }, setAttribute() {} }),
  addEventListener() {}, createElement: () => el(), body: el(),
};
globalThis.document = document;
globalThis.window = {};
globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
globalThis.location = { search: '', pathname: '/', hash: '#local' };
globalThis.history = { replaceState() {} };
globalThis.fetch = async () => { throw new Error('unexpected fetch'); };
const main = await import('./static/js/main.js');
const { SHELL_HTML } = await import('./static/js/templates.js');
main.initStatic();
if (!SHELL_HTML.includes('class="page act" id="p-home"')) throw new Error('默认页丢了');
console.log('old hash ok');
"""
        proc = subprocess.run([node, "--input-type=module", "-"], input=driver,
                              text=True, capture_output=True, cwd=ROOT)
        self.assertEqual(0, proc.returncode,
                         "旧 #local 打开面板时脚本报错：\n%s" % proc.stderr[:1200])
        self.assertIn("old hash ok", proc.stdout)

    def test_backend_local_boundary_is_still_covered(self):
        """边界不变：后端 local 公开下载/身份数据与测试保留，不随面板页删除。"""
        with open(os.path.join(ROOT, "tests", "test_api.py"), encoding="utf-8") as fh:
            api_tests = fh.read()
        self.assertIn("class TestLocalNodeYamlRoute", api_tests)
        self.assertIn("/local-merged.yaml", api_tests)
        with open(os.path.join(ROOT, "tests", "test_contract.py"), encoding="utf-8") as fh:
            contract = fh.read()
        self.assertIn("GET /api/v1/local", contract)
        with open(os.path.join(ROOT, "mihomo_pool", "adapters", "web", "handler.py"),
                  encoding="utf-8") as fh:
            handler_src = fh.read()
        with open(os.path.join(ROOT, "mihomo_pool", "runtime", "localnode.py"),
                  encoding="utf-8") as fh:
            localnode_src = fh.read()
        self.assertIn('if path == "/api/v1/local":', handler_src)
        self.assertIn("def save_local_node_file(", localnode_src)


# ── 状态文件读不出来：面板必须说「这次是按空状态启动的」 ─────────────────────
# 服务端现在把两件事分开给：state_errors 属于**这一次启动**（文件读不出来 → 已经按
# 空状态起来了，代价写在 consequence 里），state_history 是**盘上留着的证据**
# （*.broken-* 文件，重启也不会消失）。面板不许把它们合并成一句话——前者是
# 「你配的东西现在没了」，后者是「这事发生过、原文件还在」，人要做的动作不一样。
STATE_ERROR_DRIVER = """
const none = stateErrorLines({});
check(none.length === 0, '没坏文件时一个字都不说（横幅隐藏） → ' + JSON.stringify(none));
check(stateErrorLines(null).length === 0, 'status 还没拿到时也不许说话');

// 这次启动读不出来：哪份文件、为什么、丢了什么代价、证据在哪，四件都要有。
const one = stateErrorLines({state_errors: [{
  file: 'port_entries.json',
  reason: 'JSONDecodeError: Unterminated string starting at',
  consequence: '所有端口条目都按没有处理，下一次重载会把 listener 全拆掉',
  kept: 'port_entries.json.broken-1797127592',
  kept_moved: true,
}]});
check(one.length === 1, '一条错误 → 一行字');
const t = one[0];
check(t.includes('port_entries.json'), '要点名是哪份文件 → ' + t);
check(t.includes('Unterminated string'), '要带上服务端给的原因 → ' + t);
check(t.includes('listener'), '要说清代价（不是「出错了」四个字） → ' + t);
check(t.includes('port_entries.json.broken-1797127592'), '要给出证据文件的名字 → ' + t);
check(/这次按空的状态启动/.test(t), '要说清「已经按空状态起来了」，不是「读的时候出了问题」 → ' + t);

// 挪不动的时候不许说「已另存为」（那是替系统撒谎）。
const stuck = stateErrorLines({state_errors: [{
  file: 'settings.json', reason: 'PermissionError', consequence: '设置按出厂值启动',
  kept: '', kept_moved: false,
}]})[0];
check(!/已另存为/.test(stuck), '没能挪走时不许说「已另存为」 → ' + stuck);
check(/原处/.test(stuck) && /备份/.test(stuck), '没能挪走时要让人先手工备份 → ' + stuck);

// 历史证据：不许说成「这次坏了」，也不能假装它还在坏。
const hist = stateErrorLines({state_history: [
  {file: 'local.json.broken-1797127600', dir: 'runtime', age_s: 3600, age_text: '1 小时前'},
]});
check(hist.length === 1, '历史证据一行一条');
check(/以前/.test(hist[0]), '历史证据要写「以前」，不能说得像这一刻 → ' + hist[0]);
check(hist[0].includes('1 小时前'), '要说清是多久以前的 → ' + hist[0]);
check(!/这次按空的状态启动/.test(hist[0]), '历史证据不许冒充「这次坏了」 → ' + hist[0]);
check(/可以删掉/.test(hist[0]), '要告诉人怎么让它消失（删掉证据文件） → ' + hist[0]);

// 服务端少给字段（老版本/升级中）不许渲染出 undefined。
const bare = stateErrorLines({state_errors: [{}], state_history: [{}]});
check(bare.length === 2 && !/undefined|null|NaN/.test(bare.join(' ')),
      '字段缺失时不许把 undefined 印到脸上 → ' + JSON.stringify(bare));
"""


DRIVER_TAIL = """
if (problems.length) { console.log('FAIL ' + problems.join(' | ')); process.exit(1); }
"""


class TestStateErrorBanner(unittest.TestCase):
    """真跑 index.html 的 stateErrorLines，喂服务端会发的形状（item 91）。"""

    def _run(self, driver):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过状态文件横幅断言")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("ageText", "clockText", "nowSec", "processStart",
                                       "processStartPhrase", "processStartClockBrief",
                                       "stateErrorRows", "stateErrorLines"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            # 收尾由这里统一加：驱动自己忘了 `if (problems.length) process.exit(1)`
            # 时，整组断言会「永远全绿」——这个坑本轮和前面几轮都踩过。
            fh.write(DRIVER_HEAD + funcs + driver + DRIVER_TAIL)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "状态文件横幅断言失败：\n%s\n%s"
                         % (proc.stdout[-3000:], proc.stderr[-2000:]))
        # 驱动漏了结尾的 process.exit 就是「永远全绿」——本轮与上几轮都栽在这上面。
        self.assertNotIn("FAIL ", proc.stdout)

    def test_state_error_lines(self):
        self._run(STATE_ERROR_DRIVER)

    def test_banner_is_wired_into_the_panel(self):
        # 光有渲染函数不算：元素要在页面上、refresh() 要真的调它，否则等于没写。
        html = panel_source()
        self.assertIn('id="state-errors"', html, "面板里要有这块横幅元素")
        refresh = panel_function(html, "refresh")
        self.assertIn("renderStateBanner(s)", refresh,
                      "refresh() 拿到 status 之后必须调 renderStateBanner")
        render = panel_function(html, "renderStateBanner")
        self.assertIn("stateErrorLines", render, "横幅的内容只能来自 stateErrorLines")
        self.assertRegex(render, r"display\s*=\s*['\"]none['\"]",
                         "没有错误时必须把它藏起来，不能留一块空白红底")
        self.assertRegex(render, r"display\s*=\s*['\"]block['\"]",
                         "有错误时必须真的显示出来（只藏不显示 = 白写）")


CORE_CARD_DRIVER = """
// ── 「运行状态」卡：内核已退出、自动重启连败三次 ──
const failing = {
  runtime_ok: false, core_alive: false,
  last_error: '内核未运行（127.0.0.1:9095 连不上）',
  core_health: {
    failures: 3, last_fail: 'mihomo 启动即退出(code=1)', last_fail_age_s: 45,
    retry_in_s: 30, restarts: 0, checked: false, listener_problems: null
  }
};
const failText = runCardText(failing);
check(/已连续失败 3 次/.test(failText.text), '说清已经失败了几次 → ' + failText.text);
check(/启动即退出/.test(failText.text), '卡上要写原因，不能只说「自动重启中」 → ' + failText.text);
check(/30 秒后重试/.test(failText.text), '要说还要等多久 → ' + failText.text);
check(/45 秒前/.test(failText.title), 'title 里给失败的时点 → ' + failText.title);
check(!/undefined|null|NaN/.test(failText.text + failText.title), '不许把 undefined 印到脸上');
check(!/都由本池应答/.test(failText.title), '内核都没起来，不许说端口没问题');

// ── 老服务端（没有 core_health 字段）：退回那句老话，但别编数 ──
const old = runCardText({ runtime_ok: false, core_alive: false });
check(old.text === '内核已退出·自动重启中', '没有 core_health 时说老话 → ' + old.text);
check(!/undefined|null|NaN/.test(old.text + old.title), '缺字段不许印 undefined');

// ── 还没导入过配置 ──
const idle = runCardText({ runtime_ok: false, core_alive: true });
check(idle.text === '未就绪', '「还没导配置」和「内核退出」要分开说 → ' + idle.text);

// ── 跑得好好的 ──
const ok = runCardText({ runtime_ok: true, core_alive: true, core_health: {} });
check(ok.text === '运行中', '正常时就是运行中 → ' + ok.text);

// ── title：自动拉起过几次 + 拉起之后逐口核对的结果（历史证据，不冒充此刻） ──
const lost = runCardTitle({ core_health: {
  restarts: 2, last_restart_age_s: 120, checked: true, check_kind: 'core-restart',
  listeners_count: 3, listeners_age_s: 120,
  listener_problems: [{port: 22002, state: 'foreign'}], listener_unchecked: []
}});
check(/自动拉起过内核 2 次/.test(lost), '要说拉起过几次 → ' + lost);
check(/2 分钟前/.test(lost), '要说最近一次是多久以前（ageText 与 Python 一致） → ' + lost);
check(/22002/.test(lost) && /不是本池在应答/.test(lost), '要点名是哪个口、是什么问题 → ' + lost);
check(/此刻的状态看/.test(lost), '这是那次核对的结论，不许冒充此刻 → ' + lost);

const clean = runCardTitle({ core_health: {
  restarts: 1, last_restart_age_s: 30, checked: true, check_kind: 'startup',
  listeners_count: 3, listeners_ok: 3, listeners_age_s: 30,
  listener_problems: [], listener_unchecked: []
}});
check(/3 个口确认是本池在应答/.test(clean), '核对过且全绿才可以说全绿 → ' + clean);
check(!/都还是本池在应答/.test(clean),
      '「都还是本池在应答」把没查到的口也算进去了，这句话不许再出现 → ' + clean);
check(/开机那次重载/.test(clean), '开机那次要说成开机（不是「自动拉起」） → ' + clean);

// ── 3 个口里 1 个没查到：只能说「2 个确认」，不许说「3 个口都…」 ──
const partial = runCardTitle({ core_health: {
  restarts: 1, last_restart_age_s: 120, checked: true, check_kind: 'core-restart',
  listeners_count: 3, listeners_ok: 2, listeners_age_s: 120,
  listener_problems: [], listener_unchecked: [22003]
}});
check(!/3 个口都还是本池在应答/.test(partial),
      '没查到的口不许算进「都还是本池在应答」 → ' + partial);
check(/2 个口确认是本池在应答/.test(partial), '确认口数照抄服务端 → ' + partial);
check(/另有 1 个口没查到/.test(partial), '没查到的口要单独说、且不算核对过 → ' + partial);

// ── 全都没核到：不许写「0 个口都…」，也不许写「0 个口确认」 ──
const allUnchecked = runCardTitle({ core_health: {
  checked: true, check_kind: 'core-restart', listeners_count: 3, listeners_ok: 0,
  listeners_age_s: 120, listener_problems: [], listener_unchecked: [22003, 22004, 22005]
}});
check(!/0 个口都/.test(allUnchecked), '「0 个口都还是本池在应答」是一句假结论 → ' + allUnchecked);
check(!/0 个口确认是/.test(allUnchecked), '一个都没核到就别写「0 个口确认」 → ' + allUnchecked);
check(/一个口都没核到/.test(allUnchecked), '全都没核到要说清楚 → ' + allUnchecked);
check(/3 个口没查到/.test(allUnchecked), '还要说有几个口没查到 → ' + allUnchecked);

// ── 一个端口条目都没有：说没什么可核对的，不许写「0 个口都…」 ──
const noEntries = runCardTitle({ core_health: {
  checked: true, check_kind: 'core-restart', listeners_count: 0, listeners_ok: 0,
  listeners_age_s: 120, listener_problems: [], listener_unchecked: []
}});
check(/没有端口条目/.test(noEntries), '没有条目就要说没有条目 → ' + noEntries);
check(!/0 个口都/.test(noEntries), '不许写「0 个口都还是本池在应答」 → ' + noEntries);

// ── 3 个口 = ok + unknown + none：「判不了」的不许算进「确认是本池在应答」 ──
// 现场就是这条（item 135）：旧服务端把 LISTENER_UNKNOWN 也数进 listeners_ok，
// 面板照抄完说「2 个口确认是本池在应答」，其中一个是连上不回话、判不出来的。
const unjudged = runCardTitle({ core_health: {
  restarts: 1, last_restart_age_s: 120, checked: true, check_kind: 'core-restart',
  listeners_count: 3, listeners_ok: 1, listeners_age_s: 120,
  listener_problems: [], listener_unchecked: [], listener_unknown: [22002]
}});
check(/1 个口确认是本池在应答/.test(unjudged),
      '确认口数照抄服务端（只数 ok） → ' + unjudged);
check(/1 个口判不了/.test(unjudged),
      '判不了的口要单独说、并说清判不了是什么样 → ' + unjudged);
check(!/2 个口确认/.test(unjudged),
      '判不了的口不许并进确认数（否则又是一句比证据强的话） → ' + unjudged);
check(/连上不回话/.test(unjudged), '判不了要说清是连上不回话 / 超时 → ' + unjudged);

// ── 一个口都没确认、但有判不了的口：走「一个口都没核到」，把 K 一起说出来 ──
const onlyUnjudged = runCardTitle({ core_health: {
  checked: true, check_kind: 'core-restart', listeners_count: 2, listeners_ok: 0,
  listeners_age_s: 120, listener_problems: [], listener_unchecked: [],
  listener_unknown: [22002, 22003]
}});
check(!/0 个口都/.test(onlyUnjudged), '「0 个口都…」是一句假结论 → ' + onlyUnjudged);
check(!/0 个口确认是/.test(onlyUnjudged), '一个都没确认就别写「0 个口确认」 → ' + onlyUnjudged);
check(/一个口都没核到/.test(onlyUnjudged), '一个口都没确认要说清楚 → ' + onlyUnjudged);
check(/2 个口判不了/.test(onlyUnjudged), '判不了的口数也要一起说出来 → ' + onlyUnjudged);
// item 139：这句以前写成「这一轮一个口都没核到（2 个口判不了（连上不回话 / 超时））」——
// 同一句里两层括号，读起来拗口。现在后面直接接一句平铺的话，只留判不了那层括号。
check(/一个口都没核到：2 个口判不了（连上不回话 \\/ 超时）/.test(onlyUnjudged),
      '「一个口都没核到」后面直接接着说判不了几个，别再套一层括号（item 139） → ' + onlyUnjudged);
check(!/（[^）]*（/.test(onlyUnjudged),
      '同一句话里不许出现两层括号（item 139） → ' + onlyUnjudged);

// ── 一个口都没确认，既没查到又判不了：两类各说各的，谁也不并进确认，也不套两层括号 ──
const zeroBoth = runCardTitle({ core_health: {
  checked: true, check_kind: 'core-restart', listeners_count: 3, listeners_ok: 0,
  listeners_age_s: 120, listener_problems: [], listener_unchecked: [22001],
  listener_unknown: [22002, 22003]
}});
check(/一个口都没核到：1 个口没查到、2 个口判不了（连上不回话 \\/ 超时）/.test(zeroBoth),
      '没查到与判不了分开数着说，接在同一个冒号后面（item 139） → ' + zeroBoth);
check(!/（[^）]*（/.test(zeroBoth), '两层括号不许再出现（item 139） → ' + zeroBoth);
check(!/0 个口都/.test(zeroBoth) && !/0 个口确认是/.test(zeroBoth),
      '一个都没确认，不许写「0 个口都…」/「0 个口确认」 → ' + zeroBoth);
check(!/3 个口确认/.test(zeroBoth), '不许把三个口都算进确认 → ' + zeroBoth);

// ── 老服务端（没有 listener_unknown）：只说这一类「这个服务端没给」，不印 undefined ──
const noUnknownField = runCardTitle({ core_health: {
  checked: true, check_kind: 'core-restart', listeners_count: 3, listeners_ok: 1,
  listeners_age_s: 120, listener_problems: [], listener_unchecked: []
}});
check(!/undefined|NaN/.test(noUnknownField), '缺字段不许印 undefined → ' + noUnknownField);
check(/1 个口确认是本池在应答/.test(noUnknownField),
      '确认口数照抄服务端，不自己拿 count 推 → ' + noUnknownField);
check(!/3 个口确认/.test(noUnknownField),
      '服务端没给判不了的口数时，不许把剩下的口都算成确认 → ' + noUnknownField);
check(/判不了/.test(noUnknownField) && /没给/.test(noUnknownField),
      '缺字段时只说这一类「这个服务端没给」 → ' + noUnknownField);

// ── 老服务端（没有 listeners_ok）：不许印 undefined，也不许自己拿 count 减 unchecked ──
const noOkField = runCardTitle({ core_health: {
  checked: true, check_kind: 'core-restart', listeners_count: 3,
  listeners_age_s: 120, listener_problems: [], listener_unchecked: [22003]
}});
check(!/undefined|NaN/.test(noOkField), '缺字段不许印 undefined → ' + noOkField);
check(!/都还是本池在应答/.test(noOkField),
      '服务端没给确认口数时不许自己推算「3 个口都…」 → ' + noOkField);
check(/没给「确认是本池在应答」的口数/.test(noOkField),
      '缺字段就说不知道确认了几个 → ' + noOkField);

const unchecked = runCardTitle({ core_health: {
  checked: false, check_error: 'socket 自己出错了', listener_problems: null
}});
check(/没能核对端口/.test(unchecked), '没核对成就说没核对成 → ' + unchecked);
check(!/都由本池应答|都还是本池在应答/.test(unchecked), '没核对不许暗示全绿 → ' + unchecked);

// 时点给不出时：不许写 0 秒前 / 刚刚（那是「刚重启过」的另一种谎）
const noTime = runCardTitle({ core_health: {
  restarts: 1, last_restart_age_s: null, checked: true,
  listeners_count: 2, listeners_ok: 2, listeners_age_s: null,
  listener_problems: [], listener_unchecked: []
}});
check(/不知道是多久以前/.test(noTime), '时点给不出就说不知道 → ' + noTime);
check(!/0 秒前|刚刚/.test(noTime), '不许把「不知道」写成「刚刚」 → ' + noTime);

// 什么都没发生：title 留空，别给一句编出来的「一切正常」
check(runCardTitle({}) === '', '没有可说的就不要写 title → ' + JSON.stringify(runCardTitle({})));
"""


class TestCoreStateCard(unittest.TestCase):
    """「运行状态」卡：内核自动重启这条路以前只会说「自动重启中」（item 92）。

    面板是内核的父进程，内核退出后会自己拉起它。可是「试了几次 / 为什么起不来 /
    多久再试 / 拉起来之后那些口还在不在」这四件事以前全在 runtime/service.log 里：
    用户在卡上看到的「正在好转」和「一直在失败」一模一样。
    """

    def _run(self, driver):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过运行状态卡断言")
        html = panel_source()
        funcs = "\n".join(
            panel_function(html, name)
            for name in ("runHealth", "runClip", "runCardText", "runCardTitle", "ageText",
                         "clockText", "nowSec", "processStart", "processStartPhrase",
                         "processSincePhrase"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(DRIVER_HEAD + funcs + driver + DRIVER_TAIL)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "运行状态卡断言失败：\n%s\n%s"
                         % (proc.stdout[-3000:], proc.stderr[-2000:]))
        self.assertNotIn("FAIL ", proc.stdout)

    def test_core_state_card(self):
        self._run(CORE_CARD_DRIVER)

    def test_card_is_wired_into_the_panel(self):
        html = panel_source()
        self.assertIn('id="c-run"', html, "概览上要有运行状态卡")
        refresh = panel_function(html, "refresh")
        self.assertIn("runCardText(", refresh, "refresh() 必须用 runCardText 画那张卡")
        self.assertIn("runCardTitle(", refresh, "title 里的重启证据也必须来自 runCardTitle")
        # 那句老话只许留在 runCardText 里：refresh() 里再写一份，两处就又开始各说各的。
        self.assertNotIn("内核已退出·自动重启中", refresh,
                         "卡片文案只许有一个来源（runCardText），不许在 refresh() 里再写一遍")


# ── item 140：进程内计数要有起点 ──────────────────────────────────────────
# `status.core_health.restarts` 是「这次进程里自动拉起成功的次数」，但服务端从来没给过
# 「这次进程是什么时候起的」：3 次/10 分钟（崩溃循环）与 3 次/5 天（偶发）在卡上一模一样，
# 而且 restarts==0 时那句话整个消失——重启面板后的「这次还没坏过」与「从来没坏过」分不开。
# 现在 `status.process = {started_ts, started_age_s}` 是唯一起点，面板四处「本进程 /
# 这一次启动」都指向它；起点缺失 / 为 null / 有值必须三句不同的话，一律不编时间。
PROCESS_START_DRIVER = DRIVER_HEAD + r"""
const now = nowSec();
const started = now - 7200;   // 2 小时前：年龄断言不受同一天 / 跨天影响

// ── 三种回执形状必须三句不同的话，且都不编时间 ──
const ok = {process: {started_ts: started, started_age_s: 7200}};
const unknown = {process: {started_ts: null, started_age_s: null}};
const missing = {};

const okPhrase = processStartPhrase(ok, now);
check(okPhrase.includes('这次启动于'), '有起点就说这次启动于哪一刻 → ' + okPhrase);
check(okPhrase.includes('2 小时前'), '年龄按服务端那把尺、用当前时刻现算 → ' + okPhrase);
check(processStartPhrase(unknown, now) === '服务端不知道这次进程是哪一刻起的',
      '起点是 null 时说「服务端不知道」 → ' + processStartPhrase(unknown, now));
check(processStartPhrase(missing, now) === '这个服务端没给进程起点',
      '整个字段缺失时说「这个服务端没给」 → ' + processStartPhrase(missing, now));
check(processStartPhrase(unknown, now) !== processStartPhrase(missing, now),
      'null 与缺字段必须是两句不同的话');
[unknown, missing].forEach((st, i) => {
  const p = processStartPhrase(st, now);
  check(!/刚启动|刚刚|0 秒前|\d\d:\d\d/.test(p),
        '第 ' + i + ' 种缺起点时不许编时间 → ' + p);
});

// ── 年龄随浏览器开着的时间变长（复用 paintFreshness 的 10 秒 tick，不另起定时器）──
const fixed = {process: {started_ts: 1000000}};
const p1 = processStartPhrase(fixed, 1000000 + 3600);
const p2 = processStartPhrase(fixed, 1000000 + 7200);
check(p1.includes('1 小时前'), '1 小时后写 1 小时前 → ' + p1);
check(p2.includes('2 小时前'), '2 小时后写 2 小时前 → ' + p2);
check(p1 !== p2, '同一份 STATUS 重画两次，年龄要变长（不是照抄 started_age_s 快照）');

// ── 运行状态卡：重启那句必须带起点；restarts==0 也要有「自那次启动以来」──
const restarted = runCardTitle({process: {started_ts: started}, core_health: {
  restarts: 3, last_restart_age_s: 40, checked: false}});
check(restarted.includes('这次启动于'), '重启那句带起点 → ' + restarted);
check(restarted.includes('2 小时前'), '重启那句带起点的年龄 → ' + restarted);
check(restarted.includes('自那以来面板自动拉起过内核 3 次'), '次数挂在起点之后 → ' + restarted);
check(restarted.includes('最近一次在 40 秒前'), '最近一次照旧 → ' + restarted);

const clean = runCardTitle({process: {started_ts: started}, core_health: {
  restarts: 0, checked: false}});
check(clean.includes('这次启动以来'), 'restarts==0 且起点可用时要说「自那次启动以来」 → ' + clean);
check(clean.includes('没自动重启过内核'), 'restarts==0 时明确说没自动重启过 → ' + clean);
check(clean.includes('自 ' + clockText(started) + ' 这次启动以来'),
      '那句要给出起点的时刻（不能只说「这次启动」） → ' + clean);

const zeroUnknown = runCardTitle({process: {started_ts: null}, core_health: {restarts: 0}});
check(!/这次启动以来/.test(zeroUnknown) && !/刚启动|刚刚|0 秒前/.test(zeroUnknown),
      'restarts==0 但起点未知时不许编一句「自那以来」 → ' + zeroUnknown);

const noStart = runCardTitle({core_health: {restarts: 2, last_restart_age_s: null}});
check(noStart.includes('这个服务端没给进程起点'), '缺起点时重启那句照实说不知道 → ' + noStart);
check(!noStart.includes('这次启动于'), '缺起点时不许编一个「这次启动于」 → ' + noStart);
check(!/刚启动|刚刚|0 秒前/.test(noStart), '缺起点时不许编时间 → ' + noStart);

// ── 日志那行：本进程轮转次数指向同一起点 ──
const logBase = {mihomo: {exists: true, size_bytes: 1024, size_text: '1.0 KB',
  cap_bytes: 8388608, cap_text: '8.0 MB', rotations: 2, truncated_bytes: 0,
  truncated_text: '0 B', last_rotate_ts: 1, last_rotate_age_s: 120,
  last_rotate_source: 'process', rotated_file: null, error: ''}};
const logOk = logCardText(logBase, ok);
check(logOk.text.includes('本进程轮转过 2 次'), '日志行仍说轮转次数 → ' + logOk.text);
// 可见行只给时刻：这句话后面紧跟着「最近 2 分钟前」，再塞一个「2 小时前」就是两个年龄挨着。
const logText = '内核日志 1.0 KB / 上限 8.0 MB（本进程轮转过 2 次（自 '
  + clockText(started) + ' 这次启动起），最近 2 分钟前，从日志文件上截掉 0 B）';
check(logOk.text === logText,
      '日志可见行按「次数（自时刻这次启动起）→ 最近一次 → 截掉字节」排 → ' + logOk.text);
check(!/，\d+ (秒|分钟|小时|天)前[）)]?，最近/.test(logOk.text),
      '日志可见行不许两个年龄挨着（「，X 前[）]，最近」） → ' + logOk.text);
check(!logOk.text.includes(ageText(7200) + '前'),
      '起点年龄不进日志可见行（它在 title 里） → ' + logOk.text);
check(logOk.title.includes('起点 ') && logOk.title.includes('2 小时前'),
      '日志 title 也指向同一个起点 → ' + logOk.title);
const logUnknown = logCardText(logBase, unknown);
check(logUnknown.title.includes('服务端不知道这次进程是哪一刻起的'),
      '起点 null 时日志 title 说不知道 → ' + logUnknown.title);
const logMissing = logCardText(logBase, missing);
check(logMissing.title.includes('这个服务端没给进程起点'),
      '缺字段时日志 title 说没给起点 → ' + logMissing.title);
[logUnknown, logMissing].forEach((l, i) => {
  check(!/刚启动|0 秒前|\d\d:\d\d/.test(l.text + l.title),
        '第 ' + i + ' 种缺起点时日志行不许编时间 → ' + l.text + ' / ' + l.title);
});

// ── 写盘失败横幅：本进程累计次数指向同一起点 ──
const write = {state_write: {failures: 3, last: {file: 'settings.json', reason: 'x',
  age_s: 60, consequence: 'y'}}};
const writeOk = stateWriteLine(Object.assign({process: ok.process}, write));
check(writeOk.includes('本进程已累计 3 次'), '写盘横幅仍说累计次数 → ' + writeOk);
check(writeOk.includes('起点是 ' + clockText(started)),
      '写盘可见行只给起点时刻 → ' + writeOk);
check(!writeOk.includes('2 小时前'), '写盘可见行不许带起点年龄 → ' + writeOk);
const writeOkTitle = stateWriteTitle(Object.assign({process: ok.process}, write));
check(writeOkTitle.includes('起点 ' + clockText(started)) && writeOkTitle.includes('2 小时前'),
      '写盘 title 里给完整起点（时刻 + 年龄） → ' + writeOkTitle);
const writeUnknown = stateWriteLine(Object.assign({process: unknown.process}, write));
check(writeUnknown.includes('服务端不知道这次进程是哪一刻起的'),
      '起点 null 时写盘横幅说不知道 → ' + writeUnknown);
const writeMissing = stateWriteLine(write);
check(writeMissing.includes('这个服务端没给进程起点'),
      '缺字段时写盘横幅说没给起点 → ' + writeMissing);

// ── 状态文件横幅：「这一次启动」指向同一个起点 ──
const errs = {state_errors: [{file: 'port_entries.json', reason: 'JSONDecodeError',
  consequence: '全按空处理', kept: 'port_entries.json.broken-1', kept_moved: true}]};
const errOk = stateErrorLines(Object.assign({process: ok.process}, errs));
check(errOk.length === 1 && errOk[0].includes('这次按空的状态启动'),
      '状态文件横幅仍是「这一次启动」 → ' + JSON.stringify(errOk));
check(errOk[0].includes('起点是 ' + clockText(started)),
      '状态横幅可见行只给起点时刻 → ' + errOk[0]);
check(!errOk[0].includes('2 小时前'), '状态横幅可见行不许带起点年龄 → ' + errOk[0]);
const errOkTitles = stateErrorTitles(Object.assign({process: ok.process}, errs));
check(errOkTitles.length === 1 && errOkTitles[0].includes('这次启动于 ' + clockText(started))
      && errOkTitles[0].includes('2 小时前'),
      '状态横幅 title 里给完整起点（时刻 + 年龄） → ' + JSON.stringify(errOkTitles));
const errUnknown = stateErrorLines(Object.assign({process: unknown.process}, errs));
check(errUnknown[0].includes('服务端不知道这次进程是哪一刻起的'),
      '起点 null 时状态横幅说不知道 → ' + errUnknown[0]);
const errMissing = stateErrorLines(errs);
check(errMissing[0].includes('这个服务端没给进程起点'),
      '缺字段时状态横幅说没给起点 → ' + errMissing[0]);
[errUnknown, errMissing].forEach((e, i) => {
  check(!/刚启动|0 秒前|\d\d:\d\d/.test(e.join(' ')),
        '第 ' + i + ' 种缺起点时状态横幅不许编时间 → ' + e.join(' '));
});

// ── 四处指向同一个起点：同一份 STATUS 喂进去，时刻文字必须一致 ──
const stamp = clockText(started);
[restarted, logOk.text, writeOk, errOk[0]].forEach((t, i) => {
  check(t.includes(stamp), '第 ' + i + ' 处没用同一个起点（' + stamp + '） → ' + t);
});
"""


PAINT_ORIGINS_DRIVER = DRIVER_HEAD + r"""
// 真界面的 STATUS 初值就是 {}，不是 null；一次都没取到 /status 时 paintFreshness
// 的 10 秒 tick 会照常调到这里。没有回执时什么都不许说，更不许把「服务端没给起点」
// 写进 title——那一刻整页正写着「还没有取到数据」。
let STATUS={};
const els={};
function makeEl(){
  return {title:'',textContent:'',className:'',style:{},innerHTML:'',
          appendChild(){},remove(){}};
}
function $(sel){return els[sel]||(els[sel]=makeEl());}
const document={createElement:()=>makeEl()};

const run=$('#c-run');
run.title='sentinel-title';
const sub=$('#c-run .sub');
sub.textContent='sentinel-sub';

paintProcessOrigins();
check(run.title==='sentinel-title',
      'STATUS={} 时不许改写 #c-run 的 title（没有回执就什么都不说） → ' + JSON.stringify(run.title));
check(sub.textContent==='sentinel-sub',
      'STATUS={} 时也不许改副行 → ' + JSON.stringify(sub.textContent));
check(!/这个服务端没给进程起点|服务端不知道这次进程是哪一刻起的|0 秒前/.test(run.title),
      '没有回执时 title 里不许出现「服务端没给 / 不知道 / 0 秒前」 → ' + run.title);

// 有回执时照旧重画：证明上面那条不是「函数整个不跑」。
STATUS={process:{started_ts:nowSec()-7200,started_age_s:7200},
        core_health:{restarts:0}, logs:undefined,
        state_errors:[], state_history:[], state_write:{failures:0,last:null}};
paintProcessOrigins();
check(run.title!=='sentinel-title',
      '有回执时要重画 title（guard 不是把函数掐死） → ' + JSON.stringify(run.title));
check(run.title.includes('这次启动以来'),
      '有回执时 title 写「自 <时刻> 这次启动以来」 → ' + run.title);
"""


class TestProcessOriginText(unittest.TestCase):
    """item 140：进程内计数的起点，真跑 index.html 里的四处渲染函数断言。"""

    FUNCS = ("runHealth", "runClip", "runCardText", "runCardTitle", "ageText", "clockText",
             "nowSec", "processStart", "processStartPhrase",
             "processStartClockPhrase", "processStartClockBrief", "processSincePhrase",
             "processScopeText", "logCardText", "stateWriteParts", "stateWriteLine",
             "stateWriteTitle", "stateErrorRows", "stateErrorLines", "stateErrorTitles")

    def test_process_origin_text(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，进程起点的面板断言没法验（没验不算通过）。")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name) for name in self.FUNCS)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + PROCESS_START_DRIVER + DRIVER_TAIL)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "进程起点文案断言失败：\n%s\n%s"
                         % (proc.stdout[-3000:], proc.stderr[-2000:]))
        self.assertNotIn("FAIL ", proc.stdout)

    def test_no_receipt_does_not_paint_process_origin(self):
        # STATUS 的初值是 {}（真值）：没有回执时 paintProcessOrigins 必须直接 return，
        # 不许把「这个服务端没给进程起点」之类写进 title（此刻整页正写着没取到数据）。
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，paintProcessOrigins 的断言没法验（没验不算通过）。")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name) for name in (
            "statusReceipt", "paintProcessOrigins", "runHealth", "runClip", "runCardText",
            "runCardTitle", "ageText", "clockText", "nowSec", "processStart",
            "processStartPhrase", "processSincePhrase", "processStartClockPhrase",
            "processStartClockBrief", "processScopeText", "logCardText", "stateErrorRows",
            "stateErrorLines", "stateErrorTitles", "stateWriteParts", "stateWriteLine",
            "stateWriteTitle", "renderStateBanner", "renderStateWriteBanner"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + PAINT_ORIGINS_DRIVER + DRIVER_TAIL)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "没有回执时的起点重画断言失败：\n%s\n%s"
                         % (proc.stdout[-3000:], proc.stderr[-2000:]))
        self.assertNotIn("FAIL ", proc.stdout)

    def test_age_repaint_reuses_the_freshness_tick(self):
        # 函数写对了但没人重画，年龄就停在服务端那次快照上（一小时后还写「2 小时前」）。
        html = panel_source()
        paint = panel_function(html, "paintFreshness")
        self.assertIn("paintProcessOrigins()", paint,
                      "起点的年龄要复用 paintFreshness 的 10 秒 tick 重画")
        repaint = panel_function(html, "paintProcessOrigins")
        self.assertIn("runCardTitle(s)", repaint, "运行状态卡的 title 要重画")
        self.assertIn("logCardText(s.logs,s)", repaint, "日志那行要重画")
        self.assertIn("renderStateBanner(s)", repaint, "状态文件横幅要重画")
        self.assertIn("renderStateWriteBanner(s)", repaint, "写盘失败横幅要重画")
        self.assertNotIn("setInterval(paintProcessOrigins", html,
                         "不许再起一个定时器：tick 只有一个（item 93）")
        refresh = panel_function(html, "refresh")
        self.assertIn("logCardText(s.logs,s)", refresh,
                      "refresh 要把整份 status 交给日志那行，它才能读到同一起点")
        # 年龄放在 title 里就必须真的接到 DOM 上：只写函数不设 title 等于年龄丢了。
        write_banner = panel_function(html, "renderStateWriteBanner")
        self.assertIn("stateWriteTitle(st)", write_banner,
                      "写盘横幅的 title 要带起点年龄")
        self.assertIn("row.title", write_banner)
        err_banner = panel_function(html, "renderStateBanner")
        self.assertIn("stateErrorTitles(st)", err_banner,
                      "状态文件横幅的 title 要带起点年龄")
        self.assertIn("row.title", err_banner)


FRESHNESS_DRIVER = DRIVER_HEAD + """
// ── 成功：时刻 + 「刚刚」 ──
const t0 = nowSec();
let r = freshnessText(t0, null, t0);
check(r.bad === false && /^数据取于 \\d\\d:\\d\\d（刚刚）$/.test(r.text),
  '取到数时写「数据取于 HH:MM（刚刚）」 → ' + r.text);
check(r.title.includes('点一下重新取一次'), '那行可点要说清（title） → ' + r.title);
r = freshnessText(t0, null, t0 + 1800);
check(r.text.includes('30 分钟前'), '年龄按服务端那把尺写 → ' + r.text);
r = freshnessText(t0 - 5400, null, t0);
check(r.text.includes('1 小时前'), '5400 秒 = 「1 小时前」 → ' + r.text);
// ── 这次失败、以前成功过：先说失败，再说上次成功的时刻与年龄 ──
const fail = {ts: t0 + 60, msg: 'HTTP 503'};
r = freshnessText(t0, fail, t0 + 180);
check(r.bad === true, '这次没取到 = 坏（红字），不是「一切正常」');
check(r.text.startsWith('这次没取到数据（上次成功 '), '先失败再上次成功 → ' + r.text);
check(r.text.includes('HTTP 503'), '失败原因照实写 → ' + r.text);
check(r.text.includes('3 分钟前'), '上次成功的年龄也要写 → ' + r.text);
// ── 从没成功过：不许提「上次成功」，更不许写「刚刚」 ──
r = freshnessText(null, {ts: t0, msg: 'ECONNREFUSED'}, t0);
check(r.bad === true && r.text.startsWith('这次没取到数据：'), '没有上一次时只写原因 → ' + r.text);
check(!r.text.includes('上次成功'), '没成功过就别编一个「上次成功」 → ' + r.text);
check(!/刚刚|秒前/.test(r.text), '取不到的时候写「刚刚/秒前」＝ 把不知道说成新鲜 → ' + r.text);
// ── 什么都没有（还没进过面板的数据） ──
r = freshnessText(null, null, t0);
check(r.text === '还没有取到数据' && r.bad === true, '没取过就说没取过 → ' + r.text);
check(!/刚刚|秒前/.test(r.text), '同上：不许假装「此刻」 → ' + r.text);
// ── 绿点是个结论：这一次没取到就一律不亮 ──
check(dotClass(true, null) === 'dot on', '取到且内核在应答 = 绿点');
check(dotClass(false, null) === 'dot', '取到但内核没应答 = 红点');
check(dotClass(true, {msg: 'x'}) === 'dot stale', '这次没取到 = 空心 stale，绝不亮');
check(dotClass(false, {msg: 'x'}) === 'dot stale', '没取到就是没取到，不沿用上一次的颜色');
"""


class TestPageFreshness(unittest.TestCase):
    """整页数据的时刻（item 93）：每个数都有时刻了，唯独整页没有。

    面板没有定时轮询，取不到数时更是连一个字都不变（只有一个 3.2 秒的 toast），
    而绿点还亮着——绿点是「此刻内核在应答」的结论。这里钉三件事：
    三种状态（取到 / 这次没取到 / 从没取到过）必须分开说；绿点由 dotClass 一处
    决定；被画出来的那行字随时间自己变长，但不发请求。
    """

    def _run(self, driver):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，整页时刻的断言没法验（没验不算通过）。")
        html = panel_source()
        funcs = "\n".join(
            panel_function(html, name)
            for name in ("ageText", "clockText", "nowSec", "freshnessText", "dotClass"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + driver + DRIVER_TAIL)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "整页时刻断言失败：\n%s\n%s" % (proc.stdout[-3000:], proc.stderr[-2000:]))
        self.assertNotIn("FAIL ", proc.stdout)

    def test_freshness_text_says_when_and_never_pretends(self):
        self._run(FRESHNESS_DRIVER)

    def test_page_wires_the_freshness_line(self):
        html = panel_source()
        self.assertIn('id="fresh"', html, "顶栏要有那行取数时刻")
        self.assertIn('data-act="refresh-all"', html, "那行要可点（重新取一次）")
        self.assertIn("act==='refresh-all'", html, "点击委托要接住它")
        self.assertIn("function refreshAll", html)
        refresh = panel_function(html, "refresh")
        self.assertIn("setLastLoad(nowSec())", refresh, "取到 /status 要记下时刻")
        self.assertIn("setLastFail({ts:nowSec(),msg:e.message})", refresh, "取不到也要记下原因")
        # 失败那条路自己也要重画：只在成功路径重画，失败时页面就一个字的提示都不留
        # （以前只有一个 3.2 秒的 toast）。两种都钉住，别只钉「函数里出现过」。
        self.assertRegex(refresh, r"setLastFail\(\{ts:nowSec\(\),msg:e\.message\}\);\s*\n\s*paintFreshness\(\)",
                         "失败时要记下原因并立刻重画那行")
        self.assertIn("paintFreshness()", refresh, "成败都要重画那行")
        self.assertIn("setLastFail(null)", refresh, "取到之后要把「这次没取到」清掉（否则绿点永远不亮）")
        # 绿点只许在 paintFreshness 里按 dotClass 画：refresh() 再自己拼一次，两处就又开始各说各的。
        self.assertNotIn("$('#dot')", refresh, "绿点的判据只能有一处（paintFreshness/dotClass）")
        # 设置是另一份回执，取不到不该把已经拿到的状态一起判成失败、也不该掐掉后面的请求。
        self.assertIn("设置没取到", refresh)
        self.assertLess(refresh.index("设置没取到"), refresh.index("loadPortEntries()"),
                        "设置失败之后仍要把端口条目取回来")
        enter = panel_function(html, "enterPanel")
        self.assertIn("setInterval(paintFreshness", enter,
                      "年龄要随时间自己变长，否则一小时后还写着「30 秒前」")
        # 面板不做定时轮询：每个 /portentries 会逐口握手，拿它当轮询就是让面板不停敲内核。
        for call in ("setInterval(refresh", "setInterval(load", "setInterval(()=>", "setInterval(async"):
            self.assertNotIn(call, html, "不许加定时轮询：%s" % call)

    def test_token_expiry_goes_back_to_the_login_layer(self):
        html = panel_source()
        api_src = panel_function(html, "api")
        self.assertIn("r.status===401", api_src, "401 不能当成普通的「加载失败」")
        self.assertIn("tokenExpired()", api_src)
        te = panel_function(html, "tokenExpired")
        self.assertIn("removeItem", te, "失效的 token 要从本机清掉")
        self.assertIn("#login", te, "Token 失效要回登录层，别让旧数冒充现况")
        self.assertIn("Token 已失效", te)


# ── item 112：面板鉴权说真话 ──────────────────────────────────────────────
# 服务端一直在 /api/v1/auth 回 auth_required，面板却只看 200/401：没设 MPOOL_TOKEN
# 时照样弹登录层；`.env.example` 的 changeme 和真 token 一模一样。下面钉三件事：
# 横幅正文就是服务端的 reason（面板不重判）、强 token / 没有 auth 段时一个字都不画、
# 这条横幅由 refresh() 每次重画（不是画一次就被下一次抹掉的那种）。
AUTH_BANNER_DRIVER = r"""
const empty = __EMPTY__;
const example = __EXAMPLE__;
const strong = __STRONG__;

// 1. 空 token：服务端的 reason 已经被盘成可见文字，且点名后果（不是一句「不安全」）。
const t1 = authBannerText(empty);
check(t1.includes('同网段'), '空 token 的横幅要写到「同网段」 → ' + t1);
check(t1.includes('端口条目') && t1.includes('设置') && t1.includes('重载') && t1.includes('导入订阅'),
      '空 token 的横幅要点名四类可写操作 → ' + t1);
check(t1 === empty.reason, '横幅正文就是服务端 reason（面板不另写一份判据）');

// 2. 示例值：说清是公开仓库里的示例值、等于没有 token。
const t2 = authBannerText(example);
check(t2.includes('示例') && t2.includes('等于没有 token'),
      '示例值的横幅要说清是公开示例值、等于没有 token → ' + t2);
check(t2 === example.reason, '示例值的横幅同样只照抄服务端 reason');

// 3. 强 token：一条横幅都不许有（空态不许假警报）。
const t3 = authBannerText(strong);
check(t3 === '', '强 token 不许有横幅 → ' + t3);

// 4. 没有鉴权结论 / 字段缺失 / 类型不对：一律静默，不许自己假设。
check(authBannerText(null) === '', 'auth 是 null 时静默');
check(authBannerText(undefined) === '', '没有 auth 段（老服务端）时静默');
check(authBannerText({}) === '', '空对象时静默');
check(authBannerText({required: false}) === '', '缺 weak 字段时不许假设 weak');
check(authBannerText({weak: false}) === '', 'weak:false 时一条都不画');
check(authBannerText({weak: 'true'}) === '', 'weak 不是布尔 true 时不许报警');

// 5. 服务端 weak 但没给 reason：兜底也要点名后果，不许写 undefined。
const t4 = authBannerText({weak: true, reason: ''});
check(t4.includes('端口条目') && t4.includes('导入订阅'), '没有 reason 时兜底也要点名后果 → ' + t4);
check(!/undefined|null|NaN/.test(t4), '兜底句里不许出现 undefined/null/NaN → ' + t4);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('auth banner text: all checks passed');
"""


class TestPanelAuthBanner(unittest.TestCase):
    """item 112：面板读服务端的鉴权结论，把它摆成一条持久的横幅。

    喂给面板的是 `views.auth_state()` **真产出的** reason（跨语言），所以服务端
    只回一句「不安全」、或面板自己另写一份判据，这组用例都会红。
    """

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, ROOT)
        from mihomo_pool.adapters.web import views
        cls.views = views

    def _run_driver(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，鉴权横幅没法验（没验不算通过）。")
        html = panel_source()
        body = (AUTH_BANNER_DRIVER
                .replace("__EMPTY__", json.dumps(self.views.auth_state(""), ensure_ascii=False))
                .replace("__EXAMPLE__", json.dumps(self.views.auth_state("changeme"), ensure_ascii=False))
                .replace("__STRONG__", json.dumps(self.views.auth_state("s3cret-abc-123"), ensure_ascii=False)))
        script = panel_function(html, "authBannerText") + DRIVER_HEAD + body
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False, encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "鉴权横幅断言失败：\n%s\n%s" % (proc.stdout[-2000:], proc.stderr[-2000:]))
        self.assertNotIn("FAIL ", proc.stdout + proc.stderr,
                         "驱动里出了 FAIL 行却仍退出 0：尾巴没盯住")
        return proc.stdout

    def test_banner_text_is_the_server_reason(self):
        out = self._run_driver()
        self.assertIn("auth banner text: all checks passed", out)

    def test_banner_is_wired_persistent_and_red(self):
        html = panel_source()
        with open(os.path.join(ROOT, "static", "app.css"), encoding="utf-8") as fh:
            css = fh.read()
        # 横幅元素是静态的（不是每次 refresh 由整块 innerHTML 重建出来的）。
        # 用 assertTrue 而不是 assertIn：后者失败时会把整页 HTML 打出来。
        self.assertTrue('<div id="auth-banner" role="status"></div>' in html,
                        "缺 #auth-banner：鉴权结论没有地方一直摆着")
        rule = re.search(r"(#[^{}]*#auth-banner[^{}]*)\{([^}]*)\}", css)
        self.assertIsNotNone(rule, "#auth-banner 没有样式：红横幅得由 --danger 令牌画")
        state_rule = re.search(r"#state-errors,#state-write\{([^}]*)\}", css)
        self.assertIsNotNone(state_rule, "状态横幅的样式没了")
        # 同一套红：三种颜色令牌必须与状态横幅逐字一致，不另造颜色。
        for token in ("var(--danger)", "var(--danger-soft)", "var(--danger-text)"):
            self.assertIn(token, rule.group(2), "#auth-banner 要用 %s 画" % token)
            self.assertIn(token, state_rule.group(1),
                          "状态横幅与鉴权横幅必须同色（%s）" % token)
        self.assertIn("display:none", rule.group(2), "没有 weak 时不许占位")

        # refresh 每次都重画：这正是「下次 refresh 也不抹掉」的接线。
        refresh = panel_function(html, "refresh")
        self.assertIn("renderAuthBanner(s.auth)", refresh,
                      "refresh() 每次都要按 status.auth 重画，否则下一次重画就把它抹掉")

        render = panel_function(html, "renderAuthBanner")
        self.assertIn("authBannerText(auth)", render, "显示文字必须走那个纯函数")
        self.assertIn("'#auth-banner'", render)
        self.assertIn("style.display", render)

        # 横幅的显示只由 renderAuthBanner 决定：别处不许把它藏起来。
        for name in ("enterPanel", "paintFreshness", "toast", "renderStateBanner",
                     "renderStateWriteBanner", "tokenExpired", "logout"):
            self.assertNotIn("#auth-banner", panel_function(html, name),
                             "%s 不该去动鉴权横幅：显示只由 renderAuthBanner 决定" % name)

        # 登录/启动拿到的 auth 回执也要先画一次，别等 refresh（失败时也不至于一条不剩）。
        for name in ("boot", "doLogin"):
            self.assertIn("applyAuth(", panel_function(html, name),
                          "%s 拿到 /api/v1/auth 的回执要交给 applyAuth" % name)
        self.assertIn("renderAuthBanner", panel_function(html, "applyAuth"))

        # boot 必须真的读 auth_required：不带 token 问一次，200 且不要求才直接进面板。
        boot = panel_function(html, "boot")
        self.assertIn("fetch('/api/v1/auth')", boot,
                      "没有 URL token / 本机 token 时，要先不带 token 问一次服务端")
        self.assertIn("auth_required", boot,
                      "boot 要读服务端的 auth_required，不能只看 HTTP 200/401")
        self.assertLess(boot.index("fetch('/api/v1/auth')"),
                        boot.index("$('#login').style.display='flex'"),
                        "不带 token 的那一问必须在「显示登录层」之前")


# ── item 97：内核日志那一行 ────────────────────────────────────────────────
# runtime/mihomo.log 以前只增不减：ensure_running() 只 open(..., "ab")，全仓库没有
# 轮转/截断/上限，而 runtime/ 是持久卷。盘写满之后第一件坏的事是所有状态写盘。
# 服务端现在自己轮转（copytruncate），面板这一行只说三件事：多大 / 上限多少 /
# 轮转过没有——而且只照抄 status.logs，不在前端重算一遍。
LOG_CARD_DRIVER = DRIVER_HEAD + r"""
const base=(over)=>Object.assign({exists:true,size_bytes:3355443,size_text:'3.2 MB',
  cap_bytes:8388608,cap_text:'8.0 MB',keep_bytes:1048576,keep_text:'1.0 MB',
  rotations:0,truncated_bytes:0,truncated_text:'0 B',
  last_rotate_ts:null,last_rotate_age_s:null,last_rotate_source:'',
  rotated_file:null,error:''}, over||{});
const sizeRe=/(^|[^0-9.])0(\.0)?\s*(B|KB|MB)/;

// 1. 旧服务端没有 logs 字段：不许显示 0 MB（「不知道」与「0」是两句话）。
const none=logCardText(undefined);
check(none.text.includes('不知道内核日志多大'), '没有 logs 字段时说「不知道多大」 → '+none.text);
check(!sizeRe.test(none.text), '没有 logs 字段时不许显示 0 B/0 MB → '+none.text);
check(!none.text.includes('还没轮转过'), '不知道轮转过没有时就别说「还没轮转过」 → '+none.text);
check(none.bad===false, '旧服务端不算故障，不标红');
check(logCardText({}).text===none.text, 'logs 是空对象时同样按「不知道」处理');
check(logCardText(null).text===none.text, 'logs 是 null 时同样按「不知道」处理');

// 2. 本进程轮转过：次数 + 最近一次多久前 + 从日志文件上截掉多少；.1 那句也要有。
const rp=logCardText({mihomo:base({rotations:1,truncated_bytes:8388608,truncated_text:'8.0 MB',
  last_rotate_ts:1,last_rotate_age_s:7200,last_rotate_source:'process',
  rotated_file:{name:'mihomo.log.1',bytes:1048576,bytes_text:'1.0 MB',age_s:7200}})});
check(rp.text.includes('3.2 MB'), '能读出来时写大小 → '+rp.text);
check(rp.text.includes('8.0 MB'), '同时写上限（大小与上限不能只给一个） → '+rp.text);
check(rp.text.includes('本进程轮转过 1 次'), '写轮转次数 → '+rp.text);
check(rp.text.includes('2 小时前'), '写最近一次多久以前 → '+rp.text);
check(rp.text.includes('从日志文件上截掉 8.0 MB'), '写从日志文件上截掉多少 → '+rp.text);
check(!/丢/.test(rp.text), '本进程分支不许出现「丢」：截掉的不等于从盘上消失的 → '+rp.text);
check(!rp.text.includes('共丢'), '旧的「共丢」措辞不许回来 → '+rp.text);
check(rp.text.includes('mihomo.log.1')&&rp.text.includes('1.0 MB'),
      'process 分支也要说 .1 留着尾部（大小） → '+rp.text);
check(rp.bad===false, '正常的轮转不标红');

// 3. 从没轮转过（也没 .1）。
const never=logCardText({mihomo:base()});
check(never.text.includes('还没轮转过'), '从没轮转过就说「还没轮转过」 → '+never.text);
check(!never.text.includes('本进程轮转过'), '没轮转过不许写次数 → '+never.text);
check(!never.text.includes('mihomo.log.1'), '没有 .1 时不许凭空说它留着尾部 → '+never.text);

// 4. 本进程没转过、但盘上有 .1（上一次进程 = 上一次上线轮转过）。
const prev=logCardText({mihomo:base({last_rotate_age_s:1800,last_rotate_source:'file',
  rotated_file:{name:'mihomo.log.1',bytes:1048576,bytes_text:'1.0 MB',age_s:1800}})});
check(prev.text.includes('进程重启前轮转过'), '.1 在就写「进程重启前轮转过」 → '+prev.text);
check(!prev.text.includes('还没轮转过'), '.1 在时绝不许说「还没轮转过」 → '+prev.text);
check(!/丢/.test(prev.text), 'file 分支同样不许出现「丢」 → '+prev.text);
check(prev.text.includes('mihomo.log.1')&&prev.text.includes('1.0 MB')
      &&prev.text.includes('30 分钟前'),
      '点名 .1、给出它的大小与多久以前 → '+prev.text);

// 5. 大小读不出来：说读不出来 + 原因，不写 0 B。
const bad=logCardText({mihomo:base({exists:null,size_bytes:null,size_text:'',
  error:'内核日志大小读不出来：[Errno 13] Permission denied'})});
check(bad.text.includes('读不出来'), '读不出来要说读不出来 → '+bad.text);
check(bad.text.includes('Permission denied'), '原因要照抄 → '+bad.text);
check(!sizeRe.test(bad.text), '读不出来时不许显示 0 B → '+bad.text);
check(bad.bad===true, '读不出来要标红');

// 6. 轮转失败：标红 + 原因（原文件没动）。
const fail=logCardText({mihomo:base({size_bytes:9000000,size_text:'8.6 MB',
  error:'内核日志轮转失败（mihomo.log.1 写不进去：[Errno 28] No space left on device）：原文件没动'})});
check(fail.bad===true, '轮转失败必须标红');
check(fail.text.includes('No space left on device'), '轮转失败要写原因 → '+fail.text);
check(fail.text.includes('原文件没动'), '轮转失败要写清原文件没动 → '+fail.text);

// 7. 刚过上限、还没轮到检查：照实说超了，不冒充已处理，也不标红。
const over=logCardText({mihomo:base({size_bytes:9000000,size_text:'8.6 MB'})});
check(over.text.includes('已超过上限'), '超过上限时要说 → '+over.text);
check(!over.text.includes('本进程轮转过'), '没轮转过不许说轮转过 → '+over.text);
check(over.bad===false, '还没轮到检查时不算故障');

// 8. 文件还没有（内核没起过）。
const cold=logCardText({mihomo:base({exists:false,size_bytes:0,size_text:'0 B'})});
check(cold.text.includes('还没有'), '内核没起过时说「还没有」 → '+cold.text);
check(cold.bad===false, '没有日志不是故障');

// 9. 风格：全角括号、没有 undefined。
[rp,never,prev,bad,fail,none,cold,over].forEach((t,i)=>{
  check(!/undefined|null|NaN/.test(t.text), '第 '+i+' 句里不许出现 undefined/null/NaN → '+t.text);
  check(!/[()]/.test(t.text), '整句不许混进半角括号 → '+t.text);
  check(!/丢/.test(t.text), '第 '+i+' 句不许出现「丢」：截掉 ≠ 从盘上消失 → '+t.text);
});

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('log card text: all checks passed');
"""


class TestLogCardText(unittest.TestCase):
    """「运行状态」卡里内核日志那行：真跑 index.html 里的 logCardText 断言。"""

    def test_log_card_text_says_the_right_thing(self):
        # 方法名必须以 test_ 开头：叫 _run 的话 unittest 一条都不会跑——
        # 本仓库已经有过「驱动漏尾巴、变异全绿」的事故，这条自己也别再踩。
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过面板文案断言")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("ageText", "clockText", "nowSec", "processStart",
                                       "processStartPhrase", "processStartClockPhrase",
                                       "processScopeText",
                                       "logCardText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + LOG_CARD_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "内核日志文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))


class TestLogCardWiring(unittest.TestCase):
    """日志那行的三根线：status.logs → logCardText → 「运行状态」卡，以及红色规则。

    文案在 `TestLogCardText` 里真跑函数验；服务端轮转/失败/证据在
    `tests/test_mgr.py::TestCoreLogRotation` 里真造临时目录验。这里只钉接线，
    防「函数写对了但没人调用」「加了类名却没有对应 CSS」「面板自己又算一遍」。
    """

    def setUp(self):
        self.html = panel_source()

    def test_refresh_hands_status_logs_to_the_card(self):
        refresh = panel_function(self.html, "refresh")
        self.assertIn("logCardText(s.logs,s)", refresh,
                      "内核日志那行只读 status.logs，并拿同一份 status 取进程起点"
                      "（服务端 logs_view 是唯一事实源；起点也只在 status.process 一处）")
        self.assertIn("'<span class=\"sub'+(logs.bad?' err':'')", refresh,
                      "副行标红由 logCardText 的 bad 决定")
        self.assertIn("esc(logs.text)", refresh)
        self.assertIn("logs.title", refresh, "机制与来源要写进 title")
        self.assertNotIn("size_bytes", refresh,
                         "面板不许自己再算一遍大小：那正是两处各说各话的开头")

    def test_the_red_sub_line_has_its_own_css_rule(self):
        with open(os.path.join(ROOT, "static", "app.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn(".card .v .sub.err{color:var(--danger-text)}", css,
                      "`.card .v .sub` 的选择器比 `.err` 重：光加类名那句话还是灰的，"
                      "轮转失败标不出来")


# ── item 98：configs/history 占多少、上限多少、恢复会新增一份 ─────────────────────
# 以前那句「最多展示 50 条」说的是列表，磁盘上一条都不少；目录读不出来时表格
# 也只写「还没有历史」——「查过、确实是空」和「没查成」成了同一句话。
HISTORY_DRIVER = """
// ── 有数据：四件事都说清（占多少 / 上限 / 超了删最老的 / 恢复也新增）──
const usage = {
  count: 6, bytes: 708000, bytes_text: '691.4 KB',
  oldest_ts: 1700000000, oldest_age_s: 172800, oldest_age_text: '2 天前',
  oldest_file: '20240101-000000-a.yaml',
  max_files: 50, max_bytes: 0, max_bytes_text: '', list_limit: 50, error: '',
  last_prune: {ts: 1700000100, age_s: 10800, age_text: '3 小时前',
               pruned: 2, pruned_bytes: 1100000, pruned_bytes_text: '1.0 MB',
               failed: 0, reason: ''}
};
const normal = histHintText(usage);
check(normal.includes('现在 6 份'), '现在占几份 → ' + normal);
check(normal.includes('691.4 KB'), '现在占多少字节（服务端给的文案） → ' + normal);
check(normal.includes('最老一份 2 天前'), '最老一份多久以前（服务端给的文案） → ' + normal);
check(normal.includes('上限 50 份'), '上限多少 → ' + normal);
check(normal.includes('先删最老的'), '超过上限会删最老的 → ' + normal);
check(normal.includes('恢复') && normal.includes('新增一份留档'),
      '恢复一次也会新增一份留档（这句以前没人说） → ' + normal);
check(normal.includes('最近一次清理 3 小时前'), '最近一次清理是什么时候 → ' + normal);
check(normal.includes('删了 2 份'), '最近一次清理删了几份 → ' + normal);
check(!/\\d+ 秒前/.test(normal), '年龄文案只许照抄服务端，不许面板自己格式化 → ' + normal);

// ── 可选总字节上限 ──
const capped = histHintText(Object.assign({}, usage,
  {max_bytes: 268435456, max_bytes_text: '256.0 MB'}));
check(capped.includes('上限 50 份 / 256.0 MB'), '总字节上限也要说 → ' + capped);

// ── 查过、确实是空 ──
const empty = histHintText({count: 0, bytes: 0, bytes_text: '0 B',
  oldest_ts: null, oldest_age_s: null, oldest_age_text: '',
  max_files: 50, max_bytes: 0, max_bytes_text: '', list_limit: 50,
  last_prune: null, error: ''});
check(empty.includes('还没有留档'), '空目录说「还没有留档」 → ' + empty);
check(!empty.includes('读不出来'), '空目录不是「读不出来」 → ' + empty);
check(empty.includes('上限 50 份'), '空目录也要说上限 → ' + empty);
check(empty.includes('恢复') && empty.includes('新增一份留档'), '空目录也要说恢复会新增 → ' + empty);

// ── 读不出来：不许说「0 份 / 还没有留档」──
const brokenUsage = {count: null, bytes: null, bytes_text: '',
  oldest_ts: null, oldest_age_s: null, oldest_age_text: '',
  max_files: 50, max_bytes: 0, max_bytes_text: '', list_limit: 50,
  last_prune: null, error: 'Permission denied'};
const broken = histHintText(brokenUsage);
check(broken.includes('读不出来') && broken.includes('Permission denied'),
      '读不出来要带原因 → ' + broken);
check(!broken.includes('还没有留档'), '读不出来不许说成「还没有」 → ' + broken);
check(!/\\b0 份|0 B/.test(broken), '读不出来不许报 0 条 / 0 B → ' + broken);
check(!broken.includes('configs/history 读不出来：configs/history'),
      '原因里已经带了目录时不许再拼一遍前缀 → ' + broken);
check(broken.includes('上限 50 份'), '读不出来时上限仍是已知的服务端配置 → ' + broken);
check(broken.includes('恢复') && broken.includes('新增一份留档'),
      '读不出来时恢复的语义照样要说 → ' + broken);

// ── 旧服务端（没有 history_usage）：说不知道，不许显示 0 ──
const unknown = histHintText(undefined);
check(unknown.includes('不知道'), '旧服务端没给用量就说不知道 → ' + unknown);
check(!unknown.includes('0 份') && !unknown.includes('还没有留档'),
      '不知道时不许编成 0 份 / 还没有 → ' + unknown);
check(unknown.includes('恢复') && unknown.includes('新增一份留档'),
      '不知道用量也要说恢复会新增 → ' + unknown);

// ── 新服务端但这次没查出条数：另一句话 ──
const notChecked = histHintText({count: null, bytes: null, max_files: 50,
  max_bytes: 0, list_limit: 50, last_prune: null, error: ''});
check(notChecked.includes('没查成'), '没有条数也没有错误时说「没查成」 → ' + notChecked);
check(!notChecked.includes('还没有留档'), '没查成不许说成空 → ' + notChecked);

// ── 时点给不出时不许编「最老一份 0 秒前」──
const noAge = histHintText({count: 2, bytes: 3, bytes_text: '3 B',
  oldest_age_s: null, oldest_age_text: '', max_files: 50, max_bytes: 0,
  list_limit: 50, last_prune: null, error: ''});
check(!noAge.includes('最老一份'), '最老一份的年龄给不出时就不说 → ' + noAge);
check(!/\\d+ 秒前/.test(noAge), '给不出时点不许写 0 秒前 → ' + noAge);

// ── 没有最近一次清理记录：不提；表里只列最近 N 份时说明 ──
const many = histHintText({count: 120, bytes: 1000, bytes_text: '1000 B',
  oldest_age_text: '9 天前', max_files: 200, max_bytes: 0, list_limit: 50,
  last_prune: null, error: ''});
check(!many.includes('最近一次清理'), '没有清理记录就不提 → ' + many);
const pruneBad = histHintText({count: 1, bytes: 1, bytes_text: '1 B',
  oldest_age_text: '1 天前', max_files: 50, max_bytes: 0, list_limit: 50,
  last_prune: null, last_prune_error: '最近一次清理的记录读不出来：bad', error: ''});
check(pruneBad.includes('最近一次清理的记录读不出来'),
      '清理记录坏了要说出来，不能当没有 → ' + pruneBad);
check(many.includes('表里只列最近 50 份'), '总数多于列表条数时说明表里列了多少 → ' + many);

// ── 表格行：读不出来 ≠ 还没有历史 ──
const badRows = histRowsHtml({history: [], history_usage: brokenUsage});
check(badRows.includes('读不出来') && badRows.includes('Permission denied'),
      '目录读不出来时表格也要说读不出来 → ' + badRows);
check(!badRows.includes('还没有历史'), '读不出来时表格不许说「还没有历史」 → ' + badRows);
const emptyRows = histRowsHtml({history: [], history_usage: empty});
check(emptyRows.includes('还没有历史'), '查过确实是空才说「还没有历史」 → ' + emptyRows);
const listRows = histRowsHtml({history: [{file: '20240101-000000-sub.yaml', size: 12}],
  history_usage: usage});
check(listRows.includes('20240101-000000-sub.yaml') && listRows.includes('12B'),
      '有文件时照旧列文件与字节数 → ' + listRows);
check(listRows.includes('恢复'), '每行仍要有恢复按钮 → ' + listRows);
const oldRows = histRowsHtml({history: [{file: 'a.yaml', size: 3}]});
check(oldRows.includes('a.yaml'), '旧服务端没有 history_usage 也要列表 → ' + oldRows);

for (const p of problems) console.error('FAIL ' + p);
if (problems.length) process.exit(1);
console.log('history hint: all checks passed');
"""


class TestHistoryPanel(unittest.TestCase):
    """配置页「历史版本」表上方的用量提示与空态/读不出来两种空表。"""

    def _run(self, names):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过历史版本文案断言")
        html = panel_source()
        funcs = "\n".join(panel_function(html, name) for name in names)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + HISTORY_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "历史版本提示断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_hint_and_rows_render_from_server_fields(self):
        self._run(("esc", "histHintText", "histRowsHtml"))

    def test_hint_is_above_the_table_and_wired(self):
        html = panel_source()
        self.assertLess(html.index('id="hist-hint"'), html.index('id="hist-body"'),
                        "用量提示要在历史版本表上方（卡片要求「表上方说清」）")
        self.assertIn("$('#hist-hint').textContent=histHintText(d.history_usage)", html,
                      "loadHistory 要把服务端的用量交给提示函数")
        self.assertIn("$('#hist-body').innerHTML=histRowsHtml(d)", html,
                      "历史表格要由 histRowsHtml 渲染（读得出来/读不出来两句话只写一处）")
        self.assertNotIn("最多展示 50 条", html,
                         "旧那句「最多展示 50 条」说的是列表、读起来像上限，不许留")
        self.assertIn("这次没取到（不是「没有历史」）", html,
                      "整条请求失败时要与「确实没有历史」分开说")


STATE_WRITE_DRIVER = DRIVER_HEAD + """
// ── 三种话：成功 / 只在内存 / 失败 ──
const ok = actionToastText('已保存端口 20001', {saved: true, write: null});
check(ok === '已保存端口 20001', '成功回执只说动作本身 → ' + ok);
check(!/没写进盘|失败/.test(ok), '成功回执不许出现写盘失败的字样 → ' + ok);
check(writeReceiptBad({saved: true, write: null}) === false, '成功回执不标红');

const mem = actionToastText('端口 20001 已生效', {
  saved: false,
  write: {file: 'port_entries.json',
          reason: 'OSError: [Errno 28] No space left on device',
          consequence: '只在内存里生效：重启后会退回上一份', age_s: 0}});
check(mem.includes('没写进盘'), '只在内存要说「没写进盘」 → ' + mem);
check(mem.includes('No space left'), '只在内存要带原因 → ' + mem);
check(mem.includes('重启后会退回上一份'), '只在内存要带后果 → ' + mem);
check(mem !== ok, '「只在内存」与「成功」必须是两种话');
check(writeReceiptBad({saved: false}) === true, '只在内存要标红');

const failed = actionToastText('保存端口 20001', {error: '端口 20083 已被别的进程占用'});
check(failed.includes('失败'), '失败回执写「失败」 → ' + failed);
check(failed.includes('已被别的进程占用'), '失败回执带原因 → ' + failed);
check(failed.includes('没有确认生效'), '失败回执带后果 → ' + failed);
check(failed !== ok && failed !== mem, '失败、只在内存、成功三种话必须不同');

const orphan = actionToastText('已删除来源：2 节点', {
  saved: true, write: null, file_removed: false,
  file_reason: 'OSError: [Errno 13] Permission denied',
  file_consequence: '盘上留下一个孤儿文件：来源已从索引里删掉，但文件还在'});
check(orphan.includes('来源文件没删掉') && orphan.includes('Permission denied'),
      '删来源时文件没删掉要单独说 → ' + orphan);
check(writeReceiptBad({file_removed: false}) === true, '孤儿文件要标红');

// ── 写侧横幅：取 status.state_write，年龄照抄服务端 ──
const line = stateWriteLine({state_write: {failures: 2, last: {
  file: 'settings.json', reason: 'OSError: [Errno 28] No space left on device',
  age_s: 180, consequence: '只在内存里生效：重启后会退回上一份'}}});
check(line.startsWith('上一次写盘没成功：settings.json'), '横幅点名文件 → ' + line);
check(line.includes('No space left') && line.includes('3 分钟前'),
      '横幅带原因与服务端算的年龄 → ' + line);
check(line.includes('后果：只在内存里生效'), '横幅带后果 → ' + line);
check(line.includes('2 次'), '多次失败要说累计次数 → ' + line);
check(!line.includes('读不出来'), '写侧横幅不许混进读侧（item 91）的话 → ' + line);

const noAge = stateWriteLine({state_write: {failures: 1, last: {
  file: 'local.json', reason: 'OSError: x', age_s: null, consequence: '重启后要重新学'}}});
check(noAge.includes('时刻不明'), '给不出年龄就写「时刻不明」 → ' + noAge);
check(!/0 秒/.test(noAge), '绝不许把不知道的年龄写成 0 秒 → ' + noAge);

check(stateWriteLine({state_write: {failures: 0, last: null}}) === '',
      '一次都没失败过时横幅不出现（成功路径不许假警报）');
const unknown = stateWriteLine({state_write: {failures: null, last: null}});
check(unknown.includes('不知道'), '「不知道」与「一次都没失败过」要能分开说 → ' + unknown);
check(stateWriteLine({}) === '', '没有 state_write 字段的老服务端不硬编一句话');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('state write panel: all checks passed');
"""


class TestStateWriteTruth(unittest.TestCase):
    """写盘失败要有真话（item 101）：回执三态 + 写侧横幅。

    第一部分真跑 index.html 里的渲染函数；第二部分钉接线与「写侧不混读侧」。
    """

    FUNCS = ("ageText", "clockText", "nowSec", "processStart", "processStartPhrase",
             "processStartClockBrief", "processScopeText", "stateWriteParts",
             "stateWriteLine", "writeReceiptProblems", "writeReceiptText",
             "writeReceiptBad", "actionToastText", "actionToastBad")

    @staticmethod
    def _html():
        return panel_source()

    def test_receipts_and_banner_speak_truthfully(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过写盘回执断言")
        html = self._html()
        funcs = "\n".join(panel_function(html, name) for name in self.FUNCS)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + STATE_WRITE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "写盘回执断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_every_write_action_passes_its_receipt(self):
        html = self._html()
        for name in ("toggleNode", "savePortEntry", "toggleEntry", "removeEntry",
                     "impUrl", "impPath", "toggleSource", "removeSource",
                     "refreshSources", "restore", "saveSettings", "syncZones"):
            body = panel_function(html, name)
            self.assertIn("actionToastText(", body,
                          "%s 的 toast 要用写盘回执（成功/只在内存/失败三种话）" % name)
        # 回执里的 saved=false 必须标红：不标红的「只在内存」和成功看起来一样。
        for name in ("toggleNode", "savePortEntry", "toggleEntry", "removeEntry",
                     "removeSource", "saveSettings"):
            self.assertIn("actionToastBad(", panel_function(html, name),
                          "%s 写盘失败时要标红" % name)

    def test_write_banner_is_separate_from_the_read_side(self):
        html = self._html()
        self.assertIn('<div id="state-errors" role="status"></div>', html)
        self.assertIn('<div id="state-write" role="status"></div>', html,
                      "写侧横幅要有自己的元素，不能塞进 item 91 的读侧横幅")
        self.assertIn("renderStateWriteBanner(s)", panel_function(html, "refresh"),
                      "刷新时要真的画写侧横幅")
        self.assertIn("renderStateBanner(s)", panel_function(html, "refresh"),
                      "读侧横幅仍在；两条分开画")
        with open(os.path.join(ROOT, "static", "app.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn("#state-errors,#state-write{", css,
                      "写侧横幅要有样式；不加会显示成裸文本")


# ── item 117：来源那行的时间只来自记录或文件 mtime，不写「刚刚」冒充 ──────────
# status.source 现在带 imported_ts / imported_age_s / ts_source（record = 导入时落盘
# 的记录，file = 文件 mtime）。面板以前直接把 imported_at 拼进那一行；现在要能说
# 「导入于 …（3 小时前）」、说清时间是从哪种证据来的，**给不出时刻时写「不明」**——
# 「刚刚」是这一族里最坏的一句假话（它读起来正是「此刻」）。
SOURCE_META_DRIVER = DRIVER_HEAD + """
// ── 旧记录：只有 imported_at 字符串（老数据 / 老服务端）──
const old = sourceMetaText({name: 's.yaml', size: 3, sha256: 'x',
  imported_at: '2026-12-12 23:40:11'});
check(old.includes('s.yaml') && old.includes('3B') && old.includes('sha:x'),
      '旧记录仍渲染名字/size/sha → ' + old);
check(old.includes('导入于 2026-12-12 23:40:11'), '旧记录照抄记录里的时刻 → ' + old);
check(!/\\d+ (秒|分钟|小时|天)前/.test(old), '旧记录没有 age 时不许编一个年龄 → ' + old);
check(!old.includes('刚刚'), '旧记录不许写「刚刚」 → ' + old);

// ── 新记录：带 epoch 与 age ──
const fresh = sourceMetaText({name: '合并 3 个来源', size: 407000, sha256: '1a2b3c4d',
  imported_ts: 1797140411, imported_at: '2026-12-12 23:40:11',
  imported_age_s: 3 * 3600, ts_source: 'record'});
check(fresh.includes('合并 3 个来源'), '新记录保留「合并 N 个来源」 → ' + fresh);
check(fresh.includes('导入于 2026-12-12 23:40:11'), '新记录仍给出精确时刻 → ' + fresh);
check(fresh.includes('3 小时前'), '新记录写明多久以前 → ' + fresh);
check(fresh.includes('按导入记录'), '新记录标明时间来自落盘记录 → ' + fresh);
check(!fresh.includes('刚刚'), '3 小时前不许写成「刚刚」 → ' + fresh);

// ── 没有记录、退回文件 mtime：名字照实是文件名，时间标明「按文件时间」──
const byFile = sourceMetaText({name: 'source.yaml', size: 407000, sha256: 'x',
  imported_ts: 1797140411, imported_at: '2026-12-12 23:40:11',
  imported_age_s: 10800, ts_source: 'file'});
check(byFile.includes('按文件时间'), 'mtime 兜底时标明是文件时间 → ' + byFile);
check(byFile.includes('3 小时前'), 'mtime 兜底也给「多久以前」 → ' + byFile);
check(byFile.includes('source.yaml'), '没有记录时名字照实是文件名 → ' + byFile);

// ── 刚导入（age 0）：这一句「刚刚」是有据的，可以说 ──
const justNow = sourceWhenText({imported_ts: 1797140411, imported_at: '2026-12-12 23:40:11',
  imported_age_s: 0, ts_source: 'record'});
check(justNow.includes('刚刚'), '刚导入时说「刚刚」是可以的（时间是有据的） → ' + justNow);

// ── 时刻给不出来：写「不明」，绝不给一个看起来精确的时刻 ──
const unknown = sourceMetaText({name: 'source.yaml', size: 1, sha256: 'x',
  imported_ts: null, imported_at: null, imported_age_s: null, ts_source: null});
check(unknown.includes('source.yaml') && unknown.includes('sha:x'),
      '不知道时间也照样渲染内容 → ' + unknown);
check(unknown.includes('导入时间不明'), '给不出时刻时写「导入时间不明」 → ' + unknown);
check(!unknown.includes('刚刚'), '未知时间不许写「刚刚」 → ' + unknown);
check(!/\\d+ (秒|分钟|小时|天)前/.test(unknown), '未知时间不许出现「N 秒前」 → ' + unknown);
check(!unknown.includes('导入于'), '未知时间不许给一个看起来精确的时刻 → ' + unknown);

const mtimeDead = sourceMetaText({name: 'source.yaml', size: 1, sha256: 'x',
  imported_ts: null, imported_at: null, imported_age_s: null, ts_source: 'file'});
check(mtimeDead.includes('文件时间也读不出来'), 'mtime 也读不出来时要说明 → ' + mtimeDead);
check(!mtimeDead.includes('刚刚'), 'mtime 读不出来时不许写「刚刚」 → ' + mtimeDead);

// ── 没有来源：整行就是空的（调用方据此不显示那块）──
check(sourceMetaText(null) === '', '没有来源时返回空串');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('panel source meta line: all checks passed');
"""


class TestSourceMetaLine(unittest.TestCase):
    """「来源」那行：真跑 index.html 里的渲染函数，喂新旧两种记录与未知时间。"""

    def _index(self):
        return panel_source()

    def test_old_and_new_records_render_and_unknown_time_is_not_just_now(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过来源那行文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("ageText", "clockText",
                                       "sourceWhenText", "sourceMetaText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + SOURCE_META_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "来源那行的文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_refresh_renders_the_line_through_the_function(self):
        # 函数写对了但没人调用是这类改动最容易漏的一步（以前的整行拼在 refresh 里）。
        body = panel_function(self._index(), "refresh")
        self.assertIn("sourceMetaText(s.source)", body,
                      "来源那行要调 sourceMetaText（status.source 里的证据都在它里面）")
        self.assertNotIn("导入于 ${s.source.imported_at}", body,
                         "别再在 refresh 里自己拼一句「导入于 …」：时间来源与年龄要说清")


# ── item 149：订阅地址默认不能把完整 URL 摆出来（悬停 / 截图 / 录屏都算视图）──────
# 来源页以前把 `s.url` 同时当可见文本和 title：可见文本被 CSS 截断，但鼠标一停就整条
# 露出来，里面有 token。这里钉两件事：**主行与任何 title 都不含完整 URL**；完整地址
# 只能由显式动作展开，复制也只能从展开后的块里点。
SOURCE_URL_MASK_DRIVER = DRIVER_HEAD + r"""
const secret = 'https://sub.example.com/api/v1/sub?token=SECRET123&user=alice#frag';
const snap = {id: 'clash', name: 'clash', url: secret, node_count: 3,
  measured_count: 2, usable_count: 1, enabled: true, imported_at: '2026-12-13'};

// 掩码本身：只留 scheme+host，路径 / query / hash 都压掉，原文一个字都不能反推。
const masked = maskUrl(secret);
check(masked === 'https://sub.example.com/…?***#***',
      '默认文本保留 scheme+host，路径 / query / hash 掩掉 → ' + masked);
const creds = maskUrl('https://user:pass@h.example.com/p?t=1');
check(creds === 'https://***@h.example.com/…?***', '带账号密码时压成 ***@host → ' + creds);
check(!creds.includes('user') && !creds.includes('pass'), '掩码不许带出用户名密码 → ' + creds);
const noPath = maskUrl('https://h.example.com');
check(noPath === 'https://h.example.com/', '没有路径时也不补出原文 → ' + noPath);
const bad = maskUrl('sub.example.com/path?token=SECRET123');
check(bad === '（地址已隐藏）', '不是标准 URL 时整串掩掉，不许带出任何片段 → ' + bad);
check(!bad.includes('SECRET123') && !bad.includes('sub.example.com'), '非 URL 兜底不带原文');

// 整行渲染：主行（可见文本 + 全部 title）不许出现路径 / 参数 / token。
const row = sourceRowHtml(snap, 500, 180);
const cut = row.indexOf('<tr class="url-row"');
const main = cut < 0 ? row : row.slice(0, cut);
check(cut >= 0, '完整地址必须单独放在可展开的子行里（默认隐藏）');
check(!main.includes(secret), '主行不许出现完整订阅 URL');
check(!main.includes('SECRET123'), '主行不许出现 token');
check(!main.includes('/api/v1/sub'), '主行不许出现订阅路径');
check(!main.includes('alice'), '主行不许出现 query 里的账号');
check(main.includes('https://sub.example.com'), '主行仍要能认出是哪个 host');
check(main.includes('…?***'), '主行给出脱敏形态（路径与参数已掩）');
check(main.includes('data-act="src-url"'), '主行有显式的「显示完整地址」按钮');
check(main.includes('aria-expanded="false"'), '展开按钮默认 aria-expanded=false');
check(main.includes('显示完整地址'), '按钮文案说清这是显式动作');
for (const m of main.matchAll(/title="([^"]*)"/g)) {
  const t = m[1];
  check(!t.includes('SECRET123') && !t.includes('/api/v1/sub') && !t.includes('?token='),
        '任何 title 都不许放完整地址 → ' + t);
  check(t !== secret, 'title 不许是完整 URL 本身 → ' + t);
}

// 子行默认 hidden；完整地址与复制入口只在展开后出现。
check(row.includes('<tr class="url-row" hidden>'), '展开块默认 hidden');
check(row.includes('SECRET123'), '展开块里才放完整地址（点开才能看见）');
check(row.includes('<code>'), '展开块用代码样式展示全文');
check(row.includes('data-act="src-url-copy"'), '复制是展开块里的显式动作');

// 本地导入没有 URL：不给展开按钮，也不凭空造一个地址。
const local = sourceRowHtml({id: 'local', name: '本地', url: '', node_count: 1,
  measured_count: 0, usable_count: 0, enabled: true, imported_at: '2026-12-13'}, 500, 180);
check(local.includes('（本地导入）'), '本地导入仍写「（本地导入）」');
check(!local.includes('src-url'), '本地导入没有可展开的地址');

// ── 显式展开 / 收起的回路（用一个最小假 DOM）──
const fullRow = {hidden: true, classList: {contains(n) { return n === 'url-row'; }}};
const mainRow = {nextElementSibling: fullRow};
const btn = {textContent: '显示完整地址', attrs: {}, _row: mainRow,
  closest(sel) { return sel === 'tr' ? this._row : null; },
  setAttribute(k, v) { this.attrs[k] = v; }};
toggleFullUrl(btn);
check(fullRow.hidden === false, '点「显示完整地址」后才展开');
check(btn.textContent === '收起完整地址', '展开后按钮转「收起完整地址」 → ' + btn.textContent);
check(btn.attrs['aria-expanded'] === 'true', '展开后 aria-expanded=true');
toggleFullUrl(btn);
check(fullRow.hidden === true, '再点一次收起，回到脱敏');
check(btn.textContent === '显示完整地址' && btn.attrs['aria-expanded'] === 'false',
      '收起后按钮与 aria-expanded 都回到默认');

// 复制只读展开块里的 <code>，并且只走 copyText（= 剪贴板）。
let copied = null;
function copyText(t) { copied = t; }
const codeEl = {textContent: secret};
copyFullUrl({closest(sel) {
  return sel === '.url-full' ? {querySelector(q) { return q === 'code' ? codeEl : null; }} : null;
}});
check(copied === secret, '复制的内容来自展开块里的 <code>（不是另存的 data-*）');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('source url masking: all checks passed');
"""


class TestSourceUrlMasking(unittest.TestCase):
    """item 149：默认视图与 title 都不许出现完整订阅 URL（含 token）。"""

    def _index(self):
        return panel_source()

    def test_default_row_and_titles_hide_the_full_url(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过来源地址脱敏断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "ageText", "delayStampTip",
                                       "sourceDelayCells", "maskUrl", "sourceNodeCell",
                                       "sourceMergeCell", "sourceFileNote", "sourceRowHtml",
                                       "sourceCronCell",
                                       "toggleFullUrl", "copyFullUrl"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + SOURCE_URL_MASK_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "来源地址脱敏断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_the_old_full_url_in_title_is_gone_and_reveal_is_wired(self):
        html = self._index()
        self.assertTrue('title="${esc(s.url)}"' not in html,
                        "完整订阅地址不许再放进 title（悬停就全露出来了）")
        row = panel_function(html, "sourceRowHtml")
        self.assertIn("maskUrl(s.url)", row, "来源行必须渲染脱敏后的地址")
        self.assertTrue('title="${esc(s.url)}"' not in row,
                        "sourceRowHtml 里也不许有旧的 title 写法")
        # 展开/复制必须真接上：按钮 data-act 在点击委托里，复制只读展开块里的 <code>。
        self.assertIn("act==='src-url'", html, "「显示完整地址」按钮没有点击分支")
        self.assertIn("act==='src-url-copy'", html, "展开块里的复制按钮没有点击分支")
        self.assertIn("toggleFullUrl(b)", html, "展开分支要接 toggleFullUrl")
        self.assertIn("copyFullUrl(b)", html, "复制分支要接 copyFullUrl")
        self.assertIn("classList.contains('url-row')", panel_function(html, "toggleFullUrl"),
                      "展开只认紧跟主行的 url-row（别把整页地址都展开）")
        self.assertIn("querySelector('code')", panel_function(html, "copyFullUrl"),
                      "复制要读展开块里的 <code>，别把完整地址另存一份到 data-* 属性")


# ── item 150：端口条目的「测通」要有行内进行中 / 结果，不可测时禁用并说明前提 ─────
PROBE_STATE_DRIVER = DRIVER_HEAD + r"""
const base = {port: 20001, name: 'random3', mode: 'random', enabled: true,
  listener_ok: true, skip_reason: '', state: '', state_label: '', warn_reason: '',
  members: ['A'], members_active: ['A'], dropped_members: [], note: '', probe: {}};
function probeBtn(html) {
  const m = html.match(/<button[^>]*data-act="pe-probe"[^>]*>[^<]*<\/button>/);
  return m ? m[0] : '';
}

// ── 可测 / 三种不可测前提 ──
let g = probeGate(base, true, null);
check(g.disabled === false, '可测时按钮不禁用');
check(g.label === '测通', '可测时按钮文案是「测通」 → ' + g.label);
check(typeof g.title === 'string' && g.title.includes('20001') && g.title.includes('12 秒'),
      '可测时 title 说清打哪条口、最长多久 → ' + g.title);

g = probeGate({...base, enabled: false}, true, null);
check(g.disabled === true, '已停用条目禁用「测通」');
check(g.title.includes('已停用'), '已停用时 title 说清前提 → ' + g.title);

g = probeGate({...base, listener_ok: false, skip_reason: '成员不在节点名单'},
              true, null);
check(g.disabled === true, '这一轮没生成的条目禁用「测通」');
check(g.title.includes('没生成') && g.title.includes('成员不在节点名单'),
      '未生成时 title 带 skip_reason → ' + g.title);

g = probeGate(base, false, null);
check(g.disabled === true, '内核不可用时禁用「测通」');
check(g.title.includes('内核不可用'), '内核不可用时 title 说清原因 → ' + g.title);

g = probeGate(base, true, {running: true});
check(g.disabled === true, '进行中按钮禁用，防重复发请求');
check(g.label.includes('测试中'), '进行中按钮转「测试中…」 → ' + g.label);

// coreUp 未知（还没取到 /status）时不禁用：不把「没取到」当成「内核没了」。
g = probeGate(base, null, null);
check(g.disabled === false, '内核状态未知时不禁用（还没取到 status）');

// ── 行内状态文案 ──
const running = probeInline(base, {running: true});
check(running.text.includes('测试中'), '行内进行中写「测试中」 → ' + running.text);

const ok = probeInline(base, {ok: true, ip: '203.0.113.9', ms: 321, user: 'acct-1'});
check(ok.cls === 'ok', '成功结果用 ok 类');
check(ok.text.includes('203.0.113.9') && ok.text.includes('321ms')
      && ok.text.includes('acct-1'),
      '通：出口 IP + 耗时 + 账号都要在行里 → ' + ok.text);

const bad = probeInline(base, {ok: false,
  error: 'URLError: timed out\n第二行不该出现在行内'});
check(bad.cls === 'err', '失败结果用 err 类');
check(bad.text.includes('URLError: timed out'), '不通：行内给原因 → ' + bad.text);
check(!bad.text.includes('第二行不该出现在行内'), '不通：行内只取原因首行 → ' + bad.text);
check(bad.tip.includes('第二行不该出现在行内'), '原因全文进 title，行内不被长原因撑开');

// 服务端记下的上一次结果：刷新列表后还能回看，且写清是多久以前。
const lastOk = probeInline({...base,
  probe: {ok: true, ip: '198.51.100.7', ms: 88, age_s: 180, ts: 1}}, null);
check(lastOk.text.includes('198.51.100.7') && lastOk.text.includes('88ms'),
      '上次测通也能回看 IP 与耗时 → ' + lastOk.text);
check(lastOk.text.includes('3 分钟前'), '上次结果写明多久以前 → ' + lastOk.text);
const lastBad = probeInline({...base,
  probe: {ok: false, error: 'connect refused', age_s: 20, ts: 1}}, null);
check(lastBad.text.includes('connect refused') && lastBad.text.includes('20 秒前'),
      '上次不通也回看原因与时间 → ' + lastBad.text);
const never = probeInline(base, null);
check(never.text.includes('还没测过'), '没测过的行要说「还没测过」 → ' + never.text);

// ── 行渲染：按钮 disabled 条件、title / aria-label、行内结果元素 ──
const okRow = entryRows([base], true, '', true, {});
let btn = probeBtn(okRow);
check(!!btn, '可测行有「测通」按钮');
check(!/ disabled/.test(btn), '可测行按钮不禁用 → ' + btn);
check(/title="[^"]+"/.test(btn), '按钮有 title（可读名称） → ' + btn);
check(/aria-label="[^"]+"/.test(btn), '按钮有无障碍名称 → ' + btn);
check(okRow.includes('class="probe-state'), '行内有结果元素');
check(okRow.includes('data-probe-port="20001"'), '结果元素标了端口，重画时能对上');

const offRow = entryRows([{...base, enabled: false}], true, '', true, {});
btn = probeBtn(offRow);
check(/ disabled/.test(btn), '已停用行按钮 disabled → ' + btn);
check(/title="[^"]*已停用/.test(btn), '已停用行 title 说清前提 → ' + btn);

const skipRow = entryRows([{...base, listener_ok: false}], true, '', true, {});
btn = probeBtn(skipRow);
check(/ disabled/.test(btn), '未生成行按钮 disabled → ' + btn);
check(/title="[^"]*没生成/.test(btn), '未生成行 title 说清前提 → ' + btn);

const coreRow = entryRows([base], true, '', false, {});
btn = probeBtn(coreRow);
check(/ disabled/.test(btn), '内核不可用时按钮 disabled → ' + btn);
check(/title="[^"]*内核不可用/.test(btn), '内核不可用 title 说清原因 → ' + btn);

const runningRow = entryRows([base], true, '', true, {20001: {running: true}});
btn = probeBtn(runningRow);
check(/ disabled/.test(btn), '测试中按钮 disabled → ' + btn);
check(btn.includes('测试中…'), '测试中按钮转文案 → ' + btn);

const resultRow = entryRows([base], true, '',
  true, {20001: {ok: true, ip: '1.2.3.4', ms: 5, user: 'u'}});
check(/probe-state ok/.test(resultRow), '成功结果留在行里（ok 类）');
check(resultRow.includes('1.2.3.4'), '成功结果的行内文本带出口 IP');

// 概览那张表没有动作列，别把测通按钮/结果塞进去。
const home = entryRows([base], false, '', true, {});
check(!home.includes('pe-probe'), '概览条目表不出现「测通」按钮');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('port entry probe state: all checks passed');
"""


class TestPortProbeState(unittest.TestCase):
    """item 150：「测通」的三态禁用、行内进行中/结果、按钮可读名称。"""

    def _index(self):
        return panel_source()

    def test_probe_gate_inline_state_and_rows(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过端口测通状态断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "ageText", "modeText", "entryState",
                                       "probeAccount", "probeAccountNote", "probeGate",
                                       "probeReasonLine", "probeInline", "entryRows"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + PROBE_STATE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "端口测通状态断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_probe_is_wired_to_inline_state_without_backend_change(self):
        html = self._index()
        body = panel_function(html, "probeEntry")
        self.assertIn("/api/v1/portentries/probe", body,
                      "probeEntry 还打原来那条接口")
        self.assertIn("PROBE_UI[port]={running:true}", body,
                      "点击后先把该行置为进行中")
        self.assertGreaterEqual(body.count("paintPortTables()"), 2,
                                "进行中与结果各重画一次行内状态")
        self.assertIn("if(act==='pe-probe')probeEntry(", html,
                      "点击委托要接到 probeEntry，别只留 toast")
        refresh = panel_function(html, "refresh")
        self.assertIn("paintPortTables()", refresh,
                      "status 的内核结论变了要用缓存条目重画（禁用条件跟着走）")
        # 后端语义与返回不改：probe 路由仍是一行透传。
        with open(os.path.join(ROOT, "mihomo_pool", "adapters", "web", "handler.py"),
                  encoding="utf-8") as fh:
            server = fh.read()
        self.assertIn('pool.probe_port_entry(body.get("port"),', server,
                      "probe 路由不该被面板改动带着改")

# ── 带账号的条目「测通」必须带账号，random 要明说本条目不区分账号 ────────────────
# 规格：sticky / specify 默认取账号列表第一个（结果里写清账号 X），random 不带账号且
# 文案含「本条目不区分账号」；失败时按账号测的那次也要把账号留在原因行。
PROBE_ACCOUNT_DRIVER = DRIVER_HEAD + r"""
let PORTENTRIES = [
  {port: 20001, name: 'sticky2', mode: 'sticky', enabled: true,
   listener_ok: true, skip_reason: '', probe: {}, users: {'acct-1': 'A', 'acct-2': 'B'},
   credentials: [{user: 'acct-1', password: 'p1', node: 'A'},
                 {user: 'acct-2', password: 'p2', node: 'B'}]},
  {port: 20002, name: 'specify1', mode: 'specify', enabled: true,
   listener_ok: true, skip_reason: '', probe: {}, users: {},
   credentials: [{user: 'u20002-hk-a-1234', password: 'p3', node: 'hk-a'}]},
  {port: 20003, name: 'random3', mode: 'random', enabled: true,
   listener_ok: true, skip_reason: '', probe: {}, users: {}, credentials: []},
];
let PROBE_UI = {};
const calls = [], toasts = [];
let apiMode = 'ok';
function coreUsable() { return true; }
function paintPortTables() {}
function toast(text, bad) { toasts.push({text: text, bad: bad}); }
async function api(path, opts) {
  const body = JSON.parse(opts.body);
  calls.push({path: path, body: body});
  if (apiMode === 'throw') throw new Error('URLError: timed out');
  return {ok: true, ip: '203.0.113.9', ms: 120, user: body.user || ''};
}

(async () => {
  // sticky：默认第一个账号，请求体里带 user，结果行写清用的是谁。
  await probeEntry(20001);
  check(calls[0].body.port === 20001, 'sticky 请求仍打这条端口 → ' + JSON.stringify(calls[0].body));
  check(calls[0].body.user === 'acct-1', 'sticky 默认用账号列表第一个 → ' + JSON.stringify(calls[0].body));
  const stickyGate = probeGate(PORTENTRIES[0], true, null);
  check(stickyGate.title.includes('acct-1') && stickyGate.title.includes('默认第一个'),
        '多账号条目的按钮 title 说清默认用第一个 → ' + stickyGate.title);
  const stickyText = probeInline(PORTENTRIES[0], PROBE_UI[20001]).text;
  check(stickyText.includes('账号 acct-1'), 'sticky 结果行带账号 → ' + stickyText);

  // specify：账号是派生用户名，也要带进请求体与结果行。
  await probeEntry(20002);
  check(calls[1].body.user === 'u20002-hk-a-1234',
        'specify 请求体带派生账号 → ' + JSON.stringify(calls[1].body));
  const specifyText = probeInline(PORTENTRIES[1], PROBE_UI[20002]).text;
  check(specifyText.includes('账号 u20002-hk-a-1234'), 'specify 结果行带账号 → ' + specifyText);

  // random：不带 user，成功行必须明说「本条目不区分账号」，不能空一截。
  await probeEntry(20003);
  check(!Object.prototype.hasOwnProperty.call(calls[2].body, 'user'),
        'random 请求体不带账号 → ' + JSON.stringify(calls[2].body));
  const randomText = probeInline(PORTENTRIES[2], PROBE_UI[20003]).text;
  check(randomText.includes('本条目不区分账号'),
        'random 成功行写「本条目不区分账号」 → ' + randomText);
  check(!randomText.includes('账号 —') && !/·\s*账号\s*$/.test(randomText),
        'random 成功行不留空的账号字段 → ' + randomText);

  // 老服务端的条目没有 credentials：sticky 退回 users 的键，账号照样要带上。
  PORTENTRIES.push({port: 20004, name: 'legacy', mode: 'sticky', enabled: true,
                    listener_ok: true, skip_reason: '', probe: {},
                    users: {'legacy-a': 'A'}});
  await probeEntry(20004);
  check(calls[3].body.user === 'legacy-a',
        '没有 credentials 时 sticky 退回 users 第一个账号 → ' + JSON.stringify(calls[3].body));

  // 失败分支：按账号测的，账号要留在原因行与 toast 里。
  apiMode = 'throw';
  await probeEntry(20001);
  const badText = probeInline(PORTENTRIES[0], PROBE_UI[20001]).text;
  check(badText.includes('账号 acct-1') && badText.includes('URLError'),
        '失败行同时带账号与原因 → ' + badText);
  check(toasts[toasts.length - 1].text.includes('账号 acct-1'),
        '失败 toast 也带账号 → ' + toasts[toasts.length - 1].text);

  if (problems.length) {
    for (const p of problems) console.error('FAIL ' + p);
    process.exit(1);
  }
  console.log('probe account: all checks passed');
})().catch(e => { console.error(e); process.exit(1); });
"""


class TestPortProbeAccount(unittest.TestCase):
    """带账号条目的测通要带账号；random 无账号且文案明确。"""

    def _index(self):
        return panel_source()

    def test_probe_carries_account_and_random_says_none(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过测通带账号断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("ageText", "probeAccount", "probeAccountNote",
                                       "probeGate", "probeReasonLine", "probeInline",
                                       "probeEntry"))
        # panel_function 从 "function" 开始截，async 关键字在它前面：补回去，否则
        # node 会把 probeEntry 当普通函数，里面的 await 直接语法错误。
        funcs = funcs.replace("\nfunction probeEntry(", "\nasync function probeEntry(")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + PROBE_ACCOUNT_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "测通带账号断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_probe_entry_passes_user_only_when_the_entry_has_one(self):
        body = panel_function(self._index(), "probeEntry")
        self.assertIn("const acct=probeAccount(e)", body,
                      "测通要先取条目账号（默认第一个）")
        self.assertIn("if(acct)body.user=acct.user", body,
                      "只有带账号的条目才把 user 放进请求体")
        self.assertIn("probeAccountNote(e", body,
                      "结果文案要区分「账号 X」与「本条目不区分账号」")

# ── item 162：手动链路实测的结果区（不是 toast） ────────────────────────────────
# 用户那句话：「选目标 + 选中转 → 显示进行中与结果（通：实测延迟 + 实际路径；不通：
# 原因首行），结果可回看，不只 toast。」这里真跑 `chainProbeResultHtml`，喂四种回执
# 断言可见文字；路径必须来自内核回执，内核没给就明写「内核没给路径」，不许拿请求参数
# 凑一条。
CHAIN_PROBE_DRIVER = DRIVER_HEAD + """
const strip = h => String(h || '').replace(/<[^>]*>/g, ' ').replace(/\\s+/g, ' ');

const ok = chainProbeResultHtml({
  status: 'ok', reachable: true, target: '目标A', transit: '中转B',
  latency_ms: 123, path: ['目标A', '中转B'], path_source: 'kernel', path_note: '',
  temp: {removed: true, restore_ok: true,
         note: '临时建了 POOL-PROBE-x；已删除临时配置；已重载回原配置'}});
const okText = strip(ok);
check(okText.includes('通'), '通的结果要显式写「通」 → ' + okText);
check(okText.includes('123ms'), '通时显示实测延迟 → ' + okText);
check(okText.includes('目标A → 中转B'), '通时显示实际路径 → ' + okText);
check(okText.includes('已删除'), '通时把「临时配置已删除」的回执带出来 → ' + okText);
check(okText.includes('已重载回原配置'), '通时把重载回原配置也说出来 → ' + okText);

const miss = chainProbeResultHtml({
  status: 'ok', reachable: true, target: '目标A', transit: '中转B',
  latency_ms: 88, path: null, path_source: 'kernel-missing',
  path_note: '内核没给路径：/proxies 的 POOL-PROBE-x 没有 dialer-proxy，不拿请求里的中转冒充'});
const missText = strip(miss);
check(missText.includes('内核没给路径'), '内核没给路径时必须明写 → ' + missText);
check(!missText.includes('实际路径'), '内核没给路径时不许写「实际路径」 → ' + missText);
check(!missText.includes('实际路径 目标A → 中转B'), '内核没给路径时不许拿请求参数画一条 → ' + missText);

const fail = chainProbeResultHtml({
  status: 'fail', reachable: false, target: '目标A', transit: '中转B',
  reason: '链路实测不通：503 Upstream\\n第二行完整原因',
  detail: '完整：503 Upstream（含内核回执全文）'});
const failText = strip(fail);
check(failText.includes('不通'), '不通时要显式写「不通」 → ' + failText);
check(failText.includes('链路实测不通：503 Upstream'), '不通时首行原因要可见 → ' + failText);
check(!failText.includes('第二行完整原因'), '不通时正文只放原因首行 → ' + failText);
check(/>.*title=/.test(fail) || /title="/.test(fail), '全文原因要放进 title 供回看 → ' + fail);

const blocked = chainProbeResultHtml({
  status: 'blocked', target: '目标A', transit: '中转B',
  reason: '目标没有测速值：目标A 还没有任何测速结果'});
const blockedText = strip(blocked);
check(blockedText.includes('测不了'), '不能测时写「测不了」 → ' + blockedText);
check(blockedText.includes('目标没有测速值'), '不能测时原因首句要可见 → ' + blockedText);

const running = chainProbeResultHtml({status: 'running', max_s: 25});
const runText = strip(running);
check(runText.includes('实测中'), '进行中要能看见 → ' + runText);
check(runText.includes('25'), '进行中要写清最长多少秒 → ' + runText);

if (problems.length) {
  console.error(problems.join('\\n'));
  process.exit(1);
}
"""


class TestChainProbePanel(unittest.TestCase):
    """item 162 面板：选目标 + 中转，结果留在页面上（可回看），不是弹一下就没。"""

    def _index(self):
        return panel_source()

    def test_result_rendering_covers_all_four_states(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过链路实测结果断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "chainProbeFirstLine",
                                       "chainProbeResultHtml"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + CHAIN_PROBE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "链路实测结果断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_panel_has_target_transit_selects_and_a_persistent_result_area(self):
        html = self._index()
        nodes = html.split('id="p-nodes"', 1)[1].split('<div class="page"', 1)[0]
        self.assertIn("指定中转", nodes)
        self.assertIn("端口页的「手动链路实测」", nodes)
        for needle in ('id="chain-probe-target"', 'id="chain-probe-transit"',
                       'id="chain-probe-btn"', 'data-act="chain-probe"',
                       'id="chain-probe-result"'):
            self.assertIn(needle, html, "手动链路实测缺 %s" % needle)
        onclick = panel_function(html, "onClick")
        self.assertIn("act==='chain-probe'", onclick)
        self.assertIn("runChainProbe()", onclick)
        self.assertIn("最长 30 秒", html,
                      "面板要写清一次实测最多多久，按钮不许永远转")

    def test_run_probe_fills_result_area_with_running_and_final_state(self):
        html = self._index()
        body = panel_function(html, "runChainProbe")
        self.assertIn("/api/v1/chains/probe", body)
        self.assertIn("chain-probe-target", body)
        self.assertIn("chain-probe-transit", body)
        self.assertIn("setChainProbeResult({status:'running'", body,
                      "点下去先显示进行中，而不是只 toast")
        self.assertIn("AbortController", body,
                      "前端要有自己的兜底超时，服务端失联也不能让按钮永远转")
        self.assertIn("finally", body, "无论成败都要把按钮恢复")
        self.assertNotIn("toast(", body,
                         "结果不能只弹 toast：必须留在结果区")
        # 结果区真的写进 DOM，不是变量里存一下就完。
        setter = panel_function(html, "setChainProbeResult")
        self.assertIn("#chain-probe-result", setter)
        self.assertIn("innerHTML", setter)

    def test_port_page_refresh_populates_probe_selects(self):
        html = self._index()
        body = panel_function(html, "loadPortNodes")
        self.assertIn("renderChainProbeOptions", body,
                      "进端口页时要用手上的节点填目标/中转下拉")
        opts = panel_function(html, "renderChainProbeOptions")
        self.assertIn("chain-probe-target", opts)
        self.assertIn("chain-probe-transit", opts)
        self.assertIn("disabled", opts, "停用节点不进下拉（否则只能吃 400）")

    def test_chain_suggestion_row_can_probe_without_creating_an_entry(self):
        html = self._index()
        rows = panel_function(html, "loadChainSuggest")
        self.assertIn("chain-probe-one", rows,
                      "链式推荐每行要给「实测这条」入口")
        m = re.search(r"act==='chain-probe-one'\)\{([^}]*)\}", html)
        self.assertIsNotNone(m, "点击委托没接 chain-probe-one")
        self.assertIn("runChainProbe", m.group(1))
        self.assertNotIn("/api/v1/chains/apply", m.group(1),
                         "实测入口不许顺手建端口条目")

# ── item 159：没有出口 IP 时，面板要说清是哪一态（关闭 / 还没跑 / 失败 / 成功）──
# 生产快照是 settings.ipq_enabled=0、ipq_health.enabled=false、四个源 asked=0、
# last_run=null：节点页 23 行出口 IP / 地理位置全空，页头却只留一片空白。这里真跑
# index.html 里的状态判据与两个空单元格渲染器，四态文案必须互不相同，关闭态不许
# 被画成「还没测」，恢复路径要指到 设置 → IP 质量检测。
IPQ_EXPORT_STATE_DRIVER = r"""
IPQ_SRC_TOTAL = 4;
const SRC_OFF = {
  'ip-api': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
  'ipapi.is': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
  'proxycheck': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
  'stopforumspam': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
};
const SRC_OK = {
  'ip-api': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'ipapi.is': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'proxycheck': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'stopforumspam': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
};
const BASE = {
  enabled: true, has_data: false, failures: 0, last_status: 'none',
  last_run_ts: null, last_run_age_s: null, last_ok_ts: null, last_ok_age_s: null,
  last_fail: {ts: null, age_s: null, reason: '', source: ''},
  skipped_budget: 0, skipped_cap: 0, sources: SRC_OFF, auto_test_s: 1800,
  budget_s: 45, max_ips: 40, last_run: null, last_skip: null,
};
const OFF = Object.assign({}, BASE, {enabled: false});
const NEVER = Object.assign({}, BASE);
const FAILED = Object.assign({}, BASE, {
  has_data: false, failures: 2, last_status: 'fail',
  last_run_ts: 100, last_run_age_s: 120, sources: SRC_OK,
  last_fail: {ts: 100, age_s: 120, reason: 'ip-api 批量失败：超时', source: 'ip-api'},
  last_run: {ts: 100, probed: 0, quality_updated: false, ips_saved: false},
});
const OK = Object.assign({}, BASE, {
  has_data: true, last_status: 'ok', last_run_ts: 100, last_run_age_s: 120,
  last_ok_ts: 100, last_ok_age_s: 120, sources: SRC_OK,
  last_run: {ts: 100, probed: 2, quality_updated: true, ips_saved: true},
});

// 四态判据只来自 ipq_health：关闭 / 还没跑 / 跑了但失败 / 成功。
check(ipqExportState(OFF) === 'off', '关闭态判据 = off → ' + ipqExportState(OFF));
check(ipqExportState(NEVER) === 'not_run', '还没跑判据 = not_run → ' + ipqExportState(NEVER));
check(ipqExportState(FAILED) === 'failed', '失败判据 = failed → ' + ipqExportState(FAILED));
check(ipqExportState(OK) === 'ok', '成功判据 = ok → ' + ipqExportState(OK));

const recovery = ipqRecoveryText();
check(recovery.includes('设置') && recovery.includes('IP 质量检测'),
      '恢复路径点明「设置 → IP 质量检测」 → ' + recovery);
check(recovery.includes('开启'), '恢复路径说清要开启 → ' + recovery);
check(recovery.includes('下一轮测速'), '恢复路径说清下一轮测速才会带出口 IP → ' + recovery);
check(!recovery.includes('马上'), '恢复路径不许承诺「马上」 → ' + recovery);

const offText = ipqHealthText(OFF);
const neverText = ipqHealthText(NEVER);
const failedText = ipqHealthText(FAILED);
const okText = ipqHealthText(OK);
check(offText.includes('已关闭'), '关闭态页头写「已关闭」 → ' + offText);
check(offText.includes('出口 IP') && offText.includes('地理位置'),
      '关闭态要点名出口 IP 与地理位置（不只是纯度） → ' + offText);
check(offText.includes('设置') && offText.includes('IP 质量检测') && offText.includes('开启'),
      '关闭态页头给恢复路径 → ' + offText);
check(!offText.includes('还没测'), '关闭态不许画成「还没测」 → ' + offText);
check(neverText.includes('还没跑'), '开着但没跑过：写「还没跑」 → ' + neverText);
check(failedText.includes('失败') && failedText.includes('ip-api 批量失败：超时'),
      '失败态照抄服务端失败原因 → ' + failedText);
check(okText.includes('出口 IP') && okText.includes('探到'),
      '成功态说清这一轮探到了出口 IP → ' + okText);
check(new Set([offText, neverText, failedText, okText]).size === 4,
      '四态页头文案必须互不相同');

// 每行空单元格：同一个判据，同一套话术。关闭不是「还没测」。
const offNote = ipqRowNote(OFF);
check(offNote.includes('已关闭') && offNote.includes('设置') && offNote.includes('IP 质量检测'),
      '关闭态行内说明给恢复路径 → ' + offNote);
check(!offNote.includes('还没测'), '关闭态行内也不许写「还没测」 → ' + offNote);
check(ipqRowNote(NEVER).includes('还没跑'), '没跑过的行内写「还没跑」');
check(ipqRowNote(FAILED).includes('ip-api 批量失败：超时'),
      '失败的行内带上服务端失败原因');
check(/没有这条|没探到/.test(ipqRowNote(OK)), '成功态但这一行没结果时说明没探到这条');

const ipEmpty = ipCellHtml({ip: '', disabled: false}, 21600, OFF);
check(ipEmpty.includes('title=') && ipEmpty.includes('已关闭'),
      '出口 IP 空单元格的 title 要说清是关掉了 → ' + ipEmpty);
check(!ipEmpty.includes('还没测'), '出口 IP 空单元格不许把关闭画成「还没测」');
const geoEmpty = geoCellHtml({ip: '', country: '', city: '', quality_age_s: null}, 172800, OFF);
check(geoEmpty.includes('title=') && geoEmpty.includes('已关闭'),
      '地理位置空单元格的 title 要说清是关掉了 → ' + geoEmpty);
const ipFull = ipCellHtml({ip: '1.2.3.4', ip_age_s: 60}, 21600, OFF);
check(ipFull.includes('1.2.3.4'), '有出口 IP 时照旧只显示地址');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('ipq export states: all checks passed');
"""


class TestIpqExportStates(unittest.TestCase):
    """item 159：关闭 / 还没跑 / 失败 / 成功四态，页头与行内同一判据（真跑面板函数）。"""

    def _index(self):
        return panel_source()

    def test_four_states_and_empty_cells(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过出口 IP 四态断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "ageText", "clockText", "nowSec",
                                       "processStart", "statusReceipt", "ipqExportState",
                                       "ipqRecoveryText", "ipqRowNote", "ipqHealthText",
                                       "nodeProbeFailure", "nodeProbeWhy",
                                       "geoCoords", "geoCoordText",
                                       "ipCellHtml", "geoCellHtml"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + IPQ_EXPORT_STATE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "出口 IP 四态断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_nodes_page_hands_the_same_health_to_empty_cells(self):
        html = self._index()
        self.assertIn("ipCellHtml(n,IP_TTL,d.ipq_health)", html,
                      "节点页出口 IP 空单元格要拿到同一份 ipq_health")
        self.assertIn("geoCellHtml(n,IPQ_TTL,d.ipq_health)", html,
                      "节点页地理位置空单元格要拿到同一份 ipq_health")


# ── item 206：出口 IP / 地理与纯度开关解耦 + 顶层实测经纬度 ──
NODE_GEO_DRIVER = r"""
const SRC = {
  'ip-api': {ok: true, asked: 2, answered: 2, failed: 0, reason: ''},
  'ipapi.is': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
  'proxycheck': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
  'stopforumspam': {ok: null, asked: 0, answered: 0, failed: 0, reason: ''},
};
const GEO_OK = {
  enabled: true, last_run_ts: 100, last_run_age_s: 120,
  last_ok_ts: 100, last_ok_age_s: 120, failures: 0,
  last_fail: {ts: null, age_s: null, reason: '', source: ''},
  last_status: 'ok',
  last_run: {probed: 2, quality_updated: false, geo_updated: 2},
  last_skip: null, skipped_budget: 0, skipped_cap: 0,
  has_data: true, records: 2, ttl_s: 172800, ip_ttl_s: 21600,
};
const H_OK = {
  enabled: false, geo_enabled: true, has_data: true, quality_records: 2,
  last_status: 'ok', last_run_ts: 100, last_run_age_s: 120,
  last_run: {probed: 2, quality_updated: false},
  last_fail: {ts: null, age_s: null, reason: '', source: ''},
  last_skip: null, skipped_budget: 0, skipped_cap: 0,
  sources: SRC, auto_test_s: 1800, geo: GEO_OK,
};
// 纯度关掉不再等于「出口 IP / 地理位置不会更新」。
const okText = ipqHealthText(H_OK, {});
check(okText.includes('纯度检测已关闭'), '纯度关闭要明说 → ' + okText);
check(okText.includes('出口 IP / 地理位置') && okText.includes('更新'),
      '说明出口 IP / 地理位置仍会更新 → ' + okText);
check(!okText.includes('不会更新'), '不许再把地理画成关掉 → ' + okText);
check(ipqExportState(H_OK) === 'ok', '地理健康为 ok 时导出态是 ok → ' + ipqExportState(H_OK));
const okRow = ipqRowNote(H_OK);
check(!okRow.includes('已关闭'), '行内说明不再说 IP 质量检测已关闭 → ' + okRow);
check(okRow.includes('探到 2 个出口 IP') || okRow.includes('没探到'),
      '行内说明用地理回执的探测数 → ' + okRow);

const GEO_FAIL = Object.assign({}, GEO_OK, {
  last_status: 'fail', failures: 2, last_ok_ts: null, last_ok_age_s: null,
  last_run: {probed: 0, quality_updated: false, geo_updated: 0},
  last_fail: {ts: 100, age_s: 120, reason: 'ip-api 批量失败：超时', source: 'ip-api'},
});
const H_FAIL = Object.assign({}, H_OK, {
  last_status: 'fail', last_run_ts: 100, last_run_age_s: 120,
  last_fail: GEO_FAIL.last_fail, geo: GEO_FAIL, auto_test_s: 0,
});
const failText = ipqHealthText(H_FAIL, {});
check(failText.includes('失败') && failText.includes('超时'),
      '地理失败原因要可见 → ' + failText);
check(failText.includes('旧的位置记录保留着'), '失败保留旧记录要说出来 → ' + failText);
check(failText.includes('只有手动测速才会重试'), '自动测速关着时说清重试方式 → ' + failText);
check(ipqExportState(H_FAIL) === 'failed', '地理失败导出态 failed');
check(ipqRowNote(H_FAIL).includes('超时'), '行内说明照抄地理失败原因');

const GEO_NEVER = Object.assign({}, GEO_OK, {
  last_run_ts: null, last_run_age_s: null, last_ok_ts: null, last_ok_age_s: null,
  last_status: 'none', last_run: null, has_data: false, records: 0,
});
const H_NEVER = Object.assign({}, H_OK, {
  last_run_ts: null, last_run_age_s: null, last_status: 'none', last_run: null,
  has_data: false, quality_records: 0, geo: GEO_NEVER,
});
const neverText = ipqHealthText(H_NEVER, {});
check(neverText.includes('还没跑过'), '地理没跑过照实说 → ' + neverText);
check(ipqExportState(H_NEVER) === 'not_run', '地理没跑过导出态 not_run');
const dedupeOk = dedupeNoteText({nodes: [{name: 'a', ip: ''}], ipq_health: H_OK});
check(!dedupeOk.includes('IP 质量检测已关闭'), '纯度关闭不再解释为合并失效原因 → ' + dedupeOk);
const dedupeFail = dedupeNoteText({nodes: [{name: 'a', ip: ''}], ipq_health: H_FAIL});
check(dedupeFail.includes('超时'), '合并说明带地理失败原因 → ' + dedupeFail);

// 经纬度：顶层 lat/lon 优先（item 206），缺则回退旧 quality；缺字段不编造。
const c1 = geoCoords({lat: 1.5, lon: 2.5, quality: {lat: 9, lon: 9}});
check(c1 && c1.lat === 1.5 && c1.lon === 2.5, '顶层 lat/lon 优先 → ' + JSON.stringify(c1));
const c2 = geoCoords({quality: {lat: 3, lon: 4}});
check(c2 && c2.lat === 3 && c2.lon === 4, '旧 quality 字段仍兼容');
check(geoCoords({lat: 1.5}) === null, '只有半个顶层坐标返回 null');
check(geoCoords({}) === null, '没有坐标返回 null，不编 0/0');
const gcell = geoCellHtml({lat: 1.5, lon: 2.5, country: 'US', city: 'LA',
  quality_age_s: 60, ip: '1.2.3.4'}, 172800);
check(gcell.includes('1.5000, 2.5000'), '位置列用顶层经纬度 → ' + gcell);
const gmiss = geoCellHtml({country: 'US', city: 'LA', quality_age_s: 60}, 172800);
check(gmiss.includes('未定位'), '缺经纬度仍写未定位');
check(gmiss.includes('没有可用的经纬度情报'), '未定位给出原因 → ' + gmiss);

// item 206 追加修复：仍探测失败的延迟节点显示「未定位」+ 逐节点原因，
// 不把 region:* 估算质心当实测；延迟数值与超时状态并存时文案不误导。
const GEO_PARTIAL = {
  enabled: true, last_run_ts: 100, last_run_age_s: 120,
  last_ok_ts: null, last_ok_age_s: null, failures: 1,
  last_fail: {ts: 100, age_s: 120, reason: '这一轮没有探到 1 个节点的出口 IP',
              source: '探测'},
  last_status: 'partial',
  last_run: {probed: 1, quality_updated: false, geo_updated: 1},
  last_skip: null, skipped_budget: 0, skipped_cap: 0,
  has_data: true, records: 1, ttl_s: 172800, ip_ttl_s: 21600,
  node_failures: {
    'slow1': {
      ts: 100, age_s: 120,
      reason: '出口 IP 探测失败：http://api.ipify.org 超时；https://api.ipify.org 回执不是 IP',
      tried: [{endpoint: 'http://api.ipify.org', error: '超时'},
              {endpoint: 'https://api.ipify.org', error: '回执不是 IP'}],
    },
  },
};
const H_PARTIAL = Object.assign({}, H_OK, {geo: GEO_PARTIAL, last_status: 'partial'});
const slowNode = {
  name: 'slow1', names: ['slow1'], delay_ms: 1219, availability: 'timeout',
  available: false, tested: true, ip: '', country: '', city: '', lat: null, lon: null,
  ip_age_s: null, quality_age_s: null, geo: [23.7, 121.0], geo_source: 'region:TW',
};
const slowGeo = geoCellHtml(slowNode, 172800, H_PARTIAL);
const slowGeoVisible = slowGeo.replace(/<[^>]*>/g, ' ');
check(slowGeoVisible.includes('未定位'), '未定位的延迟节点位置列可见写未定位 → ' + slowGeo);
check(slowGeo.includes('出口 IP 探测失败') && slowGeo.includes('超时')
      && slowGeo.includes('回执不是 IP'),
      '未定位 title 带逐节点失败原因与尝试端点 → ' + slowGeo);
check(!slowGeo.includes('23.7000') && !slowGeo.includes('121.0000'),
      '不把地区估算质心当实测坐标 → ' + slowGeo);
const slowIp = ipCellHtml(slowNode, 21600, H_PARTIAL);
check(/^<span class="muted" title="[^"]*">—<\/span>$/.test(slowIp),
      '没有出口 IP 的延迟节点出口 IP 格仍是 — → ' + slowIp);
check(slowIp.includes('出口 IP 探测失败'),
      '出口 IP 空格的 title 带逐节点失败原因 → ' + slowIp);
const slowDelay = delayCellHtml(slowNode);
check(slowDelay.includes('1219ms') && slowDelay.includes('超过门限')
      && !slowDelay.includes('测速超时'),
      '延迟数值与超时状态并存时不误导 → ' + slowDelay);
const slowAvail = availCell(slowNode, 500);
check(slowAvail.includes('超时') && slowAvail.includes('超过门限 500ms'),
      '状态列超时 badge 说清是超过门限 → ' + slowAvail);
const noFailWhy = geoCellHtml(slowNode, 172800,
  Object.assign({}, H_PARTIAL, {geo: Object.assign({}, GEO_PARTIAL, {node_failures: {}})}));
check(noFailWhy.includes('未定位') && noFailWhy.includes('探到'),
      '没有逐节点原因时回退到地理健康原因 → ' + noFailWhy);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('node geo decoupled: all checks passed');
"""


NODE_CHAIN_DRIVER = DRIVER_HEAD + """
const noChain = nodeChainStatusText(null);
check(noChain.includes('未配置链式'), '未配置说直连 → ' + noChain);
const ok = nodeChainStatusText({via: 'b', path: ['a', 'b'], effective: true,
  status: 'ok', path_source: 'kernel', delay_ms: 123, error: ''});
check(ok.includes('链式 a ← b') && ok.includes('路径来自内核') && ok.includes('端到端 123ms'),
      '有效链式写清路径/来源/端到端延迟 → ' + ok);
const bad = nodeChainStatusText({via: 'b', effective: false, status: 'invalid',
  error: '中转节点已停用：b'});
check(bad.includes('链式不可用') && bad.includes('已停用'), '无效链式写原因 → ' + bad);
const mismatch = nodeChainStatusText({via: 'b', path: ['a', 'c'], effective: true,
  status: 'fail', path_source: 'kernel-mismatch', error: '内核链不是配置的链'});
check(mismatch.includes('链式失败') && mismatch.includes('内核链不是配置的链'),
      '内核路径不符写失败原因 → ' + mismatch);
check(nodeChainTestError(['a'], {a: {status: 'fail', error: '读不到 /proxies'}}).includes('读不到'),
      '测速回执链式失败要能标红');
check(nodeChainTestError(['a'], {a: {status: 'ok', error: ''}}) === '',
      '链式成功不误报');
const cellOk = delayCellHtml({availability: 'ok', delay_ms: 123,
  chain: {via: 'b', path: ['a', 'b'], status: 'ok', path_source: 'kernel',
          delay_ms: 123, error: '', effective: true}});
check(cellOk.includes('链式') && cellOk.includes('123ms') && cellOk.includes('路径来自内核'),
      '延迟格标链式且 title 带内核来源 → ' + cellOk);
const cellBad = delayCellHtml({availability: 'timeout', delay_ms: null,
  chain: {via: 'b', path: [], status: 'fail', path_source: 'kernel-missing',
          delay_ms: null, error: '内核 /proxies 读不到预期的 dialer-proxy'}});
check(cellBad.includes('链式') && cellBad.includes('失败') && cellBad.includes('读不到'),
      '链式失败不许显示成直连成功 → ' + cellBad);
if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('node chain panel: all checks passed');
"""


class TestNodeChainPanel(unittest.TestCase):
    """item 207 面板：操作列测速/链式、链式状态/失败原因与保存/清除接线。"""

    def _html(self):
        return panel_source()

    def test_chain_status_and_delay_cell_render_truthfully(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，链式状态文案没法验（没验不算通过）。")
        html = self._html()
        funcs = "\n".join(panel_function(html, name) for name in (
            "esc", "chainPathText", "nodeChainStatusText", "nodeChainTestError",
            "delayCellHtml"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + NODE_CHAIN_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "链式面板断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))
        self.assertIn("node chain panel: all checks passed", proc.stdout)

    def test_panel_wires_node_chain_buttons_and_controls(self):
        html = self._html()
        head = re.search(r'<tr id="nodes-head">(.*?)</tr>', html, re.S)
        ths = re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), re.S)
        self.assertEqual(["序号", "节点", "延迟", "出口 IP", "地理位置", "状态", "操作"], ths,
                         "节点页 7 列（序号在最前），链式入口加在操作列")
        for needle in ('data-act="node-test"', 'data-act="node-chain"',
                       'data-act="node-toggle"', 'id="nc-node"', 'id="nc-via"',
                       'data-act="node-chain-save"', 'data-act="node-chain-clear"',
                       'id="nc-status"'):
            self.assertIn(needle, html, "节点链式入口缺 %s" % needle)
        onclick = panel_function(html, "onClick")
        for needle in ("act==='node-test'", "testNodeRow(b)", "act==='node-chain'",
                       "openNodeChain(b)", "act==='node-toggle'", "toggleNode(b)",
                       "act==='node-chain-save'", "saveNodeChain()",
                       "act==='node-chain-clear'", "clearNodeChain()"):
            self.assertIn(needle, onclick, "节点链式/行内操作的事件委托缺接线：%s" % needle)
        save = panel_function(html, "saveNodeChain")
        self.assertIn("/api/v1/nodes/chain", save)
        self.assertIn("actionToastText(", save)
        self.assertIn("actionToastBad(", save)
        clear = panel_function(html, "clearNodeChain")
        self.assertIn("/api/v1/nodes/chain", clear)
        self.assertIn("clear", clear)
        run = panel_function(html, "runNodeTest")
        self.assertIn("/api/v1/nodes/test", run)
        self.assertIn("nodes", run)
        self.assertIn("node", run)
        opts = panel_function(html, "renderNodeChainOptions")
        self.assertIn("disabled", opts, "停用节点不进中转下拉")
        self.assertIn("#nc-via", opts)


class TestNodeGeoPanel(unittest.TestCase):
    """item 206：面板适配解耦后的地理健康与顶层经纬度（真跑面板函数）。"""

    def _index(self):
        return panel_source()

    def test_decoupled_health_and_top_level_coords(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过节点地理文案断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in (
            "esc", "ageText", "clockText", "nowSec", "processStart",
            "statusReceipt", "geoHealth", "ipqExportState", "ipqRecoveryText",
            "ipqRowNote", "ipqHealthText", "dedupeNoteText", "geoCoords",
            "geoCoordText", "infoAgeNote", "nodeProbeFailure", "nodeProbeWhy",
            "ipCellHtml", "geoCellHtml", "delayCellHtml", "availCell"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + NODE_GEO_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "节点地理解耦断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_globe_prefers_measured_and_labels_estimates(self):
        src = open(os.path.join(ROOT, "static", "globe.js"), encoding="utf-8").read()
        self.assertIn("n.lat", src, "地球仪优先读顶层实测 lat")
        self.assertIn("n.lon", src, "地球仪优先读顶层实测 lon")
        self.assertIn("geo_source === 'measured'", src,
                      "地球仪要区分实测与地区估算")
        self.assertIn("按地区估算", src, "估算节点单独标出，不混进实测")
        self.assertIn("未定位", src, "缺坐标的节点保留未定位")
        self.assertIn("positionOf", src, "坐标来源收在一处判据里")


# ── item 160：导入请求期间的进行中态、回执与失败留存（真跑 impUrl/impPath）──
IMPORT_FEEDBACK_DRIVER = r"""
let IMP_BUSY = false;
const E = {};
function $(sel) {
  const id = String(sel).replace(/^#/, '');
  if (!E[id]) E[id] = {id, value: id === 'imp-url' ? 'https://sub.example/x' : '/tmp/x.yaml',
                       disabled: false, textContent: '', className: '', style: {}};
  return E[id];
}
const calls = [];
let pending = [];
function api(path, opt) {
  calls.push({path, opt});
  return new Promise((res, rej) => pending.push({res, rej}));
}
function loadHistory() {}
function loadSources() {}
function refresh() {}

const okReload = {nodes: 5, skipped_entries: [], listeners: []};

(async () => {
  // 1) 进行中：两个输入/按钮都禁用，按钮旁立刻出现拉取说明。
  const first = impUrl();
  await Promise.resolve();
  check(E['imp-url'].disabled === true, '导入中禁用 URL 输入框');
  check(E['imp-path'].disabled === true, '导入中禁用文件输入框');
  check(E['imp-url-btn'].disabled === true, '导入中禁用 URL 导入按钮');
  check(E['imp-path-btn'].disabled === true, '导入中禁用文件导入按钮');
  check(E['imp-url-busy'].textContent.includes('正在拉取订阅'),
        '按钮旁立刻显示「正在拉取订阅」 → ' + E['imp-url-busy'].textContent);
  check(E['imp-url-busy'].textContent.includes('30 秒')
        && E['imp-url-busy'].textContent.includes('10MB'),
        '进行中态说清最长 30 秒 / 10MB → ' + E['imp-url-busy'].textContent);

  // 2) 防重复：请求还没回来时再点不得发第二个请求。
  await impUrl();
  check(calls.length === 1, '请求期间再点不得发第二个请求 → ' + calls.length);

  // 3) 成功：导入区留下可回看的回执，输入/按钮恢复。
  pending.shift().res({action: 'added',
    source: {id: 'sub', name: 'sub.example', nodes: 3}, reload: okReload});
  await first;
  check(E['imp-url'].disabled === false && E['imp-url-btn'].disabled === false,
        '成功后输入与按钮恢复');
  check(E['imp-url-busy'].textContent === '', '成功后进行中说明清掉');
  const okText = E['imp-url-receipt'].textContent;
  check(okText.includes('已新增来源') && okText.includes('sub.example'),
        '导入区回执写明新增/更新与来源名 → ' + okText);
  check(okText.includes('3') && okText.includes('5'),
        '导入区回执写明文件节点数与合并后节点数 → ' + okText);
  check(okText.includes('节点'), '导入区回执里节点数有落点 → ' + okText);
  const withListener = importReceiptText({action: 'updated',
    source: {id: 'sub', name: 'sub.example', nodes: 2},
    reload: {nodes: 2, skipped_entries: [{port: 22001, reason: '成员为空'}],
             listeners: []}});
  check(withListener.includes('22001') && withListener.includes('没生成'),
        '导入回执复用 changeToastText，带这一轮 listener 重建结果 → ' + withListener);

  // 4) 失败：导入区留下原因首行 + 重试提示，按钮恢复。
  E['imp-url-receipt'].textContent = '';
  const second = impUrl();
  await Promise.resolve();
  pending.shift().rej(new Error('订阅拉取失败：HTTP 500\n堆栈不该出现在导入区'));
  await second;
  const badText = E['imp-url-receipt'].textContent;
  check(badText.includes('HTTP 500'), '失败回执带服务端原因 → ' + badText);
  check(!badText.includes('堆栈不该出现在导入区'),
        '失败回执只留原因首行（多行堆栈不塞进导入区） → ' + badText);
  check(badText.includes('重试'), '失败回执给重试提示 → ' + badText);
  check(E['imp-url'].disabled === false && E['imp-url-btn'].disabled === false,
        '失败后输入与按钮也必须恢复');
  check(E['imp-url-busy'].textContent === '', '失败后进行中说明清掉');

  check(E.toast.style.display==='block' && E.toast.textContent.includes('HTTP 500'),
        '立即重试前底部仍显示失败 toast');
  const retry = impUrl();
  check(E.toast.style.display==='none' && !E.toast.textContent,
        '正在拉取时底部旧失败 toast 应消失并清空');
  check(!E['imp-url-receipt'].textContent && E['imp-url-busy'].textContent.includes('正在拉取'),
        '重试时旧失败回执应已清空');
  pending.shift().res({action: 'added', source: {name:'retry.yaml'}, reload:okReload});
  await retry;
  check(E['imp-url-receipt'].textContent.includes('retry.yaml'), '只显示本次结果');

  // 5) 文件导入同一套：进行中态在文件按钮旁。
  $('#imp-path-receipt').textContent = '';
  const third = impPath();
  await Promise.resolve();
  check(E['imp-path'].disabled === true && E['imp-path-btn'].disabled === true,
        '文件导入中禁用两个输入与按钮');
  check(E['imp-path-busy'].textContent.includes('正在读取文件'),
        '文件按钮旁显示读取说明 → ' + E['imp-path-busy'].textContent);
  pending.shift().res({action: 'updated',
    source: {id: 'local', name: 'x.yaml', nodes: 2}, reload: okReload});
  await third;
  check(E['imp-path-receipt'].textContent.includes('已更新来源'),
        '文件导入成功也留导入区回执');
  check(E['imp-path'].disabled === false, '文件导入结束按钮恢复');

  clearTimeout(E.toast._h);
  if (problems.length) {
    for (const p of problems) console.error('FAIL ' + p);
    process.exit(1);
  }
  console.log('import feedback: all checks passed');
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


class TestImportFeedback(unittest.TestCase):
    """item 160：导入期间进行中态 / 防连点 / 成功与失败都留在导入区。"""

    def _index(self):
        return panel_source()

    def test_busy_state_receipt_and_recovery(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过导入回执断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "changeSkipped", "changeListenerProblems",
                                       "changeNotApplied", "writeReceiptProblems",
                                       "writeReceiptText", "writeReceiptBad",
                                       "actionToastText", "actionToastBad",
                                       "changeToastText", "changeToastBad",
                                       "importReceiptText", "importErrorText",
                                       "toast", "setImportBusy", "showImportReceipt",
                                       "impUrl", "impPath"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + IMPORT_FEEDBACK_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "导入回执断言失败：\n%s\n%s"
                         % (proc.stdout[-3000:], proc.stderr[-3000:]))

    def test_import_area_has_busy_receipt_and_button_ids(self):
        html = self._index()
        for needle in ('id="imp-url-btn"', 'id="imp-path-btn"',
                       'id="imp-url-busy"', 'id="imp-path-busy"',
                       'id="imp-url-receipt"', 'id="imp-path-receipt"'):
            self.assertIn(needle, html, "导入区缺 %s：进行中态与回执都要有落点" % needle)
        # 回执就在导入按钮下面，不是屏底 toast：1666×1389 打开这一页时，
        # 用户点完按钮不用等它淡出，也不用滚动去找 #toast。
        start = html.index('<div class="page" id="p-import">')
        end = html.index('<div class="page" id="p-ports">', start)
        page = html[start:end]
        self.assertLess(page.index('id="imp-url-btn"'),
                        page.index('id="imp-url-receipt"'),
                        "URL 导入回执要排在按钮之后（同一块导入区）")
        self.assertLess(page.index('id="imp-path-btn"'),
                        page.index('id="imp-path-receipt"'),
                        "文件导入回执要排在按钮之后（同一块导入区）")
        self.assertNotIn('id="imp-url-receipt" style="display:none"', page,
                         "回执不是隐藏元素：结果要在视口里可见")
        for name in ("impUrl", "impPath"):
            body = panel_function(html, name)
            self.assertIn("if(IMP_BUSY)", body, "%s 要先挡连点" % name)
            self.assertIn("setImportBusy(true", body, "%s 点击后立刻进入进行中态" % name)
            self.assertIn("finally", body, "%s 无论成功失败都要恢复按钮" % name)
            self.assertIn("showImportReceipt(", body, "%s 结果要留在导入区" % name)


# ── item 161：来源文件读不到不许画 0；差额原因与同 sha 回执 ──
SOURCE_TRUTH_DRIVER = DRIVER_HEAD + r"""
const missing = {id: 'clash', name: 'clash', url: 'https://sub.example/clash',
  file_state: 'missing', file_error: '', node_count: null, loaded_count: null,
  measured_count: null, usable_count: null, merged_count: null, skipped_count: null,
  duplicate_count: 0, name_conflict_count: 0, invalid_count: 0, skip_reason: '',
  nodes: 307, enabled: true, imported_at: '2026-12-11 10:00'};
const missingRow = sourceRowHtml(missing, 500, 180);
check(missingRow.includes('来源文件读不到'), '缺文件时行内说清读不到 → ' + missingRow.slice(0, 400));
check(missingRow.includes('307'), '缺文件时引用上次导入记录的节点数（307）');
check(missingRow.includes('重新导入'), '缺文件时给修复动作：重新导入这条');
check(!/<td[^>]*>\s*0\s*<\/td>/.test(missingRow), '读不到文件不许把节点数画成 0');
check(!missingRow.includes('>0</td>'), '读不到文件时任何一格都不许落成 0');

const unreadable = Object.assign({}, missing, {file_state: 'unreadable',
  file_error: 'YAML 解析失败：line 2'});
const unreadableRow = sourceRowHtml(unreadable, 500, 180);
check(unreadableRow.includes('读不出来'), '解析失败说「读不出来」');
check(unreadableRow.includes('YAML 解析失败：line 2'), '解析失败照抄服务端原因');

const merged = {id: 'clash-577ed6', name: 'clash-577ed6', url: 'https://sub.example/c',
  file_state: 'ok', node_count: 29, loaded_count: 23, measured_count: 20,
  usable_count: 12, merged_count: 25, skipped_count: 4, duplicate_count: 3,
  name_conflict_count: 1, invalid_count: 0,
  skip_reason: '与来源 clash 的节点内容重复（同内容指纹）',
  nodes: 29, enabled: true, imported_at: '2026-12-11 10:30'};
const mergedRow = sourceRowHtml(merged, 500, 180);
check(mergedRow.includes('>25<'), '进了配置几个要写成可见数字 25 → ' + mergedRow);
check(mergedRow.includes('少 4'), '差额 4 个要可见 → ' + mergedRow);
check(mergedRow.includes('与来源 clash 的节点内容重复'),
      '差额第一条原因要在 title 里 → ' + mergedRow);
check(mergedRow.includes('内容重复 3'), '差额原因带重复计数 3');
check(mergedRow.includes('同名 1'), '差额原因带同名计数 1');

const duplicate = sourceRowHtml({...merged, merged_count:0, skipped_count:29,
  duplicate_count:29, other_source_duplicate_count:29, name_conflict_count:0,
  measured_count:20, usable_count:16}, 500, 180).split('</td>');
check(duplicate[2].replace(/<[^>]+>/g, ' ').includes('与其他来源内容重复 29'),
      '进配置格内写明跨来源重复数');
[20,16].forEach((n,i)=>{
  const title=duplicate[3+i].match(/title="([^"]+)"/)[1];
  check(title.includes(n+' 个节点') && title.includes('按节点名匹配合并池测速记录')
        && title.includes('含其他来源的同名节点') && title.includes('不是本来源单独测速'),
        '测速两格 title 写明单位与口径 → '+title);
});
const allIn = Object.assign({}, merged, {merged_count: 29, skipped_count: 0,
  duplicate_count: 0, name_conflict_count: 0, skip_reason: ''});
const allInRow = sourceRowHtml(allIn, 500, 180);
check(allInRow.includes('>29<'), '全部进了配置时照给 29');
check(!allInRow.includes('少 0'), '没有差额时不写「少 0」');

const same = importReceiptText({action: 'updated', same_content: true,
  source: {id: 'clash', name: 'clash', nodes: 307},
  reload: {nodes: 301, skipped_entries: [], listeners: []}}, 'url');
check(same.includes('已更新来源') && same.includes('clash'),
      '同 sha 回执写更新与来源名 → ' + same);
check(same.includes('307'), '同 sha 回执带文件节点数 307');
check(same.includes('同一 sha256'), '同 sha 回执点明同一 sha256');
const renamed = importReceiptText({action:'updated', same_content:true,
  name_changed:true, url_changed:false, source:{name:'b.yaml'}});
check(renamed.includes('同一 sha256') && renamed.includes('名称已更新')
      && renamed.includes('订阅地址未变') && !renamed.includes('来源没有变化'), '改名回执 → '+renamed);
const linked = importReceiptText({action:'updated', same_content:true,
  name_changed:false, url_changed:true});
check(linked.includes('名称未变') && linked.includes('订阅地址已更新'), '补地址回执 → '+linked);
check(same.includes('不是这次的改动数'), '同 sha 回执说清节点数不是这次改动数');
const changed = importReceiptText({action: 'updated', same_content: false,
  source: {id: 'clash', name: 'clash', nodes: 307},
  reload: {nodes: 301, skipped_entries: [], listeners: []}}, 'url');
check(!changed.includes('同一 sha256'), '内容变了就不许说同一 sha256');

const hint = sourcesHint(500, 180);
check(hint.includes('进配置'), '来源页提示解释「进配置」列 → ' + hint);
check(hint.includes('读不到') && hint.includes('—'),
      '来源页提示说清读不到文件时显示「—」而不是 0 → ' + hint);

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('source truth: all checks passed');
"""


class TestSourceTruth(unittest.TestCase):
    """item 161：来源文件缺失不画 0、差额可查、同 sha 导入回执。"""

    def _index(self):
        return panel_source()

    def test_toggle_failure_refreshes_source_button_from_server(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in (
            "esc", "ageText", "delayStampTip", "sourceDelayCells", "sourceNodeCell",
            "sourceMergeCell", "sourceFileNote", "sourceRowHtml", "sourceCronCell",
            "loadSources",
            "toggleSource", "writeReceiptProblems", "writeReceiptText", "actionToastText"))
        handler = panel_function(html, "onClick")
        self.assertIn("act==='src-toggle'", handler)
        self.assertIn("await toggleSource(", handler)
        driver = r'''
const assert=require('node:assert/strict');
''' + handler + r'''
const click=onClick;
const STATUS={}, list={}, $=id=>id==='#src-list'?list:null;
let NODE_PAYLOAD=null, NODE_SHOWN_ROWS=0;
let enabled=true, message='', reads=0;
function toast(msg){message=msg}
const requests=[];
async function api(path,opt){
  if(path==='/api/v1/sources/toggle'){
    requests.push(JSON.parse(opt.body));
    throw Error('未停用：请先启用其他来源');
  }
  assert.equal(path,'/api/v1/sources');
  reads++;
  return {sources:[{id:'a',enabled,merged_count:enabled?23:0}]};
}
(async()=>{
  function press(){
    const row=sourceRowHtml({id:'a',enabled},500,null);
    const [,act,id,en]=row.match(/data-act="(src-toggle)" data-id="([^"]+)" data-en="([01])"/);
    return click({target:{closest:()=>({dataset:{act,id,en}})}});
  }
  await press();
  assert.deepEqual(requests,[{id:'a',enabled:false}]);
  assert.equal(reads,1);
  assert.match(message,/请先启用其他来源/);
  assert.match(list.innerHTML,/data-en="0">停用</);
  enabled=false;
  await press();
  assert.deepEqual(requests[1],{id:'a',enabled:true});
  assert.equal(reads,2);
  assert.match(list.innerHTML,/data-en="1">启用</);
})().catch(e=>{console.error(e);process.exit(1)});
'''
        proc = subprocess.run([node, "-"], input=funcs + driver, text=True, capture_output=True)
        self.assertEqual(0, proc.returncode, proc.stderr)

    def test_missing_file_merge_delta_and_same_sha(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过来源真实性断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "ageText", "delayStampTip",
                                       "sourceDelayCells", "maskUrl", "sourceNodeCell",
                                       "sourceMergeCell", "sourceFileNote",
                                       "sourceRowHtml", "sourceCronCell", "sourcesHint",
                                       "changeSkipped", "changeListenerProblems",
                                       "changeNotApplied", "writeReceiptProblems",
                                       "writeReceiptText", "writeReceiptBad",
                                       "actionToastText", "changeToastText",
                                       "importReceiptText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + SOURCE_TRUTH_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "来源真实性断言失败：\n%s\n%s"
                         % (proc.stdout[-3000:], proc.stderr[-3000:]))


# ── item 159 补充：没有任何出口 IP 时，「按出口 IP 合并」开关要说明不生效 ──
# 产品体验 16:50 的观察：ipq 关闭时 23 行都没有出口 IP，勾选前后还是 23 行，
# 看起来像开关坏了。判据只取回执里的 nodes 与 ipq_health，不看全局设置。
DEDUPE_NOTE_DRIVER = r"""
const OFF = {enabled: false, sources: {}, last_run: null, last_status: 'none'};
const NEVER = {enabled: true, sources: {}, last_run: null, last_status: 'none',
  last_skip: {reason: '没有可测节点'}};
const FAILED = {enabled: true, sources: {}, last_run: {probed: 0},
  last_status: 'fail', last_fail: {reason: 'ip-api 批量失败：超时', source: 'ip-api'}};

const offNote = dedupeNoteText({
  nodes: [{name: 'hk-01', ip: ''}, {name: 'hk-02', ip: null}],
  ipq_health: OFF,
});
check(offNote.includes('现在没有出口 IP'), '全缺时开关旁写「现在没有出口 IP」 → ' + offNote);
check(offNote.includes('按出口合并不会生效'),
      '全缺时说清「按出口合并不会生效」 → ' + offNote);
check(offNote.includes('IP 质量检测已关闭'),
      'ipq 关闭时要说明为什么没有出口 IP → ' + offNote);
check(offNote.includes('设置') && offNote.includes('IP 质量检测'),
      'ipq 关闭时给恢复路径，别只说不会生效 → ' + offNote);

// 只要有一条出口 IP，合并就可能生效，不许再挂「不会生效」。
const mixed = dedupeNoteText({
  nodes: [{name: 'hk-01', ip: ''}, {name: 'hk-02', ip: '1.2.3.4'}],
  ipq_health: OFF,
});
check(mixed === '', '只要有一条出口 IP 就不写「不会生效」 → ' + mixed);

// 没关但这一轮还没跑 / 跑了失败，也要按服务端健康状态说不同的话。
check(dedupeNoteText({nodes: [{name: 'a', ip: ''}], ipq_health: NEVER})
        .includes('还没跑过'),
      '开着但没跑过：说清还没跑过');
check(dedupeNoteText({nodes: [{name: 'a', ip: ''}], ipq_health: FAILED})
        .includes('ip-api 批量失败：超时'),
      '探测失败：照抄服务端失败原因');
check(dedupeNoteText({nodes: [], ipq_health: OFF}) === '',
      '没有节点时不挂这句（页面已经写了「没有节点」）');

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('dedupe note: all checks passed');
"""


class TestDedupeNote(unittest.TestCase):
    """item 159 补充：出口 IP 全缺时，「按出口 IP 合并」开关旁说明不生效。"""

    def _index(self):
        return panel_source()

    def test_toggle_says_merge_will_not_apply_without_ips(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过去重开关说明断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("ipqExportState", "ipqRecoveryText",
                                       "dedupeNoteText"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(funcs + DRIVER_HEAD + DEDUPE_NOTE_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "去重开关说明断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))

    def test_load_nodes_paints_the_note_from_the_receipt(self):
        html = self._index()
        self.assertIn('id="dedupe-note"', html,
                      "「按出口 IP 合并」开关旁要有放说明的位置")
        self.assertIn("dedupeNoteText(d)", html,
                      "loadNodes 要按回执里的 nodes 与 ipq_health 更新这句说明")

class TestGlobeWiring(unittest.TestCase):
    """节点地球仪（item 166）的接线门禁：删掉接线必须红。

    浏览器冒烟 `tools/globe-smoke.cjs` 要 playwright-core + Chrome，进不了 CI；
    这里只钉「面板能不能加载地球仪、后端有没有给坐标」这几处接线，任何一处被
    顺手改掉（换回旧 app.css?v=1、删掉挂载 section、删掉 script 标签、后端不再
    回 geo）都在 CI 里直接红，不用等到人在浏览器里发现概览是空的。
    """

    def setUp(self):
        self.html = panel_source()
        with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as fh:
            self.shell = fh.read()
        with open(os.path.join(ROOT, "static", "globe.js"), encoding="utf-8") as fh:
            self.globe = fh.read()

    def test_index_html_mounts_globe(self):
        for needle in ('id="globe"', '<canvas aria-label="拖动旋转地球'):
            self.assertIn(needle, self.html, "概览缺少地球仪接线：%s" % needle)
        for src in ('/static/land.js', '/static/globe.js'):
            self.assertRegex(self.shell, r'<script\s+defer\s+src="%s"></script>' % re.escape(src),
                             "地球仪脚本要以 classic + defer 保留：%s" % src)
        self.assertIn('<script type="module" src="/static/js/main.js"></script>', self.shell)
        self.assertLess(self.shell.index('/static/js/main.js'), self.shell.index('/static/land.js'),
                        "模块入口要先执行，地球仪脚本才有 DOM")
        # 地球仪用的控件 id 必须都在页面上，否则 globe.js 取到 null 后整段不再执行
        for ctrl in ("orbit-count", "orbit-node", "orbit-port", "orbit-route",
                     "orbit-play", "orbit-phase", "orbit-origin", "orbit-place",
                     "orbit-note"):
            self.assertIn('id="%s"' % ctrl, self.html, "缺少地球仪控件 #%s" % ctrl)

    def test_globe_js_exposes_entry_and_matches_ids(self):
        self.assertIn("window.nodeGlobe", self.globe, "globe.js 没有向页面暴露 nodeGlobe")
        for ctrl in ("orbit-count", "orbit-node", "orbit-port", "orbit-route",
                     "orbit-play", "orbit-phase", "orbit-origin", "orbit-place",
                     "orbit-note"):
            self.assertIn("'%s'" % ctrl.split("-", 1)[1], self.globe,
                          "globe.js 没有用到控件 %s（id 约定是 orbit-<名字>）" % ctrl)
        self.assertIn("landDots", self.globe, "globe.js 不再读 landDots（陆地点阵）")

    def test_backend_gives_geo(self):
        # 节点行现在由 domain 派生（item 229）：`mihomo_mgr.nodes_view` 只喂数据，
        # 行本身的键在 `mihomo_pool/domain/views.py:node_row`。两处拼起来才是这条
        # 断言的完整对象——判据与文案不变，只是跟着代码搬家。
        src = "".join(
            open(os.path.join(ROOT, rel), encoding="utf-8").read()
            for rel in ("mihomo_mgr.py", os.path.join("mihomo_pool", "domain", "views.py")))
        self.assertIn('"geo": geo', src, "节点视图不再回 geo，地球仪拿不到坐标")
        self.assertIn('"geo_source": geo_source', src, "节点视图不再回 geo_source")
        self.assertIn("def node_geo(", src, "node_geo 被删了")

    def test_globe_assets_parse(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过地球仪脚本语法检查")
        for rel in ("static/globe.js", "static/land.js", "tools/globe-smoke.cjs"):
            proc = subprocess.run([node, "--check", os.path.join(ROOT, rel)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, "%s 语法错误：\n%s" % (rel, proc.stderr[:800]))


# ── item 209：来源页/导入页的 cron 定时刷新、下次执行与刷新回执 ───────────────
SOURCE_CRON_DRIVER = DRIVER_HEAD + r"""
const set = {id:'clash', name:'clash', url:'https://sub.example/x',
  cron:'*/5 * * * *', next_run_at:'2026-12-17 12:05:00',
  last_attempt_at:'2026-12-17 12:00:00', last_status:'ok', last_error:'',
  last_diff:{added_count:2, removed_count:1, unchanged_count:5,
             analysis:{requested:2, analyzed:1, failed:1}}};
const html = sourceCronCell(set);
check(html.includes('id="cron-clash"'), '来源行有 cron 输入框 → ' + html.slice(0,200));
check(html.includes('value="*/5 * * * *"'), '输入框回显当前 cron');
check(html.includes('data-act="src-cron-save"') && html.includes('data-act="src-cron-clear"'),
      '有保存与清空按钮');
check(html.includes('下次 2026-12-17 12:05:00'), '展示下次执行时间');
check(html.includes('上次尝试 2026-12-17 12:00:00'), '展示上次尝试时间');
check(html.includes('成功'), '展示上次结果');
check(html.includes('新增 2 / 删除 1 / 未变 5'), '展示刷新 diff 数量');
check(html.includes('分析 1/2 失败 1'), '展示分析触发/失败摘要');

const empty = sourceCronCell({id:'a', name:'a', url:'https://sub.example/a',
  cron:'', next_run_at:null, last_attempt_at:null, last_status:'never',
  last_error:'', last_diff:null});
check(empty.includes('未设置') && empty.includes('未运行') && empty.includes('未设置定时'),
      '空 cron/未运行照实写，不编假时刻 → ' + empty);
check(!/0 秒|1970|刚刚/.test(empty), '空值不写 0 秒/1970/刚刚');
check(!empty.includes('下次执行时间未知'), '未设置 cron 时不说「未知」，直接说未设置');

const failed = sourceCronCell({id:'b', name:'b', url:'https://sub.example/b',
  cron:'0 * * * *', next_run_at:null, last_attempt_at:null,
  last_status:'failed', last_error:'连接超时', last_diff:null});
check(failed.includes('下次执行时间未知'), '有 cron 但无 next_run 时诚实说未知 → ' + failed);
check(failed.includes('失败') && failed.includes('连接超时'), '失败原因可读显示');
check(!/0 秒|1970/.test(failed), '失败态不编时间');

const local = sourceCronCell({id:'local', name:'本地', url:''});
check(local.includes('—') && !local.includes('src-cron-save'),
      '本地来源不支持定时，显示「—」不给保存按钮 → ' + local);

const running = sourceCronCell({id:'c', name:'c', url:'https://x/c',
  cron:'* * * * *', next_run_at:'2026-12-17 12:01:00', last_status:'running',
  last_attempt_at:null, last_error:'', last_diff:null});
check(running.includes('进行中'), '进行中状态可读');
"""

SOURCE_CRON_WIRE_DRIVER = r"""
const assert = require('node:assert/strict');
let E = {};
function document_get(id){ return E[id] || null; }
const document = {getElementById: document_get};
let toastMsg = '', toastBad = false;
function toast(m, b){ toastMsg = String(m); toastBad = !!b; }
let loads = 0;
function loadSources(){ loads += 1; }
let calls = [], mode = 'ok';
async function api(path, opt){
  const body = JSON.parse(opt.body);
  calls.push({path, body});
  if (mode === 'throw') throw new Error('cron 表达式无效：分钟字段超出范围 0-59：61');
  if (mode === 'warn') return {ok:true, cron:body.cron, next_run:null, saved:false,
    write:{file:'sources.json', reason:'OSError: 只读',
           consequence:'只在内存里生效：重启后会退回上一份', age_s:1}};
  if (body.cron === '') return {ok:true, cron:'', next_run:null, next_run_at:null,
    saved:true, write:null};
  return {ok:true, cron:body.cron, next_run:1797141000,
    next_run_at:'2026-12-17 12:05:00', saved:true, write:null};
}
(async () => {
  E['cron-clash'] = {value: '*/5 * * * *'};
  await saveSourceCron('clash');
  assert.equal(calls[0].path, '/api/v1/sources/cron');
  assert.deepEqual(calls[0].body, {id:'clash', cron:'*/5 * * * *'});
  assert(toastMsg.includes('已保存定时') && toastMsg.includes('下次执行 2026-12-17 12:05:00'),
         '保存成功 toast 展示 cron 与下次执行 → ' + toastMsg);
  assert.equal(toastBad, false);
  assert.equal(loads, 1, '保存成功后重拉来源列表');

  // 非法 cron：可读错误、标红、不重画成已保存
  mode = 'throw';
  await saveSourceCron('clash');
  assert(toastMsg.includes('超出范围') && toastBad === true,
         '非法 cron 显示可读错误并标红 → ' + toastMsg);
  assert(!toastMsg.includes('已保存定时'), '失败不许说已保存 → ' + toastMsg);
  assert.equal(loads, 1, '保存失败不刷新成已保存状态');

  // 写盘失败：saved:false 也当失败处理，带后果说明并重拉服务端状态
  mode = 'warn';
  await saveSourceCron('clash');
  assert(toastMsg.includes('没写进盘') && toastBad === true,
         '写盘失败要说清并在内存生效的后果 → ' + toastMsg);
  assert.equal(loads, 2);

  // 清空：空 cron 发出去，toast 说明不再自动刷新
  mode = 'ok';
  await clearSourceCron('clash');
  assert.deepEqual(calls[calls.length - 1].body, {id:'clash', cron:''});
  assert(toastMsg.includes('已清空定时') && toastMsg.includes('不再自动刷新'),
         '清空成功说清不再自动刷新 → ' + toastMsg);
  assert.equal(loads, 3);
  console.log('source cron wire: all checks passed');
})().catch(e => { console.error(e); process.exit(1); });
"""


class TestSourceCronPanel(unittest.TestCase):
    """item 209：来源页 cron 输入/展示/错误与导入表单 cron 接线。"""

    def _index(self):
        return panel_source()

    def test_source_cron_cell_and_wiring(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过来源页 cron 断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name)
                          for name in ("esc", "sourceCronCell"))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(funcs + SOURCE_CRON_DRIVER)
            path = fh.name
        try:
            proc = subprocess.run([node, path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        self.assertEqual(proc.returncode, 0,
                         "来源页 cron 文案断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))
        # 接线：行渲染确实调用 sourceCronCell，点击委托接住保存/清空，导入表单带 cron。
        row = panel_function(html, "sourceRowHtml")
        self.assertIn("sourceCronCell(s)", row, "来源行必须渲染定时刷新格")
        self.assertIn("act==='src-cron-save'", html)
        self.assertIn("act==='src-cron-clear'", html)
        self.assertIn("saveSourceCron(b.dataset.id)", html)
        self.assertIn("clearSourceCron(b.dataset.id)", html)
        self.assertIn('id="imp-cron"', html, "导入 URL 表单要有可选 cron 输入")
        imp = panel_function(html, "impUrl")
        self.assertIn("body.cron", imp, "导入 URL 时把 cron 一起发给服务端")
        self.assertIn("/api/v1/sources/cron", panel_function(html, "saveSourceCron"))
        self.assertIn("/api/v1/sources/cron", panel_function(html, "clearSourceCron"))
        refresh = panel_function(html, "refreshSources")
        self.assertIn("firstOk.diff", refresh, "刷新回执要展示 diff/分析摘要")
        self.assertIn("added_count", refresh)

    def test_save_and_clear_cron_wire_errors_and_receipts(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过来源页 cron 保存/错误断言")
        html = self._index()
        funcs = "\n".join(panel_function(html, name) for name in (
            "esc", "writeReceiptProblems", "writeReceiptText", "writeReceiptBad",
            "actionToastText", "actionToastBad", "saveSourceCron", "clearSourceCron"))
        script = funcs + SOURCE_CRON_WIRE_DRIVER
        proc = subprocess.run([node, "-"], input=script, text=True,
                              capture_output=True)
        self.assertEqual(proc.returncode, 0,
                         "来源页 cron 保存/错误断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))


NODE_TEST_UX_DRIVER = DRIVER_HEAD + r"""
const mkRow = (name, extra) => Object.assign({
  name, names:[name], aliases:1, delay_ms:null, availability:'untested',
  tested:false, disabled:false, available:false
}, extra || {});
const rows = [
  mkRow('slow', {delay_ms:400, availability:'ok', available:true, tested:true}),
  mkRow('dead', {delay_ms:null, availability:'timeout', tested:true}),
  mkRow('fast', {delay_ms:100, availability:'ok', available:true, tested:true}),
  mkRow('untested'),
  mkRow('off', {delay_ms:80, availability:'disabled', disabled:true}),
];
// 默认排序：有数值按延迟升序 → 未测/在测（原顺序）→ 超时/失败末尾；禁用行不抢成功组。
const ord0 = orderNodeRows(rows, {}).map(nodeRowKey);
check(JSON.stringify(ord0.slice(0,2)) === JSON.stringify(['n:fast','n:slow']),
      '有数值延迟按延迟升序在前 → ' + ord0.join(','));
check(ord0[ord0.length-1] === 'n:dead', '超时/失败排末尾 → ' + ord0.join(','));
check(ord0.indexOf('n:off') < ord0.indexOf('n:dead'), '禁用行不占成功组，也不被当失败编造');

// 在测/排队：按队列顺序保持在中段；单节点重排同样套规则。
const state = {};
state['n:slow'] = {status:'testing', queue:0};
state['n:fast'] = {status:'queued', queue:1};
state['n:dead'] = {status:'fail', error:'测速超时', queue:2};
const ord1 = orderNodeRows(rows, state).map(nodeRowKey);
check(ord1[0] === 'n:slow' && ord1[1] === 'n:fast',
      '未测/在测按队列顺序（testing/queued 不按旧延迟抢前）→ ' + ord1.join(','));
check(ord1[ord1.length-1] === 'n:dead', '失败行仍排末尾 → ' + ord1.join(','));

// 结果判定：合并行按组内最优数值；链式失败排失败并保留原因；不把超时写成成功。
const merged = nodeTestOutcome(['a','b'], {delays:{a:120, b:'x'}, chains:{}});
check(merged.status === 'success' && merged.delay_ms === 120
      && merged.measured.length === 1 && merged.measured[0] === 'a',
      '合并行按组内最优数值 120ms，measured 只记有数值的 → ' + JSON.stringify(merged));
const mergedDead = nodeTestOutcome(['a','b'], {delays:{a:'x', b:'x'}, chains:{}});
check(mergedDead.status === 'fail', '全超时是失败不是成功');
const chainFail = nodeTestOutcome(['a','b'], {delays:{a:120},
  chains:{a:{status:'fail', error:'内核路径不是配置的链'}}});
check(chainFail.status === 'fail' && chainFail.chain && chainFail.error.includes('内核路径'),
      '链式失败排失败并保留原因 → ' + JSON.stringify(chainFail));
const missing = nodeTestOutcome(['a'], {});
check(missing.status === 'fail' && missing.error.includes('超时'),
      '缺 delays 字段不能编成成功');

// 加载态/序号/禁用行：spinner + 文案；禁用行不显示加载图标/不显示旧数字。
const testingCell = nodeDelayCellHtml(rows[0], {status:'testing'}, 500);
check(testingCell.includes('spinner') && testingCell.includes('测速中') && !testingCell.includes('400ms'),
      '在测行显示 spinner + 测速中 且不显示旧延迟 → ' + testingCell);
const queuedCell = nodeDelayCellHtml(rows[0], {status:'queued'}, 500);
check(queuedCell.includes('待测') && !queuedCell.includes('400ms'), '排队行显示待测不冒充旧延迟');
const okCell = nodeDelayCellHtml(rows[0], {status:'success', delay_ms:120, chain:false}, 500);
check(okCell.includes('120ms') && /d-ok/.test(okCell), '成功行显示新延迟');
const badCell = nodeDelayCellHtml(rows[0], {status:'fail', error:'测速超时', timeout:true}, 500);
check(badCell.includes('超时') && /d-bad/.test(badCell), '失败/超时行标红并带原因 → ' + badCell);
const offCell = nodeDelayCellHtml(rows[4], {status:'testing'}, 500);
check(offCell.includes('已禁用') && !offCell.includes('spinner'),
      '禁用行不显示加载态 → ' + offCell);
check(nodeAvailCellHtml(rows[0], {status:'testing'}, 500).includes('测速中'),
      '状态列在测时也说明测速中');

// 队列：按当前可见行顺序、排除禁用行，合并行按全部真实节点计节点数。
const q = testQueueForRows([
  mkRow('g1', {names:['a','b'], aliases:2}),
  mkRow('off', {disabled:true}),
  mkRow('c'),
]);
check(q.length === 2 && q[0].key === 'g:' + JSON.stringify(['a','b']) && q[0].node_count === 2 && q[1].node_count === 1,
      '队列排除禁用行、合并行记真实节点数 → ' + JSON.stringify(q));

// 进度/摘要：数字来自本次实际会话，不编数；摘要不含「成功」。
const prog = testProgressText({total_rows:4, total_nodes:6, started:2, done:1, running:1, ok:1, fail:0});
check(prog.includes('1/4') && prog.includes('6 个节点') && prog.includes('在测 1')
      && prog.includes('剩余 2'), '进度标明本轮行数/节点数/在测/剩余 → ' + prog);
const sum = testSummaryText({total_rows:4, total_nodes:6, measured_nodes:3, usable_nodes:2, fail:1, fail_nodes:3});
check(sum.includes('测出数值 3') && sum.includes('门限内 2') && sum.includes('超时/失败 3')
      && !sum.includes('成功'), '摘要给测出数值/门限内/超时失败且不说成功 → ' + sum);

// 滚动跟随：只算容器内最近位移；容器外上方/下方才滚，不越界。
check(scrollNearestDelta(100, 500, 40, 84) === -60, '在测行在容器上方 → 向上滚 delta=-60');
check(scrollNearestDelta(100, 500, 480, 524) === 24, '在测行在容器下方 → 向下滚 delta=24');
check(scrollNearestDelta(100, 500, 150, 194) === 0, '已在可视区 → 不滚');

// 设置并行数：合法 1-64，缺失/非法回落 8（不把 0/65 当上限）。
check(testParallelValue({test_parallel:3}) === 3, '合法 test_parallel 直接用');
check(testParallelValue({test_parallel:1}) === 1, 'N=1 原样保留');
for (const bad of [{}, {test_parallel:0}, {test_parallel:65}, {test_parallel:'x'}, {test_parallel:null}]) {
  check(testParallelValue(bad) === 8, '非法/缺失 test_parallel 回落实测默认 8 → ' + JSON.stringify(bad));
}

if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('node test ux: all checks passed');
"""


class TestNodeTestUx(unittest.TestCase):
    """item 221：测速并行设置、队列/实时重排、加载态/序号/动画/滚动跟随。"""

    def _html(self):
        return panel_source()

    def _css(self):
        with open(os.path.join(ROOT, "static", "app.css"), encoding="utf-8") as fh:
            return fh.read()

    def test_settings_and_header_seq(self):
        html = self._html()
        self.assertIn('id="s-par"', html, "设置页要有测速并行数输入")
        self.assertIn("测速全部并发上限", html, "并行数说明要写清测速全部并发上限")
        refresh = panel_function(html, "refresh")
        self.assertIn("$('#s-par').value=x.test_parallel??8", refresh,
                      "刷新设置要回填 test_parallel（缺字段回落 8）")
        save = panel_function(html, "saveSettings")
        self.assertIn("test_parallel:+$('#s-par').value", save, "保存设置要提交 test_parallel")
        head = re.search(r'<tr id="nodes-head">(.*?)</tr>', html, re.S)
        ths = re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), re.S)
        self.assertEqual(["序号", "节点", "延迟", "出口 IP", "地理位置", "状态", "操作"], ths)
        self.assertIn('colspan="7"', html, "初始加载/空行 colspan 同步成 7 列")
        self.assertIn('id="nodes-scroll"', html, "表格滚动容器要有稳定 id")
        self.assertIn('id="nodes-test-status"', html, "测试进度要有落点")
        self.assertIn('id="btn-test-all"', html)
        self.assertIn('id="btn-test-all-home"', html)

    def test_test_all_queue_parallel_and_order(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，测速状态机断言没法验（没验不算通过）。")
        html = self._html()
        funcs = "\n".join(panel_function(html, name) for name in (
            "esc", "nodeNames", "nodeRowKey", "delayCellHtml", "availCell",
            "testReasonShort", "nodeDelayCellHtml", "nodeAvailCellHtml", "nodeTestOutcome",
            "orderNodeRows", "testQueueForRows", "testProgressText",
            "testSummaryText", "scrollNearestDelta", "testParallelValue"))
        script = funcs + NODE_TEST_UX_DRIVER
        proc = subprocess.run([node, "-"], input=script, text=True,
                              capture_output=True)
        self.assertEqual(proc.returncode, 0,
                         "节点测速体验断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))
        self.assertIn("node test ux: all checks passed", proc.stdout)
        # 接线：testAll 真按可见行入队、按 test_parallel 并发、即时反馈并可恢复。
        test_all = panel_function(html, "testAll")
        for needle in ("testQueueForRows(NODE_ROWS)", "testParallelValue(",
                       "run.running<run.limit", "NTEST_ACTIVE", "testProgressText(",
                       "testSummaryText(", "analyze_only:true", "NTEST_FOLLOW=true",
                       "setTestAllButtons(true", "testSummaryText(run)"):
            self.assertIn(needle, test_all, "testAll 缺接线：%s" % needle)
        self.assertIn("测速被其他测速打断", test_all, "冲突失败要给可读原因并恢复")
        # 刷新不冲掉测试态/不闪回：loadNodes 走测试顺序与行级渲染，不整表 innerHTML 重写。
        load_nodes = panel_function(html, "loadNodes")
        self.assertIn("applyNodeRowOrder(rows)", load_nodes)
        self.assertIn("renderNodesTable(rows, d, {animate:false})", load_nodes)
        self.assertNotIn("$('#nodes-body').innerHTML=", load_nodes,
                         "loadNodes 不许整表 innerHTML 重绘（会闪屏/重启 spinner）")

    def test_single_node_reorder_and_refresh_keeps_order(self):
        html = self._html()
        run = panel_function(html, "runNodeTest")
        for needle in ("nodeTestOutcome(list, d)", "NTEST_STATE[key]",
                       "NODE_TEST_FINAL_KEYS", "renderNodeTestView({animate:true,followKey:key})",
                       "NTEST_SINGLE_ACTIVE", "loadNodes()"):
            self.assertIn(needle, run, "runNodeTest 缺接线：%s" % needle)
        self.assertIn("/api/v1/nodes/test", run)
        self.assertIn("nodes", run)
        self.assertIn("node", run)
        render = panel_function(html, "renderNodeTestView")
        self.assertIn("applyNodeRowOrder(rows)", render)
        self.assertIn("followNodeRow", render)
        # 用户之后点列头排序可显式改变排序：清掉测试顺序锁
        set_sort = panel_function(html, "setSort")
        self.assertIn("NODE_TEST_ORDER_LOCK=false", set_sort)
        self.assertIn("NODE_TEST_FINAL_KEYS=null", set_sort)

    def test_animation_hooks_and_reduced_motion(self):
        css = self._css()
        for needle in (".spinner{", "@keyframes node-spin", ".nt-enter",
                       "tr.node-row{transition", "@media (prefers-reduced-motion: reduce)",
                       "animation:none"):
            self.assertIn(needle, css, "动画/减弱动效样式缺：%s" % needle)
        html = self._html()
        table = panel_function(html, "renderNodesTable")
        for needle in ("getBoundingClientRect", "translateY(", "nt-move",
                       "updateNodeRowDom", "appendChild(node)", "nodeRowFullCells("):
            self.assertIn(needle, table, "行级 FLIP/增量渲染缺：%s" % needle)
        self.assertNotIn("innerHTML=rows", table, "不得整表重绘")
        self.assertIn("colspan=\"6\"", table, "别名展开行 colspan=6（加序号列共 7 列）")
        self.assertIn("colspan=\"7\"", table, "空/错误行 colspan=7")

    def test_scroll_follow_only_container_and_pauses(self):
        html = self._html()
        follow = panel_function(html, "followNodeRow")
        for needle in ("#nodes-scroll", "scrollNearestDelta", "NODE_TEST_PROG_SCROLL",
                       "NODE_TEST_SCROLL_LAST", "box.scrollTop"):
            self.assertIn(needle, follow, "滚动跟随缺容器内实现：%s" % needle)
        scroll = panel_function(html, "onNodesScroll")
        self.assertIn("setNodeTestFollow(false)", scroll,
                      "用户手动滚动后要暂停自动跟随直到下次测速")
        setter = panel_function(html, "setNodeTestFollow")
        self.assertIn("NTEST_FOLLOW=!!v", setter, "暂停自动跟随要写回 NTEST_FOLLOW")

    def test_finished_state_releases_after_successful_refresh(self):
        html = self._html()
        helper = panel_function(html, "releaseFinishedNodeTestState")
        self.assertIn("delete NTEST_STATE", helper,
                      "完成后释放已完成会话覆盖")
        self.assertIn("testing", helper)
        self.assertIn("queued", helper,
                      "进行中/排队状态不能被刷新清掉")
        run = panel_function(html, "runNodeTest")
        self.assertIn("releaseFinishedNodeTestState", run,
                      "单节点测速完成后按成功刷新释放覆盖")
        self.assertIn("loadNodes().then", run,
                      "清理必须挂在 /api/v1/nodes 取数成功之后")
        self.assertIn("NODE_TEST_ORDER_LOCK=true", run,
                      "单节点完成后保留最终顺序锁")
        self.assertIn("NODE_TEST_FINAL_KEYS", run)
        test_all = panel_function(html, "testAll")
        self.assertIn("releaseFinishedNodeTestState", test_all,
                      "测速全部完成后也要按成功刷新释放覆盖")
        self.assertIn("loadNodes().then", test_all)
        self.assertIn("NODE_TEST_ORDER_LOCK=true", test_all)
        # analyze_only 异步链路仍先分析再刷新；释放逻辑不是抢在取数之前执行。
        self.assertIn("analyze_only:true", test_all)
        load_nodes = panel_function(html, "loadNodes")
        self.assertNotIn("delete NTEST_STATE", load_nodes,
                         "loadNodes 自己不清测试态（进行中刷新不冲）")
        self.assertIn("releaseFinishedNodeTestState", load_nodes)
        self.assertIn("!NTEST_ACTIVE&&!NTEST_SINGLE_ACTIVE", load_nodes,
                      "进行中测速时 loadNodes 不得释放会话状态")


NODE_TEST_TOAST_DRIVER = r"""
const rt = await import('./tools/panel-runtime.mjs');
const doc = rt.makeDocument();
let response = null;
const requests = [];
const fakeFetch = async (path, opt) => {
  if (String(path).startsWith('/api/v1/nodes/test')) {
    requests.push(JSON.parse((opt && opt.body) || '{}'));
    return rt.resp(response);
  }
  if (path === '/api/v1/status') return rt.resp({ ok: true, status: rt.baseStatus() });
  if (path === '/api/v1/settings') return rt.resp({ ok: true, settings: Object.assign(rt.baseSettings(), { country_threshold_ms: '1000' }) });
  if (String(path).startsWith('/api/v1/nodes?')) return rt.resp({
    ok: true, node_count: 0, nodes: [], delays_age_s: null, ip_ttl_s: null, ipq_ttl_s: null,
  });
  if (String(path).startsWith('/api/v1/sources')) return rt.resp({ ok: true, sources: [] });
  if (String(path).startsWith('/api/v1/portentries')) return rt.resp({
    ok: true, entries: [], range: { first: 22000, last: 22999 }, zones: [], zone_enabled: false,
  });
  if (path === '/api/v1/local') return rt.resp({ ok: true, local: { public_ip: '1.2.3.4' } });
  return rt.resp({ ok: true });
};
rt.installRuntime({ document: doc.document, store: {}, fetch: fakeFetch });
const main = await import('./static/js/main.js');
const nodes = await import('./static/js/nodes.js');
main.initStatic();
const toastState = () => ({
  text: doc.el('#toast').textContent,
  bad: doc.el('#toast').style.borderColor === 'var(--danger)',
});
const run = async (names, payload) => {
  response = payload;
  await nodes.runNodeTest(names, null);
  await rt.flush();
  return toastState();
};
const problems = [];
function check(ok, msg) { if (ok) console.log('ok   ' + msg); else problems.push(msg); }
const aliases = [
  'HK-Tsing Yi-285532-blib', 'HK-Tsing Yi-285532-blge', 'HK-Tsing Yi-285532-blgc',
  'HK-Tsing Yi-285532-blil', 'HK-Tsing Yi-285532-blgu',
];
const merged = await run(aliases, { ok: true, delays: {
  [aliases[0]]: 853, [aliases[1]]: 299, [aliases[2]]: 285, [aliases[3]]: 287, [aliases[4]]: 409,
}, chains: {} });
check(merged.text === '测速完成：HK-Tsing Yi-285532-blgc 285ms',
      '合并行 toast 取最佳别名与最佳延迟 → ' + JSON.stringify(merged));
check(!merged.text.includes('853') && !merged.text.includes('blib'),
      '合并行 toast 不取首个别名/853ms → ' + merged.text);
check(merged.bad === false, '合并行成功 toast 非错误态');
check(requests[requests.length - 1].nodes && requests[requests.length - 1].nodes.length === 5,
      '合并行请求仍发 5 个别名');
const partial = await run(['a', 'b', 'c'], { ok: true, delays: { a: 'x', b: 285, c: 'x' }, chains: {} });
check(partial.text === '测速完成：b 285ms' && partial.bad === false,
      '部分结果只取有数值的最佳别名 → ' + JSON.stringify(partial));
const dead = await run(['a', 'b'], { ok: true, delays: { a: 'x', b: 'x' }, chains: {} });
check(dead.text === '测速完成，但没有测出延迟' && dead.bad === true,
      '合并行全超时明确没测出延迟 → ' + JSON.stringify(dead));
const fail = await run(['a', 'b'], { ok: true, delays: { a: 120, b: 100 },
  chains: { a: { status: 'fail', error: '内核路径不是配置的链' } } });
check(fail.text === '链式失败（a）：内核路径不是配置的链' && fail.bad === true,
      '合并行链式失败保留原因 → ' + JSON.stringify(fail));
const chain = await run(['a', 'b'], { ok: true, delays: { a: 120, b: 90 },
  chains: { b: { status: 'ok', path: ['b', 'c'], path_source: 'kernel' } } });
check(chain.text === '链式测速完成：b 90ms（路径 b ← c，来源 kernel）' && chain.bad === false,
      '合并行链式成功取最佳并带路径来源 → ' + JSON.stringify(chain));
const chainNonFast = await run(['a', 'b'], { ok: true, delays: { a: 85, b: 90 },
  chains: { b: { status: 'ok', path: ['b', 'c'], path_source: 'kernel' } } });
check(chainNonFast.text === '测速完成：a 85ms' && chainNonFast.bad === false,
      '链式 ok 在非最快别名时走普通最佳 toast，不拼错路径 → ' + JSON.stringify(chainNonFast));
const chainDisabled = await run(['a', 'b'], { ok: true, delays: { a: 120, b: 100 },
  chains: { a: { status: 'disabled' } } });
check(chainDisabled.text === '链式失败（a）：链式测速失败' && chainDisabled.bad === true,
      '合并行链式 disabled 走链式失败分支 → ' + JSON.stringify(chainDisabled));
const single = await run(['solo'], { ok: true, delays: { solo: 637 }, chains: {} });
check(single.text === '测速完成：solo 637ms' && single.bad === false,
      '单节点普通 toast 原行为保留 → ' + JSON.stringify(single));
const singleChain = await run(['solo'], { ok: true, delays: { solo: 156 },
  chains: { solo: { status: 'ok', path: ['solo', 'via'], path_source: 'kernel' } } });
check(singleChain.text === '链式测速完成：solo 156ms（路径 solo ← via，来源 kernel）'
      && singleChain.bad === false,
      '单节点链式 toast 原行为保留 → ' + JSON.stringify(singleChain));
const singleDead = await run(['solo'], { ok: true, delays: { solo: 'x' }, chains: {} });
check(singleDead.text === '测速完成，但没有测出延迟' && singleDead.bad === true,
      '单节点超时 toast 原行为保留 → ' + JSON.stringify(singleDead));
if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('merged node test toast: all checks passed');
process.exit(0);
"""


class TestMergedNodeTestToast(unittest.TestCase):
    """item 244：合并行单节点测速 toast 与 nodeTestOutcome 最佳结果一致。"""

    def test_merged_row_toast_uses_node_test_outcome_best(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，合并行测速 toast 没法验（没验不算通过）。")
        proc = subprocess.run([node, "--input-type=module", "-"], input=NODE_TEST_TOAST_DRIVER,
                              text=True, capture_output=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0,
                         "合并行测速 toast 断言失败：\n%s\n%s"
                         % (proc.stdout[-2500:], proc.stderr[-2500:]))
        self.assertIn("merged node test toast: all checks passed", proc.stdout)


THEME_MEDIA_DRIVER = r"""
const rt = await import('./tools/panel-runtime.mjs');
const doc = rt.makeDocument();
const store = {};
const attrs = { 'data-scheme-pref': 'auto' };
doc.document.documentElement.getAttribute = k => attrs[k] || '';
doc.document.documentElement.setAttribute = (k, v) => { attrs[k] = String(v); };
let dark = true;
let listener = null;
const queries = [];
const fakeMatchMedia = q => {
  queries.push(q);
  return {
    get matches() { return dark; },
    addEventListener(type, fn) { if (type === 'change') listener = fn; },
  };
};
rt.installRuntime({
  document: doc.document, store,
  fetch: async () => { throw new Error('unexpected fetch'); },
  matchMedia: fakeMatchMedia,
});
const main = await import('./static/js/main.js');
main.initStatic();
const problems = [];
function check(ok, msg) { if (ok) console.log('ok   ' + msg); else problems.push(msg); }
check(queries.length === 1 && queries[0] === '(prefers-color-scheme: dark)',
      'bindThemeMedia 订阅系统深色媒体查询 → ' + JSON.stringify(queries));
check(typeof listener === 'function', 'change 事件监听已注册');
if (listener) {
  dark = true; attrs['data-scheme-pref'] = 'auto'; listener();
  check(attrs['data-scheme'] === 'dark' && store.mpool_scheme === 'auto',
        'auto 跟随系统事件应用深色 → ' + JSON.stringify({ attrs, store }));
  dark = false; attrs['data-scheme-pref'] = 'auto'; listener();
  check(attrs['data-scheme'] === 'light' && store.mpool_scheme === 'auto',
        'auto 跟随系统事件应用亮色 → ' + JSON.stringify({ attrs, store }));
  dark = false; attrs['data-scheme-pref'] = 'dark'; attrs['data-scheme'] = 'dark'; listener();
  check(attrs['data-scheme'] === 'dark', '显式偏好不被系统变化覆盖 → ' + JSON.stringify(attrs));
}
if (problems.length) {
  for (const p of problems) console.error('FAIL ' + p);
  process.exit(1);
}
console.log('theme media listener: all checks passed');
process.exit(0);
"""


class TestThemeMediaListener(unittest.TestCase):
    """MINOR-2：bindThemeMedia 的系统主题变化监听在测试 runtime 中可触发并生效。"""

    def test_theme_media_change_is_wired_and_honors_manual_pref(self):
        node = shutil.which("node")
        if not node:
            self.fail("没有 node，主题媒体监听没法验（没验不算通过）。")
        proc = subprocess.run([node, "--input-type=module", "-"], input=THEME_MEDIA_DRIVER,
                              text=True, capture_output=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0,
                         "主题媒体监听断言失败：\n%s\n%s"
                         % (proc.stdout[-2000:], proc.stderr[-2000:]))
        self.assertIn("theme media listener: all checks passed", proc.stdout)
