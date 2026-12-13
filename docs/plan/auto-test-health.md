# 自动测速这条路：四件事以前只有日志知道（item 96）

## 上一轮修的是什么，这一轮差在哪

`core-restart-evidence.md`（item 92）修的是**内核自动重启**那条没人按按钮的路：失败了几次、
为什么、多久再试、拉起来之后端口还在不在，四件事以前只有 `runtime/service.log` 知道。

面板上还有第二条没人按按钮的路，而且比第一条更值钱：**自动测速**（`_auto_loop`）。
页面上每一个延迟数字都出自它——节点页的「延迟」「可用」、端口条目的三态、来源页的两列、
国家分区的成员、链式推荐的中转。这条路以前也只会在日志里说话：

```python
except Exception as exc:
    self._auto_fail += 1
    wait = backoff_delay(self._auto_fail, AUTO_RETRY_MIN_S, AUTO_RETRY_MAX_S)
    self.last_auto_test = {"ts": time.time(), "error": str(exc)}   # ← 问题在这行
    self._next_auto = time.time() + wait
```

三个后果，每个都是「面板在说假话」：

1. **失败一次就把上一次成功整份删掉**。`last_auto_test` 的语义是「上一次测速」，可它被写成了
   「最后一次尝试」：成功时是 `{ts,total,measured,usable}`，失败时是 `{ts,error}`。于是
   「上一次成功是什么时候、那时测出多少个数」在盘上、内存里都不存在了。
2. 面板那张卡（`renderAutoCard`）只好整块换成「上次出错: …」。同一屏的其它地方却在说
   「按 30 分钟前那次测速」（item 80/81：延迟的时刻），而那批数正是**上一次成功**的那批——
   卡上不再有任何东西把这两句话连起来。
3. **连续失败几次、多久再试，只有日志知道**。退避是 30s→60s→…→5min，面板上
   「刚刚探过一次，正在按 30 秒退避重试」与「已经连续失败 40 次，退到 5 分钟一次」长得一样。

## 改法

服务端拆成两份，各说各的事：

- `last_auto_test`：**永远是上一次成功的那轮**（失败不再覆盖它）。字段不变
  （`ts/total/ok/measured/usable`），所以面板与外部调用方读到的还是同一份数。
- `status.auto_health`（新）：`failures` / `last_fail` / `last_fail_ts` / `last_fail_age_s` /
  `retry_in_s` / `last_ok_ts` / `last_ok_age_s` / `enabled`。

三条边界：

- **计数只有一处**：`failures` 读的是 `_auto_fail`（它本来就是那个计数器），`last_ok_ts`
  直接取 `last_auto_test["ts"]`——不在两处各数一遍、各算一遍。
- **时不出来就是 `None`**：给不出时点/退避时是 `null`，绝不写 0（0 读起来是「刚刚」）。
  尤其 `retry_in_s`：成功那一轮把下一次排在 `period` 之后，那不是「重试」——所以只有
  `failures > 0` 时才报它。
- **关掉自动测速时照实说关闭**：`enabled=false` 时历史只是历史，面板写「已关闭（设置里可开）」，
  不拿旧的失败记录报警。

面板（`index.html`）把这张卡拆成三个纯函数 + 一个薄渲染器：

- `autoCardText(at,h)`：有上一次成功时用。主行照旧是那批数（`上次 14:02 · 2/301 可用`），
  副行在后面补一句「此后自动测速一直在失败」：`64 个测出数值；自动测速已连续失败 12 次
  （最近一次在 3 分钟前，原因：…，约 30 秒后重试）`，并且**副行标红**（`subBad` → `.sub.err`，
  只换颜色不够时形状也要变，这是 item 93 绿点的同一套做法）。
- `autoCardEmptyText(h)`：一次都没成功过时用。这时候写「等待首轮…」是假话——它已经试过很多次了。
- `renderAutoCard(at,h)`：只做 DOM，判据全在服务端。

`title` 里写清那张卡上面的数是**上一次成功那轮**的，以及「这一页其它地方的延迟也还是那次
测出来的——每处自己写着是哪一刻的」。

## 门禁

- `tests/test_mgr.py::TestAutoTestMetric`（+6，真跑 `_auto_loop`）：
  - 成功那轮把 `last_ok_ts` 记下来，且**没在失败时不许报 `retry_in_s`**（`None`，不是 0）；
  - 失败**不覆盖** `last_auto_test`：`ts/measured/usable` 还是上一次成功的，`error` 键不许出现，
    失败进 `auto_health`；
  - 连续两次失败累计到 2，退避变长；一次都没成功过时 `last_ok_ts/last_ok_age_s` 是 `None`；
  - 成功一次就清零，且 `retry_in_s` 回到 `None`（不是 0）；
  - 设置里关掉时 `enabled=False` 且不凭空造一轮记录；
  - `Pool.__new__` 摆的池子没有那份字典时按「没记录」答，不许 AttributeError。
- `tests/test_panel_js.py`：
  - `TestPanelCardText`（真跑 `autoCardText` / `autoCardEmptyText`）：失败时主行仍是上一次成功的
    `2/301 可用`、副行同时给出次数 / 最近一次 / 多久重试；`subBad===true`；时点不知道时**不许**
    出现「N 秒前」；退避不知道时**不许**提「重试」；没失败时副行不许标红；从没成功过时不许写
    「等待首轮…」；整句里不许混进半角括号；`title` 里不许出现 `**`（title 是非 Markdown 去处）。
  - `TestAutoTestCardWiring`（静态接线）：`refresh()` 把 `s.auto_health` 递给 `renderAutoCard`、
    副行的红由 `cardLine` 按 `subBad` 决定、`'上次出错: '` 那句不许回来；并且
    `static/app.css` 必须有 `.card .v .sub.err{color:var(--danger-text)}` 这条规则——
    `.card .v .sub` 的选择器比 `.err` 重，光加类名那句话还是灰的。
- 全量 `tests/run_all.py` **579/579**（+8，无 SKIP，exit 0）；`node tools/ui-audit.mjs`
  52 pass / 0 fail；`node tools/contrast-check.mjs` 42/42。

## 变异（各自红）

1. 失败路径把 `self.last_auto_test = {"ts":…, "error":…}` 加回去 →「失败不许把上一次成功的那轮盖掉」红。
2. `retry_in_s` 无条件计算（成功那轮也报）→「没在失败时不许报 N 秒后重试」红。
3. 面板副行去掉 `subBad` →「此后一直在失败要标红」红。
4. `autoCardEmptyText` 写回「等待首轮…」→「从没成功过不许写等待首轮」红。
5. 删掉 `.card .v .sub.err` 那条 CSS → 接线断言红。

## 记法

- 「上一次尝试」和「上一次成功」是两件事，而**面板上那句话读起来只可能是一件事**。
  一个字段同时被两种语义写，早晚会被读成它当时不是的那一种；这时要拆字段，不是改文案。
- 修「失败被说成成功」的镜像问题同样重要：**失败把成功记录抹掉**，等于让用户在「一直在失败」
  的时候看不见「本该有的那批数」，也看不见它有多旧。界面上「未知」与「没有」永远是两句话。
- 同一族已经规律到可以按「**没人按按钮的路**」去数：内核看护（item 92）、自动测速（本条）、
  下一次该数的是「谁在写盘」那类后台动作。
