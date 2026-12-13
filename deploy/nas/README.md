# NAS 生产部署（xrznas，192.168.1.4）

线上跑在 NAS 的 docker compose 里，**本机（arch-desktop）不再做生产**。这份目录是部署侧的全部文件：
NAS 上只需要 `docker-compose.yml`（存成 NAS 上的 `docker-compose.yaml`）和 `.env`，加上两个持久目录。

```
/vol1/1000/docker/mihomo-pool/
├── docker-compose.yaml   # 本目录的 docker-compose.yml
├── .env                  # MPOOL_TAG / MPOOL_TOKEN / 端口段
├── runtime/              # 面板的运行态：端口条目、内核日志、geo 库、设置（bind）
└── configs/              # 来源与合并产物：sources/、source.yaml、ports.conf（bind）
```

没有源码：镜像由 GitHub Actions 构建推 Docker Hub（`xirizhi/mihomo-pool:<完整 40 位提交号>`），
NAS 只 `pull`。部署目录里出现源码目录就说明谁把老办法又搬回来了。

镜像 tag 是**完整 40 位**提交号，不是前 12 位：NAS 上的版本漂移监控用 `tag-sha`（= 最新 `v*` tag
指向的 40 位提交号）和 `image:` 比的，截短就永远对不上，每打一个 tag 都会报「有新版本」。
面板、CI 回执与日志里有时只**显示**前 12 位，那只是显示，`.env` 里要写完整的那一串。

`docker-compose.yaml` 是**手工副本**，仓库改了它不会自己过去（story 就漏同步过一个卷声明，
重拉镜像后页面配置丢了）。改完仓库这份就跑 `deploy/nas/sync.sh` 对齐，见下面「compose 同步」。

## 首次部署

### 1. 建目录、放 compose

```sh
# NAS 上
ssh xrznas
mkdir -p /vol1/1000/docker/mihomo-pool/{runtime,configs}
```

```sh
# 开发机上（本仓库根目录）：把部署件抄过去，在 NAS 上就叫 docker-compose.yaml
scp deploy/nas/docker-compose.yml xrznas:/vol1/1000/docker/mihomo-pool/docker-compose.yaml
```

`docker compose` 认 `docker-compose.yaml` / `docker-compose.yml` 两个名字；这里统一用 `.yaml`，
nas-ops 那边的上线脚本也是按 `-f docker-compose.yaml` 找的。

### 2. 写 .env

```sh
cd /vol1/1000/docker/mihomo-pool
cat > .env <<'EOF'
MPOOL_TAG=<要部署的完整提交号（40 位），见下>
MPOOL_TOKEN=<自己的 token>
MPOOL_PORT=8006
MPOOL_PORT_RANGE=22000-22999
MPOOL_CONTROLLER=127.0.0.1:9095
EOF
chmod 600 .env
```

- **MPOOL_TAG**：镜像 tag，就是某个 commit 的**完整 40 位**提交号（`git rev-parse HEAD` 那一整串）。
  取法：GitHub 上 `docker` workflow 最近一次成功的 run，或者 `docker image ls xirizhi/mihomo-pool` 看本机
  已有哪个。面板与 CI 回执里只**显示**前 12 位，别照着那 12 位抄——照抄会拉到不存在的 tag。
  没设时 `docker compose` 直接报 `MPOOL_TAG 未设置` 退出，不会静默起一个错的版本。
- **MPOOL_TOKEN**：面板令牌。**从旧机无缝迁移就沿用旧机 `.env` 里那个**（已是 `MPOOL_TOKEN=<值>` 行），
  客户端和书签里的 token 一字不用改；新装一台就用
  `openssl rand -hex 24`（或 `python3 -c 'import secrets;print(secrets.token_urlsafe(32))'`）生成一个。
  反正 `.env` 权限 600，别进任何提交。
- `MPOOL_PORT` / `MPOOL_CONTROLLER` 在 compose 里是写死的（面板 8006、内核控制口 9095），`.env` 里
  留着这两行只是让「这台机器开哪些口」一眼看全；真要改得同时改 compose。
- `MPOOL_PORT_RANGE` 只是给 `configs/ports.conf` 缺失时的兜底，**迁移时它会被旧文件盖掉**，见第 4 步。

### 3. 从旧机搬 runtime/ 与 configs/

```sh
# 旧机（arch-desktop）上先停面板：别让两份同时写同一批文件
cd ~/Projects/mihomo-pool && ./stop.sh
# 只搬这两个目录。bin/（镜像里已有内核）与 .env（token 写进 NAS 的 .env）都不搬
rsync -a runtime configs xrznas:/vol1/1000/docker/mihomo-pool/
```

