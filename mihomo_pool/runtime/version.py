"""Panel build identification without import-time side effects."""
import datetime
import os
import subprocess


def panel_version(root, env=None, environ=None):
    """Identify the panel build: image commit, git checkout, or file mtime."""
    if not isinstance(root, str) or not root.strip():
        raise ValueError("panel_version 需要根目录")
    env_map = env or {}
    source_env = os.environ if environ is None else environ
    build = (source_env.get("MPOOL_BUILD_COMMIT")
             or env_map.get("MPOOL_BUILD_COMMIT") or "").strip()
    if build:
        return {"commit": build[:12], "date": "", "source": "image", "dirty": False}
    try:
        sha = subprocess.check_output(
            ["git", "-C", root, "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL, timeout=5,
        ).decode("utf-8", "replace").strip()
        when = subprocess.check_output(
            ["git", "-C", root, "log", "-1", "--format=%ci"],
            stderr=subprocess.DEVNULL, timeout=5,
        ).decode("utf-8", "replace").strip()
        try:
            dirty = bool(subprocess.check_output(
                ["git", "-C", root, "status", "--porcelain"],
                stderr=subprocess.DEVNULL, timeout=5,
            ).strip())
        except (OSError, subprocess.SubprocessError):
            dirty = False
        if sha:
            return {"commit": sha + ("+dirty" if dirty else ""),
                    "date": when[:16], "source": "git", "dirty": dirty}
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        when = datetime.datetime.fromtimestamp(
            os.path.getmtime(os.path.join(root, "index.html"))
        ).strftime("%Y-%m-%d %H:%M")
    except OSError:
        when = ""
    return {"commit": "", "date": when, "source": "mtime", "dirty": None}
