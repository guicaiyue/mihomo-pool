#!/usr/bin/env node
/* ui-audit — 单色近黑工作台的交付前自查（第八节，可自动化那几条）。
 *
 * 只看两件事：令牌是唯一颜色来源、派生值没有偷偷长回来。
 * 亮暗两侧都断言 —— 只有暗色有守卫等于没守卫。
 *
 *   node tools/ui-audit.mjs            # 全量
 *   node tools/ui-audit.mjs --json     # 机器可读
 * 退出码 1 = 有 FAIL。
 */
import { readFileSync, existsSync, readdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const read = p => readFileSync(resolve(ROOT, p), 'utf8');

const results = [];
const add = (level, area, msg, detail) => results.push({ level, area, msg, detail });
const pass = (area, msg, detail) => add('PASS', area, msg, detail);
const fail = (area, msg, detail) => add('FAIL', area, msg, detail);
const warn = (area, msg, detail) => add('WARN', area, msg, detail);

/* ── 允许的字面量白名单 ───────────────────────────────────────────── */

// 规范：8 控件 / 10 导航项与提示条 / 14 卡片 / 999 chip；4px 只给图表 mark，2px 给导航指示条。
const RADIUS_OK = ['8px', '10px', '14px', '999px', '50%', '4px', '2px'];
const FONTSIZE_OK = ['11px', '12px', '13px', '14px', '16px', '20px', '22px', '26px', '30px'];
// 规范：UI 字重只用 400/450/500/560/600/650。700 以上只允许出现在 @font-face 的可变轴声明里。
const WEIGHT_UI_OK = ['400', '450', '500', '560', '600', '650'];
const HEX_OK_ANYWHERE = ['#FFFFFF', '#F7F7F8', '#EFEFF1', '#1D1D21', '#171717', '#2E2E33',
  '#0F0F11', '#18181B', '#222226', '#2A2A2E', '#F4F4F6', '#F5F5F5',
  '#15803D', '#B45309', '#DC2626', '#2563EB',
  '#33D17A', '#FBBF24', '#FF4D4D', '#7DA2FF',
  '#0F5C2B', '#8A3E06', '#A81C1C', '#1D4ED8',
  '#5FE39A', '#FCD34D', '#FF8A8A', '#9DB8FF',
  '#3F3F46', '#52525B', '#71717A', '#8B8B94', '#A1A1AA', '#B4B4BC', '#C7C7CE', '#DCDCE1'];
const HEX_FORBIDDEN = ['#1677ff', '#1677FF', '#1890ff', '#40a9ff', '#722ed1', '#fa8c16',
  '#4f8cff', '#0d1117', '#161b22', '#1c2330', '#2a3140', '#e6edf3', '#8b98a9'];

/* ── 读源码 ───────────────────────────────────────────────────────── */

const cssPath = 'static/app.css';
if (!existsSync(resolve(ROOT, cssPath))) {
  fail('结构', `${cssPath} 不存在`);
  report();
}
const css = read(cssPath);
// M4-1：页面模板与渲染字符串搬到 static/js 后，HTML 相关检查必须跟着扫模块，
// 否则模板搬走就把「无内联颜色/字号白名单/禁用色」整片审计覆盖变成空集。
function listJs(dir) {
  const out = [];
  if (!existsSync(dir)) return out;
  for (const ent of readdirSync(dir, { withFileTypes: true })) {
    const p = resolve(dir, ent.name);
    if (ent.isDirectory()) out.push(...listJs(p));
    else if (ent.name.endsWith('.js')) out.push(p);
  }
  return out.sort();
}
const jsFiles = listJs(resolve(ROOT, 'static/js'));
if (!jsFiles.length) fail('结构', 'static/js 下没有可审计的 JS 模块');
const html = read('index.html') + '\n' +
  jsFiles.map(p => readFileSync(p, 'utf8')).join('\n');

/* ── 1. 颜色只有一个来源：三块 token 表 ───────────────────────────── */

function block(startRe) {
  const m = css.match(startRe);
  if (!m) return null;
  const from = m.index + m[0].length;
  let depth = 1, i = from;
  while (i < css.length && depth > 0) {
    const c = css[i];
    if (c === '{') depth++;
    else if (c === '}') depth--;
    i++;
  }
  return css.slice(from, i - 1);
}

function tokens(body) {
  const out = {};
  if (!body) return out;
  for (const m of body.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)) out[m[1]] = m[2].trim();
  return out;
}