搬完在旧机上把 unit 停掉，别两边都跑：

```sh
# 旧机
systemctl --user disable --now mihomo-pool
ss -ltnp | grep -E '8006|9095' || echo "旧机已经不占口了"
```

### 4. 把端口段改成 22000-22999（**迁移必做**，否则第 5 步白做）

端口段的来源优先级是 `configs/ports.conf` 的 `range` > 环境变量 `MPOOL_PORT_RANGE` > 内置默认
20000-20999（`mihomo_mgr.py` 的 `_load_port_range`）。旧机搬过来的那份 `ports.conf` 写着
`range = 20000-20999`，于是 `.env` 里的 `MPOOL_PORT_RANGE=22000-22999` 被**静默忽略**：

```sh
cd /vol1/1000/docker/mihomo-pool
grep range configs/ports.conf                     # 旧机：range = 20000-20999
sed -i 's/^range *=.*/range = 22000-22999/' configs/ports.conf
grep range configs/ports.conf                     # 现在：range = 22000-22999
```

只删掉 `range` 那一行**不解决**：文件存在时环境变量就不再生效，会退回默认的 20000-20999
（真要让环境变量说话，得把整个 `configs/ports.conf` 删掉）。改这一行最省事。

### 5. 把已有端口条目的端口挪出 20000-20999

`runtime/port_entries.json` 里的端口是**绝对数字**，不跟着端口段走：旧机的三条在
`20001-20003`，而 NAS 上 `20000-20031` 被另一个 mihomo 占着。撞上的表现很间接：内核加载配置时报
`bind: address already in use`（在 `runtime/mihomo.log` 里），面板这边只是「条目应用失败」或
「内核没起来」，`/health` 照样 200。

```sh
cd /vol1/1000/docker/mihomo-pool
cp runtime/port_entries.json runtime/port_entries.json.bak-$(date +%F)
python3 - <<'PY'
import json
p = "runtime/port_entries.json"
d = json.load(open(p, encoding="utf-8"))
entries = d["entries"] if isinstance(d, dict) else d
for e in entries:
    if 20000 <= int(e["port"]) <= 20999:      # 整段 +2000 → 22000-22999
        e["port"] = int(e["port"]) + 2000
entries.sort(key=lambda e: int(e["port"]))
json.dump({"entries": entries}, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("已挪：", [e["port"] for e in entries])
PY
```

也可以进面板一条条挪，但面板里编辑条目时端口是只读的（「端口就是身份」），等于按新端口新建一条、
删掉旧的——sticky/specify 条目的账号密码得手抄过去。批量搬的时候改文件更稳，改完重启容器原样生效。

### 6. 起容器

```sh
cd /vol1/1000/docker/mihomo-pool
docker compose pull          # 拉 MPOOL_TAG 指向的那个镜像
docker compose up -d
docker compose ps            # STATUS 里 health: starting，25 秒后变 healthy
curl -fsS http://127.0.0.1:8006/health
```

面板在 <http://192.168.1.4:8006/>。首次 `up` 之后进面板确认三件事：端口条目还在、订阅来源都在、
设置（门限/关键词/自动测速）没丢——这三样正是 bind 挂载要保住的东西。

## 从尾网访问面板：`tailscale serve` 8007 + Homepage 入口

面板自己只绑 `0.0.0.0:8006`（局域网/内网直连）。**尾网（tailnet）上的 https 入口是 tailscale
在 NAS 上另开的 8007**，两条并存；Homepage 的「网络与代理」一组里那两张卡就是这两个地址。

| 入口 | 地址 | 谁在听 | 谁用 |
|---|---|---|---|
| 尾网（https） | <https://xrznas.tail1eeff.ts.net:8007/> | tailscaled（8007）→ 反代到 `127.0.0.1:8006` | 不在同一网段、装了 tailscale 的机器 |
| 局域网 | <http://192.168.1.4:8006/> | 面板自己（`0.0.0.0:8006`） | 同网段直连，不需要 tailscale |

两条入口都**只是面板的入口**，登录仍是面板自己的 token（`.env` 的 `MPOOL_TOKEN`）。链接里不放
token：放进去等于把它抄进 Homepage 的配置、浏览器历史和每一张截图。

### 开、关、查

