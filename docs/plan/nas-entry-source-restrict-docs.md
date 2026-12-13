# item 127（后续）：NAS 条目段的来源限制，写进部署文档

> 分支 `docs/nas-entry-source-restrict`（从 `origin/master` 切出）。
> 只动 `deploy/nas/README.md`（`README.md` 加一行指路）；**不改代码、不动 compose、不碰 NAS 生产**。

## 背景

NAS 上的条目段（`22000-22999`）现在有一道 nftables 来源限制：`pool_guard` / `pool_guard6` 只放行
入口接口 `tailscale0` 与本机 `lo`，其余一律丢。仓库文档里没有这一节，而且上一轮（#106，
`docs/plan/nas-tailnet-homepage-docs.md`）写下的三处话现在被它推翻：

1. 「`22000-22999` 其余端口没有 listener……**不是防火墙挡的**」——现在有防火墙；
2. 「都绑 `*`（所有地址，含尾网与局域网）」——绑定没变，但局域网已被丢；
3. 「放行口径按『只在内网』写：面板 `8006` 与条目段只对 `192.168.0.0/16`（以及 Tailscale 网段）放行」
   （「host 网络下的注意点」里那条）——条目段实际只对尾网与本机放行，局域网进不来。

第 3 条不在来源点名要改的两句里，但它和第 1、2 条是同一件事的同一个口径；不改就会自相矛盾，
所以一并改正（是改正事实，不是顺手扩范围）。

## 基线（改前量过）

- `deploy/nas/README.md`：477 行；`不是防火墙挡的` 命中 1 处，`含尾网与局域网` 命中 1 处。
- 门禁基线（`master` @ a47cbac，改动前）：`tests/run_all.py` 738/738 passed；
  `ui-audit` 52 pass / 0 warn / 0 fail（14 项检查域）；`contrast-check` 42/42 过 4.5:1。
- 本轮没有从开发机连上 NAS 复核（`ssh xrznas` 在本环境连不通，非交互 shell 会一直挂着）。
  文档里的实测数字全部取自来源（2026-12-13 在 NAS 上的真机实测），本轮不新增、不改写数字。

## todo

- [x] **新增一小节「代理口的来源限制（nftables `pool_guard`）」**：放在「代理口（22000-22999）对尾网
      只开三条」之后，写清三件落地文件（`/etc/nftables.d/pool_guard.nft`、
      `/etc/nftables.d/load_pool_guard.sh`、`/etc/systemd/system/pool-guard-nft.service`）、
      `input` 链四条规则与其顺序、`enable --now` 已开机自起。
- [x] **写清判据是入口接口不是源地址段**：`100.64.0.0/10` 是共享 CGNAT，仅凭源地址说明不了
      来自尾网；接口判据对 IPv4/IPv6 同一套。
- [x] **段号来源与联动**：`configs/ports.conf` 的 `range = 22000-22999`，换段要同步改表里两个 `dport`。
- [x] **逐口正反验证表**：本机 `127.0.0.1` 三口通、尾网 v4/v6 通、局域网 v4/v6 被丢、公网全 closed；
      面板 `GET /api/v1/listeners?budget=5` 仍 `ok` + `problems: []`（走 `127.0.0.1` 被 `iif lo` 放行）。
- [x] **反证只看计数器**：`counter` 在局域网尝试后增长（实测 0 → 7 包，v4/v6 各自）、尾网流量不增长；
      明确写「不要为了证明撤掉线上保护」。
- [x] **账号口径写清**：22001 无 `users`（无鉴权出口）；22002/22003 的 `users` 兼任选路
      （`IN-USER,acct-1,ID-Lenteng-…`），不能当纯认证撤掉，撤了退化成 `IN-PORT` 默认路由。
- [x] **恢复办法照抄可跑**：临时放开（`disable --now` + `nft delete` 两张表）、重新收紧
      （`enable --now` 或 `reload`）、彻底删除三件 + `daemon-reload`；核法 `nft list table ip pool_guard`。
      并写明面板 8006/8007 不在这张表里，不受影响。
- [x] **改正 #106 写的三句**：`不是防火墙挡的`、`都绑 *（含尾网与局域网）`、
      「放行口径按『只在内网』写」那一条。
- [x] **`README.md` 指路**：在「生产部署（NAS）」段已有的 `deploy/nas/README.md` 指路行补上这一节。
- [x] `deploy/nas/README.md` 的「恢复 / 回滚」段加一行指过去（只撤来源限制，不影响面板）。

## 验收

- 文档里的命令能原样复制；路径、单元名、段号、判据与来源给的事实一致（本轮无 NAS 访问，照来源写）。
- 全文不再出现「不是防火墙挡的」「含尾网与局域网」这类被推翻的说法。
- 只改文档：门禁三条（单测 + ui-audit + contrast-check）跑通，证明没连带坏掉。
- 没有代码/配置/生产改动，`runtime/`、`configs/`、`bin/`、`.env` 不进提交。

## 结果

- 改了两个文件：`deploy/nas/README.md`（新增「代理口的来源限制：只给尾网与 NAS 本机」一节，并改正
  被推翻的三句）、`README.md`（「生产部署（NAS）」段加一行指过去）。
- 门禁（改后现跑）：`tests/run_all.py` 738/738 passed、`ui-audit` 52 pass / 0 warn / 0 fail
  （14 项检查域）、`contrast-check` 42/42 过 4.5:1——与改前基线一致，只动文档没有连带影响。
- 全文复核：`不是防火墙挡的`、`含尾网与局域网`、「放行口径按只在内网」三类说法已清零
  （`grep` 复核，0 命中）。