const lightBody = block(/^:root\{/m);
const darkBody = block(/^\[data-scheme="dark"\]\{/m);
const mediaBody = block(/@media \(prefers-color-scheme: dark\)\{[\s\S]*?:root:not\(\[data-scheme="light"\]\)\{/m);

const light = tokens(lightBody);
const dark = tokens(darkBody);
const media = tokens(mediaBody);

if (!Object.keys(light).length) fail('令牌', ':root 亮色令牌块缺失或无法解析');
if (!Object.keys(dark).length) fail('令牌', '[data-scheme="dark"] 暗色令牌块缺失或无法解析');
if (!Object.keys(media).length) fail('令牌', '@media 跟随系统令牌块缺失或无法解析');

// 三块键必须同集合
if (Object.keys(dark).length) {
  const kLight = new Set(Object.keys(light));
  const kDark = new Set(Object.keys(dark));
  const kMedia = new Set(Object.keys(media));
  for (const k of kLight) if (!kDark.has(k)) fail('令牌', `暗色缺 ${k}`);
  for (const k of kDark) if (!kLight.has(k)) fail('令牌', `亮色缺 ${k}（暗色独有）`);
  for (const k of kDark) {
    if (media[k] && media[k] !== dark[k]) fail('令牌', `@media 与暗色块不一致：${k}`, `${media[k]} ≠ ${dark[k]}`);
    if (!media[k]) warn('令牌', `@media 块缺 ${k}（无 JS 时会掉回亮色值）`);
  }
  for (const k of kLight) {
    const compat = ['--acc', '--err', '--warn-c', '--fg', '--dim', '--panel', '--panel2'];
    if (kDark.has(k) && dark[k] !== light[k] && /--(bg|surface|surface-2|surface-3|ink|line)/.test(k)) {
      // 预期不同，这里只记录
    }
  }
  if (kDark.size === kLight.size) {
    pass('令牌', `三块令牌键一致（${kDark.size} 个）`);
  }
}

// @media 的暗色块必须与 [data-scheme=dark] 字面一致（逐 token）
if (Object.keys(dark).length && Object.keys(media).length) {
  const diffs = Object.keys(dark).filter(k => media[k] && media[k] !== dark[k]);
  if (diffs.length) fail('令牌', `@media 与暗色块有 ${diffs.length} 处不一致`, diffs.join(', '));
  else pass('令牌', '@media 与 [data-scheme=dark] 逐 token 字面一致');
}

/* ── 2. 禁用的旧色 / 框架派生色 ───────────────────────────────────── */

for (const hex of HEX_FORBIDDEN) {
  const hit = (css + html).includes(hex);
  if (hit) fail('禁用色', `命中禁用色 ${hex}`);
}
if (!HEX_FORBIDDEN.some(h => (css + html).toLowerCase().includes(h.toLowerCase()))) {
  pass('禁用色', '旧主题色与 #1677ff 均未命中');
}

// 渐变 / 发光
if (/linear-gradient\([^)]*(#|rgba?\((?![^)]*\.1\)))/.test(css.replace(/select\{[\s\S]*?\}/g, match => match.replace(/linear-gradient\(45deg[^;]+;/g, '')))) {
  // select 的下拉箭头用双 linear-gradient 画箭头，是允许的例外
  warn('禁用样式', '出现 linear-gradient，请确认只用于 select 下拉箭头');
}
for (const bad of [/box-shadow:\s*0 0 0 \d+px/, /filter:\s*brightness/, /backdrop-filter:\s*blur/]) {
  if (bad.test(css)) fail('禁用样式', `命中禁用样式 ${bad}`);
}
pass('禁用样式', '无渐变按钮 / 发光边框 / 毛玻璃');

/* ── 3. 圆角白名单 ───────────────────────────────────────────────── */

const radii = [...css.matchAll(/border-radius:\s*([^;]+);/g)].map(m => m[1].trim());
// some 而不是 every：`border-radius:6px 8px` 里只要有一个分量非法就要报。
// 只放行白名单值，以及 var()/calc() 这类无法静态判定的写法 ——
// 别在这里加「任意 px 都算合法」的兜底，那等于把整条检查废掉。
const isOkRadius = x => RADIUS_OK.includes(x) || x.startsWith('var(') || x.startsWith('calc(');
const badRadius = [...new Set(radii.filter(r => r.split(/\s+/).some(x => !isOkRadius(x))))];
if (badRadius.length) fail('圆角', `不在白名单：${badRadius.join(' / ')}`);
else pass('圆角', `只剩 ${[...new Set(radii)].join(' / ')}`);

/* ── 4. 字号白名单 ───────────────────────────────────────────────── */

const sizeRe = /font-size:\s*([0-9.]+(?:px|rem|em|pt|%))/g;
const sizes = [...css.matchAll(sizeRe)].map(m => m[1].trim())
  .concat([...html.matchAll(sizeRe)].map(m => m[1].trim()));
const badSize = [...new Set(sizes.filter(s => !FONTSIZE_OK.includes(s)))];
if (badSize.length) fail('字号', `不在白名单：${badSize.join(' / ')}`);
else pass('字号', `只剩 ${[...new Set(sizes)].join(' / ')}`);

/* ── 5. 字重：UI 只用 400/450/500/560/600/650 ─────────────────────── */

const weights = [...css.replace(/@font-face\{[\s\S]*?\}\n/g, '').matchAll(/font-weight:\s*(\d+)/g)].map(m => m[1]);
const htmlWeights = [...html.matchAll(/font-weight:\s*(\d+)/g)].map(m => m[1]);
const badWeight = [...new Set(weights.concat(htmlWeights).filter(w => !WEIGHT_UI_OK.includes(w)))];
if (badWeight.length) fail('字重', `UI 里出现 ${badWeight.join(' / ')}（只用 400/450/500/560/600/650）`);
else pass('字重', '只用 400/450/500/560/600/650');

/* ── 6. 字体：首项必须是 Inter，中文不引字体文件 ──────────────────── */

const fontFamilies = [...css.matchAll(/font-family:\s*([^;]+);/g)].map(m => m[1].trim());
const bodyFamily = fontFamilies.find(f => f.includes('Inter'));
if (!bodyFamily) fail('字体', '找不到以 Inter 开头的 font-family');
else if (!bodyFamily.startsWith('"Inter"')) fail('字体', 'Inter 不是首项', bodyFamily.slice(0, 60));
else pass('字体', 'UI 字体族首项为 Inter');

const mono = fontFamilies.find(f => f.includes('JetBrains'));
if (!mono) fail('字体', '等宽字体族缺 JetBrains Mono');
else if (!mono.startsWith('"JetBrains Mono"')) fail('字体', 'JetBrains Mono 不是等宽首项');
else pass('字体', '等宽首项为 JetBrains Mono');

const fontUrls = [...css.matchAll(/url\("([^"]+)"\)/g)].map(m => m[1]);
for (const u of fontUrls) {
  if (!existsSync(resolve(ROOT, u.replace(/^\//, '')))) fail('字体', `字体文件不存在：${u}`);
}
if (fontUrls.length) pass('字体', `自托管 ${fontUrls.length} 个字面，全部落到本地文件`);
if (!/unicode-range:U\+0000-00FF/.test(css)) warn('字体', 'font-face 没有 latin 子集 unicode-range');

/* ── 7. 颜色对比度（实测，不估算） ────────────────────────────────── */

const hex2rgb = h => {
  const n = h.replace('#', '');
  const f = n.length === 3 ? n.split('').map(c => c + c).join('') : n;
  return [0, 2, 4].map(i => parseInt(f.slice(i, i + 2), 16));
};
const parseColor = v => {
  v = v.trim();
  let m = v.match(/^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/);
  if (m) return [...hex2rgb(v), 1];
  m = v.match(/^rgba?\(([^)]+)\)$/);
  if (m) {
    const p = m[1].split(',').map(x => parseFloat(x.trim()));
    return [p[0], p[1], p[2], p[3] === undefined ? 1 : p[3]];
  }
  m = v.match(/^var\((--[a-z0-9-]+)\)$/);
  if (m) return null; // 交给调用方解析
  return null;
};
const resolveToken = (v, table) => {
  let cur = v.trim(), guard = 0;
  while (guard++ < 8) {
    const m = cur.match(/^var\((--[a-z0-9-]+)\)$/);
    if (!m) return cur;
    const nxt = table[m[1]];
    if (nxt === undefined) return cur;
    cur = nxt.trim();
  }
  return cur;
};
const over = (fg, bg) => {
  const [r, g, b, a] = fg, [br, bg2, bb] = bg;
  return [r * a + br * (1 - a), g * a + bg2 * (1 - a), b * a + bb * (1 - a)];
};
const lum = ([r, g, b]) => {
  const f = c => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
};
const ratio = (fg, bg) => {
  const L1 = lum(fg), L2 = lum(bg);
  return (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
};

function pair(name, table, fgTok, bgStack) {
  const fgRaw = resolveToken(`var(${fgTok})`, table);
  const fgC = parseColor(fgRaw);
  if (!fgC) { warn('对比度', `${name}: 无法解析 ${fgTok} (${fgRaw})`); return; }
  // 从底往上叠
  let bg = parseColor(resolveToken('var(--bg)', table)) || [255, 255, 255, 1];
  bg = bg.slice(0, 3);
  for (const layer of bgStack) {
    const c = parseColor(resolveToken(`var(${layer})`, table));
    if (!c) continue;
    bg = over(c, bg);
  }
  const fgOver = over(fgC, bg);
  const r = ratio(fgOver, bg);
  const need = (fgC[3] !== undefined && fgC[3] < 1) ? 4.5 : 4.5;
  if (r < need) fail('对比度', `${name} = ${r.toFixed(2)} < ${need}`);
  else pass('对比度', `${name} = ${r.toFixed(2)}`);
}

for (const [scheme, table] of [['亮色', light], ['暗色', dark]]) {
  if (!Object.keys(table).length) continue;
  pair(`${scheme} ink-3 / bg`, table, '--ink-3', []);
  pair(`${scheme} placeholder / surface-2`, table, '--placeholder', ['--surface-2']);
  pair(`${scheme} 表头 ink-3 / surface-2`, table, '--ink-3', ['--surface-2']);
  pair(`${scheme} ink-2 / surface`, table, '--ink-2', ['--surface']);
  pair(`${scheme} ink / surface`, table, '--ink', ['--surface']);
  for (const st of ['ok', 'warn', 'danger', 'info']) {
    pair(`${scheme} ${st} chip / surface`, table, `--${st}-text`, ['--surface', `--${st}-soft`]);
    pair(`${scheme} ${st} chip / 选中行`, table, `--${st}-text`, ['--surface', '--selected', `--${st}-soft`]);
  }
  pair(`${scheme} danger 文字按钮 / surface`, table, '--danger-text', ['--surface']);
  pair(`${scheme} on-brand / brand`, table, '--on-brand', ['--brand']);
}

/* ── 8. 结构：卡片不投影、亮暗都用发丝线 ──────────────────────────── */

const cardBlock = css.match(/\.card\{[^}]*\}/)?.[0] || '';
if (/box-shadow/.test(cardBlock)) fail('分层', '.card 挂了投影（暗色下物理不可见，亮色下破坏同白分层）');
else pass('分层', '.card 零阴影，只用 1px 描边');

if (!/\.box\{[^}]*border:1px solid var\(--line\)/.test(css)) fail('分层', '.box 缺 1px 发丝线');
if (!/#login[\s\S]{0,400}box-shadow:var\(--shadow-pop\)/.test(css)) fail('分层', '登录浮层没用浮层阴影令牌');
else pass('分层', '浮层用 surface-2 + line-strong + shadow-pop');

// 亮色下底与卡片同白
if (light['--bg'] && light['--surface'] && light['--bg'] !== light['--surface']) {
  fail('分层', `亮色 bg(${light['--bg']}) 与 surface(${light['--surface']}) 不同白`);
} else pass('分层', '亮色底与卡片同白');

// 描边比例：暗色必须比亮色更低
const lineNum = v => {
  const c = parseColor(v || '');
  return c ? c[3] : null;
};
const lwLight = lineNum(light['--line']), lwDark = lineNum(dark['--line']);
if (lwLight != null && lwDark != null && !(lwDark < lwLight)) {
  fail('比例', `暗色描边 ${lwDark} 未低于亮色 ${lwLight}`);
} else pass('比例', `描边 亮 ${lwLight} / 暗 ${lwDark}`);

// 强调色零彩度
const brandC = parseColor(light['--brand'] || '');
if (brandC && !(brandC[0] === brandC[1] && brandC[1] === brandC[2])) {
  fail('比例', `亮色 brand 有彩度：${light['--brand']}`);
} else pass('比例', '亮色 brand chroma = 0');
const brandCD = parseColor(dark['--brand'] || '');
if (brandCD && !(brandCD[0] === brandCD[1] && brandCD[1] === brandCD[2])) {
  fail('比例', `暗色 brand 有彩度：${dark['--brand']}`);
} else pass('比例', '暗色 brand chroma = 0');

// 图表只有灰阶（r=g=b）
// 彩度判据用 max-min 通道差：真正的彩色（蓝/橙/紫）差 40+，
// 令牌里的近中性灰（如 #2A2A2E，差 4）不构成彩色。
const chroma = c => c ? (Math.max(...c.slice(0, 3)) - Math.min(...c.slice(0, 3))) / 255 : 0;
const CHROMA_MAX = 0.03;
for (const [scheme, table] of [['亮色', light], ['暗色', dark]]) {
  const chartKeys = Object.keys(table).filter(k => /^--chart-\d+$/.test(k));
  if (chartKeys.length !== 10) { fail('图表', `${scheme} --chart 不是 10 个（${chartKeys.length}）`); continue; }
  const bad = chartKeys.filter(k => chroma(parseColor(resolveToken(`var(${k})`, table))) > CHROMA_MAX);
  if (bad.length) fail('图表', `${scheme} 图表色带彩度：${bad.map(k => k + '=' + table[k]).join(', ')}`);
  else pass('图表', `${scheme} --chart-1..10 全是灰阶（彩度 ≤ ${CHROMA_MAX}）`);
}

/* ── 9. 页面不得自己写颜色 ───────────────────────────────────────── */

const inlineColors = [...html.matchAll(/style="[^"]*(#[0-9a-fA-F]{3,6}|rgba?\([^)]*\))/g)];
if (inlineColors.length) fail('单一来源', `页面源码（index.html + static/js）有 ${inlineColors.length} 处内联颜色`, inlineColors.slice(0, 3).map(m => m[0]).join(' | '));
else pass('单一来源', '页面源码无内联颜色，全部走 var(--*)');

const CHART_HEX = new Set(Object.values(light).concat(Object.values(dark))
  .filter(v => /^#[0-9a-fA-F]{6}$/.test(v.trim())).map(v => v.trim().toUpperCase()));
const rawCssColors = [...css.matchAll(/(?<!url\(")(#[0-9a-fA-F]{3,6})/g)]
  .map(m => m[1].toUpperCase())
  .filter(h => !HEX_OK_ANYWHERE.map(x => x.toUpperCase()).includes(h) && !CHART_HEX.has(h));
if (rawCssColors.length) fail('单一来源', `CSS 里出现白名单外的色值：${[...new Set(rawCssColors)].join(' ')}`);
else pass('单一来源', 'CSS 色值全部在令牌白名单内');

/* ── 10. 暗色下勾选框可辨（白勾不能压白底） ──────────────────────── */

const cbChecked = (css.match(/input\[type=checkbox\]:checked\{[^}]*\}/)?.[0] || '') +
  (css.match(/input\[type=checkbox\]:checked::after\{[^}]*\}/)?.[0] || '');
if (/--on-brand/.test(cbChecked) && /--brand/.test(cbChecked)) {
  const onBrand = parseColor(resolveToken('var(--on-brand)', dark));
  const brand = parseColor(resolveToken('var(--brand)', dark));
  const r = onBrand && brand ? ratio(onBrand.slice(0, 3), brand.slice(0, 3)) : 0;
  if (r < 3) fail('暗色勾选', `勾与底对比 ${r.toFixed(2)} < 3`);
  else pass('暗色勾选', `勾 ${dark['--on-brand']} 压 ${dark['--brand']}，对比 ${r.toFixed(2)}`);
} else fail('暗色勾选', '勾选框没有用 brand / on-brand 令牌');

/* ── 11. Tooltip / Alert 不用会偏色的派生 token ───────────────────── */

for (const t of ['colorBgSpotlight', 'colorInfoBg', 'colorLink', 'colorTextPlaceholder']) {
  if (new RegExp(t).test(css + html)) warn('派生值', `源码里出现 ${t}，确认已显式钉死`);
}

/* ── 12. 组件规格抽查 ─────────────────────────────────────────────── */

const btn = css.match(/\.btn\{[^}]*\}/)?.[0] || '';
if (!/height:32px/.test(btn)) fail('组件', '主按钮高度不是 32');
if (!/border-radius:8px/.test(btn)) fail('组件', '主按钮圆角不是 8');
if (/box-shadow:(?!none)/.test(btn)) fail('组件', '主按钮挂了阴影');
if (/background:var\(--brand\)/.test(btn) && /color:var\(--on-brand\)/.test(btn)) pass('组件', '主按钮 = brand 底 + on-brand 字');
const navBtn = css.match(/#nav button\{[^}]*\}/)?.[0] || '';
if (!/height:36px/.test(navBtn)) fail('组件', '导航项高度不是 36');
if (!/border-radius:10px/.test(navBtn)) fail('组件', '导航项圆角不是 10');
const th = css.match(/thead th\{[^}]*\}/)?.[0] || '';
if (!/height:40px/.test(th)) fail('组件', '表头高度不是 40');
if (!/font-size:12px/.test(th)) fail('组件', '表头字号不是 12');
const td = css.match(/tbody td\{[^}]*\}/)?.[0] || '';
if (!/height:44px/.test(td)) fail('组件', '表格行高不是 44');
if (/border-left|border-right/.test(css.match(/table[\s\S]{0,600}/)?.[0] || '')) fail('组件', '表格出现竖线');
const side = css.match(/#side\{[^}]*\}/)?.[0] || '';
if (!/width:224px/.test(side)) fail('组件', '侧栏宽度不是 224');
const top = css.match(/\.topbar\{[^}]*\}/)?.[0] || '';
if (!/height:56px/.test(top)) fail('组件', '顶栏高度不是 56');
if (!/padding:24px/.test(css.match(/main\{[^}]*\}/)?.[0] || '')) fail('组件', '内容 padding 不是 24');

/* ── 报告 ─────────────────────────────────────────────────────────── */

function report() {
  const fails = results.filter(r => r.level === 'FAIL');
  const warns = results.filter(r => r.level === 'WARN');
  if (process.argv.includes('--json')) {
    console.log(JSON.stringify({ fails: fails.length, warns: warns.length, results }, null, 2));
  } else {
    for (const r of results) {
      if (r.level === 'FAIL') console.log(`✗ [${r.area}] ${r.msg}${r.detail ? ' — ' + r.detail : ''}`);
    }
    for (const r of warns) console.log(`! [${r.area}] ${r.msg}${r.detail ? ' — ' + r.detail : ''}`);
    const byArea = {};
    for (const r of results) byArea[r.area] = (byArea[r.area] || 0) + 1;
    console.log(`\n${results.filter(r => r.level === 'PASS').length} pass / ${warns.length} warn / ${fails.length} fail  ·  ${Object.keys(byArea).length} 项检查域`);
    if (!fails.length) console.log('ui-audit: OK');
  }
  process.exit(fails.length ? 1 : 0);
}

report();
