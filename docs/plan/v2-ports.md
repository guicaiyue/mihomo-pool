# v2 端口模型（item 21+22）

> 分支 `v2/ports`（从 master f8da587 切出）。只推 origin，不碰 upstream。
> 设计依据 `docs/v2-redesign.md` §1/§3/§5/§7。

## 基线（动手前实测，2026-12-11）

- 门禁：`154/154 passed`；ui-audit `52 pass / 0 warn / 0 fail`；contrast `42/42`。
- 运行态：301 节点，32 个逐节点端口（17901-17932），7890/7891/7892 三个共享出口；
  本地 7893 / 17990，探测 7894，CF 8443。
- 实测可用的三个不同出口（用于交付验收）：
  - `TH-Bangkok-h-471533-xxmu` → 82.47.153.33
  - `US-Los Angeles-81993519-xeks` → 138.199.35.198
  - `JP-Tokyo-h-623111625-xgrr` → 156.231.116.252
- 内核实测（v1.19.33，`bin/mihomo -t` + 起监听实打）：
  - `listeners[].proxy` 绑组会**绕过规则**，所以 specify 的 listener 不能写 proxy；
  - `IN-USER,<用户名>,<节点>` 全局生效，`IN-PORT,<端口>,<组>` 可用作该端口的兜底；
  - `load-balance + consistent-hashing + hash-key: in-user` 通过；
  - `dialer-proxy` 通过；`relay` 组不可用（v1.19.33 已移除）。

## 方案

一个端口 = 一条 listener；端口只能落在 `configs/ports.conf` 的 `range`（默认 20000-20999）。
条目录在 `runtime/port_entries.json`，重载/重启沿用。

| mode | 生成 |
|---|---|
| random | `load-balance` 组（round-robin）+ listener `proxy: POOL-<n>` |
| sticky | `load-balance`（consistent-hashing + hash-key in-user）+ listener `users` 账号表 + `proxy` |
| specify | listener 不写 proxy，每个成员一个用户名；全局 rules 最前插 `IN-USER,<用户>,<节点>`，再插 `IN-PORT,<端口>,POOL-<n>` 兜底 |
| chain | 复制 `members[0]` 的代理字段成 `POOL-<n>-CHAIN`，加 `dialer-proxy: <via>`；listener `proxy` 到 `POOL-<n>` select 组 |

退场：`HUB-FIXED/ROTATE/ASSIGN`、`HUB-*` 三个端口、逐节点端口、`port_pins`、
`port_assignments.json`、`rot_INT` 轮换线程、`/api/v1/fixed|rotate|hub-exits|hub-node|ports/bind`。
保留：`HUB-IN-PROBE`、7893、17990、CF 隧道（三个桥接口随 hub 端口退场，保留主 CF 口）。

## todo

- [ ] 1. 端口范围：`configs/ports.conf` 解析（默认 20000-20999），越界 409，报错带范围。
- [ ] 2. 端口条目存储：`runtime/port_entries.json` 读写、增改删启停、重启沿用。
- [ ] 3. 配置生成：四种 mode 的组/listener/users/规则/chain 代理；删逐节点端口与 HUB 组；成员剔禁用、空成员跳过并记原因。
- [ ] 4. API：`GET /api/v1/portentries`、`save/remove/toggle`；`pick` 换语义（port/key/user/password）；删 fixed/rotate/hub-exits/hub-node/ports/bind。
- [ ] 5. 面板：概览端口条目表；新「端口」页（列表 + 新建/编辑 + 凭据 + 停用/删除）；去三张出口卡、立即轮换、逐节点端口/钉端口/设为固定；设置页去轮换间隔与端口数量；API/本地节点页文案。
- [ ] 6. 测试迁移：把 7890/7891/7892、hub_exits、set_fixed、rotate_now、listener_port、ports/bind 的覆盖点改成端口条目语义；新增范围/越界 409、持久化、四 mode 片段、pick 稳定、生成配置过 `mihomo -t`。
- [ ] 7. 门禁三条全绿（数量以当轮输出为准），`bin/mihomo -t` 对生成的 runtime/config.yaml 通过。
- [ ] 8. 起服务实测：random 一条挂 3 节点连打 3 个不同出口 IP；specify 不同用户名打对应节点；chain 出口为落点节点 IP；`ss -tln` 里 7890/7891/7892 与 17901.. 消失。
- [ ] 9. 文档对齐（README 端口拓扑/API/设置、design 进度），工作区清场，提交推 origin。

## 验收判据

- 三条门禁 exit 0；用例数/检查项数/对比度组数以当轮输出为准。
- `bin/mihomo -t` 对生成配置 `test is successful`。
- 实测三条 curl 的数字贴进回执；做不到的写「未验」。
