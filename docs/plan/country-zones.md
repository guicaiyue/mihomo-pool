# item 44：按国家自动分区端口

> 分支 `guicaiyue/country-zones`（从 master 3fecc33 切出）。只推 origin，不碰 upstream。
> 上一轮被「模型暂不可用」打断，工作树里只有 `mihomo_mgr.py` 的 58 行常量
> （COUNTRY_LABELS / COUNTRY_NAME_CODES / COUNTRY_LABEL_CODES / ZONE_ERR_PREFIX /
> ZONE_NAME_PREFIX），从常量之后接着写。

## 基线（动手前实测，2026-12-12）

- 门禁：`233/233 passed`（无 skip，含真内核那条）；ui-audit `52 pass / 0 warn / 0 fail · 14 域`；contrast `42/42`。
- 端口范围默认 20000-20999（`configs/ports.conf`）；条目存 `runtime/port_entries.json`；
  端口条目目前只有手写一种，`_normalize_entry` 不认任何「自动」标记。

## 方案

一个国家的节点收成一条 `mode=random` 的自动端口条目，身份是 `auto_country`（两位码），
名字 `自动分区 · 国家名` 只是给人看的。

- 分组：`country_code(name, quality)` —— 实测出口国家（ip-api 英文全名 / 中文名 / 两位码）
  优先，节点名里的地区码兜底；两种表都认，同一个国家不会被拆成两个分区。
- 成员：延迟是整数且 ≤ `country_threshold_ms`、未被禁用的节点。超阈值 / 超时 / 禁用自动移出，
  回来又自动收进（每轮同步整体重算，不做增量记忆）。
- 端口：`country_bindings`（国家→端口）已绑定且没被手写条目占着就复用；没绑定就在允许范围里
  分配最小的空闲端口。自动条目占用的端口记在 bindings 里，手写条目保存到该端口直接 409。
- 归零：某国家阈值内 0 个节点 → 删掉自动条目（端口随之归还），绑定保留，下次回来还认这个端口。
- 触发：自动测速线程跑完 `refresh_delays()` 之后同步；设置页改 `country_zones` 开关时也同步
  （关掉 = 清掉全部自动条目）。也可手动 `POST /api/v1/zones/sync`。
- 错误：写进 `last_error`，带 `ZONE_ERR_PREFIX` 前缀；成功只删自己写的那一行，不碰 reload 的错误。

`country_bindings` 默认 `{}` 是 DEFAULT_SETTINGS 里的可变对象，`dict(DEFAULT_SETTINGS)` 只复制引用：
同步里永远整体替换成新 dict，不原地 mutate 模块默认值（上一轮已想到，这次照办）。

手写条目与自动条目的边界：
- `save_port_entry` / `toggle_port_entry` / `remove_port_entry` 碰到 `auto_country` 条目一律 409，
  提示改设置里的开关；自动条目的成员只能由同步维护。
- `_normalize_entry` 把 `auto_country` 归一到两位码（不在 COUNTRY_CENTROID 里就当手写条目）。

## todo

- [x] 1. `country_code()` / `country_label()` + DEFAULT_SETTINGS 三项（country_zones=0、country_threshold_ms=1000、country_bindings={}）。
- [x] 2. `_normalize_entry` 认 `auto_country`；`update_settings` 校验三项（bindings 折成 {两位码: 端口且落在范围内}，整体替换）。
- [x] 3. `sync_country_zones()`：分组 → 阈值过滤 → 复用绑定 / 分配空闲端口 → 0 节点删条目 → 落盘 + apply；错误走 last_error。
- [x] 4. 同步接在自动测速之后（`_auto_loop`），另给 `POST /api/v1/zones/sync`、`GET /api/v1/zones`。
- [x] 5. 手写条目不能抢自动端口、不能手改/停用/删除自动条目（409，报错里给下一步）。
- [x] 6. 面板：端口页拆「手写条目 / 国家分区」两块；设置页加开关、阈值、国家→端口绑定；概览表沿用。
- [x] 7. 测试：阈值跨线成员增减、0 节点条目消失且端口归还、阈值可配、绑定复用、端口冲突被拒、默认 dict 不被改写；先红后绿。
- [x] 8. 文档对齐（README 端口拓扑 / 分配 API / 速查表 / 设置项），门禁三条全跑并贴原始输出。

## 验收判据

- 三条门禁 exit 0（用例数/检查项数以当轮输出为准）。
- 新增用例在实现前先跑红（记录红的原因），实现后转绿。
- 390 窄屏下国家分区表四列都在、不横向裁切；对比度只走既有令牌（≥ 4.5:1）。

## 结果（2026-12-12 交付轮）

- 门禁连跑三轮全绿：`253/253 passed`（基线 233，新增 20 条：16 条分区单测 + 3 条 API + 1 条窄屏列守卫，
  分区单测里含 `bin/mihomo -t` 对分区条目生成的配置真跑一条，无 SKIP）、
  ui-audit `52 pass / 0 warn / 0 fail · 14 域`、contrast `42/42`。CI 上同一套数字。
- 面板冒烟（不在 gate，手动跑）：`tools/panel-zones-smoke.mjs` OK（手写表只放手写条目、
  分区表四列、零节点国家置灰、绑定解析与保存三个新键）；`tools/panel-nodes-smoke.mjs` 仍 OK。
- 用例能红能绿：对实现做 7 处定向破坏（阈值过滤失效 / 归零不删条目 / 自动条目可被手写覆盖 /
  绑定原地改默认值 / 分区抢手写端口 / 绑定复用失效 / 成功时连别人的错误一起清），
  对应用例逐条转红，改回即绿。面板冒烟同样做了 3 处破坏（手写表混入自动条目 / 零节点不置灰 /
  保存不带分区设置），全部转红。
- 窄屏 390：本机没有浏览器，按结构断言兜住——分区表 `<thead>` 就是国家/节点/阈值/端口四列，
  CSS 里没有针对 zones 表的 `display:none`；四列内容都是 2-4 字/数字，落在 390 的可用宽度内。
  真机截图属未验。
