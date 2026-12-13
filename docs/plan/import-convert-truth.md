# 导入订阅「转换不了」：四种原因各说各的下一步

2026-12-13（item 114）。这一轮只改一件错报：`_convert_or_explain()` 以前把四种
「没转成」折成同一个 `None`，调用点于是对所有情况都说「去配 `MPOOL_SUBCONVERTER`」。
三种情况下那句话指向的下一个动作都是错的，而且 `service.log` 里一行都没有。

## 实测事实（master `b13b9ea` 之前）

用真 `server.py` 在这台机器上跑 `_convert_or_explain()`，三种输入都返回 `None`：

- `MPOOL_SUBCONVERTER` 未设置；
- 设成 `http://127.0.0.1:1`（端口关闭），先等满 `timeout=60` 秒；
- 真起一个桩转换器回 `200` + HTML 挑战页。

调用点拿到 `None` 后统一回 `400` + `_CONVERT_HINT`；那句话只对第一种情况成立。
`except` 里没有日志，`runtime/service.log` 查不到这次转换为什么失败。

## 四种原因

`_convert_or_explain()` 返回 `(content, convert)`：

- 转成：`content` 是 bytes，`convert` 为 `None`；
- 转不了：`content` 为 `None`，`convert` 是
  `{"attempted": true, "reason": ..., "detail": ...}`。

| reason | 触发条件 | 回执里说的下一步 | detail 例子 |
| --- | --- | --- | --- |
| `not_configured` | `MPOOL_SUBCONVERTER` 为空 | 配转换器地址，或换一个直出 Clash 的订阅地址 | `未设置 MPOOL_SUBCONVERTER` |
| `unreachable` | 请求抛异常：连接被拒 / 超时 / 4xx / 5xx | 检查转换器服务在不在、地址写得对不对 | `Connection refused`、`timed out after 60s`、`HTTP 500` |
| `bad_output` | 请求成功，但内容不是 Clash | 先确认订阅 URL 能直出 Clash，再看转换器日志 | `不是 Clash 配置（拿到 HTML）` |
| `too_big` | 转换结果超过 `MAX_IMPORT_BYTES`（10MB） | 换节点更少的订阅或分组 | `转换结果 N 字节，超过上限 10485760 字节` |

**只有 `not_configured` 的文案里出现 `MPOOL_SUBCONVERTER`。** item 114 的验收句是
「`unreachable` 时用户已经配过了，不许再让他配一下」；端到端用例
`TestImportUrlReceipts.test_unreachable_converter_does_not_say_configure_it` 直接
断言 `error` 里没有这个字样。任务书里 `unreachable` 的示例句中间带
`MPOOL_SUBCONVERTER=<地址>`，与同一条验收断言冲突，这里按验收断言和 item 正文
（「只有 not_configured 才能提 MPOOL_SUBCONVERTER」）执行，措辞改为「转换器地址」。

## 回执形态

`/api/v1/config/import_url`：

- 转换失败：`self._json(400, {"ok": false, "error": <那一句>, "convert": {...}})`；
  没有改 `_error()` 的既有 `{ok, error}` 契约，其它失败分支照旧走它。
- 成功（无论这次有没有真转换）：固定带 `"convert": null`。两种形态不混用：
  失败是 object，成功是 null。

## 日志

每次走到转换（成功或四种失败）都写一行：

```
[MM-DD HH:MM:SS] import convert: host=sub.example.com reason=unreachable elapsed_ms=3 ok=no detail=Connection refused
```

只写 `urllib.parse.urlsplit(url).hostname`，不写 path/query（订阅 token 常在 query 里）。
`detail` 会经过 `_scrub()`：如果异常文本里带出了整条订阅 URL（例如
`MPOOL_SUBCONVERTER` 写得不像 URL 时，urllib 的 `ValueError` 会把
`/sub?url=<编码后的订阅地址>` 带出来），原样与 URL 编码两种形态都会被替换成
`<订阅地址已隐藏>`。用例同时断言 `error`、`convert.detail`、日志里都没有那条 URL
与 token。

## 刷新也用同一个助手（追加发现）

同一份代码里还有第二处「没人转」：`Handler._refresh_sources()` 把拉到的原始字节
直接交给 `POOL.add_source()`，从不尝试 subconverter。实测（master `b13b9ea`）：

- `Pool.looks_like_clash(base64 订阅) = False`；
- `yaml.safe_load(base64 订阅)` 得到 `str` 而不是 dict；
- 于是 `add_source` 第一步就 `ConfigError: 配置根节点必须是映射`。

结果是一条 base64 订阅**导入能成功、刷新永远失败**，而且每条来源的错误都在说
YAML，实际是刷新这条路上没人转。修法与导入共用同一份实现：
`_refresh_sources()` 拉到内容后先 `looks_like_clash()`，不是 Clash 就调用
`_convert_or_explain()`；失败时这条来源回执用 `_convert_hint(convert)` 作为
`error`，不再把转换器错误说成 YAML 错误。每条来源回执都带 `convert`：

- 成功 / 拉取失败 / 原文件超 10MB：`"convert": null`；
- 转换失败：同导入的 `{attempted, reason, detail}` 对象。

`add_source()` 的校验语义没改：它拒非 Clash 是对的，转换是调用方的事。

## 不做什么

- 不改转换行为：仍然只把 URL 交给 subconverter，不自建转换逻辑。
- 不自动拉起 / 守护 subconverter（`start.sh` 的既有行为不动）。
- 不改容器打包与 compose 的 `MPOOL_SUBCONVERTER` 默认空值。
- 不加「没配转换器就拒绝启动」这类行为变更。
- 不动 `_authed` / 面板登录层（item 112 的地盘）；面板只加一条测试，断言
  `impUrl` 的 catch 仍显示服务端 `e.message`，不改面板代码。

## 测试

- `tests/test_import_convert.py`：五条单元（未配置 / 连接被拒 / 桩服务 500 /
  桩服务 200+HTML / 超上限）都是真 socket；超上限把 `server.MAX_IMPORT_BYTES`
  临时 patch 成 64 字节，避免生成 10MB 内容。另有一条「转换器地址写得不像 URL 时
  detail 不漏订阅 token」和一条成功日志用例。
- 四条端到端：真 `Handler` + `FakePool` + 随机端口，一条打「非 Clash 订阅 + 连不上
  的转换器」断言 400 / `convert.reason == "unreachable"` / `error` 不含
  `MPOOL_SUBCONVERTER`，一条打「非 Clash 订阅 + 真能转的桩」断言 200 /
  `convert: null` / `action` 正常；一条「base64 订阅 + 能转的桩」断言导入成功后
  **刷新也成功**（修前刷新会因 `配置根节点必须是映射` 变红），一条「刷新遇到连不上
  的转换器」断言每源 `error` 说「连不上」且不含 YAML 错与 `MPOOL_SUBCONVERTER`。
- `tests/test_panel_js.py::TestImportUrlToast`：断言 `impUrl` 的 catch 仍然显示
  `e.message`。
