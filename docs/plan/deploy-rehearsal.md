# 上线前先在自己机器上把那个镜像跑一遍（喂生产数据）

想打 tag 上线时，最没法回答的一个问题是：「新代码在你没见过的**既有数据**上起得来吗？」
线上（NAS）跑 `04647db`，`master` 已经多出 24 个提交；这些提交里有新路由、新字段、
新文案，但没有任何一处是拿**线上那份 `runtime/` 与 `configs/`** 跑过的——CI 只跑门禁与
一个空卷的镜像冒烟，两者都不会撞上线上那些老 json、`ports.conf` 里的端口段、
上一轮落盘的 `last_delays.json`。

这一轮把这件事变成可重复的三步，并且顺手把镜像冒烟最后那句结论换成了同一个判据。

## 一、把生产数据拷一份出来（只读）

```bash
# 只读：rsync -a 保留 mtime（last_delays.json 的年龄就是这么来的）
rsync -a -e "ssh -o BatchMode=yes" \
  xrznas:/vol1/1000/docker/mihomo-pool/configs/{ports.conf,sources.json,source.yaml} <scratch>/configs/
rsync -a -e "ssh -o BatchMode=yes" xrznas:/vol1/1000/docker/mihomo-pool/configs/history/ <scratch>/configs/history/
rsync -a -e "ssh -o BatchMode=yes" \
  xrznas:/vol1/1000/docker/mihomo-pool/runtime/{port_entries.json,settings.json,last_delays.json,ipq.json,local.json,port_assignments.json} <scratch>/runtime/
# geo 库用本地那份（与线上同一版本，8.4MB+4.4MB，不必走网络）
```

不拷的东西本身就是证据的一部分：`config.yaml`（每次 reload 会重写）、`mihomo.log`（要读新的）、
`secret` 与 `.env`（凭据不搬家；测试实例自己生成，token 自取）。

## 二、两种跑法：先源后镜像

**A. 源码跑（快，改一行五分钟）**：一个 `origin/master` 的 worktree，
`ln -s` 主树的 `.venv` 与 `bin`，`.env` 里换成不冲突的一组端口
（面板 18077 / 控制口 19095 / 同一段 22000-22999）。直接 `.venv/bin/python server.py`。

**B. 真镜像跑（这才是上线那一步）**：同一份数据目录挂进容器，只映射面板端口：

```bash
docker run -d --name mpool-upgrade -p 18079:8006 -e MPOOL_TOKEN=upgrade-token \
  -v <scratch>/runtime:/app/runtime -v <scratch>/configs:/app/configs \
  xirizhi/mihomo-pool:<40 位 sha>
```

端口段不用改：listener 绑在容器自己里面，宿主上那些 22xxx 不会被占。
`/app/geo` 的补入是「只补不覆盖」，既有 `runtime/` 里有 geo 时不会被改写——这一步在 A 里看不到，
是非跑 B 的理由之一。

## 三、证据：跑出来的东西

| 检查 | 源码跑（A） | 真镜像跑（B） |
|---|---|---|
| `reload ok` 行 | 301 nodes / 3 port entries / skipped=0 | 同左 |
| `/health` | 200，`runtime_ok: true` | 200（起来 2 秒），`node_count: 301` |
| `status.panel_version` | `{commit: 7b9c3aa6ef46, source: git}` | `{commit: 7b9c3aa6ef46, source: image}` |
| `/api/v1/listeners` | 3/3 `ok`，`problems: []`，`core_up: true` | 3/3 `ok` |
| `portentries` 每条 | `listener_state: ok`，`delays_age_s` 跟着那一轮测速 | 同左（`alive: 2`，`members_active: 3`，`dropped: 0`） |
| `tools/listeners-watch.py --expect-commit <sha>` | 退出 **0**（`MPOOL_BUILD_COMMIT` 模拟镜像身份） | 退出 **0**（真镜像自报身份） |
| 同一命令给一个错的提交号 | 退出 5 | 退出 **5**（「线上不是这一版：7b9c3aa6ef46 ≠ 04647dba90fd」） |

那个「错的提交号」不是凑数：`04647dba90fd` 就是线上现在跑的那一版，它证明这条命令
真的会读版本、而不是永远绿。

## 四、红路径：换个人的服务来占这个口（A 上做）

只证明「能绿」等于没证明——这一族问题全是被占的端口穿出来的。做法（都在 A 上）：

1. `POST /portentries/toggle {port:22001, enabled:false}` → 内核撤掉那个口；
2. 起一个假的 SOCKS5 口占住 22001（回一段不是 SOCKS5 的字节 = 别人家的服务）；
3. `POST /portentries/toggle {port:22001, enabled:true}` → **409**：「端口 22001 已被别的进程占用：
   这条条目停用期间那个口被占走了…」（启用前查占用，PR #45 那条路在真数据上也是通的）；
