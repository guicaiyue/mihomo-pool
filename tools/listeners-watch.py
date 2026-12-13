#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""listeners-watch — 问「每个端口上现在到底是谁在应答」，一次或一直看着。

为什么要有这个脚本
------------------
`GET /api/v1/listeners`（PR #55）是给**程序**的证据入口：面板看得见的每一处都会说
真话，`pick` / 「测通」也会先问一句，但只看健康状况的调用方（上线核对、监控、cron）
以前没有地方问——`status` 只报条目条数、`/health` 只报进程活没活，两者都答不出
「这三个口里有一个其实由别人的服务在应答」。

这条路由本身**故意现问现答、不做缓存、不定期探测**：缓存下来的证据只说明「上一轮
有人查过」，拿它报警就是用旧结论替此刻的状态背书。代价是服务器不知道「这个口是什么
时候变坏的」——那只能由**一直在看的那一方**记下来，也就是这个脚本。

所以这里有一条纪律：**只说自己看到的东西**。
  · 它不会写「这个口从 03:14 起就是别人的服务」，只会写「本次观察里，第一次看到它是
    别人的服务是 03:14」——没在跑的那段时间发生了什么，它不知道，也不许猜。
  · `unknown` / 没查到 / 内核不在，都不算「好」，也不算「坏」：各自有各自的出口，
    绝不折成绿灯。
  · 服务端的 `listeners` 只有**真去探过**的端口；条目还在、但这一轮**没生成** listener
    的（via 挂了、落点挂了、超出端口段、成员没了…）落在 `skipped` 里。看的人看到的必须
    是「条目还在，但这一轮没生成」，并带上原因——**那不是「条目没了」**，把它说成「不再
    是端口条目了」会让人去删掉一个其实还在的条目（这一类口答错的毛病，这个项目修了十几处）。

两种用法
--------
    # 1) 一次性核对（上线之后跑这条）：版本对不对 + 每个口是不是都由本池应答
    tools/listeners-watch.py --base-url http://192.168.1.4:8006 \\
        --token "$MPOOL_TOKEN" --expect-commit d4dff7a8e8f9

    # 2) 一直看着：只在状态变化时打一行，写进日志就是一条「什么时候变的」记录
    tools/listeners-watch.py --base-url http://192.168.1.4:8006 --interval 60

只用标准库：这个脚本要能在没装依赖的机器（NAS、CI、容器里）直接 `python3` 跑。
判据与 `/api/v1/listeners` 完全一致（同一个 SOCKS5 握手，服务器侧算好了送过来），
这里不重复实现探测。

退出码（给 cron / CI / 上线脚本判，不要解析人话）
------------------------------------------------
    0  全绿：所有条目都在跑，所有端口都是本池在应答
    1  确凿故障：有端口是别人的服务 / 没人听，或有条目压根没生成
    2  没查到：端口是 unknown 或预算用完没轮到——**不知道**，别读成健康
    3  问不到：连不上 / 鉴权失败 / 没有这条路由（老版本）/ 返回的不是那份 JSON
    4  内核不在：这一轮一个口都没问（服务器故意不探，否则每个口都会答「没人听」）
    5  版本对不上：`--expect-commit` 时线上自报的构建版本不是这一版（或问不出来）

一直看着时（`--interval`）这套码还有一条规矩：**这段观察里确认过故障，最后就退出 1**，
不会被后面几轮「又好了」盖过去——看的那几分钟里端口确实被别人占着，那就是看到了。
按 Ctrl-C 停下不算发现故障（退出 0）。

问端口那条请求的网络超时**至少**是 `--budget` 再加 3 秒（`--timeout` 给得更小也按这个算）：
服务器要扫满预算才回话，拿默认 10 秒的超时去问 10 秒预算，请求会被自己掐断，而它读起来
是「连不上」——一个凭空的故障。内核真的不应答时这条请求照样会超时，只是不会比预算更早。
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

OK = "ok"            # 这个口上是本池内核的 mixed listener 在应答
FOREIGN = "foreign"  # 有人在听，但不是我们的监听器（别人的服务占着）
NONE_STATE = "none"  # 根本没人听：这条 listener 没建成
UNKNOWN = "unknown"  # 判不了（连上不回话 / 超时），不据此报警
# 条目还在、但这一轮没生成 listener（via/落点挂了、超出端口段、成员没了…）。服务端的
# `listeners` 里根本没有它——它在 `skipped` 里。这不是第五种「口」的状态，是「口不在」，
# 但**也不等于条目被删了**，所以它要有自己的说法。
SKIPPED = "skipped"

