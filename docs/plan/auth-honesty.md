# 面板鉴权说真话：没 token 就别先要 token，示例值要说清等于没有

item 112 · 2026-12-13 · 基线 `f63a271`（开工时 `origin/master` 就在这个提交）；
开 PR 前已 rebase 到 `b13b9ea`（item 110，只动 `tools/listeners-watch.py` 与它那组用例，
与本轮文件不重叠，无冲突）。

## 一、改前的事实（都实测过）

1. `server.py::Handler._authed` 第一行是 `if not TOKEN: return True`：没设
   `MPOOL_TOKEN` 时任何 token 都通过。临时目录导入真 `server.py`、`env -u MPOOL_TOKEN`
   实测：`TOKEN=''`、`_authed({'token': ['whatever']}) → True`。
2. `/api/v1/auth` 早就回 `auth_required: bool(TOKEN)`，但 `index.html` 里
   `grep -c auth_required` = **0**：`boot()` 只看 HTTP 200/401。没设 token 时服务端
   对**不带 token** 的请求也回 200，面板却仍然弹登录层；随便输一个值也 200 就进。
   服务端把答案发出来了，面板一个字没读。
3. `.env.example` 第 3 行是 `MPOOL_TOKEN=changeme`，仓库是公开的。照抄这份示例上线的人，
   拿到的是一个「任何读过仓库的人都能登录」的面板，而面板、`status`、启动日志没有一处说。
4. 面板监听 `0.0.0.0`（`server.py:45`），POST 路由能改端口条目、改设置、重载、导入订阅
   ——不是只读面板，所以「等于没有 token」的后果不是隐私，是**谁都能改这台机器上的配置**。

## 二、判据（只加「说清楚」，不改强制行为）

服务端新增一处判据 `server.py::auth_state(token=None)`，`/api/v1/status` 的 `st["auth"]`
与 `/api/v1/auth` 的回执都读它（`/api/v1/auth` 另外保留旧字段 `auth_required`，老客户端
不会因为多了字段而坏）：

```json
{"required": true|false, "weak": true|false, "reason": "人话，说清后果"}
```

| 输入 | required | weak | reason 要点 |
|---|---|---|---|
| `MPOOL_TOKEN` 留空 | `false` | `true` | 「同网段内任何人都能打开面板，改端口条目、改设置、重载配置、导入订阅」 |
| `changeme`（大小写不敏感） | `true` | `true` | 「`.env.example` 里的公开示例 token……写死在公开仓库里……等于没有 token」 |
| 自己设的强 token | `true` | `false` | 中性说明，没有警告字样 |

`weak` 的判据只有这一处：面板不重判，只把 `reason` 摆出来（item 83 的教训——同一条
规则在两处各写一份，迟早互相打脸）。

**不做的**：`_authed` 的强制行为一个字不改（没 token 照样放行）。「没 token 拒绝启动 /
拒绝请求」是行为变更，会打断现有部署，要主人拍板；这一轮只把现状说清楚。

## 三、面板

- `boot()`：URL 里没有 `?token=`、本机也没存 token 时，先**不带 token** 调一次
  `/api/v1/auth`。200 且 `auth_required` 不为真 → 服务端不要 token，直接进面板；
  401 → 照旧显示登录层。不会再有「没设 token 却先要一个 token」。
- 新增可抽取纯函数 `authBannerText(auth)`（和 `portsHint` / `freshnessText` 同一种写法）：
  `weak` 为假（或没有 auth 段）→ 返回空串；`weak` 为真 → 返回服务端 `reason`
  （服务端没给 reason 时用一句自带后果的兜底）。
- 新增 `renderAuthBanner(auth)` 画 `#auth-banner`：静态元素、红色弱底（复用
  `--danger` / `--danger-soft` 令牌）、进入面板后就挂上；`refresh()` **每次都按
  `status.auth` 重画**，所以不是「画一次、下次 refresh 就抹掉」的那种，也不是 3 秒 toast。
- 强 token / 没有 auth 段时横幅为空且 `display:none`——空态不许假警报。

## 四、文档

- `.env.example`：`MPOOL_TOKEN` 上方写清「`changeme` 是公开示例值＝等于没有 token；
  留空＝不鉴权」。
- `README.md` 鉴权段：三种状态（留空 / 示例值 / 强 token）各自的回执与面板表现；
  路由速查表补 `auth` / `required` / `weak` / `reason`。

## 五、Todo

- [x] `auth_state()` 进 `/api/v1/status` 与 `/api/v1/auth`，三种输入的字段与 reason 内容
      由用例钉住（空 token 的 reason 必须能读到「同网段」与四类可写操作）。
- [x] 真 Handler + FakePool + 真 HTTP 的端到端用例：不设 `MPOOL_TOKEN` 时 auth 段是
      `required:false, weak:true`。
