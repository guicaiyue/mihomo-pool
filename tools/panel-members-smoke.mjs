#!/usr/bin/env node
/* panel-members-smoke — 没有浏览器时验端口条目「成员节点（可多选）」的鼠标点选链路。
 *
 * 真 import static/js/main.js（原生 ESM）跑面板模块（共享 panel-runtime 最小 DOM），模拟鼠标点选/取消
 * （触发 #pe-members 的 change 事件委托），断言：
 *   1. 点选后「已选 N 个」与保存请求里的 members 一致（不再只在筛选框回车时更新）；
 *   2. 取消点选后计数与保存集合同步去掉；
 *   3. 编辑条目回填成员与 chain via，再点选/保存仍保留 via；
 *   4. 筛选框回车全选当前结果仍只增不减已有选择；
 *   5. random / sticky / chain(via) 新建与编辑保存请求体都带对成员。
 *
 *   node tools/panel-members-smoke.mjs
 * 退出码 1 = 断言失败。它在 gate 里（`tests/test_panel_js.py` 的
 * `TestPanelSmokeScripts` 以子进程真跑它），所以改坏这条链路合不进去。
 */
import assert from 'node:assert';
import { makeDocument, installRuntime, resp, baseStatus, baseSettings, flush } from './panel-runtime.mjs';

globalThis.__MPOOL_MANUAL_BOOT__ = true;
const { SHELL_HTML } = await import('../static/js/templates.js');
const doc = makeDocument();
const el = doc.el;
const document = doc.document;

let fakeNodes = [];
let fakeEntries = [];
let lastBody = null;
async function fakeFetch(path, opt) {
  if (String(path).startsWith('/api/v1/nodes?dedupe=0') || path === '/api/v1/nodes') {
    return resp({ ok: true, nodes: fakeNodes });
  }
  if (path === '/api/v1/portentries/save') {
    lastBody = JSON.parse(opt.body);
    return resp({ ok: true });
  }
  if (path === '/api/v1/portentries') {
    return resp({ ok: true, entries: fakeEntries, range: { first: 22000, last: 22999 },
      zones: [], zone_enabled: false });
  }
  if (path === '/api/v1/status') return resp({ ok: true, status: baseStatus() });
  if (path === '/api/v1/settings') return resp({ ok: true, settings: baseSettings() });
  if (path === '/api/v1/local') return resp({ ok: true, local: { public_ip: '1.2.3.4' } });
  if (String(path).startsWith('/api/v1/sources')) return resp({ ok: true, sources: [] });
  return resp({ ok: true });
}
installRuntime({ document, store: {}, fetch: fakeFetch });
const main = await import('../static/js/main.js');
const ports = await import('../static/js/ports.js');
const events = await import('../static/js/events.js');
main.initStatic();
events.bindDelegation(document);

// 事件接线必须真在页面上：没有委托 change 监听就是这轮修的缺陷。
const selectTag = (SHELL_HTML.match(/<select[^>]*id="pe-members"[^>]*>/) || [''])[0];
assert(selectTag.includes('id="pe-members"'), '面板缺 #pe-members 多选框');
assert(!/on(?:change|input|click)=/.test(selectTag), '#pe-members 仍有内联事件属性');
assert((document.listeners.change || []).length > 0,
  '#pe-members 缺 change 委托监听：鼠标点选不会同步 PE_SELECTED 与计数');

const NODES = [
  { name: 'A', delay_ms: 80, disabled: false, tags: [] },
  { name: 'B', delay_ms: 120, disabled: false, tags: ['residential'] },
  { name: 'C', delay_ms: 200, disabled: false, tags: ['hosting'] },
];
fakeNodes = NODES;
fakeEntries = [];
await ports.loadPortNodes();