LABELS = {
    OK: "本池在应答",
    FOREIGN: "别人的服务在应答",
    NONE_STATE: "没人听",
    UNKNOWN: "没问清（unknown 或没轮上：不是健康）",
    SKIPPED: "条目还在，但这一轮没生成 listener",
}

# 一条口是坏的（或者压根没生成）：看的人要在这几行里认出「故障」。
BAD_STATES = (FOREIGN, NONE_STATE, SKIPPED)

EXIT_OK = 0
EXIT_PROBLEM = 1
EXIT_UNCHECKED = 2
EXIT_UNREACHABLE = 3
EXIT_CORE_DOWN = 4
EXIT_VERSION = 5

# 服务器认识的状态就这四种。**不认识的一律当 unknown**：以后服务端要是加了第五种状态，
# 这个脚本宁可说「判不了」，也不能把它折成绿灯（一个把未知读成正常的面板，比没有面板坏）。
KNOWN_STATES = (OK, FOREIGN, NONE_STATE, UNKNOWN)

# skip 的 kind 里只有「已停用」是正常的：条目被主人关掉，端口本来就不该在。
# 其余几种（超出端口段、via 挂了、落点挂了、其他原因没生成）都是「条目在、口不在」。
SKIP_KINDS_OK = ("disabled",)

DEFAULT_BASE = "http://127.0.0.1:8006"
DEFAULT_BUDGET_S = 5.0
DEFAULT_TIMEOUT_S = 10.0
# 服务器要扫满 `budget` 秒才回话（`listeners_view` 现问现答）。请求超时必须比它长，
# 否则「服务器正在扫」会被读成「连不上」——一个凭空的故障，正好是监控最不该说的话。
LISTEN_SWEEP_GRACE_S = 3.0

# urllib 的默认 opener 会读这些变量（大小写都算）。导出着代理去核对时，请求可能先发给
# 代理——连 127.0.0.1 / 内网地址也可能被接走，代理回的 502 或登录页看起来就像面板坏了。
PROXY_ENV_VARS = ("http_proxy", "https_proxy", "all_proxy")


def proxy_note(environ=None):
    """环境里设了代理变量时，给「问不到」补一句人话；没有就返回空串。

    只影响措辞，不参与判定、不改退出码：它回答的是「这个失败有没有可能是代理接走的」，
    好让人知道该去查代理还是查面板。
    """
    env = os.environ if environ is None else environ
    entries = []
    for name in sorted(env):
        value = str(env.get(name) or "").strip()
        if value and name.lower() in PROXY_ENV_VARS:
            entries.append("%s=%s" % (name, value))
    if not entries:
        return ""
    return ("（这可能是代理：环境里的 %s 会被 urllib 当成出口，连本地/内网地址也可能先"
            "发给它，它回的 502 / 登录页看起来就是目标在报错。要直连就给目标设 "
            "no_proxy，例如 no_proxy=127.0.0.1,localhost,192.168.0.0/16；"
            "或者临时 unset 掉这些变量再跑）" % "、".join(entries))


class WatchError(Exception):
    """问不到——连不上、鉴权失败、没有这条路由，或者回来的不是预期的那份 JSON。"""


def stamp(ts=None):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts if ts is not None else time.time()))


