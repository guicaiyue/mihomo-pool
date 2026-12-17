"""Public IP detection with an injectable clock and cache."""
import time
import urllib.request

import mihomo_mgr as mgr_mod

PUBLIC_IP_SOURCES = (
    ("https://api.ipify.org", "text"),
    ("https://ifconfig.me/ip", "text"),
    ("https://ipinfo.io/ip", "text"),
)


class PublicIpProbe:
    """Detect the public IP; cache is explicit and created per instance."""

    def __init__(self, config, log=None, cache=None, clock=None):
        self.config = config
        self.log = log or (lambda msg: None)
        self.cache = cache if cache is not None else {"ip": "", "ts": 0.0}
        self._clock = clock

    def _now(self):
        return time.time() if self._clock is None else self._clock()

    def get(self):
        now = self._now()
        fixed = (getattr(self.config, "public_ip", "") or "").strip()
        if fixed:
            return fixed
        if self.cache.get("ip") and now - self.cache.get("ts", 0.0) < 600:
            return self.cache["ip"]
        errors = []
        for url, _kind in PUBLIC_IP_SOURCES:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "mihomo-pool"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    ip = resp.read().decode("utf-8", "replace").strip()
                if ip and mgr_mod.looks_like_ip(ip):
                    self.cache.update(ip=ip, ts=now)
                    return ip
                errors.append("%s -> %r" % (url, ip[:40]))
            except Exception as exc:  # noqa: BLE001 - try every source
                errors.append("%s -> %r" % (url, exc))
        self.log("public_ip detect failed: %s" % "; ".join(errors))
        return self.cache.get("ip", "")

    def info(self):
        """Return {"ip","ts","age_s"}; ts/age are None when IP is unknown."""
        ip = str(self.cache.get("ip") or "").strip()
        ts = self.cache.get("ts") or 0.0
        if not ip:
            return {"ip": "", "ts": None, "age_s": None}
        return {"ip": ip, "ts": float(ts),
                "age_s": int(max(0, self._now() - ts))}
