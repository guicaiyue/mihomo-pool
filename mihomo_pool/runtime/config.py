"""Runtime configuration: explicit .env/env loading and a validated Config."""
import os

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8006
DEFAULT_CONTROLLER = "127.0.0.1:9095"
DEFAULT_MIXED_PORT = 7893
DEFAULT_VLESS_PORT = 17990
DEFAULT_CFWS_PORT = 8443
DEFAULT_IPQ_PORT = 7894
DEFAULT_MAX_IMPORT_BYTES = 10 * 1024 * 1024
DEFAULT_CONVERT_TIMEOUT = 60
DEFAULT_BIN = "bin/mihomo"


class Config:
    """Validated explicit runtime configuration; no module-level state."""

    def __init__(self, root, host=DEFAULT_HOST, port=DEFAULT_PORT, token="",
                 controller=DEFAULT_CONTROLLER, port_range="", bin_path=None,
                 max_import_bytes=DEFAULT_MAX_IMPORT_BYTES, subconverter="",
                 convert_timeout=DEFAULT_CONVERT_TIMEOUT, mixed_port=DEFAULT_MIXED_PORT,
                 vless_port=DEFAULT_VLESS_PORT, cfws_port=DEFAULT_CFWS_PORT,
                 ipq_port=DEFAULT_IPQ_PORT, history_max_files=None,
                 history_max_bytes=None, public_ip="", build_commit="", env=None):
        if not isinstance(root, str) or not root.strip():
            raise ValueError("config.root 不能为空")
        if not isinstance(host, str) or not host.strip():
            raise ValueError("config.host 不能为空")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
            raise ValueError("config.port 必须是 0-65535 的整数")
        for name, value in (("max_import_bytes", max_import_bytes),
                            ("convert_timeout", convert_timeout),
                            ("mixed_port", mixed_port), ("vless_port", vless_port),
                            ("cfws_port", cfws_port), ("ipq_port", ipq_port)):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError("config.%s 必须是正整数" % name)
        if not isinstance(token, str) or not isinstance(controller, str):
            raise ValueError("config.token/controller 必须是字符串")
        self.root = os.path.abspath(root)
        self.host = host
        self.port = port
        self.token = token
        self.controller = controller or DEFAULT_CONTROLLER
        self.port_range = (port_range or "").strip() if isinstance(port_range, str) else port_range
        self.bin_path = self._resolve_bin(bin_path)
        self.max_import_bytes = max_import_bytes
        self.subconverter = (subconverter or "").rstrip("/")
        self.convert_timeout = convert_timeout
        self.mixed_port = mixed_port
        self.vless_port = vless_port
        self.cfws_port = cfws_port
        self.ipq_port = ipq_port
        self.history_max_files = history_max_files
        self.history_max_bytes = history_max_bytes
        self.public_ip = (public_ip or "").strip()
        self.build_commit = (build_commit or "").strip()
        self.env = dict(env or {})

    def _resolve_bin(self, bin_path):
        if not bin_path:
            return os.path.join(self.root, DEFAULT_BIN)
        if os.path.isabs(str(bin_path)):
            return str(bin_path)
        return os.path.join(self.root, str(bin_path))

    def validate(self):
        if not isinstance(self.root, str) or not self.root.strip():
            raise ValueError("config.root 不能为空")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not 0 <= self.port <= 65535:
            raise ValueError("config.port 必须是 0-65535 的整数")
        if not isinstance(self.token, str):
            raise ValueError("config.token 必须是字符串")
        return self


def load_env(root, env=None, environ=None):
    """Load root/.env then MPOOL_* process environment overrides explicitly."""
    if not isinstance(root, str) or not root.strip():
        raise ValueError("load_env 需要配置根目录")
    target = {} if env is None else env
    path = os.path.join(root, ".env")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                target[key.strip()] = val.strip().strip('"').strip("'")
    source = os.environ if environ is None else environ
    for key, val in source.items():
        if key.startswith("MPOOL_"):
            target[key] = val
    return target


def config_from_env(root, ENV, environ=None):
    """Build a validated Config from a loaded environment mapping."""
    source = os.environ if environ is None else environ
    bin_rel = ENV.get("MPOOL_BIN") or DEFAULT_BIN
    return Config(
        root=root,
        host=DEFAULT_HOST,
        port=int(ENV.get("MPOOL_PORT") or str(DEFAULT_PORT)),
        token=ENV.get("MPOOL_TOKEN") or "",
        controller=ENV.get("MPOOL_CONTROLLER") or "127.0.0.1:9095",
        port_range=(ENV.get("MPOOL_PORT_RANGE") or "").strip(),
        bin_path=os.path.join(os.path.abspath(root), bin_rel),
        max_import_bytes=DEFAULT_MAX_IMPORT_BYTES,
        subconverter=(ENV.get("MPOOL_SUBCONVERTER") or "").rstrip("/"),
        convert_timeout=DEFAULT_CONVERT_TIMEOUT,
        mixed_port=int(ENV.get("MPOOL_LOCAL_PORT") or str(DEFAULT_MIXED_PORT)),
        vless_port=int(ENV.get("MPOOL_LOCAL_VLESS_PORT") or str(DEFAULT_VLESS_PORT)),
        cfws_port=int(ENV.get("MPOOL_CFWS_PORT") or str(DEFAULT_CFWS_PORT)),
        ipq_port=int(ENV.get("MPOOL_IPQ_PORT") or str(DEFAULT_IPQ_PORT)),
        history_max_files=ENV.get("MPOOL_HISTORY_MAX_FILES"),
        history_max_bytes=ENV.get("MPOOL_HISTORY_MAX_BYTES"),
        public_ip=(ENV.get("MPOOL_PUBLIC_IP") or "").strip(),
        build_commit=(source.get("MPOOL_BUILD_COMMIT")
                      or ENV.get("MPOOL_BUILD_COMMIT") or ""),
        env=ENV,
    )


def load_config(root, env=None, environ=None):
    """Load config explicitly; if env is omitted, read .env + process env first."""
    if env is None:
        env = load_env(root, None, environ)
    return config_from_env(root, env, environ)