function selectedFromHtml() {
  const out = [];
  for (const m of el('#pe-members').innerHTML.matchAll(/<option value="([^"]+)"([^>]*)>/g)) {
    if (/\sselected(?:\s|>|$)/.test(m[2] + '>')) out.push(m[1]);
  }
  return out;
}
function clickMembers(values) {
  el('#pe-members').selectedOptions = values.map(value => ({ value }));
  document.dispatch('change', { target: el('#pe-members') });
}
function resetForm() {
  ports.resetPortForm();
  el('#pe-filter').value = '';
  el('#pe-mode').value = 'random';
}
async function saveAndBody(port) {
  el('#pe-port').value = String(port);
  lastBody = null;
  await ports.savePortEntry();
  await flush(6);
  return lastBody;
}

// ── 1 新建 random：鼠标点选 A → 计数 1、保存 members=['A'] ──
resetForm();
el('#pe-members').selectedOptions = [];
ports.renderMemberOptions();
assert.strictEqual(el('#pe-members').innerHTML.includes('value="A"'), true, '新建时没渲染出节点 A');
clickMembers(['A']);
assert.strictEqual(el('#pe-selcount').textContent, '已选 1 个',
  '鼠标点选 A 后计数没更新 → ' + el('#pe-selcount').textContent);
let body = await saveAndBody(20101);
assert(body, '保存没发出请求');
assert.deepStrictEqual(Array.from(body.members), ['A'], 'random 新建保存的 members 不对 → ' + JSON.stringify(body.members));
console.log('ok random new members=' + JSON.stringify(body.members));

// ── 2 鼠标再点 B、取消 A：计数与保存集合都跟着变 ──
resetForm();
ports.renderMemberOptions();
clickMembers(['A', 'B']);
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个',
  '点选 A+B 后计数没到 2 → ' + el('#pe-selcount').textContent);
clickMembers(['B']);
assert.strictEqual(el('#pe-selcount').textContent, '已选 1 个',
  '取消 A 后计数没降回 1 → ' + el('#pe-selcount').textContent);
body = await saveAndBody(20102);
assert.deepStrictEqual(Array.from(body.members), ['B'], '取消点选后保存的 members 不对 → ' + JSON.stringify(body.members));
console.log('ok mouse deselect leaves ' + JSON.stringify(body.members));

// ── 3 筛选后点选只改可见行，隐藏的已选成员保留 ──
resetForm();
ports.renderMemberOptions();
clickMembers(['A']);
el('#pe-filter').value = 'B'; // 只匹配 B
ports.renderMemberOptions();
assert.strictEqual(el('#pe-selcount').textContent, '已选 1 个 · 当前筛选 1 个',
  '筛选后计数不对 → ' + el('#pe-selcount').textContent);
clickMembers(['B']); // 筛选状态下鼠标点选 B
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个 · 当前筛选 1 个',
  '筛选下点选 B 后计数不对 → ' + el('#pe-selcount').textContent);
el('#pe-filter').value = '';
ports.renderMemberOptions();
assert.deepStrictEqual(selectedFromHtml().sort(), ['A', 'B'],
  '筛选下点选把隐藏的 A 弄丢了 → ' + JSON.stringify(selectedFromHtml()));
body = await saveAndBody(20103);
assert.deepStrictEqual(Array.from(body.members).sort(), ['A', 'B'],
  '筛选下点选后保存集合不对 → ' + JSON.stringify(body.members));
console.log('ok filter-click keeps hidden selection');

// ── 3b 筛选回车全选当前结果：只增不减已有选择 ──
resetForm();
ports.renderMemberOptions();
clickMembers(['A']);
el('#pe-filter').value = 'B'; // 只匹配 B
ports.renderMemberOptions();
ports.selectVisibleMembers();
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个 · 当前筛选 1 个',
  '筛选回车全选后计数不对 → ' + el('#pe-selcount').textContent);
body = await saveAndBody(20104);
assert.deepStrictEqual(Array.from(body.members).sort(), ['A', 'B'],
  '筛选回车全选当前结果后保存集合不对 → ' + JSON.stringify(body.members));
console.log('ok filter-enter keeps hidden selection');

