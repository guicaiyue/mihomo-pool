"""Write configs/local-node.yaml from the injected application."""
import os

import mihomo_mgr as mgr_mod


def save_local_node_file(app, text=None):
    """Write local-node.yaml; never write when no connectable node exists."""
    if text is None:
        pool = app.pool
        try:
            text = pool.local_node_yaml(app.public_ip(), pool.cf_domain())
        except mgr_mod.LocalNodeUnavailable as exc:
            app.log("local-node.yaml 不生成：%s" % exc)
            return None
    try:
        path = os.path.join(app.config.root, "configs", "local-node.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path
    except Exception as exc:
        app.log("save local-node.yaml failed: %r" % exc)
        return None
