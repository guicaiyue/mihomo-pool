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

function makeEl(id, tag) {
  const el = {
    id, tagName: (tag || 'div').toUpperCase(), value: '', checked: false, disabled: false,
    textContent: '', _innerHTML: '', children: [], parentNode: null,
    dataset: {}, options: [], selectedOptions: [], style: {}, attrs: {}, title: '',
    className: '',
    get firstChild() { return this.children[0] || null; },
    get innerHTML() {
      if (this.children.length) return this.children.map(c => c.outerHTML).join('');
      return this._innerHTML;
    },
    set innerHTML(v) {
      this._innerHTML = String(v == null ? '' : v);
      this.children = [];
      const tag = String(this.tagName || '').toUpperCase();
      if (tag === 'TR') {
        for (const m of this._innerHTML.matchAll(/<td([^>]*)>([\s\S]*?)<\/td>/g)) {
          const td = makeEl('', 'td');
          const attrs = m[1] || '';
          for (const am of attrs.matchAll(/([a-zA-Z0-9_-]+)="([^"]*)"/g)) {
            td.attrs[am[1]] = am[2];
          }
          td.className = td.attrs.class || '';
          td.title = td.attrs.title || '';
          td._innerHTML = m[2];
          td.parentNode = this;
          this.children.push(td);
        }
      }
    },
    get outerHTML() {
      const tag = String(this.tagName || 'div').toLowerCase();
      const extra = [];
      if (this.id && !this.id.startsWith('created')) extra.push(`id="${this.id}"`);
      if (this.className) extra.push(`class="${this.className}"`);
      if (this.title) extra.push(`title="${this.title}"`);
      for (const [k, v] of Object.entries(this.attrs)) {
        if (k === 'class' || k === 'title' || k === 'id') continue;
        extra.push(`${k}="${v}"`);
      }
      return `<${tag}${extra.length ? ' ' + extra.join(' ') : ''}>${this.innerHTML}</${tag}>`;
    },
    classList: {
      add(c) { const set = new Set(el.className.split(/\s+/).filter(Boolean)); set.add(c); el.className = [...set].join(' '); },
      remove(c) { el.className = el.className.split(/\s+/).filter(x => x && x !== c).join(' '); },
      toggle(c) { if (el.classList.contains(c)) { el.classList.remove(c); return false; } el.classList.add(c); return true; },
      contains(c) { return el.className.split(/\s+/).includes(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'id') this.id = String(v); if (k === 'class') this.className = String(v); },
    getAttribute(k) { if (k === 'id') return this.id; if (k === 'class') return this.className; return this.attrs[k] || ''; },
    appendChild(c) {
      if (c.parentNode && c.parentNode !== this) c.parentNode.removeChild(c);
      const old = this.children.indexOf(c);
      if (old >= 0) this.children.splice(old, 1);
      c.parentNode = this;
      this.children.push(c);
      return c;
    },
    removeChild(c) {
      const i = this.children.indexOf(c);
      if (i >= 0) this.children.splice(i, 1);
      c.parentNode = null;
      return c;
    },
    addEventListener() {}, remove() { if (this.parentNode) this.parentNode.removeChild(this); },
    scrollIntoView() {}, click() {},
    closest() { return { classList: { toggle() {} } }; },
  };
  return el;
}
const els = {};
const el = sel => (els[sel] = els[sel] || makeEl(sel));

const headBlock = (/<tr id="nodes-head">([\s\S]*?)<\/tr>/.exec(html) || ['', ''])[1];
const ths = [...headBlock.matchAll(/<th([^>]*)>([\s\S]*?)<\/th>/g)].map(m => {
  const k = /data-k="([^"]+)"/.exec(m[1]);
  return { dataset: k ? { k: k[1] } : {}, textContent: m[2].replace(/<[^>]*>/g, '').trim() };
});

