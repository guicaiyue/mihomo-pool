#!/usr/bin/env node
/* panel-auth-smoke — 没有浏览器时验「面板真的读服务端的鉴权结论」这条链路（item 112）。
 *
 * 服务端一直在 /api/v1/auth 回 auth_required，面板却只看 HTTP 200/401：没设
 * MPOOL_TOKEN 时照样弹登录层，随便输都能进；用着 .env.example 的 changeme 时和
 * 真 token 一模一样。这里用最小 DOM 真跑 index.html 的内联脚本 + 一份假服务端：
 *
 *   1. no-token    服务端不要求鉴权（不带 token 也 200，auth_required:false）：
 *                  不弹登录层、直接进面板，横幅可见；再跑一次 refresh() 横幅还在；
 *   2. example-token  本地存着示例 token、服务端回 weak:true：进面板，横幅点名
 *                  公开示例值；refresh() 后还在；
 *   3. strong-token   真 token（weak:false）：一条横幅都不许有（空态不许假警报）；
 *   4. auth-required  服务端要求鉴权且没带 token（401）：照旧显示登录层，不许误进。
 *
 *   node tools/panel-auth-smoke.mjs
 * 退出码 1 = 断言失败。它在 gate 里（tests/test_panel_js.py 以子进程真跑它），
 * 所以把这条链路改回去合不进去；也能单独跑。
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

// 横幅正文由服务端 auth_state() 给（面板只照抄），这里用几句同形的假 reason：
// 内容是否写到「同网段 / 四类可写操作」由 tests/test_panel_js.py 喂真 server.py 的
// reason 去钉，本脚本只验「读没读、什么时候显示、refresh 之后还不在」。
const REASON_EMPTY = '没有设置 MPOOL_TOKEN：同一网段任何人都能改端口条目、设置、重载和导入订阅。';
const REASON_EXAMPLE = '还在用 .env.example 里的公开示例 token，等于没有 token。';
const REASON_STRONG = '已设置 MPOOL_TOKEN：面板与 API 需要 token。';

function makeEl(id) {
  return {
    id, value: '', checked: false, disabled: false, textContent: '', innerHTML: '',
    className: '', title: '',
    dataset: {}, options: [], selectedOptions: [], style: {},
    classList: { add() {}, remove() {}, toggle() { return false; }, contains() { return false; } },
    addEventListener() {}, appendChild() {}, remove() {}, scrollIntoView() {}, click() {},
    closest() { return { classList: { toggle() {} } }; },
  };
}

function baseStatus(auth) {
  return {
    runtime_ok: true, core_alive: true, mihomo_version: 'v1.19.33',
    panel_version: { commit: 'abcdef123456', date: '2026-12-13' },
    node_count: 0, port_entries: 0,
    source: null, last_error: '', port_range: { first: 22000, last: 22999 },
    core_health: { restarts: 0, failures: 0 }, state_errors: [], state_history: [],
    settings: { max_ms: 500 },
    auth,
  };
}

/* 一个独立的页面上下文：store 是这台「浏览器」的 localStorage，authHttp/authPayload
 * 决定 /api/v1/auth 怎么答，statusAuth 是 /status 里那一段 auth。 */
function makePanel({ store = {}, authHttp = 200, authPayload, statusAuth } = {}) {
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
  const paths = [];
  const intervals = [];
  const storeObj = Object.assign({}, store);
  const resp = (status, payload) => ({
    ok: status >= 200 && status < 300, status, json: async () => payload,
  });
  const settings = {
    node_name: 'pool', max_ms: 500, keywords: '', ttl_s: 1800,
    test_url: 'https://cp.cloudflare.com/generate_204', auto_test_s: 300,
    ipq_enabled: 1, country_zones: 0, country_threshold_ms: 1000, country_bindings: {},
  };
  async function fakeFetch(path, opt) {
    paths.push({ path, headers: (opt && opt.headers) || {} });
    if (path === '/api/v1/auth') return resp(authHttp, authPayload);
    if (path === '/api/v1/status') return resp(200, { ok: true, status: baseStatus(statusAuth) });
    if (path === '/api/v1/settings') return resp(200, { ok: true, settings });
    if (path === '/api/v1/portentries') {
      return resp(200, { ok: true, entries: [], range: { first: 22000, last: 22999 },
        zones: [], zone_enabled: false });
    }
    if (path === '/api/v1/local') return resp(200, { ok: true, local: { public_ip: '1.2.3.4' } });
    if (path === '/api/v1/nodes') return resp(200, { ok: true, nodes: [] });
    if (path === '/api/v1/sources') return resp(200, { ok: true, sources: [] });
    return resp(200, { ok: true });
  }
  const context = {
    document,
    window: {},
    localStorage: {
      getItem: k => (k in storeObj ? storeObj[k] : null),
      setItem: (k, v) => { storeObj[k] = String(v); },
      removeItem: k => { delete storeObj[k]; },
    },
    location: {
      search: '', pathname: '/', hash: '', origin: 'http://192.168.1.4:8006',
      hostname: '192.168.1.4', host: '192.168.1.4:8006',
    },
    history: { replaceState() {} },
    fetch: (path, opt) => fakeFetch(path, opt),
    setTimeout, clearTimeout, console, URLSearchParams,
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  return {
    els, el, paths, intervals, store: storeObj,
    read: expr => vm.runInContext(expr, context),
  };
}

const flush = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setTimeout(r, 0)); };
const banner = p => p.el('#auth-banner');
const loginShown = p => p.el('#login').style.display === 'flex';

