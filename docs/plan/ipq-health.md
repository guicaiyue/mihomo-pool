# 出口 IP / 纯度这条路：失败时没人说，一个源挂了整轮都没（item 115）

master 基线 `bfabf350`。这一轮只修「这条路坏掉时说不说得清」，**不动** `ipq_score()` 的算法、
不给 `_qscore()` 加「至少 N 个源才算数」的门槛、不新起线程。

## 现象（本轮实测，master `bfabf350`）

按 item 评论里的只读复现脚本：把 `urllib.request.urlopen` 按 URL 换桩（`req.full_url` 分流），
ip-api 批量抛 `URLError`、三个细化源正常，跑真 `check_ip_quality()` / 真 `refresh_delays()`：

```
CASE: ip-api 批量接口抖一下（最坏情况） | mode= raise
  抛出了: URLError <urlopen error ip-api 连不上>
  node_ip 缓存: {'n1': {...}, 'n2': {...}}        # 只在内存里（_save_ipq 没走到）
  node_quality: {}
  refresh_delays 返回: {'n1': 100, 'n2': 120}      # 正常返回，回执里没有 ipq 的份
  refresh_delays 期间的日志: ['ipq error: <urlopen error ...> | ... File ..., line 54 ...']
CASE: 批量接口正常、三个细化接口全挂（部分失败）
  check_ip_quality -> {'checked': 2, 'probed': 2, 'new': 2}
  node_quality: {'n1': ('1.2.3.4', 100), 'n2': ('1.2.3.5', 100)}   # 1/4 个源算出来的 100，与 4/4 长得一样
```

三件事：

1. **一个源挂了，整轮都没了**：`_ipq_query()`（ip-api 批量，主源）是四个源里唯一没有
   try/except 的；它的 `URLError` 穿出 `check_ip_quality()`，被 `refresh_delays()` 的
   `except Exception` 吞成一行带 traceback 的日志。这一轮探到的出口 IP 只在内存里
   （`_save_ipq()` 在函数末尾，异常时走不到），`node_quality` 一个字节都没更新。
2. **部分成功与全部成功长得一样**：`ipq_score()` 只对**拿到的** part 求平均——1/4 个源
   也能算出 100，而记录里没有「这个数来自几个源」的证据，面板照抄。
3. **截断也不说**：`IPQ_BUDGET_S=45` 到点就停探、`IPQ_MAX_IPS=40` 截断 IP 清单，
   两个截断都不进回执（`new` 是截断之后的 `len(pending)`），日志那句「checked N/M」
   读不出「M 里有多少是被预算截掉的」。

顺带：`ipq_enabled=0` 时回执是 `{"checked": 0, "skipped": "ipq_enabled=0"}`（这句是对的），
但 `node_ip` 为空时只回 `{"checked": 0}`——「没有可测的节点」「没开」「测了但全失败」三种情况分不开。

修完同一个脚本的实测（同一份真 `check_ip_quality()` / `refresh_delays()`）：

```
CASE 1（批量源挂）
  check_ip_quality -> {'status': 'fail', 'checked': 0, 'updated': 0, 'probed': 2, 'new': 2,
    'skipped_budget': 0, 'skipped_cap': 0,
    'sources': {'ip-api': {'ok': False, 'asked': 2, 'answered': 0, 'failed': 2,
                           'reason': '连不上（ip-api 连不上）'}, ...},
    'ips_saved': True, 'quality_updated': False, 'reason': '...；没有 48 小时内的旧情报可复用',
    'source': 'ip-api'}
  node_ip 缓存: {'n1': {'ip': '1.2.3.4', ...}, 'n2': {'ip': '1.2.3.5', ...}}   # 落盘了（_save_ipq 走到）
  node_quality: {}                                                             # 纯度确实没更新
  refresh_delays 期间日志: ['ipq 失败：纯度 0/2 节点（这一轮更新 0）；出口 IP 探到 2；
    查情报 2 个 IP；预算截掉 0 个节点、上限截掉 0 个 IP；源 ip-api 0/2（连不上（ip-api 连不上））；
    原因：ip-api 批量失败：...']                                               # 一行，无 traceback
CASE 2（三个细化源全挂）
  status=partial updated=2 sources.ipapi.is.failed=2 reason=连不上（down）
  n1: score=100 score_parts=1 sources=['ip-api']
```

## 改法

### 服务端（`mihomo_mgr.py`、`server.py`）

