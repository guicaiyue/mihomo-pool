"""Subscription fetch and subconverter conversion helpers."""
import ipaddress
import time
import urllib.error
import urllib.parse
import urllib.request
from types import MappingProxyType

import mihomo_mgr as mgr_mod

FETCH_HEADERS = MappingProxyType({
    "User-Agent": "clash.meta/mihomo-pool",
    "Accept": "*/*",
})
_CONVERT_HINT = (
    "这份内容不是 Clash 配置（可能是 base64 订阅、分享链接或 HTML 挑战页）。"
    "配 MPOOL_SUBCONVERTER=<地址> 后会自动转换；未配置时请换一个直出 Clash 的订阅地址。")
_CONVERT_HINTS = MappingProxyType({
    "unreachable": (
        "已配置的 subconverter 连不上（%s）：检查转换器地址指向的服务在不在、"
        "地址写得对不对。"),
    "bad_output": (
        "subconverter 回了 200，但内容不是 Clash 配置（可能是订阅站返回的 HTML 挑战页，"
        "或转换器自己报错）：先确认订阅 URL 能直出 Clash，再看转换器日志。"),
    "too_big": "subconverter 转出来的配置超过 10MB：换一个节点更少的订阅或分组。",
})


def converter_is_local(base):
    """Return True only for loopback converter hosts (localhost/127.0.0.0/8/::1)."""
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


def clean_detail(text):
    """Collapse error text to one bounded line for toast/log output."""
    return " ".join(str(text or "").split())[:160]


def scrub(text, url):
    """Remove a subscription URL (raw and URL-encoded forms) from readable text."""
    out = str(text or "")
    if not url:
        return out
    for variant in (url, urllib.parse.quote(url, safe=""), urllib.parse.quote(url)):
        if variant and variant in out:
            out = out.replace(variant, "<订阅地址已隐藏>")
    return out


def output_kind(data):
    """Roughly describe non-Clash converter output for bad_output details."""
    head = (data or b"")[:512].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
        return "HTML"
    if head.startswith(b"<"):
        return "HTML/XML"
    if not head:
        return "空内容"
    return "非 Clash 文本"


def convert_hint(convert):
    """Translate structured conversion failure into one actionable sentence."""
    reason = (convert or {}).get("reason") or ""
    detail = clean_detail((convert or {}).get("detail") or "")
    if reason == "not_configured":
        return _CONVERT_HINT
    template = _CONVERT_HINTS.get(reason)
    if template is None:
        return "转换失败（%s）：检查 subconverter 服务与订阅地址，再看这一轮日志。" % detail
    if "%s" in template:
        return template % detail
    return template


class SourceImporter:
    """Fetch/convert subscriptions through an explicit config and logger."""

    def __init__(self, config, log=None):
        self.config = config
        self.log = log or (lambda msg: None)

    def _open_converter(self, req, timeout, base):
        if converter_is_local(base):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            return opener.open(req, timeout=timeout)
        return urllib.request.urlopen(req, timeout=timeout)

    def convert_or_explain(self, data, url):
        """Convert a non-Clash subscription via subconverter; return (content, error)."""
        started = time.monotonic()
        host = urllib.parse.urlsplit(url).hostname or "?"

        def done(reason, detail="", content=None):
            elapsed_ms = int(round((time.monotonic() - started) * 1000))
            ok = reason == "ok"
            detail = clean_detail(scrub(detail, url))
            self.log("import convert: host=%s reason=%s elapsed_ms=%d ok=%s detail=%s"
                     % (host, reason, elapsed_ms, "yes" if ok else "no", detail))
            if ok:
                return content, None
            return None, {"attempted": True, "reason": reason, "detail": detail}

        base = self.config.subconverter
        if not base:
            return done("not_configured", "未设置 MPOOL_SUBCONVERTER")
        max_bytes = self.config.max_import_bytes
        timeout = self.config.convert_timeout
        try:
            query = urllib.parse.urlencode({"target": "clash", "url": url})
            req = urllib.request.Request(
                "%s/sub?%s" % (base, query), headers=FETCH_HEADERS)
            with self._open_converter(req, timeout, base) as resp:
                out = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            return done("unreachable", "HTTP %s" % exc.code)
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                return done("unreachable", "timed out after %ss" % timeout)
            return done("unreachable", str(reason))
        except TimeoutError:
            return done("unreachable", "timed out after %ss" % timeout)
        except Exception as exc:  # noqa: BLE001 - other failures also need readable reason
            return done("unreachable", "%s: %s" % (type(exc).__name__, exc))
        if len(out) > max_bytes:
            return done("too_big", "转换结果 %d 字节，超过上限 %d 字节"
                        % (len(out), max_bytes))
        if not mgr_mod.Pool.looks_like_clash(out):
            return done("bad_output", "不是 Clash 配置（拿到 %s）" % output_kind(out))
        return done("ok", content=out)

    def fetch_source(self, url):
        """Fetch a subscription for Pool refresh/cron, converting when needed."""
        max_bytes = self.config.max_import_bytes
        try:
            req = urllib.request.Request(url, headers=FETCH_HEADERS)
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            raise mgr_mod.SourceFetchError(
                "订阅拉取失败：HTTP %s（%s）" % (exc.code, scrub(url, url))) from None
        except Exception as exc:  # noqa: BLE001 - network errors need readable reason
            raise mgr_mod.SourceFetchError(
                "订阅拉取失败：%s" % scrub(str(exc), url)) from None
        if len(data) > max_bytes:
            raise mgr_mod.SourceFetchError("配置超过 10MB")
        if not mgr_mod.Pool.looks_like_clash(data):
            data, convert = self.convert_or_explain(data, url)
            if convert is not None:
                raise mgr_mod.SourceFetchError(convert_hint(convert), convert=convert)
            if not mgr_mod.Pool.looks_like_clash(data):
                raise mgr_mod.SourceFetchError("这份内容不是 Clash 配置")
        return {"data": data, "convert": None}
