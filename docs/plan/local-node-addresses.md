# 「本地节点」页：地址离开面板之前，先问一句「这个口上有没有人在听」

这一族已经修了十几处，判据一直是同一句话：**把地址递出去之前，先问一句「那个口上到底是谁」**。

| 修之前 | 地址递给谁 | 判据 |
|---|---|---|
| `/api/v1/pick` 口上是别人的服务 | 程序 | 409，不递地址（#72） |
| 「连接信息」对话框 | 人（粘进客户端） | 地址前插一行 `# ⚠`（#69） |
| 条目表 / 分区表 / 重载 toast | 人（看表） | 状态徽标与副行（#46–#48、#53、#73） |
| API 页那段示例命令 | 程序（粘进终端/代码） | 先挑一条能跑通的（#86） |
| 镜像冒烟 | 上线核对 | 跑 `listeners-watch.py` 的退出码（#87） |
| **「本地节点」页 + 它导出的两份 yaml** | **用户的客户端** | **以前没问过** |

最后一行是同一族里最后一个还没人问的消费者，而且它一次递给三种人：

- 面板上「复制 vmess://」的两个按钮；
- `/local-node.yaml` 订阅（clash → 配置 → 新建 → URL，**下载一次用很久**）；
- `/local-merged.yaml` 合并订阅（把它塞进你机场的分组里）。

## 修之前的两句假话

**一、探不到公网 IP 时，占位符被当成地址递出去。**

```python
links["direct"] = vmess_link(name + "-直连IP", ip or "<服务器公网IP>", ...)
```

`public_ip()` 三个源全失败（很常见：这台机器直连 api.ipify.org 是 000）时 `ip == ""`，
于是复制出来的是 `vmess://…"add": "<服务器公网IP>"…`——**语法正确、永远连不上的节点**，
旁边就一个「复制」按钮，`snippets.clash` 里也写着 `server: <服务器公网IP>`。没有一句话
说「这不是个真地址」。

而且 `local_view()` 读的是 `PUBLIC_IP_CACHE["ip"]`（缓存原值），下载那份走的是
`public_ip()`（会真去探）——**同一个「本机公网 IP 是多少」在同一个页面上有两份实现**，
两份还能给出不同答案。

**二、CF 那个标着「推荐」，而镜像里根本没有 sing-box。**

`cf_domain()` 只要从 Host 头学到过 cf_base 就返回域名，不看 8443 上有没有 listener。
可是：

- `.dockerignore` 把 `bin` 排除了 → 镜像里没有 `bin/sing-box`；
- `ensure_singbox()` 见到二进制不存在只打一行 `sing-box not found, cf-ws node disabled` 就返回；
- 于是容器里那个 `MPOOL_CFWS_PORT`（默认 8443）**从来没有 listener**。

结果：部署在容器里的那份面板，CF 节点必然连不上，却排在第一位、标着「推荐」。

## 改成什么

1. **一条判据：`Pool.port_listening(port)`** —— 去 `127.0.0.1:<port>` 做一次 TCP 连接。
   这一族前面几处用的是 SOCKS5 握手（`listener_answer`），因为那里要分清「是本池」还是
   「是别人」；这里只回答「有没有」，连得上就够了。
   **不能用「进程对象在不在」当判据**：`ensure_singbox` 在二进制缺失时连进程都没有，
   而「进程对象存在」不等于「口上有人应答」——这一条这个仓库已经吃过十几次亏。
2. **`Pool.local_node_plan(public_ip, domain)` 是唯一判据**，返回每个节点的
   `available` / `server` / `reason`。`available` 为假时 `server` 是 `None`——
   **不许退回占位符**。面板只渲染这份 plan，不自己再判一次（`localNodeText` 只认
   `available`；「地址字符串在不在」不能当第二份判据，偏的那一侧永远是「把地址递出去」）。
3. **四种「没有 CF 节点」分开说**（合成一句「异常」等于没说）：
   - 域名还没学习到（用 IP 访问学不到，得用平台域名开一次面板）；
   - 没装 sing-box（镜像里就没有，附上端口号）；
   - sing-box 没在运行；
   - 进程在，但口连不上。
