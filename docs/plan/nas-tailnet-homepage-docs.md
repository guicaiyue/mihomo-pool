# item 127：NAS 面板的尾网入口与 Homepage 入口，写进部署文档

> 分支 `docs/nas-tailnet-homepage`（从 `origin/master` 切出）。
> 只动 `deploy/nas/README.md`，`README.md` 加一行指路；**不改代码、不动 compose、不碰 NAS 生产**。

## 背景

NAS 上已经接好了两条入口，但仓库文档里没有：`deploy/nas/README.md` 只写了局域网
`http://192.168.1.4:8006/`，「host 网络下的注意点」里那句还停在「面板要域名 + TLS 得另配
（traefik file provider，或者把面板绑到 Tailscale 地址上直连）」。实际做法两样都不是：
用 `tailscale serve` 在 8007 上反代到 `127.0.0.1:8006`，Homepage 里加两张卡。下一个人照文档
去配 traefik 或改绑定，就会撞上「8006 上做 serve 之后尾网明文 400」这个坑。

## 这一轮只做文档

已核实事实来自 2026-12-13 在 NAS 上的实测，本轮只读复核了关键几条（`tailscale serve status`、
`ss -ltn`、Homepage 的 `services.yaml` / `settings.yaml`、`/health` 与不带 token 的 `/api/v1/status`）。

## todo

- [x] **两个入口的地址写在一处**：尾网 `https://xrznas.tail1eeff.ts.net:8007/`、局域网
      `http://192.168.1.4:8006/`，各一行说明（tailnet only + TLS、反代到 `127.0.0.1:8006`）。
- [x] **开/关/查命令照抄可跑**：`tailscale serve --bg --https=8007 http://127.0.0.1:8006`、
      `tailscale serve --https=8007 off`、`tailscale serve status`；写明配置存在 tailscaled 状态里，
      重启机器后仍在。
- [x] **写清为什么不是 8006**：对 8006 做 serve 会被 tailscaled 截走尾网侧流量，原来能用的
      明文 `http://100.110.164.8:8006` 变 400；8007 上 tailscaled 真绑 `100.110.164.8:8007`，
      尾网明文与 https 两条并存。
- [x] **Homepage 入口写全**：`/vol1/1000/docker/homepage/config/services.yaml` 的「网络与代理」两张卡
      （tailnet / 局域网，`siteMonitor` 都指 `/health`，链接里不放 token），
      `settings.yaml` 的 `layout:` 要有同名一项否则不显示。
- [x] **交代生成器这话到底管到哪**：文件头写着 `Managed by homepage_repository_generator.py`，
      但生成器只替换 `Code Repositories` 一组并断言其余节点未变，所以手工加组安全（实测
      `homepage-repository-refresh.service` 退 0、新分组仍在）。
- [x] **改完不显示时说清判据**：`docker compose ... up -d --force-recreate` 是首屏；
      `curl http://192.168.1.4:9030/api/services` 才是「配置读到了没」。
- [x] **代理口可用范围不写成整段开放**：只有 22001(random)/22002(sticky)/22003(specify) 在听、都绑 `*`；
      22000-22999 其余口没有 listener（尾网实测 22500 TCP 不通）。22002/22003 必须带账号，
      22001 条目没有 users 等于无鉴权出口——照实写。
- [x] **公网暴露照实写**：从外部 VPS 探 `120.231.244.216` 的 8006/8007/22001/22002/22003/22500
      全 closed，这次没有新增公网入口。
- [x] **恢复/回滚写到手能照着做**：关 serve 一条命令；Homepage 回滚到
      `services.yaml.bak.20261213-173608` 并去掉 `layout` 那段，再 `--force-recreate`；
      面板本身（compose、`.env`、端口绑定、token）没改。
- [x] **核法照抄可跑**：tailnet 内 `/health`、不带 token 的 `/api/v1/status` 期望 401、
      带 token 用 `tools/listeners-watch.py --expect-commit <40 位 sha>` 核版本与逐口应答。
- [x] `README.md` 的「生产部署（NAS）」段加一行指过去，不复制第二份。

## 验收

- 文档里每条命令都能原样复制执行；地址、端口、文件名与 NAS 上的实际状态一致（本轮已只读复核）。
- 只改文档：门禁三条（单测 + ui-audit + contrast-check）跑通，证明没连带坏掉。
- 没有代码/配置/生产改动，`runtime/`、`configs/`、`bin/`、`.env` 不进提交。

## 与来源材料的一处出入（以实测为准）

来源里写「8007 上 tailscaled 真绑 `100.110.164.8:8007`，尾网明文与 https 两条并存」。本轮实测：
监听确实在（`ss -ltn` 见 `100.110.164.8:8007` 与 `[fd7a:…]:8007`），但**只讲 HTTPS**——
`curl http://100.110.164.8:8007/health` 回 `400 Client sent an HTTP request to an HTTPS server`，
按 IP 走 TLS 则证书名对不上、握手失败；只有 `https://xrznas.tail1eeff.ts.net:8007/health` 是 200。
文档按实测写（「这个口只讲 HTTPS，用 MagicDNS 名字」），没有照抄「明文与 https 并存」那句。
要明文走 8006，实测 `http://100.110.164.8:8006/health` = 200。
