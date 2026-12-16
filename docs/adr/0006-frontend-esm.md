# ADR 0006：前端原生 ES modules（无构建）

- 状态：已采纳（RFC v2.1，2026-12-16；M0-1 落文档）
- 关联：[`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)、[`docs/TEST_PLAN.md`](../TEST_PLAN.md)

## 背景

当前 `index.html` 3472 行，4 个 `<script>`（主题 bootstrap、约 3000 行主脚本、`land.js`/`globe.js`
classic），约 57 处内联 `on*=`（含模板生成）。主脚本难以按 presenter/format/store 单测，
每次 `test_panel_js.py` 跑 43 次 node 子进程（约 15.4s）。目标是在**不引入框架/打包器/npm
构建**的前提下拆成原生 ES modules。

## 决定

1. **无构建原生 ESM**：
   - `index.html` 保留头部小段 classic 主题 bootstrap（首帧定色）；
   - 主脚本拆 `static/js/{api,format,presenters,store,dom,pages/*,main}.js`；入口
     `<script type="module" src="/static/js/main.js"></script>`；
   - `static/land.js`/`static/globe.js` 保持 classic 与加载顺序，不擅自改 module；
     `TestGlobeWiring` 契约保留；
   - 不引入 Nx/Turborepo/Bazel/pnpm/npm install/框架/构建；Docker 运行期无需 Node。
2. **Node 解析边界**：新增 `static/js/package.json` 为嵌套
   `{"private":true,"type":"module"}`（零依赖，只影响该目录 Node 解析）；**根目录不加
   `"type":"module"`**（避免影响 `land.js`/`globe.js` 等 classic 脚本）；浏览器忽略该文件。
3. **DOM/事件约定**：
   - 内联 `on*=`（约 57 处含模板生成）改事件委托/`addEventListener`；渲染后 HTML 无 `on*=` 残留；
     保留键盘/按钮语义；
   - 纯 `format`/presenter/`store` 不引用 `document`/`fetch`/定时器，可直接 Node import；
     `api`/`store` 支持注入 `fetch`/`document`；`main` 只在 boot 读 DOM/加监听/发请求，无顶层写，
     避免顶层捕获 DOM 状态。
4. **测试收敛**：
   - `tools/panel-tests.mjs` 单 Node 进程跑 presenter/wiring/DOM 场景（设置 `globalThis.document`/
     `window`/`fetch`/`matchMedia`/`localStorage` 后动态 import，cache-busting 或 `createApp()`
     重置）；
   - 5 个旧 smoke 合为同一入口多场景；`tests/test_panel_js.py` 只留一次 Node 调用与结果解析
     （43 次子进程 -> 1）；不依赖 `vm.SourceTextModule`；Node 20 CI + Node 26 本机都验；
   - `TestPanelScript` 新契约：每个 `static/js/**/*.js` 跑 `node --check` 或 Node 20 可解析；
     相对 import 图存在、无裸模块名/外网 URL；`index.html` 只有允许的 bootstrap + module 入口且无
     `on*=` 残留；登录前静态 JS 可取、穿越 404、MIME 正确（`.js` 已映射；不选 `.mjs`）；
     auth smoke 覆盖 ESM 登录/刷新/401。
5. **审计与文档测试适配**：
   - `tools/ui-audit.mjs` 扩展到扫描 `static/js/**/*.js`（否则模板搬走后审计覆盖变空）；
     `contrast-check` 仍扫 `app.css`；
   - `tests/test_docs.py` 的 `index.html` 片段断言迁到模板模块/渲染输出，强度不降；
   - 面板样式禁令继续适用：圆角 8/10/14/999，字号 11/12/13/14/16/20/22/26/30，字重
     400/450/500/560/600/650；卡片零阴影、仅浮层 `--shadow-pop`；主按钮 brand/on-brand 零彩度；
     禁止彩色主色、渐变、发光、毛玻璃、6px 圆角、emoji 图标、页面自写颜色（只写 `var(--*)`）。
6. **面板功能**：M3-3/M4-2 增加最小“诊断”卡/入口（消费 `GET /api/v1/diagnose`，决策解释可放
   条目旁）；M4-1/M4-2 归 `docs/PR_PLAN.md`。

## 后果

- 面板保持静态直出、登录前可加载静态资源（仍受现有鉴权/路径穿越边界约束）；浏览器兼容现代
  ES modules；
- `panel_js` 测试从多子进程收敛到单进程，目标耗时 `15.4s -> ≤2s`；`ui-audit` 覆盖范围不缩小；
- 不改变部署入口/Dockerfile/依赖（运行期不需 Node）。
