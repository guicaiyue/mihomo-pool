# 端口条目表把「判不了」画成绿色「运行中」

> 分支 `guicaiyue/entry-state-unchecked`（从 master `48afa9b` 切出）。
> 只推 origin，不碰 upstream；不动 NAS、不碰生产。

`listener_ok` 只说明「内核把配置收下了」；这个口上到底是谁在应答看 `listener_state`。
`unknown`（连上不回话 / 超时 / 回话不是 SOCKS5）与 `null`（这一轮没查到：内核没应答，
或逐口核对的预算用完）都是「判不了 / 没查」，但 `index.html::entryState()` 把它们和
`ok` 一起落到最后那句绿色 `badge on` + 「运行中」上——那不是不报警，那是一句确认。

## 基线（改前实测，master `48afa9b`）

`entryState()` 直接喂 payload：

```
unknown  label=[运行中]  class=badge on  title=端口 22005 没问清是谁在应答
null     label=[运行中]  class=badge on  title=这条的监听状态没查：…
ok       label=[运行中]  class=badge on
foreign  label=[端口被别的服务占着]  class=badge off
none     label=[端口没在监听]        class=badge off
```

门禁改前：`tests/run_all.py` → `733/733 passed`（0 skipped）；
`node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`；
`node tools/contrast-check.mjs` → `42/42 过 4.5:1`。

## 方案

1. `entryState()` 在 `!listener_ok`、`foreign` / `none`、chain 三态之后加第三种：
   `listener_state` 为 `unknown` / `null`（含字段缺失）时给**中性**徽标「未核清」
   （`badge plain`，不是 `badge off` 红、也不是 `badge on` 绿）。`title` 说清
   「内核收下了配置，但口上是谁在应答没核清」，unknown 与 null 的原因分开写，
   并保留服务端 `bind_note`。`ok` 仍是绿「运行中」；`已停用` / `skip_reason` /
   `!listener_ok` 的优先级不动（停用最先、skip 优先于「没核清」）。
2. 复制出去的地址（`credsText()`）在 unknown / null 上照给地址，但加一行**普通 `#` 注释**
   （不是 `# ⚠` 报警）：这次没核清 / 没查到口上是谁，别当成已经确认。与
   `apiSampleIntro()` 现有那句「这次没查到谁在应答（不是故障…）」同一口径。
   `credsWarn()` 的报警集合不动（unknown / null 仍返回空串，不挂红徽标）。
3. `apiSampleIntro()` 已符合口径（unknown / null 都写「这次没查到谁在应答（不是故障…）」）；
   不改措辞，只补一条 unknown 的断言把它钉住。
4. README「分配 API」里讲 `listener_state` 与三处改口的那段改用新口径。

## todo

- [x] `entryState()`：unknown / null 不再落到绿色「运行中」，改中性短徽标「未核清」+ 长 title
- [x] `credsText()`：unknown / null 的复制文本里加一行「这次没核清 / 没查到」的普通注释，地址照给
- [x] `apiSampleIntro()`：核过已符合口径，补 unknown 断言（不改措辞）
- [x] `tests/test_panel_js.py::TestEntryStateWording`：旧的两条「unknown 必须含运行中」改成新口径，
      注释写清「unknown 不报警 ≠ unknown 说在跑」；ok 仍要求 `badge on`，foreign / none 要求 `badge off`；
      停用 / skip_reason / !listener_ok 三条优先级各加一条「listener_state 是 unknown 也照样先报」
- [x] `TestCredsDialogWording`：unknown / null 的复制文本有「没核清 / 没查到」注释、无 `⚠`、地址照给
- [x] 变异：把 `entryState()` 换回 master 写法，同一条用例必须红（贴红）；换回新版必须绿
- [x] 门禁三条真跑：`tests/run_all.py`（0 skipped）、`ui-audit.mjs`、`contrast-check.mjs`
- [x] README 与 plan 同步新口径，清掉工作区残留（.venv / bin 是 gitignore 的本地软链）

## 验收

- unknown / null：徽标文本不含「运行中」、class 不含 `badge on` 且不含 `badge off`；
  title 有「没核清 / 没问清」与「配置被收下」这层意思。
- ok 仍「运行中」且 `badge on`；foreign / none 仍红并点名；已停用、skip_reason、
  `!listener_ok` 三条优先级不变。
- 复制文本：unknown / null 地址照给、带「没核清 / 没查到」普通注释、不带 `# ⚠`。
- 旧写法喂新用例变红；三条门禁全绿，0 skipped。

## 结果（2026-12-13）

改后 `entryState()` 真跑输出：

```
unknown  html=<span class="badge plain" title="内核收下了配置（listener_ok），但口上是谁在应答没核清：连上了却没回话 / 超时，或回话不是本池的 SOCKS5 握手。不是故障，也不等于本池 listener 在跑。（端口 22005 没问清是谁在应答……）">未核清</span>
null     html=<span class="badge plain" …>未核清</span>
ok       html=<span class="badge on" title="这个口由本池内核的 listener 应答（SOCKS5 握手有回应）">运行中</span>
foreign  html=<span class="badge off clip" …>端口被别的服务占着</span>
none     html=<span class="badge off clip" …>端口没在监听</span>
```

复制文本（`credsText`）：unknown / null 在地址前多一行
`# 注意：端口 22005 连上了没回话 / 超时，没核清是谁在应答——地址照给，但连之前别当成已经确认。`
（普通注释，不是 `# ⚠`）；ok 不变，foreign / none 仍是 `# ⚠`。

- 变异：`index.html` 换回 master 的 `entryState()` → `TestEntryStateWording` 红
  （`FAIL unknown 绝不许说「运行中」→ 运行中` 等 10 条）；换回新版 → 绿。
- `tests/run_all.py` → `733/733 passed`（0 skipped）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 只有 `unknown` / `null` 换了说法；`mihomo_mgr.py` 与服务端字段语义没动。
