# 上线核对脚本的两个假话：条目「没了」和「连不上」

> 分支 `guicaiyue/feat/listeners-watch-truth`（从 master `04dc78d` 切出）。
> 只推 origin，不碰 upstream；不动 NAS、不碰生产、不改 autoloop 规则。

PR #56 交付了 `tools/listeners-watch.py`（上线核对 / 长期监控）。它说出口的每句话都会被
当成判据，所以先把「它会不会说假话」这两处堵掉——两处都是**把一件没有的事说成有**，或者
把一件真的事说成另一件。

## 现象一：长期监控把「条目还在、只是没生成 listener」说成「不再是端口条目了」

线上真事：chain 条目的 via 死了（`20004` 那种），条目还在，内核只是不再为它生成 listener。
服务端的 `listeners` 里只有**真去探过**的端口，这种条目落在 `skipped` 里（带 `kind` /
`reason`）；而监控脚本的 Tracker 只喂 `states`，于是它在眼里等于「消失」：

```
$ python3 tools/listeners-watch.py --base-url http://127.0.0.1:<假面板> --interval 0.1 --polls 4
[...] 端口 22002：不再是端口条目了（这一轮没它）        # ← 假的：条目还在
```

两件事一起错：**措辞假**（看的人会去删一个其实还在的条目）、**原因丢了**（via 死了这几个
字一个字都没有，只能自己去翻 `runtime/mihomo.log`）。修完之后：

```
[...] 端口 22002：本池在应答 → 条目还在，但这一轮没生成 listener（via_dead：via 节点 TH-Bangkok 不可用（timeout））（上一段「本池在应答」从 … 起、持续 …）
```

分开的三件事，各说各的：

| 服务端字段 | 真相 | 说的话 |
| --- | --- | --- |
| `listeners` 里 `state=ok` | 本池在应答 | 本池在应答 |
| `listeners` 里 `state=foreign/none` | 口上是别人 / 没人听 | 别人的服务在应答 / 没人听 |
| `skipped` 里 `kind=via_dead…` | **条目还在**，这一轮没生成 listener | 条目还在，但这一轮没生成 listener（原因） |
| `skipped` 里 `kind=disabled` | 条目被停用 | 不说（停用的口本来就不该在） |
| 两份里都没有 | 条目真被删了 | 条目没了 |

## 现象二：`--budget` 一大，请求被自己掐断，读成「连不上」

`GET /api/v1/listeners` 是**现问现答**的：伺服端把每个口握手一遍、扫到预算用完才回话。
而脚本拿 `--timeout`（默认 10s）发这条请求，于是 `--budget 10`（服务端允许的上限）会在
服务器正扫的时候被自己掐断：

```
$ python3 tools/listeners-watch.py --base-url http://127.0.0.1:<慢面板> --budget 1 --timeout 1
[...] 问不到：连不上 http://…/api/v1/listeners?budget=1：timed out     # 假故障，退出码 3
```

机器和网络全好，报出来却是一个故障——**这类假故障比没有监控更坏**：它会让人去查一个没坏的
东西，查两次之后这个监控就没人看了。修法：问端口那条请求的网络超时改成
`max(--timeout, --budget + 3s)`。内核真的不应答时照样超时（有上限，不会等一辈子），只是
不会比预算更早。

## 顺带一处：「0 个口」不是「全绿」

`verdict()` 以前在没有任何端口条目时也说「全绿：0/0 个端口都由本池在应答」。退出码仍旧是
0（这确实不是故障），但这句话读起来像一份证据，而它什么都没有。改成说「没有端口条目可查
（0 个口）：这不是故障，但也不是「每个口都由本池在应答」那份证据」。

## 验收判据（`tests/test_listeners_watch.py`，63 条）

- `TestMergeView` 三条：`skipped` 的条目进表并带原因；真探到的口不会被同时说成「没生成」；
  `disabled` 不进表。
- `TestTracker` 六条：ok → 没生成说「条目还在」+ 原因、且不含「不再是端口条目」/「条目没了」；
  没生成的口不会被 `gone()` 说成「条目没了」；条目真被删时那句话还在；没生成 → 恢复说
  「条目回来了」而不是「故障恢复」；第一轮基线不吵；新增的没生成口带原因。
- `TestWatchModeAgainstRealHTTP` 两条（真 HTTP + 真子进程）：via 死了那轮打一次、带原因、
  不说「不再是端口条目」；条目真被删那轮仍说「条目没了」。
- `TestSweepOutlivesTheBudget` 两条：服务器真的扫满预算时不再被读成「连不上」（退出码 0）；
  永不应答的面板照样超时（退出码 3，且远早于 6 秒）。
- `TestVerdict` 一条：0 个口不冒充「0/0 全绿」。
- 变异四处各自红：`main` 不喂 `skipped`（端到端红）· Tracker 自己无视 `skipped`（5 条红）·
  请求超时退回 `--timeout`（预算那条红）· `gone()` 回到旧措辞（2 条红）。

## 结果（2026-12-13）

- `tests/run_all.py` → `463/463 passed`（原 449，新增 14 条）。
- `node tools/ui-audit.mjs` → `52 pass / 0 warn / 0 fail · 14 项检查域`。
- `node tools/contrast-check.mjs` → `42/42 过 4.5:1`。
- 只在本地假面板上验（真 HTTP + 真子进程），**没碰生产**；线上仍是 `04647db`，这套话术要
  等 PR #55/#56 一起上线才在线上生效。
