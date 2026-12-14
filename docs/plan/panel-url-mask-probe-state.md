# 订阅地址全量暴露（item 149）+ 端口「测通」没有可归属状态（item 150）

> 分支 `guicaiyue/mussel`（从 origin/master `59fe9f9` 切出）。
> 只推 origin（guicaiyue/mihomo-pool fork），不碰 upstream；不动 NAS、不碰生产、不部署。

同一轮两个独立盲测发现的面板问题：

1. **item 149（P2 隐私）**：来源页把完整订阅 URL 同时当可见文本与 `title`（`index.html::sourceRowHtml`）。
   可见文本被 CSS 截断，但悬停 / 录屏 / 截图会把带 token 的完整地址露出来。
2. **item 150（P3）**：端口条目「测通」只靠 `toast()` 报进行中与结果；行内没有状态，
   条目「未生成 / 已停用 / 内核不可用」时按钮照样可点，按钮也没有 `title`。

## 基线（改前实测，origin/master `59fe9f9`）

- `index.html` 2831 行；`sourceRowHtml` 在 2482–2490，完整 URL 进可见文本 + `title`（2484）。
- `entryRows` 在 1984–1992；`pe-probe` 按钮（1989）无条件渲染，点击分支在 590–598，
  只有两条 `toast()`，没有行内状态。
- 门禁：`.venv/bin/python tests/run_all.py` → `746/746 passed`（0 skipped）；
  `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`；
  `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。

## 方案

### item 149

1. 新增纯函数 `maskUrl(u)`：只保留 `scheme://host`，路径压成 `/…`，query / hash 压成
   `?***` / `#***`；带用户名密码时压成 `***@host`；不是标准 URL 的整串写「（地址已隐藏）」，
   不把原文任何一段带出来。
2. `sourceRowHtml` 默认只渲染脱敏文本，且**不再把 URL 放进任何 `title`**；后面跟一个显式按钮
   「显示完整地址」（`aria-expanded=false`、title 只写「含 token」这类前提，不含地址）。
3. 完整地址放进紧跟主行的隐藏子行 `<tr class="url-row" hidden>`，点按钮才展开；子行里一个
   `复制` 按钮读 `<code>` 的 textContent 写剪贴板——复制也必须是显式动作，除剪贴板外不写任何地方。
   再点同一按钮收起回脱敏。

### item 150

1. 纯函数 `probeGate(e, coreUp, ui)` 给出 `{disabled,label,title}`：
   - `enabled === false` → 禁用，title 写「条目已停用」；
   - `coreUp === false`（`status.core_alive`，老服务端退回 `runtime_ok`）→ 禁用，title 写「内核不可用」；
   - `listener_ok === false` → 禁用，title 写「这一轮没生成」并带 `skip_reason`；
   - 都不成立才可测；进行中（`PROBE_UI[port].running`）按钮转「测试中…」并禁用。
   `coreUp` 未知（还没取到 /status）时不禁用：不把「没取到」当成「内核没了」。
2. 纯函数 `probeInline(e, ui)` 给行内状态文本：进行中 / 本次结果 / 服务端记的上次结果 /
   「还没测过」。通：出口 IP + 耗时 + 账号；不通：原因首行（全文进 title）；带 `age_s` 时写
   「N 分钟前」。结果元素 `div.probe-state[data-probe-port]` 留在动作列里，toast 保留。
3. 点击分支改成调用 `probeEntry(port)`：先置 running 并 `paintPortTables()`（按钮转「测试中…」），
   请求返回后把结果写进 `PROBE_UI[port]` 再重画；不重取 `/api/v1/portentries`（那条会逐口握手）。
   后端 `/api/v1/portentries/probe` 一个字不动。
4. `refresh()` 里 `status.core_alive` 的结论若与上次画表时不同，用缓存的 `PORTENTRIES`
   重画两张条目表（不重新请求接口），让禁用条件跟着内核状态走。

## todo

- [x] `maskUrl` + `sourceRowHtml`：默认脱敏、title 不含完整 URL、显式展开子行、复制走展开后的按钮
- [x] `probeGate` + `probeInline` + `probeEntry` + `paintPortTables`：三态禁用、行内进行中/结果、
      按钮 title/aria-label、`refresh()` 按内核结论重画
- [x] `tests/test_panel_js.py::TestSourceUrlMasking`：钉住「主行文本与任何 title 都不含完整 URL」、
      脱敏形态、显式展开与复制入口、非 URL 兜底
- [x] `tests/test_panel_js.py::TestPortProbeState`：钉住 disabled 三条件 + 行内结果元素 + title/aria-label
      + 进行中/成功/失败/上次结果四种文案；`TestPortEntriesWording` 与 `TestSourcePageText` 的
      被测函数清单补上新依赖（断言只增）
- [x] `tools/panel-zones-smoke.mjs`：真跑 `probeEntry(20005)` 的 running → 结果状态转换
- [x] README 同步两处口径（来源地址默认脱敏、测通行内状态与三种禁用前提）
- [x] 门禁三条真跑；界面改动连跑 `tests/test_panel_js.py` ≥3 次全绿
- [x] 推送 origin、开 PR、盯 CI 与评审

## 验收

- 来源页默认只出现 `scheme://host/…?***` 这类形态；主行与所有 `title` 里都没有路径、query、
  token 原文；点「显示完整地址」才展开，收起后回到脱敏。