```sh
# NAS 上（--bg 是后台常驻，不加的话当前会话一断就没了）
tailscale serve --bg --https=8007 http://127.0.0.1:8006
tailscale serve status          # 现在有哪些 serve 规则
tailscale serve --https=8007 off
```

serve 配置存在 tailscaled 的状态里，**重启机器后仍然生效**，不用再跑一次。要确认还在就跑
`tailscale serve status`，里面该有这一段：

```
https://xrznas.tail1eeff.ts.net:8007 (tailnet only)
|-- / proxy http://127.0.0.1:8006
```

### 为什么是 8007，不是给 8006 做 serve

对 8006 做 serve 会把**原本能用的明文入口弄坏**：tailscaled 会把尾网侧发往 8006 的流量截走，
`http://100.110.164.8:8006` 从 200 变成 **400**——面板自己还好好地在 `0.0.0.0:8006` 上听，
只是尾网来的包到不了它。所以 8006 原样留给面板（局域网和尾网明文都走它），8007 单独给
tailscale。8007 上 tailscaled 绑的是 `100.110.164.8:8007`（IPv4）和
`[fd7a:115c:a1e0::c02e:a409]:8007`（IPv6）：

```
$ ss -ltn | grep -E ':800[67]'
LISTEN 0 5                        0.0.0.0:8006          0.0.0.0:*
LISTEN 0 4096               100.110.164.8:8007          0.0.0.0:*
LISTEN 0 4096 [fd7a:115c:a1e0::c02e:a409]:8007             [::]:*
```

但这个口**只讲 HTTPS**：明文打过去是 `400 Client sent an HTTP request to an HTTPS server`，
按 IP 走 TLS 又会因证书名对不上握手失败。所以尾网入口一律用 MagicDNS 名字
`https://xrznas.tail1eeff.ts.net:8007/`，别写成 IP；要明文就走 8006
（`http://100.110.164.8:8006`，这条一直是通的）。

一句话：8006 留给面板自己（明文，局域网和尾网都能用），8007 是 tailscale 的 https 门，两个端口
都别改。

### Homepage 入口（NAS 上的 Homepage）

Homepage 的配置在 `/vol1/1000/docker/homepage/config/`。面板的两张卡在 `services.yaml` 的
`网络与代理` 一组里：

```yaml
- 网络与代理:
  - mihomo-pool 面板（tailnet）:
      icon: mdi-lan-connect
      href: https://xrznas.tail1eeff.ts.net:8007/
      description: 端口池面板（tailnet only，需装 tailscale；登录用面板 token）
      siteMonitor: https://xrznas.tail1eeff.ts.net:8007/health
  - mihomo-pool 面板（局域网）:
      icon: mdi-lan
      href: http://192.168.1.4:8006/
      description: 局域网直连（同网段，不需要 tailscale）
      siteMonitor: http://192.168.1.4:8006/health
```

三件事：

1. **`siteMonitor` 指 `/health`，不是首页 `/`**：首页是登录页，没登录也回 200，拿它当探活等于
   永远绿；`/health` 才带 `ok` / `runtime_ok`（内核死没死看 `runtime_ok`，见下面「host 网络下的
   注意点」）。
2. **链接里不放 token**：面板自己有登录层，token 混进 URL 只会到处漏。
3. **分组还得在 `settings.yaml` 的 `layout:` 里有同名一项**，否则 `services.yaml` 里有组也不显示：

```yaml
layout:
  网络与代理:
    header: true
    style: column
    columns: 1
```

`services.yaml` 头两行写着 `Managed by homepage_repository_generator.py`，但**这个组是手工加的，
可以留**：生成器只替换 `Code Repositories` 那一组，并断言其余节点一个没变
（`systemctl start homepage-repository-refresh.service` 实测 `ExecMainStatus=0`，新分组仍在）。

改完首屏还是旧的，先别怀疑配置：

```sh
# NAS 上：改了 yaml 不会自动生效，要让容器重读
docker compose -f /vol1/1000/docker/homepage/docker-compose.yaml up -d --force-recreate

# 「配置到底读到了没」的判据是 Homepage 自己的 API，不是浏览器里那一页
curl -s http://192.168.1.4:9030/api/services | grep -o 'mihomo-pool' | wc -l   # 2 张卡
```

浏览器端渲染读的是 `/api/services`；那里已经有了、页面上还是旧的，是浏览器缓存，硬刷新即可。

### 代理口（22000-22999）对尾网只开三条

