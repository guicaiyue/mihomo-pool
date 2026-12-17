"""Pure/small web-facing view helpers."""
import base64
import json
import urllib.parse

EXAMPLE_TOKENS = ("changeme",)


def auth_state(token=""):
    """Return the panel auth verdict shared by /api/v1/auth and status."""
    raw = "" if token is None else str(token or "")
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


def query_flag(value, default=True):
    """Parse a query flag: 0/false/off/no is off; unknown keeps default."""
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("0", "false", "off", "no"):
        return False
    if text in ("1", "true", "on", "yes"):
        return True
    return default


def origin_url(headers, port):
    """Build the external origin from request headers, falling back to local port."""
    host = (headers.get("Host") or "").strip()
    if not host:
        return "http://127.0.0.1:%d" % port
    proto = (headers.get("X-Forwarded-Proto") or "").strip()
    if not proto:
        hostname = urllib.parse.urlsplit("//" + host).hostname or ""
        proto = ("http" if (hostname in ("127.0.0.1", "localhost")
                            or hostname.replace(".", "").isdigit()) else "https")
    return "%s://%s" % (proto, host)


def announce_host(headers):
    """Return the announced hostname (without port) or 127.0.0.1."""
    host = (headers.get("Host") or "").strip()
    hostname = urllib.parse.urlsplit("//" + host).hostname if host else ""
    return hostname or "127.0.0.1"


def vmess_link(name, add, port, uuid, net="tcp", host="", path="", tls=""):
    """Build a vmess:// share link."""
    cfg = {
        "v": "2", "ps": name, "add": add, "port": str(port), "id": uuid,
        "aid": "0", "net": net, "type": "none", "host": host, "path": path,
        "tls": tls, "sni": host or "", "scy": "auto",
    }
    payload = json.dumps(cfg, ensure_ascii=False).encode("utf-8")
    return "vmess://" + base64.b64encode(payload).decode("ascii")


def local_view(app, headers):
    """Every fact the local-node page needs, using the injected app/pool."""
    pool = app.pool
    loc = pool.local
    info = app.public_ip_info()
    ip = info["ip"]
    origin = origin_url(headers, app.config.port)
    domain = pool.cf_domain()
    plan = pool.local_node_plan(ip, domain)
    by_kind = {n["kind"]: n for n in plan}
    name = pool.node_display_name(ip)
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
        "node_name": pool.settings.get("node_name", ""),
        "public_ip": ip,
        "public_ip_ts": info["ts"],
        "public_ip_age_s": info["age_s"],
        "domain": domain,
        "subscription_url": "%s/local-node.yaml" % origin,
        "vmess_urls": links,
        "snippets": {"clash": "\n".join(snippet_lines)},
        "nodes": plan,
        "note": "CF=经平台域名 WebSocket（公网端口未放行时用它）；直连IP=需平台放行原始端口。出口都是本机 DIRECT。",
    }
