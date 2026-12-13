# 链式推荐的三个数：把「截断后的一小段」和「全部」分开说（item 100）

> 分支 `fix/chain-suggest-truth`（从 origin/master a144a62 切出）。只推 origin，不碰 upstream。

## 基线（动手前实测，2026-12-13）

301 节点、绝大多数超时的生产形状下，点「给超时 / 慢节点找中转」看到的是：

| 面板上写的 | 实际 | 代码位置 |
|---|---|---|
| 「有测速数值的中转 64 个」 | 64 是**有数值的节点数**；真正挑中转的只有里面延迟最低的 **20** 个 | `mihomo_mgr.py` `alive[:20]`（硬编码） |
| 「待救 12 个」 | 12 是 `out[:limit]` **之后**的条数（面板 `limit=12`）；真正超门限/超时的可能是 200+ | `mihomo_mgr.py` `out[:limit]`，`index.html` `?limit=12` |
| 「全部自动试并建条目」 | 只建表里那 12 条：`CHAIN_SUGGEST` 就是这个截断后的数组 | `index.html` 按钮与 `applyChainPlans()` |
| 空表「没有需要救的节点（全部在门限内）」 | `out` 空就写这句；猜不出位置的目标被 `continue` 跳过，全被跳过时也在说「全部在门限内」 | `index.html` 空态，`mihomo_mgr.py` `geo is None: continue` |
| 每条给 3 个候选 | `cands[:3]`，回执与面板都不说 | `mihomo_mgr.py` `cands[:3]` |

回执字段只有 `targets` / `alive` / `max_ms` / `delays_ts` / `delays_age_s`：没有「截断前多少条」、
「中转池多大」、「多少因没位置被跳过」，面板就算想说真话也没有数。

## 方案

只加**报告**，不动**判据**：中转池还是 20 个、每条还是 3 个候选、`limit` 还是调用方给的
（路由默认 10、面板 12）。把这几个数分开给，让面板和程序都能看出「取了哪些、截掉了多少」。

### 服务端 `suggest_chains()`

新增两个模块常量（原先是硬编码字面量）：

- `TRANSIT_POOL = 20`：拿有延迟的节点里最快的多少个当中转；
- `CANDIDATES_PER_TARGET = 3`：每条目标给几个候选。

回执新增字段（语义都能量出来，全部是真实整数；时刻类字段仍允许 `None`）：

| 字段 | 含义 |
|---|---|
| `alive` | 有测速数值的节点数（**语义不变**，超门限的也在里面） |
| `transits_used` | 真正被当中转算过的池大小 = `min(TRANSIT_POOL, alive)` |
| `needing` | 截断**前**需要救的节点数（超时 + 超门限），**含**下面三种没进 `targets` 的 |
| `shown` | 这次 `targets` 实际几条（受 `limit` 截断） |
| `candidates_min` / `candidates_max` | 这次列出的各行**实际**给了几个候选；一行都没列出时都是 `None`（item 102 起，旧的 `candidates_per_target` 已删） |
| `no_candidates` | 猜得出位置、但中转池里一个候选都排不出来的条数（算进 `needing`） |
| `not_improved` | 慢节点链式只会更慢、被 `best["est_ms"] >= delay` 筛掉的条数（算进 `needing`） |
| `skipped_no_geo` | 因猜不出位置而没法救的节点数（这些也算进 `needing`） |

顺带修掉一个更早的假话：以前 `alive == 0` 直接 `return {"targets": [], "alive": 0}`，
`needing` 之类根本没算，面板于是说「全部在门限内」。现在照常数：一个测速数值都没有时
`alive = 0`、`needing` 是全部超时/超门限的节点数，`shown = 0`，面板按「凑不出中转」说清。

`needing` 的定义只到「超时 / 超门限」为止，不把后续筛掉的原因混进去：
- 猜不出位置 → 跳过，但算 `needing`，另计 `skipped_no_geo`；
- 估不出候选（中转池里没有可用中转）→ 跳过，但算 `needing`，另计 `no_candidates`；
- 慢节点链式只会更慢 → 跳过，但算 `needing`，另计 `not_improved`；
- 受 `limit` 截断 → 只体现在 `shown`，量 = `needing - skipped_no_geo - no_candidates - not_improved - shown`。

### 面板

`chainHintText(d)`（签名去掉第二个参数 `n`，全部数从回执读）改成说的是同一件事的三层：

- 「有测速数值的节点 N 个，按延迟取最快的 K 个当中转」（`N == K` 时只说一个数：「…N 个，都当中转」）；
- 「需要救的 M 个，这次列出前 L 个」，`M > L` 才补「另有 M-L 个没列出」；`L == 0` 时写「这次一条也没列出」；
- 「每条给 K 个候选」；`skipped_no_geo > 0` 时再补「另有 X 个猜不出位置，没法救」。

时刻文案仍由现有 `delaysStampText(d)` 出，整句只出现一次（「中转按 12 分钟前的延迟选」）。