**1）回执不再只有三个数。** `check_ip_quality()` 每次运行返回一整份证据：

| 字段 | 含义 |
|---|---|
| `status` | `ok` 全绿 / `partial` 有源失败但纯度更新了 / `fail` 纯度没更新（含内部错误） / `skip` 没有可测节点 |
| `checked` / `updated` / `candidates` | 记录条数 / 这一轮**真算出来**的条数 / 有延迟的节点数 |
| `probed` / `new` | 这一轮探到的出口 IP 数 / 这一轮要查情报的 IP 数 |
| `skipped_budget` / `skipped_cap` | 被时间预算截掉的节点数 / 被 IP 数量上限截掉的 IP 数 |
| `sources` | 四个源各自 `{ok, asked, answered, failed, reason}`；没问过的源 `ok=None`（不知道，不是成功） |
| `ips_saved` / `quality_updated` | 出口 IP 有没有写盘 / 纯度有没有更新（批量源挂时前者真、后者假） |
| `reason` / `source` | 失败的人话原因 / 第一个失败源（内部错误写「内部错误」） |

`refresh_delays()` 把它挂在回执的 `.ipq` 上（`DelayRefresh(dict)` 子类）。**没有塞进映射**：
`{节点: 延迟}` 的形状被 `_auto_loop`、`len(res)`、`/api/v1/nodes/test` 的 `delays` 共用，
多一个叫 `ipq` 的键就会被当成一个节点。`/api/v1/nodes/test` 的回执另外带 `ipq`。

**2）四个源分开记，批量源挂了不带走整轮。** `_ipq_query`（ip-api 批量）、
`_ipq_query_ipapi`、`_ipq_query_proxycheck`、`_ipq_query_sfs` 现在都返回
`(数据, 失败原因)`；失败原因由 `ipq_error_reason()` 收敛成三句人话
（`超时` / `HTTP 503` / `回执不是 JSON` / `连不上（…）`）。批量源失败时：

- 不再拿三个逐 IP 源硬撞（只会再拿回一串超时）；
- 改用 `ips_cache` 里 **48 小时内**的旧情报算分（超过 48h 的旧情报不当依据）；
- 这一轮探到的出口 IP 照样写盘（`node_ip` + `ipq.json`），`ips_saved=True`、
  `quality_updated=False`，`ipq_health` 里同时说清这两件事。

整个 `check_ip_quality()` 外面还有一层兜底：内部 bug 也只记一次失败、尽力把出口 IP 落盘、
留一行日志，不再让 `refresh_delays()` 的 `except` 当唯一知情人。

**3）分数带覆盖度，算法不动。** `ipq_score()` 的公式**一字未改**；只是把它原本就分开算的
1–4 个 part 抽进 `_ipq_scored_parts(info)`，每一 part 带上来源（`ip-api` / `ipapi.is` /
`proxycheck` / `stopforumspam`），`ipq_score_sources(info)` 取来源清单。`node_quality` 每条记录加
`score_parts`（part 数）与 `sources`；`nodes_view()` 行里以 `score_parts` / `quality_sources`
给出去（行里已有的 `sources` 是**订阅来源**，不复用这个名字）。老 `ipq.json` 没有这两个字段，
按同一套判据（`risk` / `pc_risk` / `sfs_appears` 各是一路源才写得出的）在 `_load_ipq()` 补标注。

**4）`status.ipq_health`**（与 `core_health` / `auto_health` 同一副骨架）：
`enabled` / `last_run_ts`+`last_run_age_s` / `last_ok_ts`+`last_ok_age_s` / `failures` /
`last_fail{ts, age_s, reason, source}` / `skipped_budget` / `skipped_cap` /
`sources` / `last_run` / `last_status` / `last_skip` / `has_data`+`quality_records` /
`auto_test_s` / `budget_s` / `max_ips` / `ttl_s`。

三条约定：

- 时点/年龄给不出就是 `null`，**绝不写 0**（0 读起来是「刚刚」）；
- `enabled=false` 是「关掉了」，不是「没有数据」；
- `last_ok_ts` 只在**四个源全绿**的一轮前进；`failures` 数的是「连续没全绿的轮数」
  （partial 也算，全绿一轮清零）——这一条写在这里，免得以后有人以为 partial 不算失败。
  `skip`（没有可测节点）不记失败，只记 `last_skip{ts, reason}`。

`/api/v1/nodes` 也带同一份 `ipq_health`：节点页那行与行里的覆盖度必须出自同一份回执。