尾网能连到面板，不等于整个条目段都能用。实测（2026-12-13）条目段里只有这三条在听，且都绑 `*`
（所有地址），但**实际可达性由 nftables 限定为尾网与本机**——局域网已被 `pool_guard` 丢掉，见下一节：

| 端口 | 模式 | 要不要账号 |
|---|---|---|
| 22001 | random（轮询组） | **不要**：条目没有 users，等于一个无鉴权出口，谁连上都能用 |
| 22002 | sticky（按账号粘节点） | 要，SOCKS5 不带账号会被拒 |
| 22003 | specify（用户名指定节点） | 要，同上 |

`22000-22999` 其余端口**没有 listener**（尾网客户端实测 22500 TCP 不通），再加上整段只放行
`tailscale0` 与本机 `lo`（`pool_guard`，见下一节），所以整段里能连的就这三条。要新开就进面板
「端口」页新建一条，别指望整段都能连。

### 代理口的来源限制：只给尾网与 NAS 本机

绑定是 `*`，入口只留两个：条目段在 NAS 上用一张**独立的** nft 表按**入口接口**限死，只有
`tailscale0`（真正的尾网入口）与本机 `lo` 能进，其余一律丢。它**不动现有的 `lan_guard`**——
网段那套照旧管别的口，这里是单独一张，谁出事都只影响自己。

| 落地文件 | 干什么 |
|---|---|
| `/etc/nftables.d/pool_guard.nft` | `table ip pool_guard` + `table ip6 pool_guard6`，各自一条 `input` 链 |
| `/etc/nftables.d/load_pool_guard.sh` | 先删表、再 `nft -f` 重装（幂等，可以反复跑） |
| `/etc/systemd/system/pool-guard-nft.service` | oneshot、`RemainAfterExit=yes`，已 `enable --now`（开机自起） |

`input` 链里就这四条，顺序有讲究：

1. `ct state established,related accept`——已建立的连接放行，回包不会被自己的 drop 打断；
2. `iif "lo" accept`——NAS 本机自己连（面板的逐口核验就走 `127.0.0.1`）；
3. `iif "tailscale0" accept`——从尾网进来的流量；
4. `tcp dport 22000-22999 counter drop`、`udp dport 22000-22999 counter drop`——其余全丢，带计数。

**判据是入口接口，不是源地址段**：`100.64.0.0/10` 是共享的 CGNAT 空间，别的机器（运营商的、
别的 tailnet 的）也可能落在里面，只看源地址说明不了「这条流量来自尾网」。接口判据对 IPv4 与 IPv6
是同一套，`pool_guard` 与 `pool_guard6` 内容对称。

段号不是表里写死就完事：段来自 `/vol1/1000/docker/mihomo-pool/configs/ports.conf` 的
`range = 22000-22999`。**换段要同时改这张表的两个 `dport`**，否则新段没有保护、旧段白丢包。

服务单元的口径（`systemctl cat pool-guard-nft` 可以核）：`After=` 上带 `network-online.target`、
`docker.service`、`tailscaled.service`；`ExecStart` 与 `ExecReload` 都是
`/etc/nftables.d/load_pool_guard.sh`；`WantedBy=multi-user.target`。

#### 2026-12-13 真机逐口验证

| 从哪来 | 走什么地址 | 结果 |
|---|---|---|
| NAS 本机 | `127.0.0.1` → 22001 / 22002 / 22003 | 三口都通（22002 / 22003 带上账号） |
| 尾网客户端（不在本 LAN 的 Windows 机器） | IPv4 `100.110.164.8`、IPv6 `fd7a:115c:a1e0::c02e:a409` | 都通 |
| 普通局域网 | `192.168.1.x` → `192.168.1.4` 的 22001 | TCP 被丢 |
| 同网段 IPv6 | `2409:8a55:3c91:d650::3` → `…::2` | 被丢 |
| 公网 | 外部 VPS → `120.231.244.216` 的条目段 | 全 closed |

面板自己的判据没变：`GET /api/v1/listeners?budget=5` 仍是 `22001/22002/22003 = ok`、`problems: []`
——面板走 `127.0.0.1`，被 `iif lo` 放行，所以「上了来源限制」不会让面板误报。

**把副作用写在明处**：局域网里的机器以前直连 `192.168.1.4:22001` 就能用，现在会被丢——要么装
tailscale 从尾网进，要么换成面板给的其它入口。面板 `8006` 本身不受影响，局域网照常打得开。

