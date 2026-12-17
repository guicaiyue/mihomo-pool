"""状态文件路径与文件名常量（旧格式 + 新 DB/manifest）。"""
import os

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

    def relative(self, rel):
        """把 ``runtime/...`` 相对路径解析为绝对路径。"""
        return os.path.join(self.root, *str(rel).split("/"))

    def with_db_path(self, db_path):
        return StatePaths(self.root, db_path=db_path)
