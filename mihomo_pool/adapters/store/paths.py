"""状态文件路径与文件名常量（旧格式 + 新 DB/manifest）。"""
import os
import re

from .errors import PortRangeConfigError

SETTINGS_FILE = "settings.json"
LOCAL_FILE = "local.json"
SECRET_FILE = "secret"
SOURCE_META_FILE = "source_meta.json"
PORT_ENTRIES_FILE = "port_entries.json"
DISABLED_NODES_FILE = "disabled_nodes.json"
NODE_CHAINS_FILE = "node_chains.json"
LAST_DELAYS_FILE = "last_delays.json"
IPQ_FILE = "ipq.json"
SOURCES_INDEX_FILE = "sources.json"
HISTORY_PRUNE_STATE_FILE = ".prune-state.json"
STATE_DB_FILE = "state.sqlite3"
LEGACY_MANIFEST_FILE = "legacy-export-manifest.json"
PORTS_CONF_FILE = "ports.conf"
STATE_LOCK_FILE = "state.lock"
DEFAULT_PORT_RANGE = (20000, 20999)
PORT_RANGE_MIN = 10000
PORT_RANGE_MAX = 65535

LEGACY_STATE_RELATIVE_PATHS = (
    "runtime/settings.json",
    "runtime/local.json",
    "runtime/secret",
    "runtime/source_meta.json",
    "runtime/port_entries.json",
    "runtime/disabled_nodes.json",
    "runtime/node_chains.json",
    "runtime/last_delays.json",
    "runtime/ipq.json",
    "configs/sources.json",
    "configs/history/.prune-state.json",
    "runtime/legacy-export-manifest.json",
)


def parse_port_range(text, default=DEFAULT_PORT_RANGE):
    """解析 ports.conf 文本，返回 ((first, last), found)；坏配置抛错。"""
    first, last = default
    found = False
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip() != "range":
            continue
        val = val.strip()
        match = re.fullmatch(r"(\d{4,5})\s*[-~]\s*(\d{4,5})", val)
        if not match:
            raise PortRangeConfigError(
                "ports.conf 的 range 要写成 <first>-<last>（如 20000-20999），"
                "实际是 %r" % val)
        first, last = int(match.group(1)), int(match.group(2))
        found = True
    if not (PORT_RANGE_MIN <= first <= last <= PORT_RANGE_MAX):
        raise PortRangeConfigError(
            "端口范围 %d-%d 非法：两端都要在 %d-%d 之间且 first 不能大于 last"
            % (first, last, PORT_RANGE_MIN, PORT_RANGE_MAX))
    return (first, last), found


def resolve_port_range(paths, env=None, default=DEFAULT_PORT_RANGE):
    """端口范围：configs/ports.conf > MPOOL_PORT_RANGE > 默认 20000-20999。"""
    if os.path.exists(paths.ports_conf_path):
        try:
            with open(paths.ports_conf_path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise PortRangeConfigError(
                "读不到 %s: %s" % (paths.ports_conf_path, exc)) from None
        parsed, found = parse_port_range(text, default=default)
        return parsed, ("file" if found else "default")
    if isinstance(env, dict):
        raw = env.get("MPOOL_PORT_RANGE")
    elif env is not None:
        raw = env
    else:
        raw = os.environ.get("MPOOL_PORT_RANGE")
    if isinstance(raw, str) and raw.strip():
        parsed, _found = parse_port_range(
            "range = %s" % raw.strip(), default=default)
        return parsed, "env"
    return default, "default"


def broken_db_evidence(db_path):
    """返回 db_path 对应的 .broken-*（含 WAL/SHM）证据文件列表。"""
    directory = os.path.dirname(os.path.abspath(db_path))
    base = os.path.basename(db_path)
    prefixes = (
        base + ".broken-",
        base + "-wal.broken-",
        base + "-shm.broken-",
    )
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted(os.path.join(directory, name) for name in names
                  if name.startswith(prefixes))


def lock_paths_for_db(db_path):
    """由 DB 路径反推持锁用的 ``StatePaths``（锁始终落在 ``<root>/runtime/state.lock``）。"""
    directory = os.path.dirname(os.path.abspath(db_path))
    root = (os.path.dirname(directory)
            if os.path.basename(directory) == "runtime" else directory)
    return StatePaths(root, db_path=db_path)


class StatePaths:
    """把一个 checkout/runtime 根目录解析成所有旧/新状态文件路径。"""

    def __init__(self, root, db_path=None):
        self.root = os.path.abspath(root)
        self._db_path = os.path.abspath(db_path) if db_path else None

    @property
    def runtime_dir(self):
        return os.path.join(self.root, "runtime")

    @property
    def configs_dir(self):
        return os.path.join(self.root, "configs")

    @property
    def sources_dir(self):
        return os.path.join(self.configs_dir, "sources")

    @property
    def history_dir(self):
        return os.path.join(self.configs_dir, "history")

    @property
    def state_db_path(self):
        return self._db_path or os.path.join(self.runtime_dir, STATE_DB_FILE)

    @property
    def manifest_path(self):
        return os.path.join(self.runtime_dir, LEGACY_MANIFEST_FILE)

    @property
    def backup_root(self):
        return os.path.join(self.runtime_dir, "legacy-state-backup")

    @property
    def settings_path(self):
        return os.path.join(self.runtime_dir, SETTINGS_FILE)

    @property
    def local_path(self):
        return os.path.join(self.runtime_dir, LOCAL_FILE)

    @property
    def secret_path(self):
        return os.path.join(self.runtime_dir, SECRET_FILE)

    @property
    def source_meta_path(self):
        return os.path.join(self.runtime_dir, SOURCE_META_FILE)

    @property
    def port_entries_path(self):
        return os.path.join(self.runtime_dir, PORT_ENTRIES_FILE)

    @property
    def disabled_nodes_path(self):
        return os.path.join(self.runtime_dir, DISABLED_NODES_FILE)

    @property
    def node_chains_path(self):
        return os.path.join(self.runtime_dir, NODE_CHAINS_FILE)

    @property
    def last_delays_path(self):
        return os.path.join(self.runtime_dir, LAST_DELAYS_FILE)

    @property
    def ipq_path(self):
        return os.path.join(self.runtime_dir, IPQ_FILE)

    @property
    def sources_index_path(self):
        return os.path.join(self.configs_dir, SOURCES_INDEX_FILE)

    @property
    def history_prune_state_path(self):
        return os.path.join(self.history_dir, HISTORY_PRUNE_STATE_FILE)

    @property
    def ports_conf_path(self):
        return os.path.join(self.configs_dir, PORTS_CONF_FILE)

    @property
    def lock_path(self):
        return os.path.join(self.runtime_dir, STATE_LOCK_FILE)

    def relative(self, rel):
        """把 ``runtime/...`` 相对路径解析为绝对路径。"""
        return os.path.join(self.root, *str(rel).split("/"))

    def with_db_path(self, db_path):
        return StatePaths(self.root, db_path=db_path)
