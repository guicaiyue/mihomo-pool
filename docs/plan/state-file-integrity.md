# 状态文件读不出来 ≠ 没有状态（写盘也不该造得出半截文件）

前面十几轮修的都是「服务端说了一句不准的话」。这一轮的毛病在更下面一层：**服务端
根本不知道这件事发生过**——盘上那份状态读不出来，它当成「第一次跑」。

`runtime/` 与 `configs/` 下这几个 JSON 是这台机器上唯一的记录：

| 文件 | 里面是什么 | 读不出来时以前的行为 |
|---|---|---|
| `runtime/port_entries.json` | 所有端口条目（一个口一条 listener） | 当成 0 条：面板写「0」，下一次重载把 listener 全拆掉 |
| `runtime/local.json` | 本地节点的 uuid / path | **新生成一套并立刻覆盖**：客户端里粘好的地址全失效 |
| `runtime/settings.json` | 门限、分区开关、测速间隔 | 出厂值启动（分区开关、门限一起回默认） |
| `configs/sources.json` | 订阅来源索引 | 当成没有来源（`sources/` 下的文件还在，但要人工找回） |
| `runtime/disabled_nodes.json` | 禁用的节点 | 当成「都没禁用」，重新参与选路 |
| `runtime/ipq.json` | 出口 IP / 纯度缓存 | 当成空（下一轮全重探） |
| `runtime/last_delays.json` | 上一轮测速结果 | 当成没有（重启后得等首轮测速） |
| `runtime/secret` | 控制口密钥 | 空 → 生成新的（内核要跟着重建） |

读法一直长这样：

```python
except (OSError, ValueError):
    return []          # 或者 set() / {} / pass
```

## 坏文件是从哪来的：这个仓库自己造的

同一批文件一直是**直接写**的：

```python
with open(self.local_path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ...)
```

`docker compose up -d` 换镜像时是 SIGTERM，10 秒不够就 SIGKILL。写到一半被杀，盘上
留下的正是**半截 JSON**。于是「读的时候当成没有」和「写的时候造得出来」是同一个洞的
两端——只修读的那一端，下一次换镜像还会再犯。

## 改法

**一、读不出来 → 原文件整份挪到 `<name>.broken-<时间戳>`，并说出来。**

- 用 `os.replace` 挪，不 `unlink`：里面 90% 的内容本来是能手工救回来的；
- 挪不动（只读盘 / 权限）时 `kept_moved: false`，面板就说「原文件没能挪走，仍在原处，
  先手工备份它」——**不许替系统说「已另存为」**；
- 0 字节也算坏：它是「写到一半被 kill」的典型形状，不是「没有状态」。

`GET /api/v1/status` 多两个字段：

- `state_errors`：**这一次启动**读不出来的文件，每条 `reason` / `consequence`（丢了
  什么、代价是什么）/ `kept` / `kept_moved`；
- `state_history`：盘上留着的历次证据（`*.broken-*`，带 `age_text`）。前者重启就没了，
  后者不会——**证据不会因为重启消失，面板也就不该因为「这次没坏」当它没发生过**。

面板顶部一条横幅，纯文本逐条写「哪份文件 / 为什么 / 这次按空状态启动、代价是什么 /
证据在哪」；没有错误时整块不显示（`display:none`，不占位、不留空白红底）。

**二、写盘一律 `tmp + fsync + os.replace`。**

```python
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write(text); fh.flush(); os.fsync(fh.fileno())
os.replace(tmp, path)
# 目录项再 fsync 一次：否则断电时可能「rename 过但没落盘」
```

失败的那一次只毁 `.tmp`，盘上那份还是完整的。覆盖面不止上面那张表，还有
`runtime/config.yaml`、`configs/source.yaml`（内核在读的两份 yaml，半截 yaml 比没有更糟）。

## `secret` 为什么单独说

文件在但内容空时换新密钥是**必须**的（空密钥等于控制口不设防），但必须说出来——
否则「内核连不上控制口」会被当成内核挂了，重启还是同一个谜。

## `/health` 故意没接

容器健康检查回答的是「进程在不在」。一份读不出来的状态文件不该把容器翻成 unhealthy
触发重启（重启只会把 `local.json` 再换一套身份、把 `.broken-` 再挪一份）。要问状态
的事走 `/api/v1/status`，和 `/api/v1/listeners` 是同一个判断。

## 门禁

- `tests/test_mgr.py::TestBrokenStateFilesAreNotSilentlyEmpty`：半截的四个文件各自
  留证据、说清代价；空 secret；**干净安装与健康文件不许报警**（假阳性）；重启后新身份
  稳定、历史证据还在；六个 saver 各在「写不进去」时**上一份内容不变**；写盘真的经过
  `.tmp + replace`。
- `tests/test_panel_js.py::TestStateErrorBanner`：真跑 `index.html` 里的 `stateErrorLines`
  ——没坏文件不说话 / 一条错误说清四件事 / 挪不动不许说「已另存为」/ 历史证据不许冒充
  「这次坏了」/ 缺字段不许印出 `undefined`；另加一条接线断言（元素在页面上、`refresh()`
  真的调它、有错时真的显示）。
- 变异 **17 处各自红**。

## 实际验过的

真 `server.py`（真的 HTTP、真的 Pool）+ `runtime/` 里放两个半截文件：
`/api/v1/status` 回两条带 `consequence` 的错误，盘上留下两份 `.broken-<ts>`；再把这份
**真回执**喂给面板真在跑的 `stateErrorLines` → 横幅两行、点名文件、说清代价、没有
`undefined`。日志同时打两行 `state file unreadable: …`。
