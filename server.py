#!/usr/bin/env python3
"""mihomo-pool management API + panel."""
import datetime
import ipaddress
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mihomo_mgr as mgr_mod  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV = {}


def load_env():
    """.env 文件 + 真实环境变量。

    文件先读、环境变量后覆盖：这样 docker run -e MPOOL_TOKEN=... 能直接用，
    不必再往容器里挂一个 .env；本地跑仍然靠 .env。
    """
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                ENV[key.strip()] = val.strip().strip('"').strip("'")
    for key, val in os.environ.items():
        if key.startswith("MPOOL_"):
            ENV[key] = val


load_env()

HOST = "0.0.0.0"
PORT = int(ENV.get("MPOOL_PORT") or "8006")
TOKEN = ENV.get("MPOOL_TOKEN") or ""
CONTROLLER = ENV.get("MPOOL_CONTROLLER") or "127.0.0.1:9095"
PORT_RANGE = (ENV.get("MPOOL_PORT_RANGE") or "").strip()
BIN = os.path.join(ROOT, ENV.get("MPOOL_BIN") or "bin/mihomo")
MAX_IMPORT_BYTES = 10 * 1024 * 1024


# `.env.example` 里的公开示例值（大小写不敏感）：仓库是公开的，照抄它上线
# 等于把 token 写在了任何人都能看到的地方。
EXAMPLE_TOKENS = ("changeme",)


def auth_state(token=None):
    """面板鉴权的结论：在「说清楚」这一侧，不改 _authed 的强制行为。

    required：服务端要不要 token（就是「token 非空」）。
    weak：鉴权等于没有——没设 token（谁来都放行），或用的正是 `.env.example`
          里的公开示例值（谁读过仓库都能登录）。
    reason：人话，说清后果；weak 为假时是一句中性说明，面板不据此报警。

    `/api/v1/status` 与 `/api/v1/auth` 都读这一处，别在路由里各判一遍——
    同一条判据写两份，迟早一份说「弱」另一份说「不弱」。
    """
    raw = TOKEN if token is None else str(token or "")
    if not raw:
        return {"required": False, "weak": True,
                "reason": "服务端没有设置 MPOOL_TOKEN：同网段内任何人都能打开面板，"
                          "改端口条目、改设置、重载配置、导入订阅。"}
    if raw.strip().lower() in EXAMPLE_TOKENS:
        return {"required": True, "weak": True,
                "reason": "还在用 .env.example 里的公开示例 token：它写死在公开仓库里，"
                          "任何知道这个仓库的人都能登录，等于没有 token。"}
    return {"required": True, "weak": False,
            "reason": "已设置 MPOOL_TOKEN：面板与 API 需要 token。"}


# 订阅站常挂 WAF：不带 Clash UA 会拿到 403 或 HTML 挑战页（实测这个订阅就是）。
FETCH_HEADERS = {
    "User-Agent": "clash.meta/mihomo-pool",
    "Accept": "*/*",
}
# 可选：内容不是 Clash 配置时交给 subconverter 转换（base64 订阅、分享链接等）。
SUBCONVERTER = (ENV.get("MPOOL_SUBCONVERTER") or "").rstrip("/")
CONVERT_TIMEOUT = 60
# 四种失败原因各有各的下一步；只有 not_configured 才该让用户去配 MPOOL_SUBCONVERTER。
# 每条都按「一行、给 3.2 秒 toast 看」写，别拼多段。
_CONVERT_HINT = (
    "这份内容不是 Clash 配置（可能是 base64 订阅、分享链接或 HTML 挑战页）。"
    "配 MPOOL_SUBCONVERTER=<地址> 后会自动转换；未配置时请换一个直出 Clash 的订阅地址。")
_CONVERT_HINTS = {
    "unreachable": (
        "已配置的 subconverter 连不上（%s）：检查转换器地址指向的服务在不在、"
        "地址写得对不对。"),
    "bad_output": (
        "subconverter 回了 200，但内容不是 Clash 配置（可能是订阅站返回的 HTML 挑战页，"
        "或转换器自己报错）：先确认订阅 URL 能直出 Clash，再看转换器日志。"),
    "too_big": "subconverter 转出来的配置超过 10MB：换一个节点更少的订阅或分组。",
}


# 转换器常和面板同机（README 里就是 `MPOOL_SUBCONVERTER=http://127.0.0.1:25500`）。
# 对 loopback 地址发请求时不能再读 `http_proxy`：开发者导出了代理的话，默认 opener
# 会把「连本地一个关着的口」发给代理，拿回 `HTTP 502`，把真实原因（本机服务没起来
# = `Connection refused`）盖掉。远端转换器照旧走环境代理——它可能在墙外。
_LOCAL_CONVERT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _converter_is_local(base):
    """`MPOOL_SUBCONVERTER` 指向的是不是本机（127.0.0.0/8、`localhost`、`::1`）。

    用 `urlsplit().hostname` 而不是字符串包含：`http://user:pass@127.0.0.1:25500/sub?x=1`
    里带凭据与路径，主机只看 `127.0.0.1`；`127.0.0.1.example.test` 这种域名也不能被
    当成 loopback。解析不了（比如写得不像 URL）就按远端处理，让原来的错误照旧冒出来。
    """
    try:
        host = urllib.parse.urlsplit(base).hostname
    except ValueError:
        return False
    text = (host or "").strip().lower()
    if text.endswith("."):
        text = text[:-1]
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _open_converter(req, timeout):
    """按转换器地址挑 opener：本机地址不读环境代理，远端照旧走。"""
    if _converter_is_local(SUBCONVERTER):
        return _LOCAL_CONVERT_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _clean_detail(text):
    """把异常文本压成一行、限长：它要进 toast/日志，不能带换行也不能无限长。"""
    return " ".join(str(text or "").split())[:160]