// ── 1. 没设 MPOOL_TOKEN：不弹登录层，横幅可见且 refresh() 之后还在 ──
{
  const weak = { required: false, weak: true, reason: REASON_EMPTY };
  const p = makePanel({ authPayload: { ok: true, auth_required: false, ...weak }, statusAuth: weak });
  await flush();
  assert.strictEqual(loginShown(p), false, 'no-token: 服务端不要求鉴权时不许先弹登录层');
  assert.strictEqual(banner(p).style.display, 'block', 'no-token: 进面板后要有红色横幅');
  assert.ok(banner(p).textContent.includes('同一网段'), 'no-token: 横幅要照抄服务端的后果 → ' + banner(p).textContent);
  const probe = p.paths.find(x => x.path === '/api/v1/auth');
  assert.ok(probe, 'no-token: boot 要先不带 token 问一次 /api/v1/auth');
  assert.ok(!('X-Token' in probe.headers), 'no-token: 那一问不该带 token（先证明服务端要不要）');
  await p.read('refresh()');
  await flush();
  assert.strictEqual(banner(p).style.display, 'block', 'no-token: refresh() 重画后横幅不许被抹掉');
  assert.ok(banner(p).textContent.includes('同一网段'), 'no-token: 重画后文字还在');
  console.log('panel-auth-smoke: no-token OK');
}

// ── 2. 本地存着示例 token（服务端 weak:true）：进面板，横幅点名示例值，refresh 后还在 ──
{
  const weak = { required: true, weak: true, reason: REASON_EXAMPLE };
  const p = makePanel({
    store: { mpool_token: 'changeme' },
    authPayload: { ok: true, auth_required: true, ...weak },
    statusAuth: weak,
  });
  await flush();
  assert.strictEqual(loginShown(p), false, 'example-token: 内嵌的示例 token 能进面板');
  assert.strictEqual(banner(p).style.display, 'block', 'example-token: 示例 token 要有横幅');
  assert.ok(banner(p).textContent.includes('示例'), 'example-token: 横幅要说这是示例值 → ' + banner(p).textContent);
  await p.read('refresh()');
  await flush();
  assert.strictEqual(banner(p).style.display, 'block', 'example-token: refresh() 之后横幅还在');
  console.log('panel-auth-smoke: example-token OK');
}

// ── 3. 真 token（weak:false）：一条横幅都不许有（空态不许假警报）──
{
  const strong = { required: true, weak: false, reason: REASON_STRONG };
  const p = makePanel({
    store: { mpool_token: 's3cret-token' },
    authPayload: { ok: true, auth_required: true, ...strong },
    statusAuth: strong,
  });
  await flush();
  assert.strictEqual(loginShown(p), false, 'strong-token: 真 token 要能进面板');
  assert.strictEqual(banner(p).style.display, 'none', 'strong-token: 强 token 时一条横幅都不许有');
  assert.strictEqual(banner(p).textContent, '', 'strong-token: 横幅不许留字');
  await p.read('refresh()');
  await flush();
  assert.strictEqual(banner(p).style.display, 'none', 'strong-token: refresh() 之后也没有横幅');
  console.log('panel-auth-smoke: strong-token OK');
}

// ── 4. 服务端要求鉴权、没带 token（401）：照旧显示登录层，不许误进 ──
{
  const p = makePanel({ authHttp: 401, authPayload: { ok: false, error: 'token 无效' } });
  await flush();
  assert.strictEqual(loginShown(p), true, 'auth-required: 401 时要显示登录层');
  assert.notStrictEqual(banner(p).style.display, 'block', 'auth-required: 登录层不该挂横幅');
  console.log('panel-auth-smoke: auth-required OK');
}

console.log('panel-auth-smoke: OK');
