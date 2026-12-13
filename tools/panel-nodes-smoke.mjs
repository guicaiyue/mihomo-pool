#!/usr/bin/env node
/* panel-nodes-smoke — 没有浏览器时验节点页渲染。
 *
 * 用最小 DOM 跑 index.html 里的面板脚本，喂一份假 /api/v1/nodes 数据，
 * 断言：列头（出口 IP / 关键词 / 可用，且不再有「门限」）、合并行的「别名 N」、
 * 关掉合并走 dedupe=0、勾选合并行会勾上全部真实节点名。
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
  delays_age_s: 180,
  ip_ttl_s: 21600,
  ipq_ttl_s: 172800,
  nodes: [
    { name: 'fast', names: ['fast', 'slow'], aliases: 2, type: 'ss', delay_ms: 100,
      tested: true, quality: { score: 90, kind: '住宅' }, disabled: false,
      source: 'clash', sources: ['clash'], match: true, ip: '1.2.3.4',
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

context.__fixture = fixture;
vm.runInContext('STATUS={settings:{max_ms:500,keywords:""}}; ' +
  'api=async function(path){__apiPath=path;return __fixture};', context);
context.__apiPath = '';
el('#kw').value = '';
el('#dedupe').checked = true;
el('#only-ok').checked = false;
el('#src-filter').value = '';

await vm.runInContext('loadNodes()', context);

assert.strictEqual(context.__apiPath, '/api/v1/nodes?dedupe=1');
const body = el('#nodes-body').innerHTML;
for (const needle of ['别名 2', 'fast', 'slow', '1.2.3.4', 'NL · Amsterdam',
  '家宽', '可用', '未测', 'colspan="10"']) {
  assert(body.includes(needle), 'missing ' + needle + ' in rendered rows');
}
// 只查**可见文字**：title 里解释「超过门限」是正常的，以前这条按整段 HTML 比，
// 一行 title 就会把它骗红（真正的错是列名/徽标写着「门限」，见下一条 header 断言）。
const visibleBody = body.replace(/<[^>]*>/g, ' ');
assert(!visibleBody.includes('门限'), '门限 leaked into node rows: ' + visibleBody.slice(0, 300));
const heads = ths.filter(t => t.dataset.k).map(t => t.textContent);
assert.deepStrictEqual(heads,
  ['节点', '类型', '延迟', '出口 IP', '地理位置', '标签', '纯度', '关键词', '可用']);
assert(!heads.includes('门限'), '门限 header still present');
assert.strictEqual(el('#nodes-count').textContent, '共 2 行 · 3 个节点');

// 这一页的每个数都要说清是哪一刻的：延迟（页头）、出口 IP 与纯度（逐行 title）。
const ageLine = el('#nodes-age').textContent;
assert(ageLine.includes('延迟按 3 分钟前那次测速'), 'missing delay age in header: ' + ageLine);
assert(ageLine.includes('出口 IP 最旧 1 小时前测得'), 'missing ip age in header: ' + ageLine);
assert(ageLine.includes('纯度最旧 2 小时前查的'), 'missing quality age in header: ' + ageLine);
assert(body.includes('出口 IP 于 1 小时前测得'), 'ip cell lost its measured-at title');
assert(body.includes('这条 IP 的情报是 2 小时前查的'), 'quality cell lost its intel age');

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
assert.strictEqual(context.__apiPath, '/api/v1/nodes?dedupe=0');

// 勾选合并行 = 勾上两个真实节点名
vm.runInContext('toggleSel({dataset:{i:0},checked:true,closest:()=>({classList:{toggle(){}}})})', context);
const selected = [...vm.runInContext('SELECTED', context)];

assert.deepStrictEqual(selected.sort(), ['fast', 'slow']);
console.log('panel-nodes-smoke: OK · ' + heads.join(' / '));
console.log('  合并行 2 别名 · 勾选真实名 ' + selected.join(',') + ' · dedupe=0/1 都验过');
// 行数也印出来：门禁读这行，脚本被掏空成一句 OK 时这里会是空的。
console.log('  ' + el('#nodes-count').textContent);