def _scrub(text, url):
    """把订阅地址（含 token）从人读文本里抹掉，原样与 URL 编码两种形态都抹。

    真实错误文本一般只有 `Connection refused` / `HTTP 500`，但构造请求 URL 失败时
    urllib 的异常会把整条 `.../sub?url=<订阅地址>` 带出来——那不是给用户和日志看的东西。
    """
    out = str(text or "")
    if not url:
        return out
    for variant in (url, urllib.parse.quote(url, safe=""), urllib.parse.quote(url)):
        if variant and variant in out:
            out = out.replace(variant, "<订阅地址已隐藏>")
    return out


def _output_kind(data):
    """转换器回来的那坨东西粗略是什么——只用于把 bad_output 说得具体。"""
    head = (data or b"")[:512].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
        return "HTML"
    if head.startswith(b"<"):
        return "HTML/XML"
    if not head:
        return "空内容"
    return "非 Clash 文本"


def _convert_hint(convert):
    """把结构化失败原因翻成一句「下一步该看哪里」。"""
    reason = (convert or {}).get("reason") or ""
    detail = _clean_detail((convert or {}).get("detail") or "")
    if reason == "not_configured":
        return _CONVERT_HINT
    template = _CONVERT_HINTS.get(reason)
    if template is None:
        return "转换失败（%s）：检查 subconverter 服务与订阅地址，再看这一轮日志。" % detail
    if "%s" in template:
        return template % detail
    return template


def query_flag(value, default=True):
    """解析查询串里的开关：0/false/off/no 为关，缺省或无法识别时用默认值。"""
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("0", "false", "off", "no"):
        return False
    if text in ("1", "true", "on", "yes"):
        return True
    return default