**反证只看计数器，不要为了证明撤掉线上保护**：drop 规则带 `counter`，局域网客户端往条目段连几次，
`nft list table ip pool_guard` 里的计数会涨（实测 0 → 7 包，v4 / v6 各自算），尾网的正常流量不涨。
计数纹丝不动反而说明规则没在拦（表被删、没装上、接口名变了）——先按下面「恢复」重装再查原因。

**账号这条别写反**：22001（random）的条目没有 `users`，是无鉴权出口，谁连上都能用；22002（sticky）/
22003（specify）的 `users` 不只是认证，还兼任选路（`runtime/config.yaml` 里
`IN-USER,acct-1,ID-Lenteng-…` 把用户名映射到节点），所以**不能把它当纯认证撤掉**——撤了会退化成
`IN-PORT` 默认路由，选路跟着变。来源限制管的是「从哪来」，不是「谁来用」，两件事别混。

#### 恢复

面板 `8006` / `8007` 不在这张表里，下面每一步都不影响面板；被放开 / 收紧的只有条目段
`22000-22999`。

```sh
# 临时放开条目段（保留文件与 unit，只是先不跑）
systemctl disable --now pool-guard-nft
nft delete table ip pool_guard
nft delete table ip6 pool_guard6

# 重新收紧（enable 会重跑脚本；已经 enable 过的用 reload 走 ExecReload）
systemctl enable --now pool-guard-nft
systemctl reload pool-guard-nft

# 彻底不要了：删两个 /etc/nftables.d 文件 + unit，再 daemon-reload
rm /etc/nftables.d/pool_guard.nft /etc/nftables.d/load_pool_guard.sh \
   /etc/systemd/system/pool-guard-nft.service
systemctl daemon-reload
```

核法：`nft list table ip pool_guard`（空输出 = 表不在；有输出就看 `iif "tailscale0"` 与两条
`drop` 在不在）。

### 公网暴露：这次没有新增

从外部 VPS 探 `120.231.244.216` 的 8006 / 8007 / 22001 / 22002 / 22003 / 22500，**全部 closed**：
8007 是 tailnet only 的 serve（不是公网监听），条目段由 `pool_guard` 只放行尾网与本机。这次没有
加任何公网入口。

### 恢复 / 回滚

只撤条目段的来源限制（面板照常）：见上面「代理口的来源限制」一节的「恢复」，核法
`nft list table ip pool_guard`。

只撤尾网入口（面板照常用局域网 8006）：

```sh
# NAS 上
tailscale serve --https=8007 off
tailscale serve status | grep 8007 || echo "8007 已经不 serve 了"
```

只撤 Homepage 那两张卡：

```sh
# NAS 上
cd /vol1/1000/docker/homepage/config
cp -a services.yaml.bak.20261213-173608 services.yaml   # 加组之前的备份
# 再把 settings.yaml 的 layout: 里「网络与代理」那一段删掉
docker compose -f /vol1/1000/docker/homepage/docker-compose.yaml up -d --force-recreate
curl -s http://192.168.1.4:9030/api/services | grep -o 'mihomo-pool' | wc -l   # 期望 0
```

**面板本身没改**：compose、`.env`、端口绑定、token 全没动，所以撤这两样不影响面板和条目，
只是尾网与 Homepage 上少一条入口。

### 核法（照抄可跑）

```sh
# 尾网内：面板活着
curl -sS https://xrznas.tail1eeff.ts.net:8007/health

# 没带 token 要 401（不是 200，也不是连不上）
curl -sS -o /dev/null -w '%{http_code}\n' https://xrznas.tail1eeff.ts.net:8007/api/v1/status
# 401

# 带 token：版本对不对 + 每个口是不是都由本池在应答
tools/listeners-watch.py --base-url http://192.168.1.4:8006 --token "$MPOOL_TOKEN" \
    --expect-commit <刚上线的完整 40 位提交号>
```

`--base-url` 换成 `https://xrznas.tail1eeff.ts.net:8007` 就是从尾网核。

## 打 v* tag 才上线

合并 master **不会**上线——它只构建镜像 + 跑冒烟（`deploy/docker-smoke.sh`），验完就扔，不推。
这是 story 2026-12-01 定下来的：合并即上线会让串行合并把生产推着走，人也没有「这一版可以发」
的决定点，纯文档改动还会顺带重建镜像、重启生产。**打 tag 才是那个决定点**。

打上 `v*` tag 之后：