def _dur(seconds):
    seconds = int(max(0, round(seconds)))
    if seconds < 60:
        return "%d 秒" % seconds
    if seconds < 3600:
        return "%d 分 %d 秒" % (seconds // 60, seconds % 60)
    return "%d 小时 %d 分" % (seconds // 3600, seconds % 3600 // 60)


def _url(base, path):
    base = str(base or "").strip().rstrip("/")
    if not base:
        raise WatchError("没有地址：用 --base-url 或环境变量 MPOOL_URL 给一个，"
                         "例如 http://192.168.1.4:8006")
    if "://" not in base:
        base = "http://" + base
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WatchError("看不懂的地址 %r：要形如 http://host:port" % base)
    return base + path


def _get(base, path, token, timeout):
    """GET 一个 JSON。所有「问不到」都折成 WatchError，别让调用方去猜异常类型。"""
    url = _url(base, path)
    proxy_hint = proxy_note()
    req = urllib.request.Request(url, method="GET")
    if token:
        # 与面板/脚本一致：Bearer 优先（X-Token 也认，但这里只发一种，少一个歧义）。
        req.add_header("Authorization", "Bearer %s" % token)
    req.add_header("Accept", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001 - 读错误体失败不该盖住真正的错误
            pass
        if exc.code in (401, 403):
            raise WatchError("%s 鉴权失败（HTTP %d）：--token 或 MPOOL_TOKEN 给错了？%s"
                             % (path, exc.code, proxy_hint)) from None
        if exc.code == 404:
            raise WatchError("%s 不存在（HTTP 404）：%s这一版还没有这条路由（PR #55 之后才有），"
                             "或者地址指到了别的服务上%s%s"
                             % (path,
                                "线上跑的是老版本，",
                                "：%s" % body[:200] if body else "",
                                proxy_hint)) from None
        raise WatchError("%s 回 HTTP %d%s" % (path, exc.code,
                                             "：%s" % body[:200] if body else "")
                         + proxy_hint) from None
    except urllib.error.URLError as exc:
        raise WatchError("连不上 %s：%s%s"
                         % (url, getattr(exc, "reason", exc), proxy_hint)) from None
    except OSError as exc:
        raise WatchError("连不上 %s：%s%s" % (url, exc, proxy_hint)) from None
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise WatchError("%s 返回的不是 JSON（%d 字节）：地址是不是指到了面板以外的服务上？"
                         % (path, len(raw))) from None
    if not isinstance(data, dict):
        raise WatchError("%s 返回的 JSON 不是一个对象" % path)
    if data.get("ok") is False:
        raise WatchError("%s 报错：%s" % (path, data.get("error") or "没说原因"))
    return data, status


def fetch_listeners(base, token, budget, timeout):
    """问一次 `/api/v1/listeners`，并把「这份 JSON 是不是那个形状」当场判掉。

    形状不对就当问不到（exit 3）：一个字段读错的监控脚本比没有监控更坏——它会把
    「不知道」渲染成「一切正常」。
    """
    query = ""
    if budget:
        query = "?budget=%s" % urllib.parse.quote("%g" % float(budget), safe="")
    data, _ = _get(base, "/api/v1/listeners" + query, token, timeout)
    if not isinstance(data.get("listeners"), list):
        raise WatchError("/api/v1/listeners 少了 listeners 列表：这不是这一版的返回"
                         "（老版本会 404，形状不同大概是代理/别的服务在应答）")
    if "core_up" not in data:
        raise WatchError("/api/v1/listeners 少了 core_up：没法判断这一轮到底问了没有")
    for field in ("skipped", "problems", "unchecked"):
        if not isinstance(data.get(field, []), list):
            raise WatchError("/api/v1/listeners 的 %s 不是列表：形状不对就别猜，"
                             "读错一个字段的监控比没有监控更坏" % field)
    # item 138 之后服务端还会自报 `listener_ok`（确认口数）与 `listener_unknown`
    # （判不了的口）。老服务端没有这两个键——那是正常情况，照旧跑；但**给了就必须是
    # 那个形状**：一个把 `null` 读成 0、或者把字符串读成数字的监控，比没有监控更坏。
    if "listener_ok" in data:
        ok = data["listener_ok"]
        if ok is not None and (isinstance(ok, bool) or not isinstance(ok, int)):
            raise WatchError("/api/v1/listeners 的 listener_ok 既不是整数也不是 null：%r"
                             "——形状不对就别猜" % (ok,))
    if "listener_unknown" in data:
        unknown = data["listener_unknown"]
        if not isinstance(unknown, list):
            raise WatchError("/api/v1/listeners 的 listener_unknown 不是列表：%r"
                             "——形状不对就别猜" % (unknown,))
        for port in unknown:
            if isinstance(port, bool) or not str(port).strip().isdigit():
                raise WatchError("/api/v1/listeners 的 listener_unknown 里有不是端口号的项："
                                 "%r" % (port,))
    for item in data["listeners"]:
        if not isinstance(item, dict) or not str(item.get("port") or "").strip().isdigit():
            raise WatchError("/api/v1/listeners 里有一条没有 port：%r" % (item,))
        if "state" not in item:
            raise WatchError("/api/v1/listeners 的端口 %s 没带 state" % item.get("port"))
    return data


def fetch_version(base, token, timeout):
    """读 `status.panel_version`：线上跑的是哪一版（镜像自报，PR #50 之后才有）。"""
    data, _ = _get(base, "/api/v1/status", token, timeout)
    status = data.get("status")
    if not isinstance(status, dict):
        raise WatchError("/api/v1/status 少了 status 对象")
    version = status.get("panel_version") or {}
    return {
        "commit": str(version.get("commit") or ""),
        "source": str(version.get("source") or ""),
        "dirty": version.get("dirty"),
    }


def ok_mismatch(folded):
    """服务端自报的「确认口数」与这个脚本重算的数对不上时，说出差在哪。

    服务端的 `listener_ok` 只数 `state == ok` 的口；脚本是拿 `listeners` 逐口自己数的。
    两边该相等。不相等只有两种可能：回执里有一个口被算错了（最常见的是把 `unknown`
    ——连上不回话、判不了——也算成「本池在应答」），或者这份回执在中途被人改过。
    判据仍以脚本自己算的为准（见 `fold`），但**不许沉默**：看的人要能知道两个数各是
    多少、差在哪个口上，否则「两边不一致」就会被谁也没说而糊过去。
    """
    server = folded.get("server_ok")
    mine = folded.get("ok_ports") or []
    if server is None or not folded.get("core_up"):
        # 老服务端没这个字段 / 内核不在时服务端给 null：那都不是「0 个确认」，
        # 没有可对账的数，照旧不报警。
        return None
    if server == len(mine):
        return None
    parts = ["核对不一致：服务端自报确认口数 %d，脚本按 listeners 逐口重算是 %d"
             % (server, len(mine))]
    if server > len(mine):
        suspects = [(p, s) for p, s in sorted(folded["states"].items()) if s != OK]
        if suspects:
            parts.append("服务端多算的 %d 个只可能是脚本没判成 ok 的口：%s"
                         % (server - len(mine),
                            "、".join("%d（%s）" % (p, LABELS.get(s, s))
                                     for p, s in suspects)))
    else:
        parts.append("脚本判为确认的口：%s"
                     % ("、".join(str(p) for p in mine) or "无"))
    parts.append("两个数各是多少以上面两句为准，别拿服务端的数替脚本的判据")
    return "；".join(parts) + "。"


def fold(payload):
    """把 `/api/v1/listeners` 折成「这台机器现在能说的全部真话」。

    `problems` / `unchecked` **自己从 listeners 列表重算**，不直接信回执里那两个
    现成数组：它们是服务器顺手算的，而这个脚本的职责就是独立判一次——两边不一致时
    宁可自己算错，也不要跟着别人的口径走。

    服务端自报的 `listener_ok`（item 138）同样**只当对账用**：脚本的确认口数是自己
    从 `listeners` 数出来的（`ok_ports`），不拿服务端那个数去下结论；两边对不上时由
    `ok_mismatch` 说清差在哪，好让人知道该看哪几个口。老服务端没这个字段就当没有
    可对账的数（`server_ok` 是 `None`），不报警。
    """
    states = {}
    notes = {}
    for item in payload.get("listeners") or []:
        port = int(item.get("port") or 0)
        state = item.get("state")
        if state not in KNOWN_STATES:
            state = UNKNOWN
        states[port] = state
        notes[port] = str(item.get("note") or "")
    problems = [{"port": p, "state": s, "note": notes.get(p, "")}
                for p, s in sorted(states.items()) if s in (FOREIGN, NONE_STATE)]
    unchecked = [p for p, s in sorted(states.items()) if s in (UNKNOWN, None, "")]
    ok_ports = [p for p, s in sorted(states.items()) if s == OK]
    # 服务端的 `listener_ok`：**只收整数**。`null`（内核不在时）与缺字段（老服务端）
    # 都是「没有可对账的数」，绝不能折成 0——那会把「没判」读成「一个都不对」。
    server_ok = payload.get("listener_ok")
    if isinstance(server_ok, bool) or not isinstance(server_ok, int):
        server_ok = None
    skipped = []
    for item in payload.get("skipped") or []:
        kind = str(item.get("kind") or "")
        if kind in SKIP_KINDS_OK:
            continue
        skipped.append({"port": int(item.get("port") or 0),
                        "kind": kind or "not_generated",
                        "reason": str(item.get("reason") or "")})
    skipped.sort(key=lambda x: x["port"])
    disabled = sum(1 for item in payload.get("skipped") or []
                   if str(item.get("kind") or "") in SKIP_KINDS_OK)
    folded = {
        "states": states,
        "problems": problems,
        "unchecked": unchecked,
        "ok_ports": ok_ports,
        "server_ok": server_ok,
        "skipped": skipped,
        "disabled": disabled,
        "core_up": bool(payload.get("core_up")),
        "range": payload.get("range") or {},
        "budget_s": payload.get("budget_s"),
        "checked_at": payload.get("checked_at"),
    }
    folded["ok_mismatch"] = ok_mismatch(folded)
    return folded


def merge_view(states, skipped=()):
    """把「这一轮问到的端口」和「这一轮没生成的条目」并成一张表。

    服务端的 ``listeners`` 里只有**真去探过**的端口。条目还在、但这一轮没生成 listener
    的（via 挂了、落点挂了、超出端口段、成员没了…）落在 ``skipped`` 里——它以前在监控
    眼里等于「消失」，被说成「不再是端口条目了」。那句话是假的：条目还在，坏的是它生成
    不出 listener 这件事；而且原因（``kind`` / ``reason``）跟着丢了，看的人只能自己去猜。

    所以这里把它们摆回同一张表：值是多出来的 ``SKIPPED``（「口不在」），备注带上原因。
    真去探过的端口以探到的为准——一个口不可能同时「在应答」和「没生成」。
    """
    merged = dict(states or {})
    notes = {}
    for item in skipped or ():
        port = int(item.get("port") or 0)
        if port in merged:
            continue
        merged[port] = SKIPPED
        notes[port] = "%s：%s" % (str(item.get("kind") or "not_generated"),
                                 str(item.get("reason") or "没说原因"))
    return merged, notes


def _commit_matches(own, want):
    """线上自报的提交与期望的是不是同一个。空 = 问不出来（不许当通过）。"""
    own = str(own or "").strip().lower()
    want = str(want or "").strip().lower()
    if not own or not want:
        return False
    # 镜像里写的是 12 位短 sha（PR #50），命令行里常给 40 位：比前缀就够。
    n = min(len(own), len(want))
    return own[:n] == want[:n] and n >= 7


def verdict(folded, expect_commit=None, version=None):
    """判一次，返回 (退出码, 结论一句话)。顺序是有讲究的，见下面每个分支的注释。"""
    if expect_commit:
        if not version or not version.get("commit"):
            return (EXIT_VERSION,
                    "问不出版本：线上 %s 没有自报构建版本（%s）——这本身就说明线上这一版"
                    "还没有 PR #50，别拿它当「刚上线的那一版」"
                    % ("status.panel_version", (version or {}).get("source") or "source 空"))
        if version.get("source") != "image":
            return (EXIT_VERSION,
                    "问不出版本：panel_version 的 source 是 %r 而不是 image——"
                    "这不是镜像自报的值，不能用来认版本"
                    % (version.get("source") or ""))
        if not _commit_matches(version.get("commit"), expect_commit):
            return (EXIT_VERSION,
                    "线上不是这一版：线上自报 %s，期望 %s"
                    % (version.get("commit"), str(expect_commit)[:12]))
    # 内核不在的时候服务器一条口都没探（探了每个口都会答「没人听」，读起来就是
    # 「每条 listener 都坏了」）。所以先把它单独说出来：这时端口那几行不代表任何东西。
    if not folded["core_up"]:
        return (EXIT_CORE_DOWN,
                "内核不在：这一轮一个口都没问（%d 个条目在册）。先看 status.core_alive / "
                "/health 与 runtime/mihomo.log，别把「没问」读成「端口都好」"
                % len(folded["states"]))
    if folded["problems"] or folded["skipped"]:
        bits = []
        if folded["problems"]:
            bits.append("%d 个端口不是本池在应答" % len(folded["problems"]))
        if folded["skipped"]:
            bits.append("%d 条条目没生成" % len(folded["skipped"]))
        return EXIT_PROBLEM, "确凿故障：" + "、".join(bits)
    if folded["unchecked"]:
        return (EXIT_UNCHECKED,
                "没查完：%d 个口是 unknown 或没轮上（预算 %ss）——这是「不知道」，不是健康；"
                "把 --budget 调大再问一次" % (len(folded["unchecked"]), folded["budget_s"]))
    total = len(folded["states"])
    if not total:
        # 「0/0 个端口都由本池在应答」是句废话：一个口都没有，既没有证据也没有故障。
        # 退出码仍是 0（这确实不是故障），但结论不许冒充「每个口都在」那份证据。
        return (EXIT_OK,
                "没有端口条目可查（0 个口）：这不是故障，但也不是「每个口都由本池在应答」"
                "那份证据——如果本该有几个口，去看条目的 enabled 与端口段")
    return EXIT_OK, "全绿：%d/%d 个端口都由本池在应答" % (total, total)


class Tracker:
    """把连续的观察折成「状态变化」，并记住每一段是从哪一刻开始的。

    `unknown` / 没查到**不进证据**：判不了既不能宣布坏，也不能宣布好，所以它不覆盖
    上一次判定的状态。这样「ok → unknown → foreign」仍然是一次 ok → foreign 的变化，
    而内核重建 listener 时那几秒不会变成一串假的变化记录。

    「这一轮没生成 listener」的条目（`skipped`）**进证据**，而且是一条故障：那是一个
    本该在的口不在。但它和「条目被删/停用」是两件事——服务端把前者放在 `skipped` 里、
    后者直接进 `disabled`（fold 已经滤掉了）。说错这一句，看的人就会去删一个还在的条目。
    """

    def __init__(self):
        self.state = {}   # port -> 上一次判定的状态（ok / foreign / none / skipped）
        self.since = {}   # port -> 那个状态第一次被看到的时刻
        self.ever = set()  # 见过的端口：用来发现「条目没了/新增了」
        self.notes = {}   # port -> 这一轮「没生成」的原因（kind：reason）
        self.view = {}    # 这一轮并起来的表（问到的 + 没生成的）

    def observe(self, states, now, skipped=()):
        """返回这一轮**新出现**的变化（人话，一行一条）。第一轮只建基线，不说话。"""
        lines = []
        self.view, self.notes = merge_view(states, skipped)
        baseline = not self.state and not self.ever
        for port in sorted(self.view):
            state = self.view[port]
            self.ever.add(port)
            if state in (UNKNOWN, None, ""):
                continue
            prev = self.state.get(port)
            if prev == state:
                continue
            prev_since = self.since.get(port)
            self.state[port] = state
            self.since[port] = now
            if prev is None:
                if state in BAD_STATES and not baseline:
                    # 新出现的坏口（不是第一轮）：说清「第一次看到就是坏的」，不猜起点。
                    lines.append("端口 %d：第一次看到就是「%s」%s（之前这个口没在观察里出现过）"
                                 % (port, LABELS[state], self._why(port)))
                continue
            if state in BAD_STATES:
                lines.append("端口 %d：%s → %s%s（上一段「%s」从 %s 起、持续 %s）"
                             % (port, LABELS.get(prev, prev), LABELS[state], self._why(port),
                                LABELS.get(prev, prev), stamp(prev_since),
                                _dur(now - (prev_since or now))))
            elif prev == SKIPPED:
                # 没生成 → 又能生成了：这一段的说法和「故障恢复」不同，别混着说。
                lines.append("端口 %d：条目回来了，%s（这段没生成是从 %s 起、持续 %s）"
                             % (port, LABELS[state], stamp(prev_since),
                                _dur(now - (prev_since or now))))
            else:
                lines.append("端口 %d：%s → %s（故障是从 %s 起，持续 %s）"
                             % (port, LABELS.get(prev, prev), LABELS[state],
                                stamp(prev_since), _dur(now - (prev_since or now))))
        return lines

    def _why(self, port):
        note = self.notes.get(port) or ""
        return "（%s）" % note if note else ""

    def gone(self, states=None):
        """这一轮**连条目都没有了**的端口：说一次，然后忘掉。

        「条目还在、只是没生成 listener」不在这里——它在 `observe` 里（值 `SKIPPED`）。
        这两件事以前被合并成一句「不再是端口条目了」，而那句话对后一种是假的。
        """
        view = self.view if states is None else states
        lines = []
        for port in sorted(set(self.state) - set(view)):
            lines.append("端口 %d：条目没了（这一轮连条目都没有它）" % port)
            self.state.pop(port, None)
            self.since.pop(port, None)
        return lines


def render(folded, base, version=None, expect_commit=None, code=None, conclusion=""):
    """人手看的那几行。`--once` 打全，`--interval` 每轮只说变化。"""
    lines = []
    rng = folded.get("range") or {}
    head = "[%s] %s" % (stamp(), base)
    if rng:
        head += "  端口段 %s-%s（%s）" % (rng.get("first"), rng.get("last"),
                                          rng.get("source") or "?")
    lines.append(head)
    if expect_commit:
        lines.append("  " + _version_line(version, expect_commit))
    counts = {s: 0 for s in (OK, FOREIGN, NONE_STATE, UNKNOWN)}
    for state in folded["states"].values():
        counts[state if state in counts else UNKNOWN] += 1
    lines.append("  端口 %d 个：本池在应答 %d · 别人的服务 %d · 没人听 %d · 没问清 %d"
                 "（预算 %ss）" % (len(folded["states"]), counts[OK], counts[FOREIGN],
                                   counts[NONE_STATE], counts[UNKNOWN], folded["budget_s"]))
    # 服务端也自报了「确认口数」（item 138）：两边不一致就摆出来，别让看的人以为
    # 上面那行是服务端说的、或者以为服务端说的才对。脚本的判据仍是自己重算的那个。
    if folded.get("ok_mismatch"):
        lines.append("  " + folded["ok_mismatch"])
    if not folded["core_up"]:
        lines.append("  内核不在：一条口都没探——下面的「端口」行不代表健康与否")
    # 每个口一行，好的也写出来：核对要的正是「这 3 个口都在、都由本池应答」这份证据，
    # 只列坏的那些，全绿时就只剩一句结论，没人能拿它复核。
    notes = {item["port"]: item["note"] for item in folded["problems"]}
    for port, state in sorted(folded["states"].items()):
        label = LABELS.get(state) or "没问清（这一轮没轮上：不是健康）"
        note = notes.get(port) or ""
        lines.append("  端口 %d：%s%s" % (port, label, "（%s）" % note if note else ""))
    for item in folded["skipped"]:
        lines.append("  条目 %d 没生成（%s）：%s"
                     % (item["port"], item["kind"], item["reason"] or "没说原因"))
    if folded["disabled"]:
        lines.append("  另有 %d 条条目已停用（停用的口本来就不该在）" % folded["disabled"])
    if code is not None:
        lines.append("  结论：%s → 退出码 %d" % (conclusion, code))
    return "\n".join(lines)


def _version_line(version, expect_commit):
    own = (version or {}).get("commit") or ""
    src = (version or {}).get("source") or "?"
    return "版本：%s（%s）  期望：%s  %s" % (
        own or "问不出来", src, str(expect_commit)[:12],
        "✓" if _commit_matches(own, expect_commit) and src == "image" else "✗")


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="listeners-watch.py",
        description="问「每个端口上现在到底是谁在应答」：一次核对，或者一直看着并把变化写进日志。",
        epilog="退出码 0 全绿 / 1 确凿故障 / 2 没查到 / 3 问不到 / 4 内核不在 / 5 版本对不上",
    )
    parser.add_argument("--base-url", default=os.environ.get("MPOOL_URL") or DEFAULT_BASE,
                        help="面板地址，默认取 MPOOL_URL 或 %s" % DEFAULT_BASE)
    parser.add_argument("--token", default=os.environ.get("MPOOL_TOKEN") or "",
                        help="面板 token（MPOOL_TOKEN）。服务端没设 token 时不用给")
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_S,
                        help="这一轮探测总共给多少秒（服务端夹在 0.5-10s），默认 %g" % DEFAULT_BUDGET_S)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S,
                        help="单个 HTTP 请求的超时秒数，默认 %g。问端口那条会自动放到至少 "
                             "budget+%g 秒：服务器要扫满预算才回话，用更短的去问只会"
                             "把自己的请求掐断、读成「连不上」" % (DEFAULT_TIMEOUT_S,
                                                                  LISTEN_SWEEP_GRACE_S))
    parser.add_argument("--expect-commit", default=None,
                        help="期望线上是这一版（提交 sha，前 12 位即可）：先读 status.panel_version 比对")
    parser.add_argument("--interval", type=float, default=0.0,
                        help="每隔多少秒问一次；不给就是一次性核对")
    parser.add_argument("--polls", type=int, default=0,
                        help="最多问几轮（0 = 一直问，配合 --interval）；给 1 等于一次性")
    parser.add_argument("--verbose", action="store_true",
                        help="每一轮都打完整摘要（默认只在状态变化时说话）")
    args = parser.parse_args(argv)

    watch = args.interval and args.interval > 0 and args.polls != 1
    # 问端口那条请求：服务器要扫满 `budget` 秒才回话，所以它的网络超时不许比预算短。
    # 以前 `--budget 10`（服务端允许的上限）配默认 10 秒超时，会在服务器正扫的时候被自己
    # 掐断，打印「问不到：连不上 … timed out」——端口全好的机器被报成一个假故障。
    sweep_timeout = max(float(args.timeout), float(args.budget or 0) + LISTEN_SWEEP_GRACE_S)
    tracker = Tracker()
    polls = 0
    last_code = EXIT_OK
    saw_problem = False
    while True:
        polls += 1
        version = None
        try:
            if args.expect_commit:
                # 版本先问：它便宜，而且「线上到底是哪一版」常常正是端口那条问不到的原因
                # （PR #55 之前的镜像既没有 /listeners，也没有自报版本）。
                version = fetch_version(args.base_url, args.token, args.timeout)
            payload = fetch_listeners(args.base_url, args.token, args.budget, sweep_timeout)
            folded = fold(payload)
            code, conclusion = verdict(folded, args.expect_commit, version)
        except WatchError as exc:
            # 看的人自己出错（连不上 / 鉴权 / 老版本没有这条路由）不算「端口有故障」：
            # 一次性模式下直接失败退出，一直看着的模式下打一行继续——监控不该因为
            # 宿主重启那两分钟就停工。
            if version is not None:
                # 端口问不到时也别把版本这一半的答案吞掉：两句话合起来才是「为什么」。
                print("[%s] %s" % (stamp(), _version_line(version, args.expect_commit)),
                      flush=True)
            print("[%s] 问不到：%s" % (stamp(), exc), flush=True)
            if not watch:
                return EXIT_UNREACHABLE
            last_code = EXIT_UNREACHABLE
            if args.polls and polls >= args.polls:
                return EXIT_PROBLEM if saw_problem else last_code
            time.sleep(max(0.05, args.interval))
            continue

        if watch:
            # skipped 也要进 Tracker：条目还在、只是这一轮没生成 listener，那不是「条目没了」。
            changes = tracker.observe(folded["states"], time.time(), folded["skipped"])
            changes += tracker.gone()
            if polls == 1:
                # 基线：这次观察从此刻开始，之前的「什么时候变的」它不知道，也就别说。
                print(render(folded, args.base_url, version, args.expect_commit),
                      flush=True)
            elif changes:
                for line in changes:
                    print("[%s] %s" % (stamp(), line), flush=True)
            if args.verbose and polls > 1:
                print(render(folded, args.base_url, version, args.expect_commit),
                      flush=True)
            last_code = code
            saw_problem = saw_problem or code == EXIT_PROBLEM
        else:
            print(render(folded, args.base_url, version, args.expect_commit,
                         code, conclusion), flush=True)
            return code

        if args.polls and polls >= args.polls:
            # 一次有限的观察（--polls）：这段里确认过故障就报故障，别用「最后一眼是好的」
            # 把它盖过去——看的那几分钟里端口确实被别人占着，那就是看到了。
            return EXIT_PROBLEM if saw_problem else last_code
        time.sleep(max(0.05, args.interval))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        # 自己按 Ctrl-C 停下的，不算「发现了故障」。
        print("[%s] 停了" % stamp(), flush=True)
        sys.exit(EXIT_OK)
