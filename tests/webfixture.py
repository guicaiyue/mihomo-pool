"""Shared explicit-injection fixtures for migrated HTTP tests."""
from mihomo_pool.runtime.app import create_app
from mihomo_pool.runtime.config import Config

FAKE_PANEL_VERSION = {
    "commit": "0123456789ab",
    "date": "",
    "source": "git",
    "dirty": False,
}


def make_config(root, token="", subconverter="", **kwargs):
    """Build a validated config for tests without touching the real checkout."""
    return Config(root=root, host="127.0.0.1", token=token,
                  subconverter=subconverter, **kwargs)


def make_app(pool, config, log=None, panel_version=None, public_ip_probe=None,
             importer=None):
    """Build an explicit App around a fake/temp pool and config."""
    pv = dict(FAKE_PANEL_VERSION) if panel_version is None else panel_version
    return create_app(config, pool=pool, log=log, public_ip_probe=public_ip_probe,
                      importer=importer, panel_version=pv)
