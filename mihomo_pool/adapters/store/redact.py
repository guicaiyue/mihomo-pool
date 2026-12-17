"""events/decisions 入库前脱敏（敏感值不落审计表）。"""
import re

SENSITIVE_KEYS = frozenset((
    "secret", "control_secret", "ipq_ipapi_key", "cf_base",
    "host", "host_header", "controller", "controller_addr",
    "authorization", "token", "password", "url", "source_url",
    "subscription_url", "key", "api_key", "apikey",
))
REDACTED = "[redacted]"
# 短于这个长度的「敏感值」不按值替换：太短会误伤正常文本。
MIN_VALUE_LEN = 6
_TOKEN_TEXT_RE = re.compile(
    r"(?i)\b(token|access_token|refresh_token|secret|control_secret|"
    r"ipq_ipapi_key|key|api_key|apikey|password|passwd|authorization)"
    r"\s*[=:]\s*([^\s&,;\"'，。；]+)")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._+/=-]{8,}")
_SECRET_URL_RE = re.compile(
    r"(?i)([?&](?:token|access_token|key|sign|signature)=)[^\s&,;\"'，。；]+")


def sensitive_values(values):
    """归一成「按值替换」的集合：去掉非字符串/空白/过短的值。"""
    out = set()
    for value in values or ():
        if not isinstance(value, str):
            continue
        text = value.strip()
        if len(text) >= MIN_VALUE_LEN:
            out.add(text)
            out.add(value)
    return out


def redact_text(text, values=()):
    """自由文本脱敏：已知值按值抹掉，再抹 ``token=...``/``bearer ...`` 形态。"""
    if not isinstance(text, str) or not text:
        return text
    out = text
    for value in sorted(sensitive_values(values), key=len, reverse=True):
        if value in out:
            out = out.replace(value, REDACTED)
    out = _TOKEN_TEXT_RE.sub(
        lambda match: "%s=%s" % (match.group(1), REDACTED), out)
    out = _BEARER_RE.sub("bearer " + REDACTED, out)
    return out


def redact_url_token(url):
    """取订阅 URL 里的 token/sign 值（不含 URL 其余部分）。"""
    if not isinstance(url, str) or not url:
        return None
    match = _SECRET_URL_RE.search(url)
    return match.group(0)[len(match.group(1)):] if match else None


def redact_payload(value, values=()):
    """递归把敏感键/敏感值替换为 [redacted]；保持结构可读。"""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in SENSITIVE_KEYS:
                out[key] = REDACTED
            else:
                out[key] = redact_payload(item, values)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_payload(item, values) for item in value]
    if isinstance(value, str):
        return redact_text(value, values)
    return value