const document = {
  querySelector: sel => el(sel),
  querySelectorAll: sel => (sel === '#nodes-head th' ? ths : []),
  getElementById: id => el('#' + id),
  documentElement: Object.assign(makeEl('html'), {
    getAttribute() { return 'auto'; }, setAttribute() {},
  }),
  addEventListener() {}, createElement: (tag) => makeEl('', tag), body: makeEl('body'),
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
  '52.3676, 4.9041', '可用', '未测', 'colspan="6"', '<td class="seq">1</td>',
  '<td class="seq">2</td>']) {
  assert(body.includes(needle), 'missing ' + needle + ' in rendered rows');
}
// 只查**可见文字**：title 里解释「超过门限」是正常的，以前这条按整段 HTML 比，
// 一行 title 就会把它骗红（真正的错是列名/徽标写着「门限」，见下一条 header 断言）。
const visibleBody = body.replace(/<[^>]*>/g, ' ');
assert(!visibleBody.includes('门限'), '门限 leaked into node rows: ' + visibleBody.slice(0, 300));
const allHeads = ths.map(t => t.textContent);
assert.deepStrictEqual(allHeads, ['序号', '节点', '延迟', '出口 IP', '地理位置', '状态', '操作']);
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
assert(el('#nodes-body').innerHTML.includes('colspan="7"'), '空列表 colspan 要同步成 7 列');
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

