#!/usr/bin/env python3
"""mihomo-pool management API + panel entrypoint."""
import argparse
import os
import sys

USAGE = (
    "usage: server.py [--help]\n\n"
    "mihomo-pool panel/API entrypoint. Without arguments it loads .env and\n"
    "starts the HTTP server on MPOOL_PORT (default 8006)."
)


def _parse_args(argv):
    """Return an exit code for help/invalid args, or None when serving."""
    if argv in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    parser = argparse.ArgumentParser(
        prog="server.py", usage="server.py [--help]", add_help=False)
    try:
        parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    return None


def main(argv=None):
    """Thin entrypoint: parse args, load config, compose app, serve."""
    args = list(sys.argv[1:] if argv is None else argv)
    early = _parse_args(args)
    if early is not None:
        return early
    root = os.path.dirname(os.path.abspath(__file__))
    from mihomo_pool.runtime.app import create_app
    from mihomo_pool.runtime.config import load_config, load_env
    from mihomo_pool.runtime.server import make_server
    env = load_env(root)
    config = load_config(root, env=env)
    app = create_app(config)
    server = make_server(app, config)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