1. `.github/workflows/docker.yml` 构建镜像、跑冒烟；
2. 推 `xirizhi/mihomo-pool:<完整 40 位提交号>` 与 `:latest`；
3. 发一条 `mihomopool.deploy:guicaiyue/mihomo-pool:<完整 sha>` 事件，`detail` 里带
   `sha`（完整 40 位提交号，就是镜像 tag 与 NAS 要写的 `MPOOL_TAG`）、`ref`、`repo`、`message`、`paths`；
4. NAS 侧（nas-ops 仓库的规则）把 `.env` 的 `MPOOL_TAG` 改成这个 sha，`pull` + `up -d` + 验收；
5. CI 轮询这条事件的运行摘要，**首行以「上线了」或「没事可做」开头才算成功**，回「没上线：…」
   就 `::error::` 退 1。

第 5 步的判据窄得有点丑，但它是被事故逼出来的：NAS 侧部署失败时回的是「没上线：…」，中台只把
「没跑成」/「FAILED」当失败，于是那一轮 state 是 done——CI 绿了、生产停在旧版本上，只有一张
Telegram 卡片说真话。

手动跑 workflow 时勾上 `publish` 等价于打 tag（同样的构建、推送、上线事件），用来重推某一版或
演练。PR 不推镜像、不上线。没配 `AUTOLOOP_HOOK_URL` / `AUTOLOOP_SOURCE_KEY` 时只 `::warning::`
跳过，fork 或还没接中台的仓库不会因为上线炸掉 CI。

## compose 同步：`deploy/nas/sync.sh`

NAS 上那份 compose 是仓库文件的**手工副本**，改仓库不会自动生效（story 的教训：漏同步一个卷
声明，重拉镜像之后页面配置就丢了）。这个脚本专治这件事，只碰 `docker-compose.yaml` 一个文件：

```sh
deploy/nas/sync.sh                  # 默认只看：打印 NAS 上与仓库这份的 diff，什么都不改
deploy/nas/sync.sh --apply          # 备份 .bak-<时间戳> → 写入 → docker compose config -q 校验
NAS_HOST=别的别名 deploy/nas/sync.sh # 换机器只换 ssh 别名（默认 xrznas，不写死 IP）
```

- `--apply` 写完会用 `docker compose --env-file .env -f docker-compose.yaml config -q` 在 NAS 上
  校验；校验不过自动回滚到备份并退非零，不会留一份起不来的 compose。
- 只写 compose：**不读不写 `.env`**（线上 token）、不碰 `runtime/` 与 `configs/` 里的数据、
  不重启容器。同步完容器仍按旧文件跑，要生效得 `cd /vol1/1000/docker/mihomo-pool && docker compose up -d`。
- 写入是先传成同目录的 `docker-compose.yaml.new.<时间戳>` 再 `mv`，断线不会留下半份文件。

## 手动上线与回滚

```sh
cd /vol1/1000/docker/mihomo-pool

# 现在跑的是哪一版（= 容器标签 = MPOOL_TAG）
grep '^MPOOL_TAG=' .env

# 手动上线某一版（不用等 CI）
sed -i 's/^MPOOL_TAG=.*/MPOOL_TAG=<完整 40 位提交号>/' .env
docker compose pull && docker compose up -d && docker compose ps

# 核对「现在跑的到底是哪一版」：问容器自己，不用翻部署日志
curl -s -H "Authorization: Bearer $MPOOL_TOKEN" http://127.0.0.1:8006/api/v1/status \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"]["panel_version"])'
# {'commit': '04647dba90fd', 'date': '', 'source': 'image', 'dirty': False}
# commit 必须是 .env 里 MPOOL_TAG 的**前 12 位**；source 是 mtime / commit 为空 =
# 这个镜像不是仓库 Dockerfile 建的（或构建时没传 GIT_SHA），线上问不出自己是谁。

# 回滚：把 MPOOL_TAG 写回上一版，再 up -d
docker image ls --format '{{.Tag}}\t{{.CreatedSince}}' xirizhi/mihomo-pool | head   # 本机已有哪几版
sed -i 's/^MPOOL_TAG=.*/MPOOL_TAG=<上一版的完整 40 位提交号>/' .env
docker compose up -d              # 镜像本地已有，不必 pull（缺了会自动拉）
docker compose ps && curl -fsS http://127.0.0.1:8006/health
```

**上线之后还要核对每个口**：`(healthy)` 只证明进程起来了，一条 listener 的端口被宿主上别的服务
占着时内核照样回 204、只在 `runtime/mihomo.log` 留一行 `listen err`。在仓库里跑一次这条（只读）：

