#!/usr/bin/env node
/* panel-freshness-smoke — 没有浏览器时验「整页数据的时刻」这条链路。
 *
 * 用最小 DOM 跑 index.html 里真在跑的面板脚本，并让 fetch 走一份假服务端，
 * 断言四件事（它们以前一个都没人管，而且失败时的表现是「什么都不变」）：
 *   1. 取到 /status 后顶栏那行写「数据取于 HH:MM（刚刚）」，绿点亮；
 *   2. 这一次取不到 /status 时那行写「这次没取到数据（上次成功 …）」，绿点**不亮**
 *      （空心 stale）——绿点是「此刻内核在应答」的结论，取不到就不知道；
 *   3. HTTP 401 时回登录层、清掉本机 token，并说清是 token 的事；
 *   4. 那个 10 秒的定时器只重画那行字，不发请求（面板没有定时轮询）；
 *   5. 一次 refresh 只取一次 /portentries（整页最贵的请求：服务端逐个端口做 SOCKS5 握手）
 *      ——取不到的那一路也一样，且示例照实说「这次没拿到」，不许再打一遍、不许退回写死的端口；
 *   6. 一次「改条目」的动作（存 / 启停 / 删除）也只取一次，而且 /status 抖了端口表照样画出来。
 *
 *   node tools/panel-freshness-smoke.mjs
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

// ── 假服务端：按路径回答，三道开关让用例把「取不到」摆出来 ──
let statusError = null;   // 设成字符串时 /status 抛这个错（网络层失败）
let settingsHttp = 200;   // 500 = 设置取不到（不该把已经拿到的状态一起判成失败）
let authHttp = 200;       // 401 = Token 失效
let portentriesHttp = 200; // 500 = 条目列表取不到（示例要照实说「这次没拿到」）
let paths = [];
const nowS = Math.floor(Date.now() / 1000);
const okBody = (payload) => ({ ok: true, status: 200, json: async () => payload });
const resp = (status, payload) => ({ ok: status >= 200 && status < 300, status, json: async () => payload });
const STATUS_PAYLOAD = {
  ok: true,
  status: {
    runtime_ok: true, core_alive: true, mihomo_version: 'v1.19.33',
    panel_version: { commit: 'abcdef123456', date: '2026-12-13' },
    node_count: 301, port_entries: 3,
    last_auto_test: { ts: nowS - 120, ok: 64, measured: 64, usable: 2, total: 301 },
    cache_fresh: 64, cache_measured: 64, cache_usable: 2, cache_age_s: 120,
    source: null, last_error: '', port_range: { first: 22000, last: 22999 },
    core_health: { restarts: 0, failures: 0 }, state_errors: [], state_history: [],
    settings: { max_ms: 500 },
  },
};
async function fakeFetch(path) {
  paths.push(path);
  if (authHttp === 401) return resp(401, { ok: false, error: 'unauthorized token' });
  if (path === '/api/v1/status') {
    if (statusError) throw new Error(statusError);
    return okBody(STATUS_PAYLOAD);
  }
  if (path === '/api/v1/settings') {
    if (settingsHttp !== 200) return resp(settingsHttp, { ok: false, error: 'settings boom' });
    return okBody({ ok: true, settings: { node_name: 'pool', max_ms: 500, keywords: '', ttl_s: 1800,
      test_url: 'https://cp.cloudflare.com/generate_204', auto_test_s: 300, ipq_enabled: 1,
      country_zones: 0, country_threshold_ms: 1000, country_bindings: {} } });
  }
  if (path === '/api/v1/portentries') {
    if (portentriesHttp !== 200) return resp(portentriesHttp, { ok: false, error: 'portentries boom' });
    return okBody({ ok: true, entries: [], range: { first: 22000, last: 22999 },
      zones: [], zone_enabled: false });
  }
  if (path === '/api/v1/zones/preview') return okBody({ ok: true, zones: [] });
  if (path === '/api/v1/local') return okBody({ ok: true, local: { public_ip: '1.2.3.4' } });
  if (path === '/api/v1/nodes') return okBody({ ok: true, nodes: [] });
  if (path === '/api/v1/sources') return okBody({ ok: true, sources: [] });
  return okBody({ ok: true });
}

const store = { mpool_token: 'tok-123' };
const intervals = [];
const context = {
  document,
  window: {},
  localStorage: {
    getItem: k => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: k => { delete store[k]; },
  },
  location: { search: '', pathname: '/', hash: '', origin: 'http://192.168.1.4:8006',
    hostname: '192.168.1.4', host: '192.168.1.4:8006' },
  history: { replaceState() {} },
  fetch: fakeFetch,
  setTimeout, clearTimeout,
  setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
  console, URLSearchParams,
};
vm.createContext(context);
vm.runInContext(code, context);

const read = expr => vm.runInContext(expr, context);
const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setTimeout(r, 0)); };
const fresh = () => el('#fresh');
const dot = () => el('#dot');

// ── 1. 取到数：时刻写出来、绿点亮 ──
await read('refresh()');
await flush();
assert.strictEqual(read('LAST_LOAD') !== null, true, 'LAST_LOAD 没记下来（顶栏那行就没有出处）');
let text = fresh().textContent;
assert(/^数据取于 \d\d:\d\d（刚刚）$/.test(text), '顶栏那行不对：' + text);
assert(!/^\s*$/.test(fresh().title || ''), '那行要有点击说明（title）');
assert.strictEqual(dot().className, 'dot on', '取到数并且内核在应答时要点绿：' + dot().className);
const loadedAt = read('LAST_LOAD');

// ── 2. 这一次取不到：那行写明原因 + 上次成功的时刻；绿点不许再亮 ──
statusError = 'connect ECONNREFUSED 127.0.0.1:9095';
await read('refresh()');
await flush();
text = fresh().textContent;
assert(text.startsWith('这次没取到数据（上次成功 '), '失败时这行必须先说失败、再说上次成功：' + text);
assert(text.includes('ECONNREFUSED'), '失败原因要照实写出来：' + text);
assert(text.includes('刚刚'), '上次成功的年龄也要写（刚刚才取过）：' + text);
assert.strictEqual(read('LAST_LOAD'), loadedAt, '失败不该把上次成功的时刻改掉');
assert(dot().className === 'dot stale', '取不到数时绿点必须是空心 stale：' + dot().className);
assert(!/dot on/.test(dot().className), '取不到数时绿点不许亮——那是上一次的结论');
assert(el('#toast').style.display === 'block', '失败也要 toast 一句（但常驻的是顶栏那行）');

// 隔一会儿再画一次（定时器那条路）：年龄变长，但「上次成功」的时刻不变。
statusError = null;
await read(`LAST_FAIL={ts:LAST_FAIL.ts,msg:LAST_FAIL.msg}; LAST_LOAD=${loadedAt - 5400}; paintFreshness()`);
await flush();
text = fresh().textContent;
assert(text.includes('1 小时前'), '年龄要按服务端那把尺写（5400 秒 = 1 小时前）：' + text);
assert(text.startsWith('这次没取到数据'), '这次没取到时不许被画成「刚取的」：' + text);

// ── 3. 从来没取到过：说「还没取到」，不写「0 秒前」这种像「此刻」的字 ──
await read('LAST_LOAD=null;LAST_FAIL=null;paintFreshness()');
text = fresh().textContent;
assert(text === '还没有取到数据', '还没取到过时要说清：' + text);
assert(!/秒前|刚刚/.test(text), '不知道就是不知道，不许写「刚刚」：' + text);

// ── 4. 缓过来：下一次取到就把「这次没取到」清掉，绿点重新亮 ──
statusError = null;
await read('refresh()');
await flush();
assert(read('LAST_FAIL') === null, '取到之后要把「这次没取到」清掉：' + JSON.stringify(read('LAST_FAIL')));
assert(el('#fresh').textContent.startsWith('数据取于 '), '缓过来要写回时刻：' + el('#fresh').textContent);
assert(dot().className === 'dot on', '缓过来绿点要重新亮：' + dot().className);

// ── 5. 设置取不到，不该把已经拿到的状态一起判成失败 ──
settingsHttp = 500; paths = [];
await read('refresh()');
await flush();
assert(read('LAST_FAIL') === null, '设置失败不该记成「这次没取到数据」：' + JSON.stringify(read('LAST_FAIL')));
assert(el('#fresh').textContent.startsWith('数据取于 '), '状态取到了就该写时刻：' + el('#fresh').textContent);
assert.strictEqual(dot().className, 'dot on', '状态取到了，绿点照亮：' + dot().className);
assert(el('#ver').textContent.includes('v1.19.33'), '状态已经取到，版本号就该画出来');
assert(paths.includes('/api/v1/portentries'), '设置失败不该把后面的请求一起掐掉（端口条目没取）');
assert(el('#toast').textContent.includes('设置没取到'), '设置那份要单独说一句：' + el('#toast').textContent);

// ── 6. Token 失效：回登录层、清掉本机 token，别让旧数冒充现况 ──
settingsHttp = 200; authHttp = 401;
el('#login').style.display = 'none';
await read('refresh()');
await flush();
assert.strictEqual(el('#login').style.display, 'flex', 'Token 失效时要回登录层');
assert(!('mpool_token' in store), '失效的 token 要从本机清掉');
assert(el('#login-msg').textContent.includes('Token 已失效'), '登录层要说明是 token 的事：' + el('#login-msg').textContent);
assert(el('#fresh').textContent.startsWith('这次没取到数据'), 'Token 失效也是「这次没取到」：' + el('#fresh').textContent);
assert(dot().className === 'dot stale', 'Token 失效时绿点也不许亮：' + dot().className);
authHttp = 200;

// ── 7. 那个定时器只重画文字，不发请求 ──
store.mpool_token = 'tok-123';
el('#login').style.display = 'flex';
paths = [];
await read('enterPanel()');
await flush();
assert.strictEqual(intervals.length, 1,
  '进面板时该起一个刷新文字的定时器（实际 ' + intervals.length + ' 个）');
const tick = intervals[0];
assert.strictEqual(tick.ms, 10000, '10 秒一次就够（这行回答的是「刚才的还是昨天的」）');
assert.strictEqual(tick.fn, read('paintFreshness'),
  '定时器只能重画那行字：换成 refresh/loadX 就等于偷偷加了轮询，而每个 /portentries 会逐口握手');
const before = paths.length;
el('#fresh').textContent = '';
tick.fn();
await flush();
assert.strictEqual(paths.length, before, '重画那行字不该发请求（实际多发了 ' + (paths.length - before) + ' 个）');
assert(el('#fresh').textContent.startsWith('数据取于 '), '重画之后那行还得在：' + el('#fresh').textContent);
await read('enterPanel()');
await flush();
assert.strictEqual(intervals.length, 1, '重复进面板不许叠出第二个定时器');

// ── 8. 一次 refresh 只取一次 /portentries ──
// 这条请求是整页最贵的：服务端 port_entries_view() 会**逐个端口**做一次 SOCKS5 握手
// （整次 2 秒预算）。以前一次 refresh 取两遍（loadPortEntries + buildApi 自己再 fetch），
// 每按一次「刷新」就白多打一轮逐口握手——而它唯一的产出只是「示例用哪个端口」。
const peCount = () => paths.filter(p => p === '/api/v1/portentries').length;
paths = [];
portentriesHttp = 200;
await read('refresh()');
await flush();
assert.strictEqual(peCount(), 1,
  '一次 refresh 只许取一次 /portentries（实际 ' + peCount() + ' 次：' + paths.join(' ') + '）');
assert(el('#api-snippets').textContent.includes('<port>'),
  '示例照样要画出来（这次有条目列表、只是空的）');
assert(el('#api-snippets').textContent.includes('还没有端口条目'),
  '真的没有条目时说「还没有端口条目」：' + el('#api-snippets').textContent.split('\n').slice(-3).join(' | '));

// 取不到的那一路：也只许打一次，并且示例要照实说「这次没拿到」——不许为了补一张示例
// 再打一轮（那轮同样逐口握手），也不许退回一个写死的端口。
portentriesHttp = 500;
paths = [];
await read('refresh()');
await flush();
assert.strictEqual(peCount(), 1,
  '取不到条目时也只许打一次（实际 ' + peCount() + ' 次：' + paths.join(' ') + '）');
assert(el('#api-snippets').textContent.includes('这次没拿到端口条目列表'),
  '取不到条目时示例要照实说这次没拿到：' + el('#api-snippets').textContent.split('\n').slice(-3).join(' | '));
assert(!/20001/.test(el('#api-snippets').textContent), '取不到条目时不许拿写死的 20001 顶上');
portentriesHttp = 200;

// ── 9. 一次「改条目」的动作也只取一次 /portentries（item 95）──
// 存 / 启停 / 删除条目会让全部 listener 拆了重建：三个处理器以前写成
// `loadPortEntries(); refresh()`，而 refresh 里又取一遍 —— 一次动作两轮逐口握手。
// 现在走 refreshAfterPortsChange()：取一次、先画表、再让 refresh 跳过这条请求。
// 这里调的是**真的处理器**（toggleEntry），不是那个 helper——否则「把重复调用加回
// 处理器」这种回退会从这条断言底下穿过去（helper 本身没变，数出来还是 1）。
portentriesHttp = 200;
statusError = null;
paths = [];
el('#ports-body').innerHTML = '';
await read('toggleEntry(22000,false)');
await flush();
assert.strictEqual(peCount(), 1,
  '一次动作只许取一次 /portentries（实际 ' + peCount() + ' 次：' + paths.join(' ') + '）');
assert(paths.includes('/api/v1/status'), '动作之后整页状态也要重取（顶栏那行与绿点）');
assert(el('#ports-body').innerHTML.length > 0, '端口表要按新的 listener 证据重画');

// /status 抖一下的时候：那张表照样得画出来——用户刚按完「保存」，最想看的就是它。
// （只靠 refresh() 的话它会在取 /status 失败那一句 return，表停在上一次的样子。）
statusError = 'connect ECONNREFUSED 127.0.0.1:9095';
paths = [];
el('#ports-body').innerHTML = '';
await read('toggleEntry(22001,true)');
await flush();
statusError = null;
assert.strictEqual(peCount(), 1,
  '/status 失败时动作也只许取一次 /portentries（实际 ' + peCount() + ' 次）');
assert(el('#ports-body').innerHTML.length > 0,
  '/status 失败不该让端口表停在上一次的样子（表是先画的，与那次刷新无关）');
assert(el('#fresh').textContent.startsWith('这次没取到数据'),
  '/status 失败仍要如实写在顶栏那行：' + el('#fresh').textContent);

// 收尾把面板恢复到「取到了」的状态，这样最后打印的那行就是正常的时刻（不是上一段的故障）。
await read('refresh()');
await flush();

console.log('panel-freshness-smoke: OK · 数据取于 / 这次没取到 / 还没取到 三种状态都验过');
console.log('  ' + el('#fresh').textContent + ' · 绿点 ' + el('#dot').className);
