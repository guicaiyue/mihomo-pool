#!/usr/bin/env python3
"""mihomo-pool management API + panel entrypoint."""
import os
import sys

USAGE = (
    "usage: server.py [--help]\n\n"
    "mihomo-pool panel/API entrypoint. Without arguments it loads .env and\n"
    "starts the HTTP server on MPOOL_PORT (default 8006)."
)


def main(argv=None):
    """Thin entrypoint: parse args, load config, compose app, serve."""
    args = list(sys.argv[1:] if argv is None else argv)
    if "-h" in args or "--help" in args:
        print(USAGE)
        return 0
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