```sh
tools/listeners-watch.py --base-url http://192.168.1.4:8006 --token "$MPOOL_TOKEN" \
    --expect-commit <刚上线的完整 40 位提交号>
```

版本对不对、每个口是不是都由本池在应答，一次问完；退出码就是判据（`0` 全绿 / `1` 有口不是本池在应答
或有条目没生成 / `2` 有口没问清 / `3` 问不到 / `4` 内核不在 / `5` 版本对不上）。细节见仓库 README 的
「上线核对：一个口一个口问现在是谁在应答」。

回滚不改 `runtime/` 和 `configs/`：换个镜像重起同一份数据，订阅、端口条目、设置都留着。
如果新版把数据写坏了（改过 `runtime/*.json` 的结构），回滚镜像也回不去数据——那种情况先把
`runtime/` 整个备份出来再查。

回滚是临时的：下一个 `v*` tag 上线又会上线最新版。要么尽快修掉再发，要么先关掉这条链路：
`gh workflow disable docker -R guicaiyue/mihomo-pool`（关掉前记得告诉等这次上线的人）。

## 自动上线：CI 那步红了先分清「排队」和「真失败」

打 `v*` tag 之后的 `deploy` job 只做一件事：把 `mihomopool.deploy` 事件发给中台，然后盯着那一轮的
结论。它可能等很久——**中台的每个 Agent 同时只跑一轮**，`xrznas` 上「运维：ops 失败检修」这类长规则
占着执行槽时，上线那轮就排在队列里（2026-12-13 实测排了 18 分钟才轮到）。所以日志要这么读：

- `[123s] state=queued：还在中台排队等执行槽（不是部署失败）`：还没轮到，生产一个字节都没动；
- 结尾 `等了 N 分钟这条上线请求还在中台排队…`：这一轮没轮到执行，**不是**部署失败；
- `NAS 侧没上线（摘要：…）`：才是真失败，摘要里就是 NAS 给的原因（端口被占、health 不绿、
  镜像拉不下来……），同时中台会有一张「上线没成功」的卡片。

判成功看两样：中台把这一轮判成 `nothing`（回执首行的「没事可做：」，例如「804bff87 已经在跑」——
NAS 已经跑着这一版），或者判成 `done` 且摘要首行是「上线了」。**「没事可做」不是失败。**

红了之后的顺序：

1. `agent-autoloop status`（或看那张卡片）找到那一轮，读它的结论；
2. `没事可做` / `上线了` 而 CI 还是红 → 契约对不上，先修 CI 侧的判据，别急着重跑；
3. `没上线：…` → 按原因处理（多半是端口被外人占着、或 `runtime_ok` 不绿），再重跑这个 job；
4. 还在排队 → 等。重跑这个 job 不会重复部署：事件 id 是 `mihomopool.deploy:<repo>:<40 位 sha>`，
   中台对同一个 id 的重复事件不重复派发，重跑只是重新盯同一轮。

## 为什么默认端口段是 22000-22999

NAS 上 `20000-20031` 被另一个 mihomo 占着。旧的默认段 `20000-20999` 一起就会撞，而且撞得不明显：
面板自己能起来，`/health` 照样 200（这个端点恒回 `ok:true`，内核死没死看里面的 `runtime_ok`），
只有那几条落在 `20000-20031` 的 listener 起不来，客户端那边是「有的端口能用、有的超时」。
所以这台机器的条目段整体挪到 `22000` 起（`20000-20999 + 2000`），可用数量还是一千个，只是换了位置。

为什么不是 `21000-21999`：2026-12-13 第一次真上线时，部署脚本的端口预检在 `21063` 上抓到了
**Home Assistant**（`python3 -m homeassistant`，已跑 24 天）。条目端口是面板按「自己条目里没被占用」
顺序分配的，**不检查操作系统层**——它迟早会把 `21063` 分给某条条目，那条 listener 起不来。所以
整段再挪一次，先扫一遍确认干净：`ss -ltn | grep -E ':22[0-9]{3} '` 应该是空的（自己的条目除外）。

`20000-20031`（另一个 mihomo）与 `21063`（Home Assistant）不归本仓库管，别去打它们的主意；真需要时先问人。

## host 网络下的注意点

- **面板 8006 直接是宿主机 8006**，没有端口映射，`docker compose ps` 里看不到 `PORTS` 一列是正常的。
- **`ports:` 在 host 网络下是无效声明**：docker 会忽略它（启动时顶多告警），端口冲突 compose 也
  看不见——两个容器抢同一个口不会在 `docker compose up` 时报错，只会有一个在运行时 bind 失败。
  所以别靠 `ports:` 记端口，启动前用 `ss -ltn` 自己查一遍（见下面「还要占的宿主端口」）。