def _convert_or_explain(data, url):
    """不是 Clash 配置时把原始 URL 交给 subconverter 转。

    返回 ``(content, convert)``：转成时 ``content`` 是字节、``convert`` 为 None；
    转不了时 ``content`` 为 None、``convert`` 是结构化原因（reason/detail）。四种
    reason 对应四种不同的下一步，调用点别再把它们折回一句话。

    ``data`` 是刚从订阅地址拉回来的原始内容；转换走的是「让 subconverter 自己去拉
    URL」，所以这里用不到它，保留参数只为不动这个函数的既有签名。
    """
    started = time.monotonic()
    host = urllib.parse.urlsplit(url).hostname or "?"

    def done(reason, detail="", content=None):
        elapsed_ms = int(round((time.monotonic() - started) * 1000))
        ok = reason == "ok"
        detail = _clean_detail(_scrub(detail, url))
        # 目标主机 + 原因 + 耗时 + 成功与否：一行够定位，且不含订阅 token。
        log("import convert: host=%s reason=%s elapsed_ms=%d ok=%s detail=%s"
            % (host, reason, elapsed_ms, "yes" if ok else "no", detail))
        if ok:
            return content, None
        return None, {"attempted": True, "reason": reason, "detail": detail}

    if not SUBCONVERTER:
        return done("not_configured", "未设置 MPOOL_SUBCONVERTER")
    try:
        query = urllib.parse.urlencode({"target": "clash", "url": url})
        req = urllib.request.Request(
            "%s/sub?%s" % (SUBCONVERTER, query), headers=FETCH_HEADERS)
        with _open_converter(req, CONVERT_TIMEOUT) as resp:
            out = resp.read(MAX_IMPORT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        # 4xx/5xx 一律算「转换器这条路不通」；不要把响应体当配置往下走。
        return done("unreachable", "HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            return done("unreachable", "timed out after %ss" % CONVERT_TIMEOUT)
        return done("unreachable", str(reason))
    except TimeoutError:
        return done("unreachable", "timed out after %ss" % CONVERT_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - 其他失败也要给可读原因
        return done("unreachable", "%s: %s" % (type(exc).__name__, exc))
    if len(out) > MAX_IMPORT_BYTES:
        return done("too_big", "转换结果 %d 字节，超过上限 %d 字节"
                    % (len(out), MAX_IMPORT_BYTES))
    if not mgr_mod.Pool.looks_like_clash(out):
        return done("bad_output", "不是 Clash 配置（拿到 %s）" % _output_kind(out))
    return done("ok", content=out)


def _fetch_source_for_pool(url):
    """Pool 刷新来源时的拉取+转换（手动与 cron 共用；不含第三次网络实现）。"""
    try:
        req = urllib.request.Request(url, headers=FETCH_HEADERS)
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read(MAX_IMPORT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise mgr_mod.SourceFetchError(
            "订阅拉取失败：HTTP %s（%s）" % (exc.code, _scrub(url, url))) from None
    except Exception as exc:  # noqa: BLE001 - 网络错误一律给可读原因
        raise mgr_mod.SourceFetchError(
            "订阅拉取失败：%s" % _scrub(str(exc), url)) from None
    if len(data) > MAX_IMPORT_BYTES:
        raise mgr_mod.SourceFetchError("配置超过 10MB")
    if not mgr_mod.Pool.looks_like_clash(data):
        data, convert = _convert_or_explain(data, url)
        if convert is not None:
            raise mgr_mod.SourceFetchError(_convert_hint(convert),
                                           convert=convert)
        if not mgr_mod.Pool.looks_like_clash(data):
            raise mgr_mod.SourceFetchError("这份内容不是 Clash 配置")
    return {"data": data, "convert": None}


def panel_version():
    """Identify the panel build, not the mihomo core.

    The header already shows the mihomo *core* version (``mihomo v1.19.33``),
    which is identical across unrelated panel builds — two different panel
    checkouts looked "the same version" while serving different HTML. Report
    the git short sha plus its commit date so a deployment is identifiable at
    a glance. A source tarball without ``.git`` has no sha; fall back to the
    file mtime, and say the tree's cleanliness is *unknown* instead of
    reporting ``dirty: false`` — without git there is no evidence either way.

    容器里跑的面板没有 ``.git``（镜像只拷源码），所以「线上跑的是哪一版」只能靠
    构建期塞进来的 ``MPOOL_BUILD_COMMIT``（``Dockerfile`` 把 CI 的 ``GIT_SHA``
    build-arg 写成这个环境变量）：那是**镜像构建时**的提交号，比 mtime 准，
    也让部署能把「我拉的是哪个 sha」和「现在跑的是哪个 sha」对上。
    """
    build = (os.environ.get("MPOOL_BUILD_COMMIT") or ENV.get("MPOOL_BUILD_COMMIT") or "").strip()
    if build:
        # 镜像里的代码不会「改到一半」：拿到构建 sha 就说明跑的就是那一版编译产物。
        return {"commit": build[:12], "date": "", "source": "image", "dirty": False}
    try:
        # 12 位而不是 git 默认的 7 位：部署回执、镜像 tag 都用前 12 位，
        # 两边长度不一致时「对一下版本」全靠人眼数位。
        sha = subprocess.check_output(
            ["git", "-C", ROOT, "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL, timeout=5,
        ).decode("utf-8", "replace").strip()
        when = subprocess.check_output(
            ["git", "-C", ROOT, "log", "-1", "--format=%ci"],
            stderr=subprocess.DEVNULL, timeout=5,
        ).decode("utf-8", "replace").strip()
        # A dirty tree means the served files are not exactly this commit — the
        # exact "same sha, different content" trap. Mark it instead of hiding it.
        try:
            dirty = bool(subprocess.check_output(
                ["git", "-C", ROOT, "status", "--porcelain"],
                stderr=subprocess.DEVNULL, timeout=5,
            ).strip())
        except (OSError, subprocess.SubprocessError):
            dirty = False
        if sha:
            return {"commit": sha + ("+dirty" if dirty else ""),
                    "date": when[:16], "source": "git", "dirty": dirty}
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        when = datetime.datetime.fromtimestamp(
            os.path.getmtime(os.path.join(ROOT, "index.html"))
        ).strftime("%Y-%m-%d %H:%M")
    except OSError:
        when = ""
    # dirty 未知就是 None：没有 .git 时写 false 等于替一棵没查过的树担保。
    return {"commit": "", "date": when, "source": "mtime", "dirty": None}


PANEL_VERSION = panel_version()


def log(msg):
    print("[%s] %s" % (datetime.datetime.now().strftime("%m-%d %H:%M:%S"), msg), flush=True)


POOL = mgr_mod.Pool(
    root=ROOT,
    bin_path=BIN,
    controller_addr=CONTROLLER,
    log=log,
    mixed_port=int(ENV.get("MPOOL_LOCAL_PORT") or "7893"),
    vless_port=int(ENV.get("MPOOL_LOCAL_VLESS_PORT") or "17990"),
    cfws_port=int(ENV.get("MPOOL_CFWS_PORT") or "8443"),
    ipq_port=int(ENV.get("MPOOL_IPQ_PORT") or "7894"),
    port_range=PORT_RANGE or None,
    # configs/history 的上限（item 98）：默认 50 份 / 不限字节，见 .env.example。
    history_max_files=ENV.get("MPOOL_HISTORY_MAX_FILES"),
    history_max_bytes=ENV.get("MPOOL_HISTORY_MAX_BYTES"),
)
POOL.source_fetcher = _fetch_source_for_pool


def _pool_import_and_reload(data, name, **kwargs):
    """导入一个来源并 reload；真实 Pool 走整体事务，失败回到导入前状态。"""
    fn = getattr(POOL, "add_source_and_reload", None)
    if callable(fn):
        return fn(data, name, **kwargs)
    snap_fn = getattr(POOL, "_source_txn_snapshot", None)
    restore_fn = getattr(POOL, "_source_txn_restore", None)
    snap = snap_fn() if callable(snap_fn) else None
    res = POOL.add_source(data, name, **kwargs)
    try:
        reload_res = POOL.reload()
    except Exception:
        if snap is not None and callable(restore_fn):
            restore_fn(snap, reload_old=True)
        raise
    return res, reload_res


PUBLIC_IP_CACHE = {"ip": "", "ts": 0.0}


# 公网地址探测：api.ipify.org 在本机长期连不上（http/https 都是 000），
# 一条路失败就换个源；实在探测不到时允许 .env 直接写死 MPOOL_PUBLIC_IP。
PUBLIC_IP_SOURCES = (
    ("https://api.ipify.org", "text"),
    ("https://ifconfig.me/ip", "text"),
    ("https://ipinfo.io/ip", "text"),
)


def public_ip():
    now = time.time()
    fixed = (ENV.get("MPOOL_PUBLIC_IP") or "").strip()
    if fixed:
        return fixed
    if PUBLIC_IP_CACHE["ip"] and now - PUBLIC_IP_CACHE["ts"] < 600:
        return PUBLIC_IP_CACHE["ip"]
    errors = []
    for url, _kind in PUBLIC_IP_SOURCES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mihomo-pool"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                ip = resp.read().decode("utf-8", "replace").strip()
            if ip and mgr_mod.looks_like_ip(ip):
                PUBLIC_IP_CACHE.update(ip=ip, ts=now)
                return ip
            errors.append("%s -> %r" % (url, ip[:40]))
        except Exception as exc:  # noqa: BLE001 - 每个源都试，失败换下一个
            errors.append("%s -> %r" % (url, exc))
    log("public_ip detect failed: %s" % "; ".join(errors))
    return PUBLIC_IP_CACHE["ip"]


def public_ip_info():
    """缓存里那个公网 IP 是多少、是哪一刻探到的。

    给不出就是 None——**不许退回 0**（0 秒前 = 刚探的，那是把「不知道」写成
    「此刻的事实」）。这一页会把地址递出去，所以「哪个 IP」和「这 IP 是哪一刻的」
    必须一起给：探测源失败时缓存是空的，而 ``<服务器公网IP>`` 这种占位符以前就被
    原样写进 vmess 链接，旁边还配一个「复制」。
    """
    ip = str(PUBLIC_IP_CACHE.get("ip") or "").strip()
    ts = PUBLIC_IP_CACHE.get("ts") or 0.0
    if not ip:
        return {"ip": "", "ts": None, "age_s": None}
    return {"ip": ip, "ts": float(ts), "age_s": int(max(0, time.time() - ts))}


def origin_url(headers):
    host = (headers.get("Host") or "").strip()
    if not host:
        return "http://127.0.0.1:%d" % PORT
    proto = (headers.get("X-Forwarded-Proto") or "").strip()
    if not proto:
        hostname = urllib.parse.urlsplit("//" + host).hostname or ""
        proto = "http" if (hostname in ("127.0.0.1", "localhost") or hostname.replace(".", "").isdigit()) else "https"
    return "%s://%s" % (proto, host)


def save_local_node_file(text=None):
    """把订阅写一份到 ``configs/local-node.yaml``（给了 text 就写它，别重算）。

    一个能连上的节点都没有时**不写**（``LocalNodeUnavailable``）：写下去的是一份
    谁也用不了的订阅，而磁盘上那份会被当成「上次还好好的」拿出去。重算还会让
    「下载到的」和「存盘的」各自探一次口，两份内容可以不一样。
    """
    if text is None:
        try:
            text = POOL.local_node_yaml(public_ip(), POOL.cf_domain())
        except mgr_mod.LocalNodeUnavailable as exc:
            log("local-node.yaml 不生成：%s" % exc)
            return None
    try:
        path = os.path.join(ROOT, "configs", "local-node.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path
    except Exception as exc:
        log("save local-node.yaml failed: %r" % exc)
        return None


def vmess_link(name, add, port, uuid, net="tcp", host="", path="", tls=""):
    import base64
    cfg = {
        "v": "2", "ps": name, "add": add, "port": str(port), "id": uuid,
        "aid": "0", "net": net, "type": "none", "host": host, "path": path,
        "tls": tls, "sni": host or "", "scy": "auto",
    }
    return "vmess://" + base64.b64encode(json.dumps(cfg, ensure_ascii=False).encode("utf-8")).decode("ascii")


def local_view(headers):
    """「本地节点」页要的每一句话：这个地址是什么、以及现在有没有人在听。

    这一页把地址递给三种消费者——面板上可复制的 vmess 链接、`/local-node.yaml`
    订阅、`/local-merged.yaml` 合并订阅。三处以前都只回答「地址长什么样」，不回答
    「有没有人在听」：公网 IP 探不到时链接里就是 `add: <服务器公网IP>`，CF 那个还
    标着「推荐」，而镜像里根本没装 sing-box。地址离开面板就再没有机会解释自己。
    """
    loc = POOL.local
    info = public_ip_info()
    ip = info["ip"]
    origin = origin_url(headers)
    domain = POOL.cf_domain()
    plan = POOL.local_node_plan(ip, domain)
    by_kind = {n["kind"]: n for n in plan}
    name = POOL.node_display_name(ip)
    links = {}
    if by_kind["cf"]["available"]:
        links["cf"] = vmess_link(name + "-CF", domain, 443, loc["uuid"],
                                 net="ws", host=domain, path=loc["path"], tls="tls")
    if by_kind["direct"]["available"]:
        links["direct"] = vmess_link(name + "-直连IP", ip, loc["vless_port"], loc["uuid"])
    snippet_lines = []
    if by_kind["cf"]["available"]:
        snippet_lines.append(
            "- name: \"%s-CF(推荐)\"\n  type: vmess\n  server: %s\n  port: 443\n  uuid: %s\n  alterId: 0\n  cipher: auto\n  udp: true\n  network: ws\n  tls: true\n  servername: %s\n  client-fingerprint: chrome\n  ws-opts:\n    path: %s" % (name, domain, loc["uuid"], domain, loc["path"])
        )
    if by_kind["direct"]["available"]:
        snippet_lines.append(
            "- name: \"%s-直连IP\"\n  type: vmess\n  server: %s\n  port: %s\n  uuid: %s\n  alterId: 0\n  cipher: auto\n  udp: true" % (name, ip, loc["vless_port"], loc["uuid"])
        )
    return {
        "mixed_port": loc["mixed_port"],
        "vless_port": loc["vless_port"],
        "cfws_port": loc["cfws_port"],
        "uuid": loc["uuid"],
        "node_name": POOL.settings.get("node_name", ""),
        "public_ip": ip,
        # 这个 IP 是哪一刻探到的：给不出就是 None，绝不写 0（0 秒前 = 刚探的）。
        "public_ip_ts": info["ts"],
        "public_ip_age_s": info["age_s"],
        "domain": domain,
        "subscription_url": "%s/local-node.yaml" % origin,
        "vmess_urls": links,
        "snippets": {"clash": "\n".join(snippet_lines)},
        "nodes": plan,
        "note": "CF=经平台域名 WebSocket（公网端口未放行时用它）；直连IP=需平台放行原始端口。出口都是本机 DIRECT。",
    }


def announce_host(headers):
    host = (headers.get("Host") or "").strip()
    hostname = urllib.parse.urlsplit("//" + host).hostname if host else ""
    return hostname or "127.0.0.1"


class Handler(BaseHTTPRequestHandler):
    server_version = "mihomo-pool/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, obj)

    def _error(self, code, msg):
        self._json(code, {"ok": False, "error": str(msg)})

    # 面板自带的静态资源（自托管字体）。只认 static/ 下这几个扩展名，
    # 防止把任意路径读出去；字体走长缓存，换版本时改文件名即可。
    STATIC_TYPES = {
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
    }

    def _static(self, path):
        rel = urllib.parse.unquote(path[len("/static/"):])
        root = os.path.join(ROOT, "static")
        # realpath 而不是 abspath：abspath 只做字符串规范化，
        # static/ 里放一个指向 /etc/passwd 的符号链接就能读出去（实测过）。
        full = os.path.realpath(os.path.join(root, rel))
        root_real = os.path.realpath(root)
        if full != root_real and not full.startswith(root_real + os.sep):
            return self._error(404, "not found")
        ext = os.path.splitext(full)[1].lower()
        ctype = self.STATIC_TYPES.get(ext)
        if not ctype or not os.path.isfile(full):
            return self._error(404, "not found")
        with open(full, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # 字体是版本化的二进制，长缓存；CSS/JS 跟着仓库改，必须每次回源，
        # 否则二开时改了样式、浏览器还捧着三天前的旧文件（真踩过）。
        if ext in (".woff2", ".woff"):
            self.send_header("Cache-Control", "public, max-age=604800")
        else:
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return None

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_IMPORT_BYTES:
            raise ValueError("body 过大")
        return self.rfile.read(length)

    def _json_body(self):
        raw = self._body()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise ValueError("JSON 解析失败") from None
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _authed(self, query):
        if not TOKEN:
            return True
        header = self.headers.get("Authorization") or ""
        if header.startswith("Bearer ") and header[7:].strip() == TOKEN:
            return True
        if (self.headers.get("X-Token") or "").strip() == TOKEN:
            return True
        if (query.get("token") or [""])[0] == TOKEN:
            return True
        return False

    def _query(self):
        parsed = urllib.parse.urlsplit(self.path)
        try:
            query_text = parsed.query.encode("iso-8859-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            query_text = parsed.query
        return parsed.path, urllib.parse.parse_qs(query_text, keep_blank_values=True)

    def _learn(self):
        try:
            POOL.learn_cf_base(self.headers.get("Host") or "")
        except Exception:
            pass

    def do_GET(self):
        try:
            self._learn()
            path, query = self._query()
            if path == "/" or path == "/index.html":
                with open(os.path.join(ROOT, "index.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path == "/local-node.yaml":
                try:
                    text = POOL.local_node_yaml(public_ip(), POOL.cf_domain())
                except mgr_mod.LocalNodeUnavailable as exc:
                    # 一个能连上的节点都没有：409，不给文件。和 /api/v1/pick 口上是
                    # 别人的服务时同一个道理——地址递出去就再也收不回来，而用户手里
                    # 那份订阅不会自己变好。
                    return self._error(409, str(exc))
                save_local_node_file(text)
                body = text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename=local-node.yaml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return None
            if path == "/local-merged.yaml":
                url = (query.get("url") or [""])[0].strip()
                if not url.startswith(("http://", "https://")):
                    return self._error(400, "缺少 url 参数（你的机场订阅地址）")
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "clash.meta/mihomo-pool"})
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        raw = resp.read(MAX_IMPORT_BYTES + 1)
                except Exception as exc:
                    return self._error(502, "拉取订阅失败: %r" % exc)
                if len(raw) > MAX_IMPORT_BYTES:
                    return self._error(400, "订阅超过 10MB")
                merged = POOL.merged_yaml(raw.decode("utf-8-sig", "replace"), public_ip(), POOL.cf_domain())
                body = merged.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename=local-merged.yaml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return None
            if path == "/health":
                # 监控拿这个端点判断「能不能用」，所以要和 status 一个口径：
                # runtime_ok 只说明上次加载成功，内核此刻死没死要看 runtime_healthy()。
                healthy = getattr(POOL, "runtime_healthy", None)
                run_ok = healthy() if callable(healthy) else POOL.runtime_ok
                return self._json(200, {"ok": True, "runtime_ok": run_ok, "nodes": len(POOL.node_list), "ts": int(time.time())})
            if path.startswith("/static/"):
                return self._static(path)
            if not path.startswith("/api/"):
                return self._error(404, "not found")
            if not self._authed(query):
                return self._error(401, "token 无效")
            if path == "/api/v1/auth":
                # 登录校验：能走到这里就说明 token 已通过，返回面板基本信息。
                # 面板用它做进入前的门禁，避免输错了还进得去、页面到处报错。
                # 同时把「鉴权现在到底算不算数」一并说清：没设 token 时面板不该
                # 先要一个 token；示例值要说出它等于没有 token。auth_required 是
                # 旧字段，保留给老客户端。
                state = auth_state()
                return self._json(200, {"ok": True, "auth_required": state["required"],
                                        "nodes": len(POOL.node_list), **state})
            return self._route_get(path, query)
        except mgr_mod.PoolError as exc:
            return self._error(409, exc)
        except ValueError as exc:
            return self._error(400, exc)
        except Exception as exc:
            log("GET %s error: %r" % (path, exc))
            return self._error(500, exc)

    def do_POST(self):
        try:
            self._learn()
            path, query = self._query()
            if not path.startswith("/api/"):
                return self._error(404, "not found")
            if not self._authed(query):
                return self._error(401, "token 无效")
            return self._route_post(path, query)
        except mgr_mod.PoolError as exc:
            return self._error(409, exc)
        except ValueError as exc:
            return self._error(400, exc)
        except Exception as exc:
            log("POST %s error: %r" % (path, exc))
            return self._error(500, exc)

    def _route_get(self, path, query):
        if path == "/api/v1/status":
            st = POOL.status()
            st["panel_version"] = PANEL_VERSION
            # 鉴权结论跟运行状态一起发：面板每次 refresh 都重画，横幅就不会被
            # 下一次重画抹掉（与 /api/v1/auth 同一处判据）。
            st["auth"] = auth_state()
            return self._json(200, {"ok": True, "status": st})
        if path == "/api/v1/nodes":
            keywords = (query.get("keywords") or [""])[0]
            # 默认按出口 IP 合并；面板关掉开关时传 dedupe=0 拿逐节点视图。
            dedupe = query_flag((query.get("dedupe") or [""])[0], default=True)
            # 表里每个数都属于某一刻：延迟来自某一轮测速（delays_ts/age），
            # 出口 IP 与纯度来自各自的探测（行里的 ip_age_s/quality_age_s）。
            # 两套缓存的复用窗口由服务端说，别让面板去猜这些数字。
            return self._json(200, {"ok": True,
                                    "nodes": POOL.nodes_view(keywords, dedupe=dedupe),
                                    # 运行时实际可操作节点数（与 dedupe=0 / status.node_count 同源）：
                                    # 节点页总节点数只认这个数，不拿来源合计冒充。
                                    "node_count": (
                                        len(POOL.node_list)
                                        if isinstance(getattr(POOL, "node_list", None), list)
                                        else None),
                                    **POOL.delays_stamp(),
                                    # 纯度的健康证据跟着这张表一起走：节点页页头那句
                                    # 「哪一刻刷的 / 后来失败了几次」与行里的覆盖度
                                    # 必须出自同一份回执（item 115）。
                                    "ipq_health": POOL.ipq_health_view(),
                                    "ip_ttl_s": mgr_mod.NODE_IP_TTL,
                                    "ipq_ttl_s": mgr_mod.IPQ_TTL})
        if path == "/api/v1/portentries":
            return self._json(200, {"ok": True, **POOL.port_entries_view()})
        if path == "/api/v1/listeners":
            # 给程序（监控 / 上线核对 / 自动化）的证据入口：每个口现在是谁在应答。
            # budget 是可选的秒数；解析与校验在 Pool 里（非数字 400，越界夹到 0.5-10s
            # 并把生效值回在 budget_s 里，别让调用方以为自己传的生效了）。
            budget = (query.get("budget") or [""])[0].strip()
            return self._json(200, {"ok": True, **POOL.listeners_view(budget or None)})
        if path == "/api/v1/zones":
            return self._json(200, {"ok": True, **POOL.zones_view()})
        if path == "/api/v1/pick" or path == "/api/v1/assign":
            # v2 起按端口条目成员选：keywords / max_ms 在这条路由上没有语义（v1 的
            # 遗留参数，pick() 早就不看它们了）。传了就明确拒绝——老客户端传
            # max_ms=200 却拿到一个 1500ms 的节点，比报错更难查。
            for legacy in ("keywords", "max_ms"):
                if ((query.get(legacy) or [""])[0] or "").strip():
                    return self._error(
                        400, "v2 起 /api/v1/pick 按端口条目成员选，不接受 %s；"
                             "要按关键词/门限筛节点请用 /api/v1/nodes" % legacy)
            key = (query.get("key") or [""])[0]
            port = (query.get("port") or [""])[0]
            res = POOL.pick(key=key or None, port=port or None)
            host = announce_host(self.headers)
            auth = ""
            if res.get("user"):
                auth = "%s:%s@" % (urllib.parse.quote(str(res["user"]), safe=""),
                                   urllib.parse.quote(str(res.get("password") or ""), safe=""))
            res["proxy_url"] = "http://%s%s:%s" % (auth, host, res["port"])
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/settings":
            return self._json(200, {"ok": True, "settings": POOL.settings})
        if path == "/api/v1/local":
            return self._json(200, {"ok": True, "local": local_view(self.headers)})
        if path == "/api/v1/config":
            # 列表与用量出自同一次扫描（Pool 是唯一实现）：路由这层不再 listdir 各算一遍。
            # 来源那行的时间走同一份视图（status.source 也是它）：同一个数不在两处各算一遍。
            payload = POOL.history_payload()
            return self._json(200, {"ok": True, "source": POOL.source_meta_view(),
                                    "runtime_ok": POOL.runtime_ok,
                                    "last_error": POOL.last_error,
                                    "history": payload["files"],
                                    "history_usage": payload["usage"]})
        if path == "/api/v1/sources":
            # 来源页两个数都是某一轮测速的结果：时刻与数据必须出自同一个视图
            # （delays_ts/delays_age_s 由 sources_view 连同数字一起给），
            # 路由这层别再另算一次「多久以前」。
            return self._json(200, {"ok": True, **POOL.sources_view()})
        if path == "/api/v1/chains/suggest":
            limit = (query.get("limit") or ["10"])[0]
            res = POOL.suggest_chains(limit=int(limit) if str(limit).isdigit() else 10)
            return self._json(200, {"ok": True, **res})
        return self._error(404, "not found")

    def _route_post(self, path, query):
        if path == "/api/v1/nodes/test":
            body = self._json_body()
            scoped = []
            if "node" in body:
                node = body.get("node")
                if not isinstance(node, str) or not node.strip():
                    return self._error(400, "node 需为非空节点名")
                scoped.append(node.strip())
            if "nodes" in body:
                nodes = body.get("nodes")
                if not isinstance(nodes, list):
                    return self._error(400, "nodes 需为节点名数组")
                if not nodes:
                    return self._error(400, "nodes 不能为空")
                for item in nodes:
                    if not isinstance(item, str) or not item.strip():
                        return self._error(400, "nodes 里每一项都需是非空节点名")
                    if item.strip() not in scoped:
                        scoped.append(item.strip())
            if body.get("analyze_only"):
                if not scoped:
                    return self._error(400, "analyze_only 需要同时给 node 或 nodes")
                ipq = POOL.analyze_delays(scoped)
                return self._json(200, {"ok": True, "scope": scoped,
                                        "ipq": ipq, "analyzed": len(scoped)})
            res = POOL.refresh_delays(nodes=scoped) if scoped else POOL.refresh_delays()
            # count 是「有键的节点数」，测速超时也在里面（值记成 "x"）——面板以前把它写成
            # 「成功 N 个」，301 个节点里只有 64 个测出数值时也照样说「成功 301 个」。
            # measured / usable 与概览卡共用 auto_test_counts，随回执一起给。
            counts = POOL.last_test_counts(names=scoped) if scoped else POOL.last_test_counts()
            return self._json(200, {"ok": True, "delays": res, "count": len(res),
                                    # 手动测速那一轮的 ipq 回执（源计数 / 截断 / 出口 IP
                                    # 有没有落盘）：以前它被 refresh_delays() 整个丢掉。
                                    "ipq": getattr(res, "ipq", None),
                                    "scope": scoped,
                                    "chains": getattr(res, "chains", None),
                                    **counts})
        if path == "/api/v1/nodes/chain":
            body = self._json_body()
            node = body.get("node")
            if not isinstance(node, str) or not node.strip():
                return self._error(400, "缺少 node（目标节点名）")
            via = body.get("via")
            if via is None:
                via = ""
            elif not isinstance(via, str):
                return self._error(400, "via 需为中转节点名字符串")
            if body.get("clear"):
                via = ""
            res = POOL.set_node_chain(node.strip(), via.strip())
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/nodes/disable":
            body = self._json_body()
            node = str(body.get("node") or "").strip()
            if not node:
                return self._error(400, "缺少 node")
            disabled = bool(body.get("disabled", True))
            # 回执要能区分「已保存」与「已生效但没写进盘」：enable/disable 的语义不变，
            # 内存里的改动算数、照常 reload；只是写盘失败时 saved=false 并带原因/后果。
            report = None
            report_fn = getattr(POOL, "set_node_disabled_with_report", None)
            if callable(report_fn):
                report = report_fn(node, disabled)
            else:
                POOL.set_node_disabled(node, disabled)
            # 禁用/启用都要重建运行配置才生效：禁用把它从运行配置里拿掉，
            # 启用把它加回来。重载失败时把状态还原，别让持久化与运行态脱节。
            try:
                reload_res = POOL.reload()
            except Exception:
                if callable(report_fn):
                    report_fn(node, not disabled)
                else:
                    POOL.set_node_disabled(node, not disabled)
                raise
            payload = {"ok": True, "node": node, "disabled": disabled,
                       "reload": reload_res}
            if report is not None:
                payload["saved"] = report.get("saved", True)
                payload["write"] = report.get("write")
            return self._json(200, payload)
        if path == "/api/v1/settings":
            body = self._json_body()
            report = POOL.update_settings_with_report(body)
            # zone_sync：改分区设置会当场重算自动条目（会建/删 listener），它的结果必须
            # 随回执一起出去，否则面板只能说一句「已保存」。没动分区设置时它是 None
            # ——别在面板上写成「同步了 0 个国家」。
            return self._json(200, {"ok": True, "settings": report["settings"],
                                    "zone_sync": report.get("zone_sync"),
                                    "saved": report.get("saved", True),
                                    "write": report.get("write")})
        if path == "/api/v1/portentries/save":
            body = self._json_body()
            res = POOL.save_port_entry(body)
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/chains/apply":
            body = self._json_body()
            plans = body.get("plans")
            if isinstance(plans, list) and plans:
                res = POOL.apply_chain_plans(
                    plans, str(body.get("name_prefix") or "链式"),
                    try_each=bool(body.get("try_each", True)))
                return self._json(200, {"ok": True, **res})
            pairs = body.get("pairs")
            if not isinstance(pairs, list) or not pairs:
                return self._error(400, "plans 或 pairs 至少给一个")
            res = POOL.create_chain_entries(pairs, str(body.get("name_prefix") or "链式"))
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/chains/probe":
            # 一次性链路实测（item 162）：不建端口条目、不改持久状态；临时配置的
            # 创建/删除与「路径从内核 /proxies 读」都由 Pool 负责，路由只透传。
            body = self._json_body()
            target = str(body.get("target") or "").strip()
            transit = str(body.get("transit") or "").strip()
            if not target:
                return self._error(400, "缺少 target（目标节点）")
            if not transit:
                return self._error(400, "缺少 transit（中转节点）")
            res = POOL.probe_chain(target, transit)
            # 外层 ok 仍是「请求被受理并执行完」；链路通没通看 reachable/status。
            # 这样「不通」也是一份结构化结果，面板能把原因首行与路径留在页面上。
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/portentries/probe":
            body = self._json_body()
            res = POOL.probe_port_entry(body.get("port"),
                                        user=body.get("user"), password=body.get("password"))
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/portentries/remove":
            body = self._json_body()
            res = POOL.remove_port_entry(body.get("port"))
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/portentries/toggle":
            body = self._json_body()
            res = POOL.toggle_port_entry(body.get("port"), bool(body.get("enabled", True)))
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/portentries/repair":
            # 显式动作：成员被订阅轮换掉了才做，不合成配置时自动改盘（见
            # Pool.repair_port_entry 的注释）。内核没就绪时 409，不拿空名单当失效。
            body = self._json_body()
            res = POOL.repair_port_entry(body.get("port"))
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/zones/sync":
            res = POOL.sync_country_zones()
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/zones/preview":
            # 只读预算：不给 threshold_ms 就用设置里的当前阈值。越界按设置页同一套
            # 50-10000 校验，错误走 PoolError → 409，文案与 update_settings 一致。
            body = self._json_body()
            res = POOL.preview_country_zones(body.get("threshold_ms"))
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/reload":
            res = POOL.reload()
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/config/import_url":
            body = self._json_body()
            url = str(body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return self._error(400, "URL 需为 http(s)")
            cron = body.get("cron")
            if cron is not None:
                if not isinstance(cron, str):
                    return self._error(400, "cron 需为字符串（5 段：分 时 日 月 周）")
                try:
                    cron = mgr_mod.normalize_cron(cron)
                    if cron:
                        # 语法合法但永不匹配（如 0 0 31 2 *）同样在拉取前拒绝，
                        # 否则会落盘成 cron 有值而 next_run 为空。
                        mgr_mod.cron_next_run(cron, time.time())
                except ValueError as exc:
                    return self._error(400, str(exc))
                if not cron:
                    cron = None
            try:
                fetched = _fetch_source_for_pool(url)
            except mgr_mod.SourceFetchError as exc:
                if getattr(exc, "convert", None) is not None:
                    # 失败回执带结构化原因：面板仍然只显示 error（它已经会弹 e.message），
                    # 但脚本/日志能看清这次卡在哪一步。
                    return self._json(400, {"ok": False,
                                            "error": str(exc),
                                            "convert": exc.convert})
                return self._error(400, str(exc))
            data = fetched["data"]
            name = os.path.basename(urllib.parse.urlsplit(url).path) or "subscription.yaml"
            if cron:
                res, reload_res = _pool_import_and_reload(data, name, url=url, cron=cron)
            else:
                res, reload_res = _pool_import_and_reload(data, name, url=url)
            # 成功路径固定带 convert: null；失败转成时是同形 object，别混两种形态。
            return self._json(200, {"ok": True, **res, "reload": reload_res,
                                    "convert": None})
        if path == "/api/v1/config/import_path":
            body = self._json_body()
            fp = os.path.abspath(str(body.get("path") or ""))
            if not os.path.isfile(fp):
                return self._error(400, "文件不存在: %s" % fp)
            with open(fp, "rb") as fh:
                data = fh.read(MAX_IMPORT_BYTES + 1)
            if len(data) > MAX_IMPORT_BYTES:
                return self._error(400, "配置超过 10MB")
            if not mgr_mod.Pool.looks_like_clash(data):
                return self._error(
                    400, "这个文件不是 Clash 配置（拿到的是 HTML 或别的格式）；"
                         "本地文件请先转成 Clash YAML，或把内容挂成 URL 交给 subconverter。")
            res, reload_res = _pool_import_and_reload(data, os.path.basename(fp))
            return self._json(200, {"ok": True, **res, "reload": reload_res})
        if path == "/api/v1/sources/remove":
            body = self._json_body()
            res = POOL.remove_source(str(body.get("id") or ""))
            reload_res = POOL.reload()
            return self._json(200, {"ok": True, **res, "reload": reload_res})
        if path == "/api/v1/sources/toggle":
            body = self._json_body()
            res = POOL.set_source_enabled(str(body.get("id") or ""), bool(body.get("enabled", True)))
            reload_res = POOL.reload()
            return self._json(200, {"ok": True, **res, "reload": reload_res})
        if path == "/api/v1/sources/refresh":
            body = self._json_body()
            return self._refresh_sources(body.get("id"))
        if path == "/api/v1/sources/cron":
            body = self._json_body()
            source_id = str(body.get("id") or "").strip()
            if not source_id:
                return self._error(400, "缺少 id")
            if "cron" not in body and not body.get("clear"):
                return self._error(400, "缺少 cron（清空请传空字符串或 clear:true）")
            cron = "" if body.get("clear") else body.get("cron")
            if cron is None:
                cron = ""
            if not isinstance(cron, str):
                return self._error(400, "cron 需为字符串（5 段：分 时 日 月 周）")
            res = POOL.set_source_cron(source_id, cron)
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/nodes/bulk":
            body = self._json_body()
            names = body.get("nodes") or []
            if not isinstance(names, list):
                return self._error(400, "nodes 需为数组")
            disabled = bool(body.get("disabled", True))
            res = POOL.set_nodes_disabled(names, disabled)
            reload_res = POOL.reload()
            return self._json(200, {"ok": True, **res, "reload": reload_res})
        if path == "/api/v1/nodes/export":
            body = self._json_body()
            nodes = body.get("nodes")
            if not isinstance(nodes, list):
                return self._error(400, "nodes 需为数组")
            res = POOL.export_config(nodes, str(body.get("filename") or ""))
            return self._json(200, {"ok": True, **res})
        if path == "/api/v1/history/restore":
            body = self._json_body()
            name = os.path.basename(str(body.get("file") or ""))
            fp = os.path.join(ROOT, "configs", "history", name)
            if not os.path.isfile(fp):
                return self._error(400, "历史文件不存在")
            with open(fp, "rb") as fh:
                data = fh.read()
            res, reload_res = _pool_import_and_reload(data, name)
            return self._json(200, {"ok": True, **res, "reload": reload_res})
        return self._error(404, "not found")

    def _refresh_sources(self, source_id=None):
        """按保存的订阅地址重新拉取。

        只刷新有 URL 的来源；没有 URL 的（上传文件/粘贴文本）保持原样，
        它们的更新方式就是重新导入。
        """
        fn = getattr(POOL, "refresh_url_sources", None)
        if callable(fn):
            try:
                res = fn(source_id, trigger="manual",
                         fetcher=_fetch_source_for_pool)
            except ValueError as exc:
                return self._error(400, str(exc))
            return self._json(200, res)
        targets = [s for s in POOL.sources if s.get("url")]
        if source_id:
            targets = [s for s in targets if s.get("id") == source_id]
            if not targets:
                return self._error(400, "该来源没有订阅地址，无法刷新")
        if not targets:
            return self._error(400, "没有带订阅地址的来源")
        results = []
        for src in targets:
            # 导入与刷新共用同一个转换助手：一条 base64 订阅「导入能进来、刷新报
            # 配置根节点必须是映射」正是因为刷新这条路以前根本没人转。
            convert = None
            try:
                req = urllib.request.Request(
                    src["url"], headers={"User-Agent": "clash.meta/mihomo-pool"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = resp.read(MAX_IMPORT_BYTES + 1)
                if len(data) > MAX_IMPORT_BYTES:
                    raise ValueError("配置超过 10MB")
                if not mgr_mod.Pool.looks_like_clash(data):
                    data, convert = _convert_or_explain(data, src["url"])
                    if convert is not None:
                        results.append({"id": src["id"], "ok": False,
                                        "error": _convert_hint(convert),
                                        "convert": convert})
                        continue
                res = POOL.add_source(data, src.get("name") or "subscription.yaml",
                                      url=src["url"], source_id=src["id"], merge=False)
                results.append({"id": src["id"], "ok": True,
                                "nodes": res["source"].get("nodes"), "action": res["action"],
                                "saved": res.get("saved", True),
                                "write": res.get("write"),
                                "convert": None})
            except Exception as exc:
                results.append({"id": src["id"], "ok": False, "error": str(exc)[:200],
                                "convert": convert})
        ok = [r for r in results if r["ok"]]
        reload_res = None
        if ok:
            try:
                reload_res = POOL.reload()
            except Exception as exc:
                return self._json(200, {"ok": False, "error": "刷新后重载失败: %s" % exc,
                                        "results": results})
        saved = all(r.get("saved", True) for r in results)
        write = next((r.get("write") for r in results
                      if r.get("saved") is False), None)
        return self._json(200, {"ok": True, "results": results, "reload": reload_res,
                                "saved": saved, "write": write})


def main():
    def _up():
        POOL.startup()
        try:
            POOL.ensure_singbox()
        except Exception as exc:
            log("sing-box startup failed: %r" % exc)
    threading.Thread(target=_up, name="startup", daemon=True).start()
    try:
        POOL.ensure_source_scheduler()
    except Exception as exc:
        log("source cron scheduler not started: %r" % exc)
    threading.Thread(target=save_local_node_file, name="localnode", daemon=True).start()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    log("mihomo-pool serving on %s:%d (controller %s, ports %d-%d)"
        % (HOST, PORT, CONTROLLER, POOL.port_range[0], POOL.port_range[1]))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
