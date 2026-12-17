"""Composition root: build App and wire Pool, sources, probe, views."""
import datetime

import mihomo_mgr as mgr_mod

from mihomo_pool.adapters.probe.public_ip import PublicIpProbe
from mihomo_pool.adapters.sources.fetch import SourceImporter
from mihomo_pool.adapters.web import views
from mihomo_pool.runtime import localnode, version
from mihomo_pool.runtime.config import Config


def default_log(msg):
    print("[%s] %s" % (datetime.datetime.now().strftime("%m-%d %H:%M:%S"), msg), flush=True)


def build_pool(config, log):
    """Construct the real Pool explicitly from validated config."""
    return mgr_mod.Pool(
        root=config.root,
        bin_path=config.bin_path,
        controller_addr=config.controller,
        log=log,
        mixed_port=config.mixed_port,
        vless_port=config.vless_port,
        cfws_port=config.cfws_port,
        ipq_port=config.ipq_port,
        port_range=config.port_range or None,
        history_max_files=config.history_max_files,
        history_max_bytes=config.history_max_bytes,
    )


class App:
    """Explicit application object passed to handler/runtime."""

    def __init__(self, config, pool, log, probe, importer, panel_version):
        self.config = config
        self.pool = pool
        self.log = log
        self.probe = probe
        self.importer = importer
        self.panel_version = panel_version

    def public_ip(self):
        return self.probe.get()

    def public_ip_info(self):
        return self.probe.info()

    def convert_or_explain(self, data, url):
        return self.importer.convert_or_explain(data, url)

    def fetch_source(self, url):
        return self.importer.fetch_source(url)

    def save_local_node_file(self, text=None):
        return localnode.save_local_node_file(self, text)

    def local_view(self, headers):
        return views.local_view(self, headers)


def create_app(config, pool=None, log=None, public_ip_probe=None, importer=None,
               panel_version=None):
    """Build App from explicit config; fail closed on missing/invalid config."""
    if not isinstance(config, Config):
        raise ValueError("create_app 需要显式 Config")
    config.validate()
    log_fn = log or default_log
    if pool is None:
        pool = build_pool(config, log_fn)
    probe = public_ip_probe or PublicIpProbe(config, log=log_fn)
    source_importer = importer or SourceImporter(config, log=log_fn)
    pv = (panel_version if panel_version is not None
          else version.panel_version(config.root, env=config.env))
    app = App(config, pool, log_fn, probe, source_importer, pv)
    app.pool.source_fetcher = app.fetch_source
    return app