**5）每次运行一行日志**：成功 / 部分成功 / 失败 + 各源计数 + 预算与上限各截掉多少，
不再把 traceback 折进日志行。

### 面板（`index.html`）

- 纯度格：`92（2/4 源）`；`title` 写「用了 2/4 个源（ip-api、ipapi.is）：不是全量判据」。
  源总数来自 `/api/v1/nodes` 的 `ipq_health.sources`（`IPQ_SRC_TOTAL`），不在面板里另写一个 4。
- 概览「出口 IP / 纯度」块（`#home-ipq-hint`）与节点页 `#nodes-ipq`：同一个 `ipqHealthText(h)`，
  四种话术——
  - **全绿**：`纯度这一栏按 5 分钟前那次刷新（4/4 个源都答上来了）`；
  - **全绿但有一源没拿到情报**（item 129）：`纯度这一栏按 5 分钟前那次刷新（3/4 个源答上来了）；
    问到但没有可用情报：ipapi.is`——`last_status=ok` 只说明这一轮没有源失败，
    `check_ip_quality()` 里 `_ipq_query_ipapi()` 对 bogon / `_ipq_query_proxycheck()` 响应缺行
    回的是 `(None, None)`，记成 `asked+1 / answered+0 / failed+0`，所以「答上来几个」只按
    `sources[k].answered>0` 数，`sources[k].ok` 不再被当成「答上来了」；
  - **部分源**：`…这一轮只有 1/4 个源答上来（ipapi.is（超时）…）：分数是这几个源的平均，
    1/4 个源的 100 不等于全量判据；问到但没有可用情报：…；这一轮没问过的源（不是没答上来）：…
    此后已连续失败 2 次（没全绿）；约每 30 分钟一轮自动测速，届时会重试`；
    `asked>0 && answered=0 && failed=0`（问过、没情报）与 `asked=0`（这一轮没问过，
    例如批量源挂了就不再打逐 IP 源）是**两句不同的话**，不许都折成「没答上来」；
    源清单拿不到时不编数字、不点名词：`…这一轮不是所有源都答上来（源清单没拿到，不知道有几个）`；
  - **失败**：`上一次刷新（…前）失败：…；还没有成功刷新过…；已连续失败 3 次；…`，
    批量源挂时补一句 `这一轮探到的出口 IP 已经写盘，但纯度没有更新`；
  - **关掉**：`IP 质量检测已关闭（设置页可开）：纯度这一栏不会更新——这是关掉了，不是没有数据`。
- `auto_test_s=0` 时那句是 `自动测速是关的：只有手动测速才会重试`，不假装有定时器。
- 一次都没刷过写「还没有刷新过」；这个进程没跑过但盘上有记录（重启后）写
  `不知道是哪次刷的（重启后只能读回旧记录）`；两者都不写 0。
- 预算/上限截断（正常运营里常常不是 0）单独一句：`上一轮预算截掉 3 个节点、上限截掉 2 个 IP
  （预算 45 秒 / 上限 40 个），这些节点这一轮没轮到`。

## 判据与门禁

- `tests/test_mgr.py::TestIpqHealth`（真 `urlopen` 桩按 URL 分流，跑线上同一份
  `check_ip_quality()`；条数以当轮的 `unittest` 输出为准）：
  ① 批量源挂 → 不抛、出口 IP 落盘（盘上的 `ipq.json` 里真有）、`ipq_health` 记一次失败带源名、
  日志一行无 traceback；② 三个细化源全挂 → `score_parts=1` / `sources=['ip-api']`，
  行里也带出去；③ 预算截断 → `skipped_budget=2` 进回执与健康；④ `IPQ_MAX_IPS` 截断 →
  `skipped_cap=2`、只查上限内 IP；⑤ `ipq_enabled=0` → `enabled:false`、时点 `null`；
  ⑥ 全成功 → `score_parts=4`、`last_ok_ts` 前进、此后失败不抹掉它。同一族的其余用例覆盖：
  失败原因是「超时 / HTTP 403 / 回执不是 JSON」三句不同的话；批量源挂了用 48h 内旧情报
  （超过 48h 的不用）；内部错误兜底也只记一次失败、留一行；旧 `ipq.json` 按字段补来源标注；
  `refresh_delays()` 回执 `.ipq` 有值而映射形状不变；`status.ipq_health` 字段级（时点 `null`，不是 0）。