**缺字段不编数**：回执没给某个数（老调用方、局部对象）时，那句话就不说——
`needing` / `shown` / `transits_used` 缺失一律不许拿 0 顶替（「需要救的 0 个（全部在门限内）」
正是这轮要修的假话，缺数时更编不得）；`chainEmptyText` 在缺 `needing` 时写「回执没给待救数，
看不出哪些节点需要救（重试一次「找中转」）」，而不是 0 或「全部在门限内」。

空态抽成 `chainEmptyText(d)`，按 `needing` / `skipped_no_geo` 分两句以上：

- `needing == 0` → 「没有需要救的节点（全部在门限内）」；
- 有待救但都被跳过（`skipped_no_geo >= needing`）→ 「M 个超门限节点都猜不出位置，没法救」；
- 有待救、部分猜不出位置 → 「需要救的 M 个，其中 X 个猜不出位置没法救，其余没算出可用的中转」；
- 有待救但一个中转都排不出来（没有测速数值 / 候选都被筛掉）→ 说清是哪一种，**绝不说「全部在门限内」**。

按钮文案从「全部自动试并建条目」改成说清范围：有行时「自动试建列出的 L 条」，没行时
「自动试建列出的条目」（`chainApplyLabel(d)`，随每次加载更新）。

### todo

- [x] 1. 管理器：`TRANSIT_POOL` / `CANDIDATES_PER_TARGET` 提成常量，`alive[:20]` / `cands[:3]` 改用它。
- [x] 2. 管理器：回执新增 `transits_used` / `needing` / `shown` / `candidates_per_target` / `skipped_no_geo`
      （其中 `candidates_per_target` 在 item 102 已换成 `candidates_min` / `candidates_max`），
      去掉 `alive == 0` 的提前返回（`needing` 照数）。
- [x] 3. 管理器用例：64 个有延迟 + 30 个超时 + `limit=12` → `alive=64` / `transits_used=20` / `needing=30` / `shown=12`；
      加 3 个没位置的超时 → `skipped_no_geo=3` 且 `needing=33`；`limit > needing` 时 `shown == needing`；
      候选只出自最快 20 个（第 21 快的不出现）。
- [x] 4. 面板：`chainHintText(d)` 重写、新增 `chainEmptyText(d)` / `chainApplyLabel(d)`，接上按钮与空态。
- [x] 5. 面板用例：node 子进程真跑四组 payload（N>K、M>L、M==L、全是没位置的），断言可见文字里的数与短语；
      `needing == 0` 时才允许出现「全部在门限内」。
- [x] 6. README 第 157 行那段补：只有最快 20 个有延迟节点当中转、目标列表受 `limit` 截断（回执有 `needing`/`shown`）、
      每条给 3 个候选。
- [x] 7. 门禁三条全绿 + 变异验证（时间/数字按当轮输出记）。

## 门禁与变异（交付前实测，2026-12-13）

- `.venv/bin/python tests/run_all.py` → `609/609 passed`（无 SKIP：`bin/mihomo` 与 node 都在）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。

变异验证（每条改完 `find . -name __pycache__ -prune -exec rm -rf {} +`，用例脚本结尾有
`if (problems.length) process.exit(1)`）：

| 变异 | 结果 |
|---|---|
| 管理器 `"needing": len(shown)`（截断后当截断前） | 红 |
| 管理器 `"transits_used": len(alive)` | 红 |
| 管理器把 `needing += 1` 挪到位置判断之后（跳过的漏算） | 红 |
| 管理器 `skipped_no_geo` 从 `needing` 里减掉 | 红 |
| 面板空态去掉 `needing` 分支（永远说「全部在门限内」） | 红 |
| 面板 `M == L` 也写「另有 0 个没列出」 | 红 |
| 面板把 `alive` 当转池（「64 个都当中转」） | 红 |
| 面板缺 `needing` 时按 0 顶替（空态又写「全部在门限内」） | 红 |

## 边界

- **不改判据**：中转池 20、每条 3 个、`limit` 默认 10 都是原值，本轮只提成常量并报出来。
  为什么这轮不动它们：这三个数各自是一次真实的取舍（中转池 20 是估算排序的成本上限、3 是
  实测 probe 的时间预算、`limit` 是面板一屏的行数），动它们会改变「建条目」的行为，属于另一
  个问题（要动得先有 probe 预算与端口占用的实测数据）。本轮只解决「页面上说的和实际做的不一样」。
- 不碰 `configs/history/`（item 98）、不碰 `runtime/mihomo.log` 轮转（item 97）。
- 不碰生产、不发版、不打 tag；不改 `runtime/`、`configs/`、`bin/`、`.env`、`.local/`。
- 给不出的数不许编：新字段都是真实整数；`delays_ts` / `delays_age_s` 仍允许 `None`。

## 变异验证（每条断言都要能红）