// ── 4 新建 sticky：鼠标点选并保存账号映射 ──
resetForm();
el('#pe-mode').value = 'sticky';
el('#pe-users').value = 'u1=B';
ports.syncPortForm();
ports.renderMemberOptions();
clickMembers(['B']);
body = await saveAndBody(20105);
assert.deepStrictEqual(Array.from(body.members), ['B'], 'sticky 新建 members 不对 → ' + JSON.stringify(body.members));
assert.deepStrictEqual({...body.users}, { u1: 'B' }, 'sticky 新建 users 不对 → ' + JSON.stringify(body.users));
assert.strictEqual(body.mode, 'sticky');
console.log('ok sticky new');

// ── 5 新建 chain：鼠标点选 + 选 via ──
resetForm();
el('#pe-mode').value = 'chain';
el('#pe-via').value = 'C';
ports.syncPortForm();
ports.renderMemberOptions();
clickMembers(['B']);
body = await saveAndBody(20106);
assert.deepStrictEqual(Array.from(body.members), ['B'], 'chain 新建 members 不对 → ' + JSON.stringify(body.members));
assert.strictEqual(body.via, 'C', 'chain 新建 via 没带上 → ' + body.via);
console.log('ok chain new via=' + body.via);

// ── 6 编辑条目回填：成员与 via 都在，再取消/点选后保存一致 ──
async function editEntry(entry) {
  fakeEntries = [entry];
  await ports.loadPortEntries();
  resetForm();
  el('#pe-filter').value = '';
  ports.editPortEntry(entry.port);
}
const chainEntry = { port: 20107, name: 'chain-old', mode: 'chain', members: ['A', 'B'],
  users: {}, via: 'C', note: '', enabled: true };
await editEntry(chainEntry);
assert.strictEqual(el('#port-form-title').textContent, '编辑端口 20107');
assert.deepStrictEqual(selectedFromHtml(), ['A', 'B'],
  '编辑回填没把成员选中 → ' + JSON.stringify(selectedFromHtml()));
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个',
  '编辑回填后计数不对 → ' + el('#pe-selcount').textContent);
assert.strictEqual(el('#pe-via').value, 'C', '编辑回填丢了 chain via');
// 模拟用户取消 A、改选 C，再保存
clickMembers(['B', 'C']);
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个',
  '编辑时鼠标改选后计数不对 → ' + el('#pe-selcount').textContent);
body = await saveAndBody(20107);
assert.deepStrictEqual(Array.from(body.members).sort(), ['B', 'C'],
  'chain 编辑保存的 members 不对 → ' + JSON.stringify(body.members));
assert.strictEqual(body.via, 'C', 'chain 编辑保存丢了 via → ' + body.via);
console.log('ok chain edit members=' + JSON.stringify(body.members) + ' via=' + body.via);

// 编辑 random：回填 A+B，取消 A 后保存只剩 B
await editEntry({ port: 20108, name: 'random-old', mode: 'random', members: ['A', 'B'],
  users: {}, via: '', note: '', enabled: true });
clickMembers(['B']);
body = await saveAndBody(20108);
assert.deepStrictEqual(Array.from(body.members), ['B'], 'random 编辑取消点选后 members 不对 → ' + JSON.stringify(body.members));
console.log('ok random edit');

// 编辑 sticky：回填 B，点选 A 后保存 A+B 与账号
await editEntry({ port: 20109, name: 'sticky-old', mode: 'sticky', members: ['B'],
  users: { u1: 'B' }, via: '', note: '', enabled: true });
assert.strictEqual(el('#pe-users').value, 'u1=B');
clickMembers(['A', 'B']);
body = await saveAndBody(20109);
assert.deepStrictEqual(Array.from(body.members).sort(), ['A', 'B'],
  'sticky 编辑点选后 members 不对 → ' + JSON.stringify(body.members));
assert.deepStrictEqual({...body.users}, { u1: 'B' }, 'sticky 编辑 users 不对 → ' + JSON.stringify(body.users));
console.log('ok sticky edit');

console.log('panel-members-smoke: OK');
process.exit(0);