4. **两种「没有直连节点」也分开说**：还没探到本机公网 IP（`MPOOL_PUBLIC_IP` 可写死）/
   mihomo 内核没在应答。
5. **一个能连上的节点都没有时**：`/local-node.yaml` 回 **409**、不生成文件。
   和 `/api/v1/pick` 同一个道理——地址递出去就再也收不回来，而用户手里那份订阅不会
   自己变好。`configs/local-node.yaml` 也不写（写下去的是一份谁也用不了的订阅，还会被
   当成「上次还好好的」）。
6. **合并订阅例外**：本机节点给不出地址时**保留你机场的节点**（它们照样能用），
   但文件头必须写清少了哪个、为什么。文件一离开面板就没人再解释它。
7. **公网 IP 带上时刻**：`local_view` 回 `public_ip_ts` / `public_ip_age_s`，给不出就是
   `null`——绝不写 0（0 秒前 = 刚探的，那是把「不知道」写成「此刻的事实」）。
   页面写「IP: 1.2.3.4（2 分钟前探的）」或「IP: 没探到（公网 IP 探测失败）」。
8. **「复制」按钮跟着判据走**：不可用的节点，输入框里写 `（没有：<原因>）`、按钮
   `disabled`；一个可用节点都没有时，订阅地址与下载链接也一并停掉。

## 验收判据（门禁 535/535，+17）

| 用例 | 钉住的东西 |
|---|---|
| `tests/test_mgr.py::TestInject.test_local_node_yaml` | 两个口真起 listener → 两个节点都生成，文件头不报警 |
| `test_local_node_yaml_refuses_instead_of_handing_out_a_dead_address` | 两个口都没人听 → `LocalNodeUnavailable`，两种原因都在消息里 |
| `test_local_node_yaml_never_bakes_in_the_placeholder` | 探不到 IP → 文本里没有 `<服务器公网IP>`，写「还没探到本机公网 IP」 |
| `test_local_node_cf_reasons_are_distinct` | 域名没学到 / 没装 sing-box / 没起来，三种原因互不相同 |
| `test_local_node_direct_reason_says_the_core_is_down` | 直连不可用时说的是「内核没在应答」 |
| `test_merged_yaml_keeps_their_nodes_when_ours_are_dead` | 本机节点全灭时，机场节点照样在，文件头写「只生成了 0/2 个节点」 |
| `tests/test_api.py::TestLocalNodeView`（4 条） | 真跑 `local_view`：地址只在有 listener 时才有；`public_ip_age_s` 给不出就是 `null`；payload 里没有占位符 |
| `tests/test_api.py::TestLocalNodeYamlRoute`（2 条） | 真 HTTP：没人听 → 409 且**不写** `configs/local-node.yaml`；有人听 → 200 且「下载到的 == 存盘的」 |
| `tests/test_panel_js.py::TestLocalNodePageText`（6 条） | node 真跑面板函数：不可用不给地址、说清是哪个口、订阅停掉；**矛盾 payload**（`available=false` 但地址还在）下面板站 `available` 这一边 |

**变异验证 10 处各自红**（`mutate_localnode.py`，跑完即删）：CF 只看域名 / 直连只看 IP /
占位符回来 / 没人听也给文件 / 合并订阅把整份废掉 / 原因合成一句 / 年龄写成 0 /
面板拿地址在不在当判据 / 复制按钮不停 / 页面说明不写没生成哪个。

**工具教训（第二次踩）**：判红要 `subprocess.run(...).returncode`，不能接 `| tail`
——拿到的是 tail 的退出码；变异脚本每次跑前清 `__pycache__` 并带 `-B`。

## 已知局限

- `port_listening` 只证「有人在这个口上听」，证不出「听的是不是本池」：8443 上是
  sing-box（本机唯一会在那个口上听的东西），17990 是 mihomo 的 vmess listener。
  同机别的服务恰好占了这两个口时会被认成可用——与 `listener_answer` 的已知局限同一个取舍。
- 合并订阅里「你的机场节点」不由我们验证：那是别人给的东西，我们只保证自己加进去的
  那两条说真话。