- [x] `authBannerText` 纯函数用例：服务端真 reason → 可见文字；强 token → 空串；
      没有 auth 段 → 空串（不放假警报）。
- [x] `tools/panel-auth-smoke.mjs`：用最小 DOM 真跑 `index.html` 的内联脚本与 `boot()` /
      `refresh()`，四条路（无 token / 示例值 / 强 token / 401）各自断言登录层、横幅与
      「refresh 后横幅还在」。
- [x] 接线断言：`refresh()` 调 `renderAuthBanner(s.auth)`；`#auth-banner` 的 CSS 用
      `--danger` 令牌；除 `renderAuthBanner` 外没有别处把横幅藏起来。
- [x] 四处变异各自变红：① 删 weak 判据；② 面板永不显示横幅；③ 强 token 也显示横幅；
      ④ `boot()` 不读 `auth_required`（回到永远显示登录层）。每处贴红输出。
- [x] 门禁：`.venv/bin/python tests/run_all.py`（657 条基线，0 skipped）+
      `node tools/ui-audit.mjs` + `node tools/contrast-check.mjs`。
- [x] 文档与 PR：`README.md`、`.env.example`、本文件；分支 `guicaiyue/auth-honesty`，
      rebase 到最新 `origin/master` 后开 PR，盯到 CI 绿（不合并）。

## 六、基线

改前在干净 worktree（`bin/` 与 `.venv` 从主检出软链过来）跑
`env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY .venv/bin/python tests/run_all.py`：

```
Ran 657 tests in 38.690s
OK
mihomo-pool tests: 657/657 passed
```

## 七、自证

### 四处变异（就地改、跑对应用例、还原；server.py 变异前后都清 `__pycache__`）

| # | 变异 | 红在哪 | 红输出要点 |
|---|---|---|---|
| ① | `server.py`：`if raw.strip().lower() in EXAMPLE_TOKENS:` → `if False:` | 3 条 | `FAIL: test_example_token_is_weak_case_insensitive`（`示例值 'changeme' 必须被判成 weak`）、`test_auth_endpoint_carries_the_verdict`、面板驱动 `FAIL 示例值的横幅要说清是公开示例值、等于没有 token` |
| ② | `index.html`：`authBannerText` 永远 `return ''` | 2 条 | `FAIL 空 token 的横幅要写到「同网段」 → `、`FAIL: test_auth_banner_smoke_passes`、`no-token: 进面板后要有红色横幅` |
| ③ | `index.html`：`if(!auth)return ''`（忽略 `weak`） | 2 条 | `FAIL 强 token 不许有横幅 → 已设置 MPOOL_TOKEN：面板与 API 需要 token。`、`strong-token: 强 token 时一条横幅都不许有` |
| ④ | `index.html`：删掉 `boot()` 里不带 token 的那次探测 | 2 条 | `AssertionError: "fetch('/api/v1/auth')" not found in "function boot()…"`、`no-token: 服务端不要求鉴权时不许先弹登录层` |

### 端到端原文（真 `server.py` + `FakePool` + 真 HTTP，`env -u MPOOL_TOKEN`）

```
TOKEN=''
GET /api/v1/auth -> 200
{"ok": true, "auth_required": false, "nodes": 2, "required": false, "weak": true,
 "reason": "服务端没有设置 MPOOL_TOKEN：同网段内任何人都能打开面板，改端口条目、改设置、重载配置、导入订阅。"}
GET /api/v1/status -> 200
status.auth = {"required": false, "weak": true,
 "reason": "服务端没有设置 MPOOL_TOKEN：同网段内任何人都能打开面板，改端口条目、改设置、重载配置、导入订阅。"}
```

同一套真 Handler 下：`MPOOL_TOKEN=ChangeMe` → `/api/v1/auth` 200 且
`{"required": true, "weak": true, "reason": "还在用 .env.example 里的公开示例 token…"}`；
不带 token 的探测是 401。`MPOOL_TOKEN=s3cret-abc-123` → `{"required": true, "weak": false,
"reason": "已设置 MPOOL_TOKEN：面板与 API 需要 token。"}`，没有警告字样。

### 门禁（rebase 前连跑三次全绿；rebase 到 `b13b9ea` 后重跑一次，下面是那次输出）

```
Ran 671 tests in 45.763s
OK
mihomo-pool tests: 671/671 passed
52 pass / 0 warn / 0 fail  ·  14 项检查域
42/42 过 4.5:1
```

用例：`f63a271` 基线 657 条；rebase 到 `b13b9ea` 后 master 是 661 条（item 110 新增 4 条）；
本轮新增 10 条（`TestAuthHonesty` 7 条 + `TestPanelAuthBanner` 2 条 +
`TestPanelSmokeScripts.test_auth_banner_smoke_passes` 1 条）→ 671 条，0 skipped。