- 端口页：条目未生成 / 已停用 / 内核不可用时按钮 `disabled` 且 `title` 说清前提；
  可测时点「测通」按钮转「测试中…」并禁用，返回后该行留下「出口 IP + 耗时 + 账号」或
  「不通 · 原因首行」，刷新列表后仍能从 `probe` 回看；按钮始终有 title 与 aria-label。
- 后端 probe 的路径、语义、返回字段未改；API 契约未改。
- 门禁三条 exit 0、0 skipped。

## 结果（2026-12-14）

### item 149 落点

- `index.html::maskUrl()`（新增，`sourceRowHtml` 前）：`scheme://host` + `/…` + `?***` + `#***`；
  带凭据是 `***@host`；非标准 URL 返回「（地址已隐藏）」。
- `index.html::sourceRowHtml()`：默认只渲染脱敏文本（`title` 只说「已脱敏」，不含地址）；
  显式按钮 `data-act="src-url"` 打开紧跟的 `<tr class="url-row" hidden>`，里面 `<code>` 放全文、
  `data-act="src-url-copy"` 复制（只读 `<code>` 的 textContent，只进剪贴板）。
- 点击委托：`src-url` → `toggleFullUrl()`，`src-url-copy` → `copyFullUrl()`（两函数在 `copyText` 旁）。
- `static/app.css`：`td.url` 限宽 260；`.url-btn` 另起一行；`tr.url-row` 自动高、可换行；
  `.url-full` 等宽 11px、`[hidden]` 显式 display:none。
- 用例：`TestSourceUrlMasking`（2 条）真跑 `maskUrl` / `sourceRowHtml` / `toggleFullUrl` / `copyFullUrl`，
  断言主行与所有 `title` 不含完整 URL / token / 路径 / query、展开-收起回路、复制只读 `<code>`；
  静态断言钉住旧的 `title="${esc(s.url)}"` 不再存在。

改后样例（真跑 `sourceRowHtml`）：

```
<span class="muted" title="已脱敏：只保留协议与主机，路径和参数都隐藏了">https://sub.example.com/…?***#***</span>
<button ... data-act="src-url" aria-expanded="false">显示完整地址</button>
<tr class="url-row" hidden>…<code>https://sub.example.com/api/v1/sub?token=SECRET123&amp;user=alice#frag</code>…
```

### item 150 落点

- `index.html`（`entryState` 后）新增 `coreUsable()` / `probeGate()` / `probeReasonLine()` / `probeInline()`；
  `PROBE_UI`（端口 → running/结果）与 `PAINTED_CORE` 在 `PORTENTRIES` 声明处。
- `entryRows(list,withAct,emptyText,coreUp,probeUi)`：动作列给「测通」按钮加 `title` + `aria-label` +
  按三种前提 `disabled`；按钮下 `div.probe-state[data-probe-port]` 放进行中 / 本次结果 / 上次结果 /
  「还没测过」。概览表（`withAct=false`）保持原样，不塞测通按钮。
- `paintPortTables()` + `probeEntry(port)`（`loadPortEntries` 之后）：测通前先置 running 重画，
  返回后写结果再重画；`loadPortEntries` 改调 `paintPortTables()`。`refresh()` 在
  `coreUsable()!==PAINTED_CORE` 时用缓存条目补画一次（`refreshAfterPortsChange` 先画表后刷 status）。
- `static/app.css`：`.tbl td.act .probe-state` 11px / 可换行 / 限宽 340，颜色复用 `.ok` `.err`。
- 后端 `server.py` / `mihomo_mgr.py` 未改：probe 路由仍是一行 `POOL.probe_port_entry(...)`；
  返回字段不变。
- 用例：`TestPortProbeState`（2 条）真跑 `probeGate` / `probeInline` / `entryRows`，钉住
  已停用 / 内核不可用 / 未生成三条件的 `disabled` 与 title、running 文案、成功含 IP+耗时+账号、
  失败只取原因首行、上次结果带年龄、结果元素与端口标记；静态断言钉住点击分支接 `probeEntry`、
  `refresh` 会补画、后端 probe 路由未改。`TestPortEntriesWording` / `TestSourcePageText` 的函数清单
  补上 `maskUrl` / `probeGate` / `probeInline` 等新依赖（断言未删改）。
- `tools/panel-zones-smoke.mjs`：在真实面板脚本 + 最小 DOM 上卡住 probe 接口，断言先出现
  「测试中…」+ disabled，放行后同一行留下出口 IP / 耗时 / 账号。

### 门禁（改后）

- `.venv/bin/python tests/run_all.py` → `750/750 passed`（0 skipped）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- `tests.test_panel_js` 连跑 3 次全绿：每次 `Ran 81 tests ... OK`（3/3）。
- 变异：把 item 149 的脱敏 span 换回 `title="${esc(s.url)}"` → `TestSourceUrlMasking` 红；
  删掉 item 150 的「未生成」禁用分支 → `TestPortProbeState` 红。

### PR

- https://github.com/guicaiyue/mihomo-pool/pull/118 （base `master`，head `guicaiyue/mussel`）
- CI `gate`：pass（1m15s，runs/49239800546）；`gh pr view` → `MERGEABLE`，尚无评审。