- `tests/test_mgr.py` 既有的一批纯 ipq 用例全绿（条数以当轮 `unittest` 输出为准；`ipq_score` 的算法断言一条没改）。
- `tests/test_api.py`：`/api/v1/nodes` 带 `ipq_health` 的字段级断言。
- `tests/test_panel_js.py::TestIpqHealthText`：node 真跑 `ipqHealthText` / `qcell`，
  四种话术、`auto_test_s=0`、未知年龄、预算/上限、裸分数不许回来；item 129 补的四段：
  `ok` + 一源 `answered=0`（点名 + 「问到但没有可用情报」+ 带 reason 时照抄）、
  部分源里「问过没情报」与「没问过」各一句、源清单拿不到时不编数字不点名词；
  驱动脚本结尾是 `if (problems.length) process.exit(1)`。
- 门禁（`env -u http_proxy -u https_proxy -u all_proxy .venv/bin/python tests/run_all.py`）：
  **以当轮输出为准（要求 0 skipped），这里不认死一个数。** 本条 PR 期间实测：本树
  （base `f42b6ed` + 本 PR）710/710；与 master `74f23c8` 合并后 715/715（第一次跑缺
  `bin/mihomo` 出现 2 skipped，补齐后 0 skipped）。本树首跑 3 条红是同机并发门禁的
  环境红——同一棵树立刻重跑全绿，不是这批改动。`node tools/ui-audit.mjs` /
  `node tools/contrast-check.mjs` 同样以当轮输出为准（本条 PR 期间：52 pass / 0 warn / 0 fail；
  42/42 过 4.5:1）。

## 变异记录（四处各自红）

变异前清 `__pycache__`，全部用 `python -B` 跑（同秒、同 size 的旧 `.pyc` 会骗过时间戳校验）。

1. **去掉批量源的 try/except**（`_ipq_query` 恢复成 master 那种裸调用）：
   `python -B -m unittest tests.test_mgr.TestIpqHealth.test_batch_failure_does_not_take_the_round_down`
   → 退出码 1：
   ```
   AssertionError: 2 != 0 : 这一轮探到的出口 IP 不许丢
   FAILED (failures=1)
   ```
2. **删掉 `score_parts`**（记录里不再写 `score_parts` / `sources`）：
   `... test_per_ip_sources_failing_still_scores_with_coverage` → 退出码 1：
   ```
   KeyError: 'score_parts'
   FAILED (errors=1)
   ```
3. **面板写成裸分数**（`qcell` 去掉覆盖度那一段）：
   `... TestIpqHealthText.test_health_text_and_coverage` → 退出码 1：
   ```
   FAIL 纯度格读出「几个源算的」 → <span ...>92</span><span class="qbar" ...>...</span> <span ...>住宅</span>
   FAIL 1/4 源要一眼看出来 → ...
   FAILED (failures=1)
   ```
4. **未知年龄写 0**（重启后那段改成 `ageText(h.last_run_age_s||0)`）：
   同上用例 → 退出码 1：
   ```
   FAIL 未知年龄：写「不知道是哪次刷的」 → 纯度这一栏是 0 秒前刷的（重启后只能读回旧记录）
   FAIL 未知年龄：绝不写 0 → 纯度这一栏是 0 秒前刷的（重启后只能读回旧记录）
   FAILED (failures=1)
   ```

## 边界与不做

- **不改 `ipq_score()` 的算法**，也不给 `_qscore()` 加「至少 N 个源才算数」的门槛：
  那会改变哪些节点能拿端口 / 能当链式中转，是另一个决定，另立卡。这一轮只是把覆盖度
  摆到看得见的地方。
- **不新起线程**：ipq 仍然跑在测速那一轮里。
- 不碰 `server.py` 的导入/刷新转换（item 114）、`tests/portpool.py`（item 108）、
  `tools/listeners-watch.py`（item 110）。
- `ipq_health` 和 `core_health` / `auto_health` 一样只在**本进程内存**里：重启后
  `last_run_ts` 是 `null`，而 `ipq.json` 里的纯度记录还在——面板说「不知道是哪次刷的」，
  不给一个假时间。
- 预算截断（294 个节点 × 8 秒探测 vs 45 秒预算）与上限截断是**正常运营**的一部分，
  不算失败；它们单独计数、单独说，不推进 `failures`。
- 批量源挂掉时不再调用三个逐 IP 源：那一轮只复用旧情报。这不是「部分成功」的
  更优策略，只是不再在已知外部源故障时打三倍超时请求；真要让四源各自重试是另一个设计。
