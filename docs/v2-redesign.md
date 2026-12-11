# v2 重构：来源 / 节点 / 端口

> 主人 2026-12-11 18:00 给的方向。这份写「做成什么样、为什么这么选、怎么验」；不是清单，是判据。
> 已在 mihomo v1.19.33 上实机验证过的三处能力见 §4，其余都是设计判断。

## 1. 目标

把一个 mihomo 变成**可按账号/按节点指定出口的代理池**，端口数量随「端口区」而不是节点数增长。

页面收敛成四页：**来源 / 节点 / 端口 / 设置**。

- 来源：只有两种导入 —— **URL**、**文件挂载（填路径）**。paste / upload 删掉。
- 节点：全部节点都要有**出口 IP 探测**结果（IP、国家/城市、ASN/ISP、家宽/机房/移动标签），**按出口 IP 去重**。
- 端口：一个端口 = 一个**端口条目**，条目背后可以挂多个节点，支持三种出站机制（见 §3）。
- 设置：门限、测速、探测源、**端口范围**。

**没有 7890 / 7891 / 7892**：三个固定出口端口和概览页那三张卡删掉，`pick/fixed/rotate` 的语义迁到端口条目上（§5）。

## 2. 来源（只留 URL 和文件路径）

- `POST /api/v1/sources/add {url}` 与 `{path}`，别的入口全删（含面板上的粘贴框、文件上传控件）。
- **URL 抓取必须带 Clash UA**。实测：这个订阅地址对 `curl` 返回 **403**（雷池 WAF 挑战页，15KB HTML），对 `clash-verge/v2.0.5`、`mihomo/v1.19.33`、`clash.meta/mihomo-pool` 都返回 **200 / 78KB** 正常 Clash 配置。抓取失败时说清楚「拿到的是 HTML，不是订阅」。
- **来源 id 仍建议脱离文件名派生**。现行实现是「同名已在用 → 自动加 `-2`」（实测同名不同 URL 得到 `clash` 与 `clash-2`，不会覆盖），但 id 跟着名字走意味着**改个名字重导同一份内容会换 id**，历史版本和端口指派就跟着换钥匙。id 改由 URL 规范化值（无 URL 时用内容 sha256）派生，`name` 只当显示标签。
- **subconverter 集成**：内容是 Clash YAML 就直接用；不是（base64 订阅、v2ray/ss 分享链接、非 clash 格式）就转给它 —— 配置 `MPOOL_SUBCONVERTER=http://127.0.0.1:25500`，走 `/sub?target=clash&url=<encoded>`。没配时明确报「该来源不是 Clash 配置，且未配置 subconverter」，不要静默写进合并结果。
  - 部署方式：docker（`asdlokj1qpi233/subconverter`）或本地二进制，由 deploy.sh 可选起；面板设置页只管填地址。
- GEOIP/GEOSITE：**订阅里带 `GEOSITE` 规则时 mihomo 会去 GitHub 下载数据库，失败会让整份配置加载失败**（实测 400 `can't download GeoSite.dat`）。deploy.sh 预置 `runtime/geoip.metadb` + `runtime/geosite.dat`（已放好，8.4MB + 4.4MB），没下载能力的环境也能起。

## 3. 端口页（核心）

### 端口条目的三种机制

| 机制 | 做法 | 谁适合 |
|---|---|---|
| **池内随机** | 一个 listener → 一个 `load-balance` 组（`strategy: round-robin`，成员 = 该条目挂的节点） | 不关心出口 IP、只要「多个 IP 轮着来」 |
| **按账号粘性** | 同上组，`strategy: consistent-hashing` + `hash-key: in-user`；用户名 = 账号 ID，同一账号恒定同一节点 | 多账号程序（一账号一 IP） |
| **指定节点** | listener 的 `users` 里给每个节点/别名发一个用户名，配 `IN-USER,<用户名>,<节点>` 规则；再用 `MATCH` 兜底到池 | 临时要用某个具体节点 |
| **链式代理** | 生成一条 `X-over-Y` 代理条目（`dialer-proxy: Y`），可以进池、也可以被 `IN-USER` 指到 | 需要 A 落地再走 B |

