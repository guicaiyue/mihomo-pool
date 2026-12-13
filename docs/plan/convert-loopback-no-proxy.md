# 本机转换器不走环境代理（门禁也不再吃 shell 的代理变量）

2026-12-13（item 121）。导出 `http_proxy` 之后，整套门禁多一条与代码无关的红：
`tests.test_import_convert.TestConvertOrExplain.test_connection_refused` 期望
`Connection refused`，拿到的是 `HTTP 502`。这一轮把两半都修掉：生产行为（本机
转换地址不读代理）和门禁 hermetic（用例自己决定进程环境）。

## 实测事实（master `f42b6ed` = 本轮起手的 `74f23c8`）

```
$ export http_proxy=http://127.0.0.1:7897 https_proxy=http://127.0.0.1:7897
$ .venv/bin/python -m unittest tests.test_import_convert
FAIL: test_connection_refused
AssertionError: 'Connection refused' not found in 'HTTP 502'
Ran 12 tests, FAILED (failures=1)

$ env -u http_proxy -u https_proxy -u all_proxy .venv/bin/python tests/run_all.py
mihomo-pool tests: 699/699 passed          # 0 skipped，exit 0
```

（导出代理跑整套时也照样只红这一条，与卡片上「四跑四红」一致。）

机制：`_convert_or_explain()` 用 `urllib.request.urlopen(...)`，默认 opener 读
`http_proxy`，于是「连本地 127.0.0.1 上一个刚关掉的端口」被发给本机 Clash（7897），
拿回 `HTTP 502`；`unreachable` 的 detail 就从 `Connection refused` 变成 `HTTP 502`。
item 110 只清了 `tests/test_listeners_watch.py` 起子进程时的环境，没管**测试进程
自己**（`tests/test_import_convert.py` 是 item 114 新加的，直接调 `server.py`）。

## 顺手挖出来的第二个坑：urllib 的默认 opener 是进程级单例

`urllib.request.urlopen()` 第一次被调用时按**当时**的环境建好 opener 并缓存进
`urllib.request._opener`，之后再改环境变量不生效。实测：新加的「远端转换器仍走
代理」用例设完 `http_proxy` 跑一次之后，后面的 `TestImportUrlReceipts` 四条全变成
`Connection refused`——请求发给了上一条用例已经关掉的假代理。所以用例侧除了清环境，
还必须作废这个缓存（`tests/test_import_convert.py::forget_default_opener`）。
生产代码不受影响：进程环境在生命周期内不变，缓存里的 opener 与首读一致。

## 方案

`server.py`：

- `_converter_is_local(base)`：用 `urllib.parse.urlsplit(base).hostname` 取主机，判断
  `localhost` 或 `ipaddress.ip_address(host).is_loopback`（覆盖 `127.0.0.0/8` 与
  `::1`）。带凭据与路径的形态 `http://user:pass@127.0.0.1:25500/sub?...` 只看得到
  `127.0.0.1`；`127.0.0.1.example.test` 这种域名不算本机；解析不了（`not-a-url`）
  按远端处理，让原来的 `ValueError` 照旧冒出来。
- `_open_converter(req, timeout)`：本机 → `_LOCAL_CONVERT_OPENER`
  （`build_opener(ProxyHandler({}))`，构造在 import 期，**不读任何代理变量**）；
  远端 → `urllib.request.urlopen`，即照旧走环境代理（转换器可能在墙外）。
- `_convert_or_explain()` 里那一处 `urlopen` 换成 `_open_converter()`，其余一行没动：
  四种 reason（`not_configured` / `unreachable` / `bad_output` / `too_big`）、
  `_clean_detail` / `_scrub`、那行 `import convert: host=... reason=... elapsed_ms=...`
  日志都没改。

## 门禁 hermetic（用例侧）

`tests/test_import_convert.py`：

- `EnvCase.use_env(proxy=None)`：把本进程的代理变量换成用例要的样子（默认全清）、
  同时作废 opener 缓存；用例结束时 LIFO 复原（先还环境、再作废缓存）。
- `ConvertCase` / `TestImportUrlReceipts` 的 `setUp` 都先 `self.use_env()`：这组用例
  里的服务全在 `127.0.0.1`，不该被开发者 shell 的代理改写。删变量而不是设
  `no_proxy`，理由同 item 110（`no_proxy` 只覆盖它列出的地址，漏一个就重新被骗）。

## 新判据（父提交上必须红）

1. `TestEnvProxyRouting.test_loopback_converter_does_not_use_env_proxy`：真起两个桩——
   转换器桩（回 Clash 配置）与假代理桩（记录请求）；`http_proxy` 指向假代理桩。
   断言**假代理一条请求都没收到**、转换成功。父提交上实测红：

   ```
   AssertionError: Lists differ: [] != ['http://127.0.0.1:34719/sub?target=clash&url=https%3A%2F%2Fsub.example.test%2Fpath%3Ftoken%3DSECRET-TOKEN']
   ```

   （请求带着绝对 URL 被交给了代理，正是线上那条 `HTTP 502` 的来路。）
2. `TestEnvProxyRouting.test_remote_converter_still_uses_env_proxy`：转换器地址用
   `http://subconverter.invalid:25500`（永不解析），代理桩回 Clash 配置；断言转换
   成功且代理桩恰好收到一条 `target=clash` 请求。**父提交上就是绿的**——钉住「别
   一刀切不读代理」。
3. `test_loopback_addresses_are_recognized`：`127.0.0.1` / `127.0.0.2` /
   `localhost` / `LOCALHOST.` / `[::1]` / 带 `user:pass@` 的形态都算本机；
   `subconverter.example.test` / `10.0.0.1` / `127.0.0.1.example.test` / 空 /
   `not-a-url` 都不算。

变异（把 `_converter_is_local` 的 loopback 判定去掉）实测红两条：
`test_loopback_converter_does_not_use_env_proxy` 与 `test_loopback_addresses_are_recognized`
（`Ran 15 tests, FAILED (failures=2)`）。

## 不做什么

- 不改 item 110 的 `hermetic_env`（`tests/test_listeners_watch.py`），不改
  `/api/v1/listeners` 与监听核对脚本。
- 不动 `tests/portpool.py` / `tests/run_all.py`（item 119 在改），不动
  `deploy/docker-smoke.sh`（item 118 已合），不碰 `mihomo_mgr.py` 的
  `source_meta` / ipq 两条线（item 117 / 115 在跑）。
- 不改 `MPOOL_SUBCONVERTER` 的语义与「没配就不转换」的边界；回执四种原因与日志
  行为不变。
- 不改订阅 URL 的抓取（`_fetch` 那几处）——那只该走环境代理。

## todo

- [x] 量基线：不导出代理 699/699（0 skipped）；导出代理单跑 `test_import_convert` 红一条
- [x] `server.py`：`_converter_is_local` + `_open_converter`，`_convert_or_explain` 换用
- [x] 新用例三条：本机不走代理（父提交红）、远端仍走代理（父提交绿）、地址识别
- [x] 用例侧 hermetic：`EnvCase.use_env`（清环境 + 作废 opener 缓存）
- [x] 变异自测：去掉 loopback 判定 → 红
- [x] 两套环境跑完整门禁 + `node tools/ui-audit.mjs && node tools/contrast-check.mjs`
- [x] 导出代理下直接单跑 `python -m unittest tests.test_import_convert`（不经 run_all）
- [x] 文档同步（README 一条 + 本文件）
