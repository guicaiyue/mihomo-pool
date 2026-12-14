#!/usr/bin/env node
/* panel-zones-smoke — 没有浏览器时验「端口」页的两块表。
 *
 * 用最小 DOM 跑 index.html 里的面板脚本，喂一份假 /api/v1/portentries：
 * 断言手写条目表只放手写条目、国家分区表画国家/节点/阈值/端口（0 端口写「未分配」，
 * 零节点的国家整行置灰）、设置页的国家→端口绑定能解析也能回显、保存时三个新键真的发出去，
 * 以及「测通」真的从「测试中…」走到行内结果（item 150）。
 *
 *   node tools/panel-zones-smoke.mjs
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

// 手写一条 20005；自动两条：JP 有 2 个成员、HK 阈值内 0 个（条目已停用、端口未分配）。
const portentries = {
  ok: true,
  range: { first: 20000, last: 20999, source: 'default' },
  entries: [
    { port: 20005, name: '手写池', mode: 'random', members: ['a'], users: {}, via: '',
      note: '', enabled: true, auto_country: '', members_active: ['a'], credentials: [],
      listener_ok: true, skip_reason: '', probe: {} },
    { port: 20000, name: '自动分区 · 日本', mode: 'random', members: ['JP-a', 'JP-b'],
      users: {}, via: '', note: '', enabled: true, auto_country: 'JP',
      members_active: ['JP-a', 'JP-b'], credentials: [] },
  ],
  skipped: [],
  zone_enabled: true,
  zone_threshold_ms: 1000,
  zones: [
    { code: 'JP', label: '日本', members: 2, total: 3, threshold_ms: 1000, port: 20000, active: true },
    { code: 'HK', label: '香港', members: 0, total: 2, threshold_ms: 1000, port: 0, active: false },
  ],
};
const status = {
  ok: true,
  status: { runtime_ok: true, node_count: 5, port_entries: 2, cache_fresh: 5,
            port_range: { first: 20000, last: 20999, source: 'default' },
            settings: { max_ms: 500, keywords: '', ttl_s: 30, test_url: 'https://x',
                        auto_test_s: 300, ipq_enabled: 1, country_zones: 1,
                        country_threshold_ms: 1000, country_bindings: { JP: 20010 } } },
};
const settings = { ok: true, settings: status.status.settings };

context.__routes = { '/api/v1/portentries': portentries, '/api/v1/status': status, '/api/v1/settings': settings };
context.__calls = [];
vm.runInContext('__calls=[]; ' +
  'api=async function(path,opt){__calls.push({path:path,body:opt&&opt.body});' +
  'return __routes[path]||{ok:true};};', context);

await vm.runInContext('loadPortEntries()', context);

const manual = el('#ports-body').innerHTML;
assert(manual.includes('手写池'), '手写条目没画出来');
assert(manual.includes('20005'), '手写条目的端口没画出来');
assert(!manual.includes('自动分区'), '自动条目混进了手写表：' + manual.slice(0, 200));
assert(!manual.includes('>20000<'), '自动条目的端口混进了手写表');

const zones = el('#zones-body').innerHTML;
for (const needle of ['日本', 'JP', '1000', '20000', '香港', 'HK', '未分配',
  '<td>2<span class="muted">/3</span></td>']) {
  assert(zones.includes(needle), '国家分区表缺 ' + needle + '：' + zones);
}
assert(zones.includes('class="node-disabled"'), '零节点的国家没置灰');
assert(!zones.includes('colspan="4"'), '有数据时不该出现空态');

const hint = el('#zones-hint').textContent;
assert(hint.includes('1000ms'), '提示里没写阈值：' + hint);
assert(hint.includes('当前 1 个国家'), '提示里的「有几个国家有端口」不对：' + hint);

// item 56：关闭状态下那句提示以前让人点「立即同步」看预算——那条路径只会清条目、回 0 个国家。
context.__routes['/api/v1/portentries'] = { ...portentries, zone_enabled: false };
await vm.runInContext('loadPortEntries()', context);
const offHint = el('#zones-hint').textContent;
assert(offHint.includes('下表已按这个阈值算好'), '关闭状态提示要写「表已按当前阈值算好」：' + offHint);
assert(offHint.includes('打开「设置」页的 country_zones 才会真的建条目'),
  '关闭状态提示要写「打开开关才会真的建条目」：' + offHint);
assert(!/立即同步[^。；]*先看会分/.test(offHint), '关闭状态提示不许再让人点「立即同步」看预算：' + offHint);
context.__routes['/api/v1/portentries'] = portentries;

// 预览：走只读路由，toast 是验收口径原话，明细落在页面上
context.__routes['/api/v1/zones/preview'] = {
  ok: true, enabled: false, threshold_ms: 800, entries: 2,
  ports: { HK: 20000, JP: 20001 },
  zones: [
    { code: 'HK', label: '香港', members: 1, total: 2, port: 20000 },
    { code: 'JP', label: '日本', members: 2, total: 3, port: 20001 },
  ],
};
el('#zone-preview-ms').value = '800';
context.__calls = [];
await vm.runInContext('previewZones()', context);
const previewCall = context.__calls.find(c => c.path === '/api/v1/zones/preview');
assert(previewCall, '预览没打 /api/v1/zones/preview');
assert.deepStrictEqual(JSON.parse(previewCall.body), { threshold_ms: 800 },
  '预览要把阈值原样发出去：' + previewCall.body);
assert.strictEqual(el('#toast').textContent, '按阈值 800ms 会分 2 个国家（预览，未写入）',
  '预览 toast 文案不对：' + el('#toast').textContent);
const detail = el('#zone-preview-hint').textContent;
assert(detail.includes('日本（JP） 2/3 个节点 → 端口 20001'), '预览明细缺日本：' + detail);
assert(detail.includes('香港（HK） 1/2 个节点 → 端口 20000'), '预览明细缺香港：' + detail);

// 设置页：绑定回显 / 解析 / 保存时三个键都发出去
assert.strictEqual(vm.runInContext('bindingsText({HK:20011,JP:20010})', context), 'HK=20011\nJP=20010');
assert.deepStrictEqual(
  JSON.parse(JSON.stringify(vm.runInContext("parseBindings('jp=20012\\nHK:20013\\n乱写一行')", context))),
  { JP: 20012, HK: 20013, '乱写一行': 0 }, '绑定解析要认大小写/冒号，坏行原样留着让后端报错');

el('#s-nname').value = 'home';
el('#s-max').value = '500';
el('#s-kw').value = '';
el('#s-ttl').value = '30';
el('#s-url').value = 'https://x';
el('#s-auto').value = '300';
el('#s-ipq').value = '1';
el('#s-zones').value = '1';
el('#s-zone-ms').value = '1500';
el('#s-zone-bind').value = 'JP=20010';
context.__calls = [];
await vm.runInContext('saveSettings()', context);
const saved = context.__calls.find(c => c.path === '/api/v1/settings');
assert(saved, '保存设置没打 /api/v1/settings');
const body = JSON.parse(saved.body);
assert.strictEqual(body.country_zones, 1);
assert.strictEqual(body.country_threshold_ms, 1500);
assert.deepStrictEqual(JSON.parse(JSON.stringify(body.country_bindings)), { JP: 20010 });

// ── item 150：测通的行内三态（进行中 → 结果）──
// 用一个自己控制的 Promise 卡住接口，才能看到「测试中…」那一帧；放行后结果留在行里。
let resolveProbe = null;
context.__routes['/api/v1/portentries/probe'] = new Promise(res => { resolveProbe = res; });
const probePromise = vm.runInContext('probeEntry(20005)', context);
const running = el('#ports-body').innerHTML;
assert(/data-act="pe-probe"[^>]*disabled/.test(running),
  '点测通后这一行的按钮要禁用：' + running.slice(0, 400));
assert(running.includes('测试中…'), '按钮要转「测试中…」：' + running.slice(0, 400));
assert(running.includes('class="probe-state') && running.includes('测试中'),
  '行内要有进行中的状态元素：' + running.slice(0, 400));
resolveProbe({ ok: true, ip: '203.0.113.9', ms: 321, user: 'acct-1' });
await probePromise;
const done = el('#ports-body').innerHTML;
assert(done.includes('通 · 出口 203.0.113.9'), '成功后行内要有出口 IP：' + done.slice(0, 500));
assert(done.includes('321ms') && done.includes('账号 acct-1'), '行内要有耗时与账号');
assert(!done.includes('测试中…'), '结果回来后不能再停在「测试中…」');
assert(done.includes('data-probe-port="20005"'), '结果元素要标端口，重画时能对上');

console.log('panel-zones-smoke: OK · 手写 ' + (manual.match(/<tr/g) || []).length +
  ' 行 / 分区 ' + portentries.zones.length + ' 行');