4. `POST /api/v1/reload` → 回执里 `listener_problems` 挂着 22001 `foreign`，`listeners` 说清
   「内核这条 listener 没建成，配置却已经收下了」；
5. `GET /api/v1/listeners` → `problems: [{port: 22001, state: foreign}]`；
6. `tools/listeners-watch.py` → **退出 1**：「确凿故障：1 个端口不是本池在应答」；
7. 停掉假服务、再 `POST /reload` → 22001 回到 `ok`，watch 回到退出 0。

另一条更省事的做法（B 上也行）：`kill` 掉容器里的内核、在自动看护把它拉回来之前占住那个口，
内核于是 bind 失败——效果一样，但它在 CI 里是时序赛跑，不适合当门禁，只适合手工演练。

## 五、顺手换掉的那条最弱的判据：镜像冒烟

`deploy/docker-smoke.sh` 以前验到「端口条目 20000 的 listener **在听**」就收工——`connect`
成功只证明那个口开着了，而这一族问题的全部要害正是「开着的口未必是本池在答」。所以：

- 冒烟现在跑**上线核对用的同一个脚本**：`tools/listeners-watch.py`，退出码 0 才算过；
  tag 是 40 位提交号时连 `--expect-commit` 一起给，与上线后那条命令一字不差
  （顺带这也是那份脚本唯一一次真的跑在容器上——它以前只有单元测试和线上那一次只读核对）。
- 多放一条**已停用**的条目（20001）：它该落在 `skipped` 里被认成「已停用」而不是故障。
  冒烟断言 `另有 1 条条目已停用` 出现在输出里——看不见就等于它被静默丢掉了。
- 版本那一环加了 `source` 判断：`commit` 对上但 `source` 不是 `image`（比如 `git` / `mtime`）
  说明这份镜像没有构建期身份，上线后既答不出跑的是哪一版，核对脚本也会直接拒认（退出 5）。

门禁钉法（`tests/test_docker.py`，+8 条）：三条静态（跑的是哪个脚本、按 tag 核版本、
那条停用条目在），以及 `TestSmokeDecidesLikeTheDeployCheck`——把 `docker` 换成假的、
面板换成一个**真 HTTP 的桩**，然后整跑那个冒烟脚本：全绿时退出 0；端口被别人占着、
路由 404（老镜像）、停用条目被丢掉、`source` 不是 image 这四种各自退出 1 并说清是哪一环。

## 六、这一轮真跑过的三件事

- 真镜像冒烟绿：`xirizhi/mihomo-pool:7b9c3aa6ef46…`（本机 build，`--build-arg GIT_SHA` 传了
  完整 sha）→ `镜像冒烟通过`，新那一步打出「每个端口条目都由本池在应答」。
- 同一个冒烟**能红**：把镜像里的 `mihomo_mgr.py` 换成一个「`listener_answer` 恒回 foreign」
  的版本挂进容器再跑 → 退出 1，信息里带着核对脚本自己的结论与原因，不是一句「不是全绿」。
- 门禁 `517/517`（master `7b9c3aa6ef46` 时是 509，这一轮 +8）、`ui-audit 52 pass`、
  `contrast 42/42`。新测试的变异验证 5 处各自红（吞掉退出码 / 不再核版本 / 不再查停用条目 /
  不再核 `source` / 整段 7.5 退回「能 connect 就算过」）。

## 七、没覆盖到的，别当成覆盖了

- **NAS 的部署动作本身**（把 `MPOOL_TAG` 改掉、`docker compose up -d`、autoloop 回执）在
  另一套仓库里，演练只覆盖「换镜像 + 既有卷」这一半；
- 演练用的是**副本**：真实上线时那两分钟里线上还在跑旧版、写自己的 `last_delays.json`，
  所以新版起来后会先看到一份稍旧的测速（这正是 `delays_age_s` 要报出来的东西），不算故障；
- 假服务占口的红路径是**手工**步骤（第四节），不要搬进 CI：`kill` 内核与自动看护抢时间的
  写法在不同的机器上会时红时绿。

## 记法

1. **「上线前该验什么」和「上线后怎么核」是同一件事的两半**：能核的那条命令（`listeners-watch.py`）
   就该是冒烟里跑的那条，否则冒烟自己长出一套更弱的判据，而它管的恰恰是要上线的那个东西。
2. **只验绿等于没验**：占口的红路径在真数据上走一遍，才知道 409、`foreign`、退出 1
   这些字眼真会出现在人眼前。
3. **别在管道里判退出码**：`… | tail -3; echo $?` 拿到的是 `tail` 的（本轮差点把退出 5 记成 0）。