// ── item 221：测速全部的真实并发上限 / 即时加载态 / 实时重排 / 结果摘要 ──
// 用同一份最小 DOM 跑面板里真正在跑的 testAll()：按 test_parallel=2 并发，
// 断言同时在途不超过 2、首屏有 spinner/进度、结果重排成功在前失败在末尾，
// 结束后按钮恢复且旧延迟不冒充本轮结果（行级更新，不整表 innerHTML 重写）。
{
  const base = JSON.parse(JSON.stringify(fixture.nodes[1]));
  const mk = (name, names, extra) => Object.assign({}, base, {
    name, names, aliases: names.length, disabled: false,
    delay_ms: null, tested: false, availability: 'untested', available: false,
  }, extra || {});
  const testFixture = {
    ok: true, node_count: 4, delays_age_s: 180, ip_ttl_s: 21600, ipq_ttl_s: 172800,
    nodes: [
      mk('fast', ['fast', 'slow'], {aliases: 2, delay_ms: 500, tested: true,
        availability: 'ok', available: true}),
      mk('noip', ['noip']),
      mk('extra', ['extra']),
      mk('off', ['off'], {disabled: true, availability: 'disabled'}),
    ],
  };
  context.__fixture = testFixture;
  context.__sources = { ok: true, sources: [
    { id: 'clash', name: 'clash', enabled: true, file_state: 'ok',
      node_count: 4, merged_count: 4 },
  ] };
  context.__pending = [];
  context.__calls = [];
  context.__stats = { inflight: 0, max: 0 };
  context.__failMode = false;
  context.__responses = {
    'fast+slow': { ok: true, delays: { fast: 250, slow: 200 }, chains: {},
      total: 2, measured: 2, usable: 2 },
    'noip': { ok: true, delays: { noip: 'x' }, chains: {},
      total: 1, measured: 0, usable: 0 },
    'extra': { ok: true, delays: { extra: 50 }, chains: {},
      total: 1, measured: 1, usable: 1 },
  };
  // 服务端节点表跟着测速回执更新：完成后 /api/v1/nodes 应返回最新延迟与可用性，
  // 这样才验得了「前端释放本地覆盖后显示的是服务端同一份新值」。
  context.__serverDelays = { fast: 500, slow: 500 };
  context.__applyServer = function(resp) {
    const delays = (resp && resp.delays) || {};
    for (const [nm, val] of Object.entries(delays)) context.__serverDelays[nm] = val;
    for (const n of context.__fixture.nodes) {
      const names = n.names || [n.name];
      if (!names.some(nm => Object.prototype.hasOwnProperty.call(context.__serverDelays, nm))) continue;
      const vals = names.map(nm => context.__serverDelays[nm]);
      const nums = vals.filter(v => typeof v === 'number' && isFinite(v));
      if (nums.length) {
        const ms = Math.min(...nums);
        n.delay_ms = ms;
        n.tested = true;
        n.available = ms <= 500;
        n.availability = n.available ? 'ok' : 'timeout';
      } else if (vals.some(v => v === 'x' || v === null)) {
        n.delay_ms = null;
        n.tested = true;
        n.available = false;
        n.availability = 'timeout';
      }
    }
  };
  el('#dedupe').checked = true;
  el('#only-ok').checked = false;
  el('#kw').value = '';
  await vm.runInContext(`STATUS={settings:{max_ms:500,test_parallel:2}};
    api=async function(path,opt){
      const body=(opt&&opt.body)?JSON.parse(opt.body):{};
      if(String(path).indexOf('/api/v1/nodes/test')===0){
        if(body.analyze_only){ __calls.push({path:path,kind:'analyze',body:body}); return {ok:true,status:'ok'}; }
        if(__failMode) throw new Error('测速正在进行中（正在测另一批节点），等这一轮结束再试');
        __calls.push({path:path,kind:'test',body:body});
        __stats.inflight++; __stats.max=Math.max(__stats.max,__stats.inflight);
        return await new Promise(res=>{ __pending.push(function(){
          __stats.inflight--;
          const resp=__responses[body.node||body.nodes.join('+')]||{ok:true,delays:{},chains:{}};
          if(__applyServer) __applyServer(resp);
          res(resp);
        }); });
      }
      if(String(path).indexOf('/api/v1/nodes')===0){
        if(__nodesError) throw new Error(__nodesError);
        return __fixture;
      }
      if(String(path).indexOf('/api/v1/sources')===0) return __sources;
      return {ok:true};
    };
    refresh=async function(){};
  `, context);
  await vm.runInContext('loadNodes()', context);
  const waitFor = async (fn, msg) => {
    for (let i = 0; i < 400; i++) {
      if (fn()) return;
      await new Promise(r => setTimeout(r, 5));
    }
    throw new Error(msg);
  };
  const running = vm.runInContext('testAll()', context);
  await waitFor(() => context.__pending.length === 2,
    'test_parallel=2 时应同时启动 2 行测速');
  assert.strictEqual(context.__stats.max, 2, '任一时刻在途不超过配置并行数');
  assert.strictEqual(el('#btn-test-all').disabled, true, '测速开始按钮立即禁用防连点');
  assert.strictEqual(el('#btn-test-all-home').disabled, true, '概览页同名按钮同步禁用');
  const runningStatus = el('#nodes-test-status').textContent;
  assert(runningStatus.includes('测速中') && runningStatus.includes('已完成'), '立即显示进度 → ' + runningStatus);
  const duringBody = el('#nodes-body').innerHTML;
  assert((duringBody.match(/class="spinner"/g) || []).length === 2,
    '在测两行延迟格显示动态加载图标');
  assert(duringBody.includes('测速中') && !duringBody.includes('500ms'),
    '在测行不显示旧延迟 500ms');
  // 放行第一行：立即补下一行，仍在途 2 路。
  context.__pending.shift()();
  await waitFor(() => context.__calls.filter(c => c.kind === 'test').length === 3,
    '完成一行立即启动下一行');
  await waitFor(() => context.__pending.length === 2, '补位后有 2 路在途');
  assert.strictEqual(context.__stats.max, 2, '补位后仍不超过并行上限');
  while (context.__pending.length || context.__calls.filter(c => c.kind === 'test').length < 3) {
    while (context.__pending.length) context.__pending.shift()();
    await new Promise(r => setTimeout(r, 5));
  }
  await waitFor(() => el('#nodes-test-status').textContent.startsWith('测速完成'),
    '结束后输出摘要');
  await running;
  await waitFor(() => vm.runInContext('Object.keys(NTEST_STATE).length', context) === 0,
    '测速全部完成后按成功刷新释放已完成会话覆盖');
  assert.strictEqual(context.__stats.max, 2, '全程最大在途 = 配置并行数 2');
  assert.strictEqual(el('#btn-test-all').disabled, false, '结束后按钮恢复可点');
  const calls = context.__calls.filter(c => c.kind === 'test');
  assert.strictEqual(calls.length, 3, '禁用行不入队：3 行可测（合并行按真实节点 names）');
  assert.deepStrictEqual(calls.map(c => c.body.node || c.body.nodes.join('+')),
    ['fast+slow', 'noip', 'extra'], '按当前表格从上到下入队');
  assert(calls[0].body.nodes && calls[0].body.nodes.join(',') === 'fast,slow',
    '合并行按该行全部真实节点测速');
  const finishedBody = el('#nodes-body').innerHTML;
  const posExtra = finishedBody.indexOf('>extra<');
  const posFast = finishedBody.indexOf('>fast<');
  const posNoip = finishedBody.indexOf('>noip<');
  assert(posExtra >= 0 && posFast >= 0 && posNoip >= 0, '结果行都在');
  assert(posExtra < posFast && posFast < posNoip,
    '结果实时重排：有延迟升序在前（50ms → 200ms）→ 失败/超时末尾');
  assert(finishedBody.includes('50ms') && finishedBody.includes('200ms') && finishedBody.includes('超时'),
    '行内写回本轮结果与超时徽标');
  assert(!finishedBody.includes('500ms'), '本轮结果不闪回旧延迟');
  const summary = el('#nodes-test-status').textContent;
  assert(summary.includes('测出数值 3') && summary.includes('门限内 3')
    && summary.includes('超时/失败 1') && !summary.includes('成功'),
    '摘要数字与本次会话一致且不写「成功」 → ' + summary);
  const analyze = context.__calls.find(c => c.kind === 'analyze');
  assert(analyze && analyze.body.nodes.includes('fast') && analyze.body.nodes.includes('slow')
    && analyze.body.nodes.includes('extra') && !analyze.body.nodes.includes('noip'),
    '测速后按需对测出数值的节点触发 IPQ/地理分析 → ' + JSON.stringify(analyze && analyze.body));
  console.log('panel-nodes-smoke: testAll OK · 并行 2 / 队列顺序 / 加载态 / 重排 / 摘要 / 按需分析');

  // ── 单节点测速：同一套 spinner / 实时重排 / 刷新不闪回 ──
  context.__responses['noip'] = { ok: true, delays: { noip: 10 }, chains: {},
    total: 1, measured: 1, usable: 1 };
  const one = vm.runInContext("runNodeTest(['noip'], null)", context);
  await waitFor(() => context.__pending.length === 1, '单节点测速进入加载态');
  const oneBody = el('#nodes-body').innerHTML;
  assert(oneBody.includes('spinner') && oneBody.includes('测速中'), '单节点测速行显示 spinner/测速中');
  assert(!oneBody.includes('超时：测速超时'), '单节点在测时不显示旧失败结果');
  context.__pending.shift()();
  await one;
  await waitFor(() => el('#nodes-body').innerHTML.includes('10ms'),
    '单节点结果写回延迟格');
  const finalOne = el('#nodes-body').innerHTML;
  assert(finalOne.indexOf('>noip<') < finalOne.indexOf('>fast<'),
    '单节点测速也按延迟实时重排（10ms 到最前）');
  assert.strictEqual(vm.runInContext('Object.keys(NTEST_STATE).length', context), 0,
    '单节点测速成功后释放本地覆盖（行值来自服务端回执）');
  assert.strictEqual(vm.runInContext('NODE_TEST_ORDER_LOCK', context), true,
    '完成后保留最终顺序锁');
  const finalKeys = vm.runInContext('NODE_TEST_FINAL_KEYS', context);
  assert(Array.isArray(finalKeys) && finalKeys[0] === 'n:noip',
    '最终顺序锁保留本轮的最终顺序 → ' + JSON.stringify(finalKeys));
  // 后续 loadNodes 用新服务端值更新行，顺序不闪回服务端排序。
  context.__applyServer({ delays: { noip: 444 } });
  await vm.runInContext('loadNodes()', context);
  const renewed = el('#nodes-body').innerHTML;
  assert(renewed.includes('444ms'), '后续刷新显示服务端新值（本地覆盖已释放）');
  assert(renewed.indexOf('>noip<') < renewed.indexOf('>fast<'),
    '后续刷新仍按最终顺序锁排列，不闪回');
  console.log('panel-nodes-smoke: runNodeTest OK · 单节点加载态 / 实时重排 / 刷新保序');

  // ── 进行中刷新不冲掉加载态；取数失败保留本地结果 ──
  context.__responses['extra'] = { ok: true, delays: { extra: 77 }, chains: {},
    total: 1, measured: 1, usable: 1 };
  const pendingOne = vm.runInContext("runNodeTest(['extra'], null)", context);
  await waitFor(() => context.__pending.length === 1, 'extra 单节点进入加载态');
  await vm.runInContext('loadNodes()', context);
  assert(el('#nodes-body').innerHTML.includes('spinner')
    && el('#nodes-body').innerHTML.includes('测速中'),
    '进行中刷新不冲掉测速行加载态');
  assert.strictEqual(vm.runInContext("NTEST_STATE['n:extra'] && NTEST_STATE['n:extra'].status", context),
    'testing', '进行中刷新不清 NTEST_STATE');
  context.__pending.shift()();
  await pendingOne;
  await waitFor(() => el('#nodes-body').innerHTML.includes('77ms'),
    'extra 单节点完成后显示服务端 77ms');
  // 取数失败保留本地结果，不清覆盖；恢复后成功刷新才释放并显示服务端新值。
  context.__responses['extra'] = { ok: true, delays: { extra: 99 }, chains: {},
    total: 1, measured: 1, usable: 1 };
  context.__nodesError = '节点接口挂了';
  const failedRefresh = vm.runInContext("runNodeTest(['extra'], null)", context);
  await waitFor(() => context.__pending.length === 1, 'extra 再次进入加载态');
  context.__pending.shift()();
  await failedRefresh;
  assert(el('#nodes-body').innerHTML.includes('99ms'),
    '节点取数失败时保留本地测速结果 99ms');
  assert.strictEqual(vm.runInContext("NTEST_STATE['n:extra'] && NTEST_STATE['n:extra'].status", context),
    'success', '节点取数失败时保留本地会话覆盖');
  context.__nodesError = null;
  context.__applyServer({ delays: { extra: 123 } });
  await vm.runInContext('loadNodes()', context);
  await waitFor(() => el('#nodes-body').innerHTML.includes('123ms'),
    '恢复后成功刷新显示服务端新值 123ms');
  assert.strictEqual(vm.runInContext('Object.keys(NTEST_STATE).length', context), 0,
    '成功刷新后释放已完成覆盖');
  console.log('panel-nodes-smoke: release OK · 完成后释放 / 后续刷新可见 / 顺序锁 / 失败保留 / 进行中不冲');

  // ── 冲突/请求失败：可读原因、按钮与行状态恢复、可重试 ──
  context.__failMode = true;
  const conflict = vm.runInContext('testAll()', context);
  await waitFor(() => el('#nodes-test-status').textContent.startsWith('测速被其他测速打断'),
    '冲突失败时状态区给出可读原因');
  context.__failMode = false;
  await conflict;
  assert.strictEqual(el('#btn-test-all').disabled, false, '冲突结束后按钮恢复可点');
  assert(el('#nodes-test-status').textContent.includes('测速正在进行中'),
    '状态区保留冲突原因 → ' + el('#nodes-test-status').textContent);
  assert(!el('#nodes-body').innerHTML.includes('待测'),
    '中断后未测行不残留「待测」加载态');
  console.log('panel-nodes-smoke: conflict OK · 冲突原因可读 / 按钮与行状态恢复');
}
