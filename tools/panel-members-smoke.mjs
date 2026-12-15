#!/usr/bin/env node
/* panel-members-smoke — 没有浏览器时验端口条目「成员节点（可多选）」的鼠标点选链路。
 *
 * 用最小 DOM 跑 index.html 里真在跑的面板脚本，模拟鼠标点选/取消（触发
 * #pe-members 的 onchange），断言：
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

const document = {
  querySelector: sel => el(sel),
  querySelectorAll: () => [],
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

// 事件接线必须真在页面上：没有 onchange 监听就是这轮修的缺陷。
const selectTag = (html.match(/<select[^>]*id="pe-members"[^>]*>/) || [''])[0];
const changeHandler = (/onchange="([^"]+)"/.exec(selectTag) || [])[1];
assert(changeHandler, '#pe-members 缺 onchange 监听：鼠标点选不会同步 PE_SELECTED 与计数');

const NODES = [
  { name: 'A', delay_ms: 80, disabled: false, tags: [] },
  { name: 'B', delay_ms: 120, disabled: false, tags: ['residential'] },
  { name: 'C', delay_ms: 200, disabled: false, tags: ['hosting'] },
];
vm.runInContext('PORT_NODES=' + JSON.stringify(NODES) + '; ' +
  'PORTENTRIES=[]; ' +
  '__lastBody=null; ' +
  'api=async function(path,opt){__lastBody=JSON.parse(opt.body);return {ok:true};}; ' +
  'refreshAfterPortsChange=async function(){}; ' +
  'writeReceiptBad=function(){return false}; ' +
  'actionToastText=function(l){return l}; actionToastBad=function(){return false}; ' +
  'changeToastText=function(l){return l}; changeToastBad=function(){return false};',
  context);

function selectedFromHtml() {
  const out = [];
  for (const m of el('#pe-members').innerHTML.matchAll(/<option value="([^"]+)"([^>]*)>/g)) {
    if (/\sselected(?:\s|>|$)/.test(m[2] + '>')) out.push(m[1]);
  }
  return out;
}
function clickMembers(values) {
  el('#pe-members').selectedOptions = values.map(value => ({ value }));
  vm.runInContext(changeHandler, context);
}
function resetForm() {
  vm.runInContext('resetPortForm()', context);
  el('#pe-filter').value = '';
  el('#pe-mode').value = 'random';
}
function saveAndBody(port) {
  el('#pe-port').value = String(port);
  vm.runInContext('savePortEntry()', context);
  return context.__lastBody;
}
const wait = async () => { await new Promise(r => setTimeout(r, 0)); };

// ── 1 新建 random：鼠标点选 A → 计数 1、保存 members=['A'] ──
resetForm();
el('#pe-members').selectedOptions = [];
vm.runInContext('renderMemberOptions()', context);
assert.strictEqual(el('#pe-members').innerHTML.includes('value="A"'), true, '新建时没渲染出节点 A');
clickMembers(['A']);
assert.strictEqual(el('#pe-selcount').textContent, '已选 1 个',
  '鼠标点选 A 后计数没更新 → ' + el('#pe-selcount').textContent);
let body = saveAndBody(20101); await wait();
assert(body, '保存没发出请求');
assert.deepStrictEqual(Array.from(body.members), ['A'], 'random 新建保存的 members 不对 → ' + JSON.stringify(body.members));
console.log('ok random new members=' + JSON.stringify(body.members));

// ── 2 鼠标再点 B、取消 A：计数与保存集合都跟着变 ──
resetForm();
vm.runInContext('renderMemberOptions()', context);
clickMembers(['A', 'B']);
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个',
  '点选 A+B 后计数没到 2 → ' + el('#pe-selcount').textContent);
clickMembers(['B']);
assert.strictEqual(el('#pe-selcount').textContent, '已选 1 个',
  '取消 A 后计数没降回 1 → ' + el('#pe-selcount').textContent);
body = saveAndBody(20102); await wait();
assert.deepStrictEqual(Array.from(body.members), ['B'], '取消点选后保存的 members 不对 → ' + JSON.stringify(body.members));
console.log('ok mouse deselect leaves ' + JSON.stringify(body.members));

// ── 3 筛选后点选只改可见行，隐藏的已选成员保留 ──
resetForm();
vm.runInContext('renderMemberOptions()', context);
clickMembers(['A']);
el('#pe-filter').value = 'B'; // 只匹配 B
vm.runInContext('renderMemberOptions()', context);
assert.strictEqual(el('#pe-selcount').textContent, '已选 1 个 · 当前筛选 1 个',
  '筛选后计数不对 → ' + el('#pe-selcount').textContent);
clickMembers(['B']); // 筛选状态下鼠标点选 B
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个 · 当前筛选 1 个',
  '筛选下点选 B 后计数不对 → ' + el('#pe-selcount').textContent);
el('#pe-filter').value = '';
vm.runInContext('renderMemberOptions()', context);
assert.deepStrictEqual(selectedFromHtml().sort(), ['A', 'B'],
  '筛选下点选把隐藏的 A 弄丢了 → ' + JSON.stringify(selectedFromHtml()));
body = saveAndBody(20103); await wait();
assert.deepStrictEqual(Array.from(body.members).sort(), ['A', 'B'],
  '筛选下点选后保存集合不对 → ' + JSON.stringify(body.members));
console.log('ok filter-click keeps hidden selection');

// ── 3b 筛选回车全选当前结果：只增不减已有选择 ──
resetForm();
vm.runInContext('renderMemberOptions()', context);
clickMembers(['A']);
el('#pe-filter').value = 'B'; // 只匹配 B
vm.runInContext('renderMemberOptions()', context);
vm.runInContext('selectVisibleMembers()', context);
assert.strictEqual(el('#pe-selcount').textContent, '已选 2 个 · 当前筛选 1 个',
  '筛选回车全选后计数不对 → ' + el('#pe-selcount').textContent);
body = saveAndBody(20104); await wait();
assert.deepStrictEqual(Array.from(body.members).sort(), ['A', 'B'],
  '筛选回车全选当前结果后保存集合不对 → ' + JSON.stringify(body.members));
console.log('ok filter-enter keeps hidden selection');

// ── 4 新建 sticky：鼠标点选并保存账号映射 ──
resetForm();
el('#pe-mode').value = 'sticky';
el('#pe-users').value = 'u1=B';
vm.runInContext('syncPortForm()', context);
vm.runInContext('renderMemberOptions()', context);
clickMembers(['B']);
body = saveAndBody(20105); await wait();
assert.deepStrictEqual(Array.from(body.members), ['B'], 'sticky 新建 members 不对 → ' + JSON.stringify(body.members));
assert.deepStrictEqual({...body.users}, { u1: 'B' }, 'sticky 新建 users 不对 → ' + JSON.stringify(body.users));
assert.strictEqual(body.mode, 'sticky');
console.log('ok sticky new');

// ── 5 新建 chain：鼠标点选 + 选 via ──
resetForm();
el('#pe-mode').value = 'chain';
el('#pe-via').value = 'C';
vm.runInContext('syncPortForm()', context);
vm.runInContext('renderMemberOptions()', context);
clickMembers(['B']);
body = saveAndBody(20106); await wait();
assert.deepStrictEqual(Array.from(body.members), ['B'], 'chain 新建 members 不对 → ' + JSON.stringify(body.members));
assert.strictEqual(body.via, 'C', 'chain 新建 via 没带上 → ' + body.via);
console.log('ok chain new via=' + body.via);

// ── 6 编辑条目回填：成员与 via 都在，再取消/点选后保存一致 ──
function editEntry(entry) {
  vm.runInContext('PORTENTRIES=' + JSON.stringify([entry]) + ';', context);
  resetForm();
  el('#pe-filter').value = '';
  vm.runInContext('editPortEntry(' + entry.port + ')', context);
}
const chainEntry = { port: 20107, name: 'chain-old', mode: 'chain', members: ['A', 'B'],
  users: {}, via: 'C', note: '', enabled: true };
editEntry(chainEntry);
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
body = saveAndBody(20107); await wait();
assert.deepStrictEqual(Array.from(body.members).sort(), ['B', 'C'],
  'chain 编辑保存的 members 不对 → ' + JSON.stringify(body.members));
assert.strictEqual(body.via, 'C', 'chain 编辑保存丢了 via → ' + body.via);
console.log('ok chain edit members=' + JSON.stringify(body.members) + ' via=' + body.via);

// 编辑 random：回填 A+B，取消 A 后保存只剩 B
editEntry({ port: 20108, name: 'random-old', mode: 'random', members: ['A', 'B'],
  users: {}, via: '', note: '', enabled: true });
clickMembers(['B']);
body = saveAndBody(20108); await wait();
assert.deepStrictEqual(Array.from(body.members), ['B'], 'random 编辑取消点选后 members 不对 → ' + JSON.stringify(body.members));
console.log('ok random edit');

// 编辑 sticky：回填 B，点选 A 后保存 A+B 与账号
editEntry({ port: 20109, name: 'sticky-old', mode: 'sticky', members: ['B'],
  users: { u1: 'B' }, via: '', note: '', enabled: true });
assert.strictEqual(el('#pe-users').value, 'u1=B');
clickMembers(['A', 'B']);
body = saveAndBody(20109); await wait();
assert.deepStrictEqual(Array.from(body.members).sort(), ['A', 'B'],
  'sticky 编辑点选后 members 不对 → ' + JSON.stringify(body.members));
assert.deepStrictEqual({...body.users}, { u1: 'B' }, 'sticky 编辑 users 不对 → ' + JSON.stringify(body.users));
console.log('ok sticky edit');

console.log('panel-members-smoke: OK');
