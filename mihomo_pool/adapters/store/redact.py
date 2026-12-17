"""events/decisions 入库前脱敏（敏感值不落审计表）。"""

SENSITIVE_KEYS = frozenset((
    "secret", "control_secret", "ipq_ipapi_key", "cf_base",
    "host", "host_header", "controller", "controller_addr",
    "authorization", "token", "password", "url", "source_url",
    "subscription_url",
))
REDACTED = "[redacted]"


def redact_payload(value):
    """递归把敏感键的值替换为 [redacted]；保持结构可读。"""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in SENSITIVE_KEYS:
                out[key] = REDACTED
            else:
                out[key] = redact_payload(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_payload(item) for item in value]
    return value