| 变异 | 应红 |
|---|---|
| `shown` 当 `needing` 报（`"needing": len(shown_targets)`） | 管理器用例（30 ≠ 12） |
| `alive` 当 `transits_used` 报 | 管理器用例（64 ≠ 20） |
| `skipped_no_geo` 不算进 `needing`（先算 `needing` 再跳位置） | 管理器用例（33 vs 30） |
| `needing > 0` 时空态仍写「全部在门限内」 | 面板用例 |
| `M == L` 时也写「另有 0 个没列出」 | 面板用例 |
| 提示里把 `alive` 当成中转池（「64 个当中转」） | 面板用例（缺「取最快的 20 个」） |

## item 102 续修：候选数报实际，没列出的差按原因拆开（2026-12-13）

> 分支 `fix/chain-suggest-counts-truth`（从 origin/master `9883e02` 切出）。只推 origin，不碰 upstream。
> item 100 把「取了哪一段、截掉多少」报出来了，但还剩两处读起来像保证：候选数报的是上限 3，
> `needing - shown` 把「被 limit 截掉」「压根排不出候选」「链式只会更慢」「猜不出位置」混在一个差里。

### 回执（`suggest_chains()`）

- 删掉 `candidates_per_target`（常量 3 是上限，不是每行实际）。新增 `candidates_min` /
  `candidates_max`：这次**列出的各行**实际给了几个候选；一行都没列出时两者都是 `None`。
  单条真相：每行 `targets[].candidates` 是实际数组，顶层 min/max 只是它的汇总，不再有第二个
  「每条给 3 个」的字段。
- 新增 `no_candidates`：猜得出位置、但中转池里一个候选都排不出来的条数（`if not cands: continue`）。
- 新增 `not_improved`：慢节点链式只会更慢、被 `best["est_ms"] >= delay` 筛掉的条数。
- 关系固定：`needing = skipped_no_geo + no_candidates + not_improved + len(out)`，
  `shown = min(len(out), limit)`；**受 limit 截断 = needing - skipped_no_geo - no_candidates -
  not_improved - shown**。这四个原因都算在 `needing` 里，不再靠一个差表达。
- 判据一个没动：中转池仍 20、每行仍最多取 3、`limit` 默认仍 10、延迟门限与
  `skipped_no_geo` 判定原样。

### 面板（`chainHintText` / `chainEmptyText`）

- 候选那句改成实际值：`candidates_min === candidates_max` 时「每条给 N 个候选」，不同时
  「每条给 min–max 个候选」（例如池里只有 2 个可用中转 → 「每条给 2 个候选」）。
- 「另有 X 个没列出」拆成按原因的句子，最终形态例如：

  > 有测速数值的节点 64 个，按延迟取最快的 20 个当中转；需要救的 30 个，这次列出前 12 个；
  > 另有 4 个排不出候选，没法救；另有 6 个链式只会更慢，没法救；另有 5 个受 limit 截断，没列出；
  > 每条给 2–3 个候选；另有 3 个猜不出位置，没法救；中转按 12 分钟前的延迟选，估算值只做排序，建成前会实测。

- 空态也不再写「其余没算出可用的中转」：按 `no_candidates` / `not_improved` /
  `skipped_no_geo` / 受 limit 截断分开说。
- 缺字段不编数：`no_candidates` / `not_improved` / `shown` / `skipped_no_geo` 缺任一项时，
  受 limit 截断那个数就不说；`needing - shown` 的合计数不再作为兜底出现。候选 min/max
  缺一项时整句候选数都不说。

### 用例

- 管理器：池里只有 2 个可用中转 → 两行各 2 个候选，`candidates_min == candidates_max == 2`；
  分别构造「一个候选都排不出」与「链式只会更慢」两种目标，断言 `no_candidates` / `not_improved`
  各计 1、互不串；`_chain_fixture` + `limit=12` 时前三种原因都是 0，差 18 只能来自 limit 截断。
- 面板（node 真跑 `index.html` 里的函数）：候选 2 个 / 2–3 个两种文案；分成
  「另有 4 个排不出候选」「另有 6 个链式只会更慢」「另有 5 个受 limit 截断」；
  缺原因字段时不许出现合计数或编造的原因；空态按原因分开说。

### 门禁与变异（交付前实测）

- `.venv/bin/python tests/run_all.py` → `637/637 passed`（0 skipped，exit 0）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。

| 变异（改完清 `__pycache__` 复跑） | 结果 |
|---|---|
| 管理器把 `candidates_min` / `candidates_max` 改回常量 `CANDIDATES_PER_TARGET` | 红：2 个中转的用例报 `3 != 2` |
| 面板把「按原因拆开」改回一个 `needing - shown` 的合计数 | 红：6 条断言失败（缺受 limit / 排不出候选 / 链式更慢三种句子） |
| 面板候选数写死回「每条给 3 个候选」 | 红：7 条断言失败（2 个中转、min–max、缺字段三组） |
