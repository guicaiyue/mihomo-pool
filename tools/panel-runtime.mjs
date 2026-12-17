// 面板 smoke 共用的最小 DOM / 全局环境。模块本身来自 static/js 的真 ESM 文件，
// 这里只把 Node 里没有的浏览器全局（document/localStorage/fetch/...）补上。
export const ROOT = new URL('..', import.meta.url).pathname.replace(/\/$/, '');

export function makeEl(id, tag) {
  const el = {
    id, tagName: (tag || 'div').toUpperCase(), value: '', checked: false, disabled: false,
    textContent: '', _innerHTML: '', children: [], parentNode: null,
    dataset: {}, options: [], selectedOptions: [], style: {}, attrs: {}, title: '',
    className: '', _listeners: {},
    get firstChild() { return this.children[0] || null; },
    get innerHTML() {
      if (this.children.length) return this.children.map(c => c.outerHTML).join('');
      return this._innerHTML;
    },
    set innerHTML(v) {
      this._innerHTML = String(v == null ? '' : v);
      this.children = [];
      if (String(this.tagName || '').toUpperCase() === 'TR') {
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
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
    removeEventListener() {},
    remove() { if (this.parentNode) this.parentNode.removeChild(this); },
    scrollIntoView() {}, click() {},
    closest() { return null; },
  };
  return el;
}

export function makeDocument(extra) {
  const els = {};
  const listeners = {};
  const el = sel => {
    if (els[sel]) return els[sel];
    const m = /^#([\w-]+)$/.exec(String(sel));
    const node = makeEl(m ? m[1] : sel);
    els[sel] = node;
    if (m) els['#' + m[1]] = node;
    return node;
  };
  const document = {
    querySelector: sel => el(sel),
    querySelectorAll: () => [],
    getElementById: id => el('#' + id),
    documentElement: Object.assign(makeEl('html'), {
      getAttribute() { return 'auto'; }, setAttribute() {},
    }),
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    createElement: tag => makeEl('created', tag),
    body: makeEl('body'),
    dispatch(type, ev) { for (const fn of (listeners[type] || [])) fn(ev); },
    listeners,
    ...(extra || {}),
  };
  return { els, el, document, listeners };
}

export function installRuntime(opts) {
  const raw = opts.store || {};
  const storage = {
    getItem: k => (k in raw ? raw[k] : null),
    setItem: (k, v) => { raw[k] = String(v); },
    removeItem: k => { delete raw[k]; },
  };
  globalThis.__MPOOL_MANUAL_BOOT__ = true;
  globalThis.document = opts.document;
  const win = opts.window || { matchMedia: opts.matchMedia };
  globalThis.window = win;
  if (opts.matchMedia) globalThis.matchMedia = opts.matchMedia;
  else if (typeof win.matchMedia === 'function') globalThis.matchMedia = win.matchMedia;
  globalThis.localStorage = storage;
  globalThis.location = opts.location || {
    search: '', pathname: '/', hash: '', origin: 'http://192.168.1.4:8006',
    hostname: '192.168.1.4', host: '192.168.1.4:8006',
  };
  globalThis.history = { replaceState() {} };
  globalThis.fetch = opts.fetch;
  if (opts.setInterval) globalThis.setInterval = opts.setInterval;
  if (opts.clearInterval) globalThis.clearInterval = opts.clearInterval;
  return storage;
}

export function resp(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  };
}

export function baseSettings(extra) {
  return Object.assign({
    node_name: 'pool', max_ms: 500, keywords: '', ttl_s: 1800,
    test_url: 'https://cp.cloudflare.com/generate_204', auto_test_s: 300,
    test_parallel: 2, ipq_enabled: 1, country_zones: 0,
    country_threshold_ms: 1000, country_bindings: {},
  }, extra || {});
}

export function baseStatus(extra) {
  return Object.assign({
    runtime_ok: true, core_alive: true, mihomo_version: 'v1.19.33',
    panel_version: { commit: 'abcdef123456', date: '2026-12-13' },
    node_count: 0, port_entries: 0,
    source: null, last_error: '', port_range: { first: 22000, last: 22999 },
    core_health: { restarts: 0, failures: 0 }, state_errors: [], state_history: [],
    settings: baseSettings(),
  }, extra || {});
}

export async function flush(n = 8) {
  for (let i = 0; i < n; i++) await new Promise(r => setImmediate(r));
}