**关键结论**：这三种都不需要额外进程。`listeners[].proxy` 能直接绑组；`users` + `IN-USER` 规则能在**同一个端口**上按用户名分出不同节点；`hash-key: in-user` 让粘性跟着账号而不是目标域名走。所以「一个端口区 + 传参指定节点」是 mihomo 原生能力，不用自建转发器。

**不能再用的**：`relay` 组类型在这个内核版本上**已被移除**（`mihomo -t` 直接报 `The group [CHAIN] with relay type was removed, please using dialer-proxy instead`）。链式一律走 `dialer-proxy`。

### 端口范围

- 范围写在文件里（`configs/ports.conf`，或 `.env` 的 `MPOOL_PORT_RANGE`），默认 **5 位数、以 2 开头**：`20000-20999`。
- **只允许在这个范围内开端口**；越界分配、手动指定、API 请求一律 409，不静默夹回。
- 端口条目有自己的表：`runtime/port_entries.json`（端口、机制、成员节点、用户名表、备注），重载与重启沿用。

## 4. 已实机验证（mihomo v1.19.33）

```
listeners[].proxy       绑代理或策略组             ✅ 解析通过（当前 7890-7892 的写法也印证）
load-balance + hash-key:in-user + consistent-hashing  ✅ 解析通过
IN-USER,<user>,<node>   规则按入站用户名选节点      ✅ 解析通过
proxy 的 dialer-proxy   A 的流量先走 B             ✅ 解析通过（relay 组 ❌ 已移除）
listeners[].port        支持端口范围写法            ✅ 文档确认（本项目不用，按条目逐口更可控）
```

## 5. 7890/7891/7892 的退场

- 删三个 listener、概览页三张卡、`/api/v1/fixed|rotate|hub-exits` 三个接口。
- `pick` 语义保留但换宿主：`GET /api/v1/pick?port=20001&key=<账号>` → 在该端口条目内按 `consistent-hashing(in-user)` 选节点，返回该端口与用户名。**不再返回「独享端口」**——636 节点也只占 1 个端口。
- 每节点独享端口（17901+）同样退场：它现在是「301 节点只有 32 个有端口」的根因。

## 6. 节点页

- 探测：现有 ipq 四源（ip-api / ipapi.is / proxycheck.io / StopForumSpam）保留，**输出改成结构化**：出口 IP、国家、城市、ASN、ISP、标签（家宽 `residential` / 机房 `hosting` / 移动 `mobile` / 代理或 VPN `proxy` / Tor `tor`；机房与家宽互斥）。
- **按出口 IP 去重**：同一 IP 的多个节点名合并成一行，标「别名 N」，端口与测速取同 IP 内最优；列表默认按「可用 → 纯度 → 延迟」。
- 可用性判据只有一条：延迟 ≤ `max_ms` 且未被禁用。关键词命中单独一列，**不再叫「门限」**（旧版那一列的 `match` 字段是 `keywords_match`，和门限无关，会误导人挑到超时节点）；面板另给「可用」列显示 可用/超时/未测/已停用。

## 7. 分片与顺序

> **2026-12-11 全部落地**：来源 PR #2/#3、端口条目 PR #4、节点页 PR #5、面板收尾 PR #6、合并环 skill PR #7。
> 下面保留当时的判断依据，作为以后改这块时的对照。

1. **来源**：删 paste/upload、id 派生修正、UA 明确、subconverter 接入（含"不是 Clash 配置"的报错）。验收：删掉旧来源后只用 URL 重导一次，节点数与订阅一致；同一 URL 重导不新增；同名不同 URL 不互相覆盖。
2. **端口范围**：配置文件 + 校验 + 端口条目表骨架。验收：范围外端口 409；重启后条目沿用。
3. **端口页**：三种机制 + 链式，替换 17901+ 与 7890-7892；概览页重做。验收：一个端口、三个节点、三个用户名，三条 `curl -x` 打出三个不同出口 IP；链式条目出口 = B 的 IP 而落地在 A。
4. **节点页**：IP/地理/ASN/标签 + 去重 + 关键词/可用列（原门限列改名）。验收：同一 IP 的两个节点合并成一行；列表里能看到家宽/机房。
5. **收尾**：README 重写、144 例测试迁到新模型、ui-audit/contrast 仍全绿。

每一步都要能单独回滚（配置生成、端口表、页面各自独立），不要让中间态起不来。