- **host 网络容器不在 `traefik-public` 网里**：它拿不到 traefik 的 label 路由，面板要域名 + TLS
  得另配——这台机器用的是 `tailscale serve` 在 8007 上反代 `127.0.0.1:8006`（见上面「从尾网访问
  面板」），面板自己不用改绑定；traefik 的 file provider 指向 8006 也行，只是没走那条路。
  别指望挂个 label 就能出 HTTPS。反过来说，host 网络也不进任何 bridge 网络，容器之间要互访只能
  走宿主端口。
- **内核控制口 9095 只绑 127.0.0.1，但那是宿主机的 127.0.0.1**：NAS 上任何能登进来的进程/用户都能
  调内核（改配置、切节点）。别把 9095 转发出去，`MPOOL_CONTROLLER` 也别改成 0.0.0.0。
- **内核是面板的子进程**：容器里 PID 1 是入口脚本 `exec` 出来的 python，mihomo 是它拉起来的子进程。
  `docker stop` / 重建容器时整组一起收，不会留一个孤儿 mihomo 占着 22000+ 的口（systemd 那边的
  `KillMode=control-group` 管的就是这件事，容器里由内核的 cgroup 管）。反过来说，面板进程崩了，
  容器就退出，靠 `restart: unless-stopped` 整容器重来——不是内核单独活着。
- **内核日志在容器里**：`runtime/mihomo.log`（bind 到宿主机，直接 `tail -f`）；容器 stdout 只有面板日志
  （`docker compose logs -f`），已限制 `json-file` 3×20m。
- **健康检查只证明面板活着**：compose 的 healthcheck 打 `/health`，而这个端点恒回 200 + `ok:true`，
  内核状态在 `runtime_ok` 字段里。所以 `healthy` 不等于「内核在跑」——查内核看
  `curl -fsS http://127.0.0.1:8006/health` 的 `runtime_ok` 与 `runtime/mihomo.log`。
- **还要占的宿主端口**（host 网络，容器里的监听就是宿主机的监听）：
  `7893` 本地直连 mixed（绑 0.0.0.0）、`17990` 本地 vmess（绑 0.0.0.0）、`7894` 纯度探测（仅 127.0.0.1），
  加上条目段 `22000-22999`。起之前先看一眼：
  `ss -ltnp | grep -E '8006|9095|7893|7894|17990'`（没有 `ss` 就用 `netstat -tlnp`）。
- **条目段没有容器级隔离**：`22000-22999` 是宿主机的端口段，NAS 上任何容器/进程都能绑，kernel
  也只按条目分账号，不分「谁来连」。放行口径由 `pool_guard` 限成「只给尾网与本机」：只有入口接口
  `tailscale0` 与本机 `lo` 能进条目段，普通局域网也被丢（见上面「代理口的来源限制」）。
  面板 `8006` 不在这张表里，局域网与尾网都照常能开。公网别开原始端口——对外的正经入口是面板
  「本地节点」页给的 CF 节点。
- **容器里没有 sing-box**（镜像只有 mihomo + geo 库），所以 CF-WS 桥接（8443）不会起；要用就在宿主或
  另一个容器里跑，再把地址给面板。
- **subconverter 也不在容器里**：host 网络下 `.env` 写 `MPOOL_SUBCONVERTER=127.0.0.1:25500` 就能复用
  宿主装的那个（容器里的 127.0.0.1 就是宿主）。

## 排障

```sh
cd /vol1/1000/docker/mihomo-pool
docker compose ps                                        # 起来了没、health 什么状态
docker compose logs --tail 100                           # 面板日志（成功标志：serving on 0.0.0.0:8006）
docker inspect --format '{{.State.Health.Status}}' mihomo-pool
tail -n 100 runtime/mihomo.log                           # 内核日志
ss -ltnp | grep -E '8006|9095|21[0-9]{3}'                # 口被谁占了
```

- `error while interpolating ... required variable MPOOL_TAG is missing a value`：`.env` 没写或不在当前
  目录，`docker compose` 是从当前目录读 `.env` 的。
- 面板 401 / 全是 401：`.env` 的 `MPOOL_TOKEN` 与客户端用的不一致（迁移时最容易发生）。
- 端口条目应用报「不在允许范围」：第 4 步没做，`configs/ports.conf` 还是 20000-20999。
