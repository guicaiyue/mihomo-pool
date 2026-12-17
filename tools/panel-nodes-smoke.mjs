#!/usr/bin/env node
/* panel-nodes-smoke — 没有浏览器时验节点页渲染。
 *
 * 用最小 DOM 跑 index.html 里的面板脚本，喂一份假 /api/v1/nodes 与 /api/v1/sources 数据，
 * 断言：精简后的列头（节点 / 延迟 / 出口 IP / 地理位置 / 状态，操作列无 data-k）、
 * 合并行的「别名 N」、经纬度与「未定位」、节点数与来源页「进配置」合计同源一致、
 * 关掉合并走 dedupe=0，以及首次/失败/空/缺字段时不写错数或 0。
 *
 *   node tools/panel-nodes-smoke.mjs
 * 退出码 1 = 渲染断言失败。它在 gate 里（`tests/test_panel_js.py` 的
 * `TestPanelSmokeScripts` 以子进程真跑它），所以改面板把它跑红就合不进去；也能单独跑。
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import assert from 'node:assert';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const html = readFileSync(resolve(ROOT, 'index.html'), 'utf8');
const blocks = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const code = blocks[blocks.length - 1];

function makeEl(id) {
  return {
    id, value: '', checked: false, disabled: false, textContent: '', innerHTML: '',
    dataset: {}, options: [], selectedOptions: [], style: {},
    classList: { add() {}, remove() {}, toggle() { return false; }, contains() { return false; } },
    addEventListener() {}, appendChild() {}, remove() {}, scrollIntoView() {}, click() {},
    closest() { return { classList: { toggle() {} } }; },
  };
}
const els = {};
const el = sel => (els[sel] = els[sel] || makeEl(sel));

const ths = [...html.matchAll(/<th([^>]*)>/g)].map(m => {
  const k = /data-k="([^"]+)"/.exec(m[1]);
  return { dataset: k ? { k: k[1] } : {}, textContent: '' };
});

const document = {
  querySelector: sel => el(sel),
  querySelectorAll: sel => (sel === '#nodes-head th' ? ths : []),
  getElementById: id => el('#' + id),
  documentElement: Object.assign(makeEl('html'), {
    getAttribute() { return 'auto'; }, setAttribute() {},
  }),
  addEventListener() {}, createElement: () => makeEl('created'), body: makeEl('body'),
};
const context = {
  document,
  window: {},
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  location: { search: '', pathname: '/', hash: '' },
  history: { replaceState() {} },
  fetch: async () => { throw new Error('unexpected fetch'); },
  setTimeout, clearTimeout, console, URLSearchParams,
};
vm.createContext(context);
vm.runInContext(code, context);

const fixture = {
  ok: true,
  node_count: 3,
  delays_age_s: 180,
  ip_ttl_s: 21600,
  ipq_ttl_s: 172800,
  nodes: [
    { name: 'fast', names: ['fast', 'slow'], aliases: 2, type: 'ss', delay_ms: 100,
      tested: true, quality: { score: 90, kind: '住宅', lat: 52.3676, lon: 4.9041 },
      lat: 52.3676, lon: 4.9041,
      disabled: false, source: 'clash', sources: ['clash'], match: true, ip: '1.2.3.4',
      country: 'NL', city: 'Amsterdam', isp: 'X', as: 'AS1', tags: ['residential'],
      ip_age_s: 3600, quality_age_s: 7200,
      available: true, availability: 'ok' },
    { name: 'noip', names: ['noip'], aliases: 1, type: 'vmess', delay_ms: null,
      tested: false, quality: null, disabled: false, source: 'sub', sources: ['sub'],
      match: false, ip: '', country: '', city: '', isp: '', as: '', tags: [],
      ip_age_s: null, quality_age_s: null,
      available: false, availability: 'untested' },
  ],
};
const sourcesFixture = {
  ok: true,
  sources: [
    { id: 'clash', name: 'clash', enabled: true, file_state: 'ok',
      node_count: 3, merged_count: 3 },
  ],
};
let paths = [];
let sourcesError = null;
let nodesError = null;
context.__fixture = fixture;
context.__sources = sourcesFixture;
context.__setPaths = p => { paths = p; };
context.__getPaths = () => paths;
vm.runInContext(
  'STATUS={settings:{max_ms:500,keywords:""}}; ' +
  'api=async function(path){__getPaths().push(path);' +
  ' if(String(path).indexOf("/api/v1/nodes")===0){if(__nodesError)throw new Error(__nodesError);return __fixture}' +
  ' if(String(path).indexOf("/api/v1/sources")===0){if(__sourcesError)throw new Error(__sourcesError);return __sources}' +
  ' throw new Error("unexpected api "+path)};', context);
context.__sourcesError = null;
context.__nodesError = null;
el('#kw').value = '';
el('#dedupe').checked = true;
el('#only-ok').checked = false;

await vm.runInContext('loadNodes()', context);

assert.strictEqual(paths[0], '/api/v1/nodes?dedupe=1');
assert(paths.includes('/api/v1/sources'), 'loadNodes must fetch /api/v1/sources for the same-source count');
const body = el('#nodes-body').innerHTML;
for (const needle of ['别名 2', 'fast', 'slow', '1.2.3.4', 'NL · Amsterdam',
  '52.3676, 4.9041', '可用', '未测', 'colspan="5"']) {
  assert(body.includes(needle), 'missing ' + needle + ' in rendered rows');
}
// 只查**可见文字**：title 里解释「超过门限」是正常的，以前这条按整段 HTML 比，
// 一行 title 就会把它骗红（真正的错是列名/徽标写着「门限」，见下一条 header 断言）。
const visibleBody = body.replace(/<[^>]*>/g, ' ');
assert(!visibleBody.includes('门限'), '门限 leaked into node rows: ' + visibleBody.slice(0, 300));
const heads = ths.filter(t => t.dataset.k).map(t => t.textContent);
assert.deepStrictEqual(heads, ['节点', '延迟', '出口 IP', '地理位置', '状态']);
assert(!heads.includes('门限'), '门限 header still present');
assert.strictEqual(el('#nodes-count').textContent, '共 2 行 · 3 个节点');

// 这一页的每个数都要说清是哪一刻的：延迟（页头）、出口 IP 与位置情报（逐行 title）。
const ageLine = el('#nodes-age').textContent;
assert(ageLine.includes('延迟按 3 分钟前那次测速'), 'missing delay age in header: ' + ageLine);
assert(ageLine.includes('出口 IP 最旧 1 小时前测得'), 'missing ip age in header: ' + ageLine);
assert(ageLine.includes('位置情报最旧 2 小时前查的'), 'missing location intel age in header: ' + ageLine);
assert(body.includes('出口 IP 于 1 小时前测得'), 'ip cell lost its measured-at title');
assert(body.includes('这条 IP 的情报是 2 小时前查的'), 'geo cell lost its intel age');

// 缺 merged_count：计数写未知，不写 0；来源请求失败：写没取到，不沿用旧数。
context.__sources.sources[0].merged_count = undefined;
await vm.runInContext('loadNodes()', context);
assert.strictEqual(el('#nodes-count').textContent,
  '共 2 行 · 3 个节点 · 来源进配置数未知（来源页没给进配置合计）');
assert(!/ 0 个节点/.test(el('#nodes-count').textContent), '缺字段不许写 0');
context.__sources.sources[0].merged_count = 3;

// 来源合计与运行时不符（生产形态 298 vs 23）：总节点数只认运行时实际数，
// 来源合计只作为差异出现，不许把未进运行时的 298 当成节点数展示。
context.__fixture.node_count = 23;
context.__sources.sources[0].merged_count = 298;
await vm.runInContext('loadNodes()', context);
const mismatchText = el('#nodes-count').textContent;
assert(mismatchText.includes('23 个节点'), 'mismatch must show runtime count: ' + mismatchText);
assert(mismatchText.includes('来源进配置合计 298') && mismatchText.includes('差异 275'),
  'mismatch must show explicit diff: ' + mismatchText);
assert(!/298 个节点/.test(mismatchText), 'ghost 298 must not be shown as node count: ' + mismatchText);
context.__fixture.node_count = 3;
context.__sources.sources[0].merged_count = 3;

context.__sourcesError = '来源挂了';
await vm.runInContext('loadNodes()', context);
assert.strictEqual(el('#nodes-count').textContent,
  '共 2 行 · 3 个节点 · 来源页：节点数没取到：来源挂了');
assert(!/ 0 个节点/.test(el('#nodes-count').textContent), '来源失败不许写 0');
context.__sourcesError = null;

context.__nodesError = '节点接口挂了';
await assert.rejects(() => vm.runInContext('loadNodes()', context));
assert.strictEqual(el('#nodes-count').textContent, '节点数没取到：节点接口挂了');
context.__nodesError = null;

// 空列表：明确说还没有节点，不写 0。
const emptyFixture = Object.assign({}, fixture, { nodes: [], node_count: 0 });
const emptySources = { ok: true, sources: [
  { id: 'clash', name: 'clash', enabled: true, file_state: 'ok', merged_count: 0 },
] };
context.__fixture = emptyFixture;
context.__sources = emptySources;
await vm.runInContext('loadNodes()', context);
assert.strictEqual(el('#nodes-count').textContent, '还没有节点');
assert(el('#nodes-body').innerHTML.includes('没有节点'));
context.__fixture = fixture;
context.__sources = sourcesFixture;

// 延迟格的绿/红只跟服务端的 availability 走：把合并行改成「服务端说超时、数字却很小」
// 再渲染一次。旧写法按 delay_ms<=max 会判成绿色，正是这一轮删掉的第二份判据。
context.__fixture.nodes[0].availability = 'timeout';
context.__fixture.nodes[0].available = false;
context.__fixture.nodes[0].delay_ms = 120;
await vm.runInContext('loadNodes()', context);
const timed = el('#nodes-body').innerHTML;
assert(/<td class="d-bad"[^>]*>120ms<\/td>/.test(timed),
  'delay cell must follow availability, not delay_ms<=max: ' + timed.slice(0, 400));
assert(/超时/.test(timed), 'availability cell still says 超时');
context.__fixture.nodes[0].availability = 'ok';
context.__fixture.nodes[0].available = true;
context.__fixture.nodes[0].delay_ms = 100;
await vm.runInContext('loadNodes()', context);

// 关掉合并 → dedupe=0
el('#dedupe').checked = false;
await vm.runInContext('loadNodes()', context);
assert.strictEqual(paths[paths.length - 2] || paths[0], '/api/v1/nodes?dedupe=0');
assert(paths.includes('/api/v1/nodes?dedupe=0'), 'dedupe=0 request missing');
console.log('panel-nodes-smoke: OK · ' + heads.join(' / '));
console.log('  合并行 2 别名 · 经纬度与来源页计数同源 · dedupe=0/1 都验过');
// 行数也印出来：门禁读这行，脚本被掏空成一句 OK 时这里会是空的。
console.log('  ' + el('#nodes-count').textContent);
