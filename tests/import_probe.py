"""Subprocess import-purity probe with full-tree snapshots and audit hook.

Both guard suites share this helper so a regression cannot hide behind a
narrow ``runtime/``/``configs/`` snapshot or a module-level read of ``.env``.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

SENTINEL_ENV = "MPOOL_TOKEN=must-not-load-sentinel\n"

TOP_LEVEL_IGNORE = {
    ".git", ".gitnexus", ".venv", "bin", "runtime", "configs", ".local",
    ".pytest_cache", "node_modules",
}

PROBE_SCRIPT = r'''
import importlib, json, os, socket, subprocess, sys, threading, urllib.request

root = sys.argv[1]
cwd = os.getcwd()
sentinel = os.path.join(root, ".env")
before_env = dict(os.environ)

def boom(*args, **kwargs):
    raise AssertionError("forbidden side effect during import: %r" % (args,))

subprocess.check_output = boom
subprocess.Popen = boom
subprocess.run = boom
os.system = boom
urllib.request.urlopen = boom
urllib.request.build_opener = boom
socket.create_connection = boom
threading.Thread.start = boom

def audit(event, args):
    if event == "open":
        path, mode, flags = args
        try:
            path = os.path.abspath(os.fspath(path))
        except Exception:
            return
        if os.path.basename(path) == ".env" or path == sentinel:
            raise AssertionError("forbidden .env read during import: %s" % path)
        if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
            raise AssertionError("forbidden file write during import: %s (%s)" % (path, mode))
        write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if isinstance(flags, int) and (flags & write_flags):
            raise AssertionError("forbidden file write during import: %s (flags=%s)" % (path, flags))
    elif event in ("os.mkdir", "os.makedirs", "os.rmdir", "os.remove", "os.rename",
                   "os.replace", "os.unlink", "os.link", "os.symlink", "os.truncate",
                   "os.chmod", "os.chown", "os.utime"):
        raise AssertionError("forbidden filesystem mutation during import: %s %r" % (event, args))
    elif event in ("subprocess.Popen", "os.system", "os.spawn", "os.exec",
                   "os.fork", "socket.connect", "socket.getaddrinfo",
                   "socket.bind", "urllib.Request"):
        raise AssertionError("forbidden external/network side effect during import: %s" % event)

sys.addaudithook(audit)
sys.path.insert(0, root)
import server
import mihomo_mgr
modules = []
for dirpath, dirs, names in os.walk(os.path.join(root, "mihomo_pool")):
    dirs.sort()
    for name in sorted(names):
        if name.endswith(".py"):
            rel = os.path.relpath(os.path.join(dirpath, name), root)
            mod = rel[:-3].replace(os.sep, ".")
            if mod.endswith(".__init__"):
                mod = mod[:-len(".__init__")]
            modules.append(mod)
for mod in modules:
    importlib.import_module(mod)
for bad in ("POOL", "ENV", "TOKEN", "PANEL_VERSION", "PUBLIC_IP_CACHE"):
    if hasattr(server, bad):
        raise AssertionError("server.py exposes module global %s" % bad)
threads = [t.name for t in threading.enumerate() if t is not threading.main_thread()]
if threads:
    raise AssertionError("import started threads: %r" % threads)
if dict(os.environ) != before_env:
    raise AssertionError("import mutated environment")
if any("must-not-load-sentinel" in str(v) for v in os.environ.values()):
    raise AssertionError("sentinel .env leaked into environment")
print(json.dumps({"ok": True, "modules": len(modules) + 2}))
'''


def tree_snapshot(root):
    """Return a recursive content snapshot of *root* (dirs + file hashes/mtimes)."""
    out = {}
    for dirpath, dirs, names in os.walk(root):
        dirs.sort()
        for name in sorted(dirs):
            rel = os.path.relpath(os.path.join(dirpath, name), root)
            out[rel] = ("dir",)
        for name in sorted(names):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            try:
                st = os.stat(full)
                h = hashlib.sha256()
                with open(full, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(chunk)
                out[rel] = ("file", st.st_size, st.st_mtime_ns, h.hexdigest())
            except OSError as exc:
                out[rel] = ("error", repr(exc))
    return out


def copy_repo_tree(src, dst):
    """Copy a working tree for a sandboxed probe, never copying real .env/runtime."""
    src_abs = os.path.abspath(src)

    def ignore(dirpath, names):
        rel = os.path.relpath(os.path.abspath(dirpath), src_abs)
        ignored = set()
        for name in names:
            if name in ("__pycache__",) or name.endswith(".pyc"):
                ignored.add(name)
            elif rel == "." and (name in TOP_LEVEL_IGNORE or name.startswith(".env")):
                ignored.add(name)
        return ignored

    shutil.copytree(src, dst, ignore=ignore)
    return dst


def snapshot_diff(before, after):
    changed = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            changed.append(key)
    return changed


def _read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def run_clean_import_probe(src_root, timeout=60):
    """Copy *src_root* to a temp repo, write sentinel .env files, import all modules.

    Returns a dict with the CompletedProcess plus full-tree snapshot diffs for the
    repo copy and the separate clean cwd.
    """
    with tempfile.TemporaryDirectory() as base:
        repo = os.path.join(base, "repo")
        cwd = os.path.join(base, "cwd")
        os.makedirs(cwd)
        copy_repo_tree(src_root, repo)
        for target in (os.path.join(repo, ".env"), os.path.join(cwd, ".env")):
            with open(target, "w", encoding="utf-8") as fh:
                fh.write(SENTINEL_ENV)
        before_repo = tree_snapshot(repo)
        before_cwd = tree_snapshot(cwd)
        with open(os.path.join(repo, ".env"), "rb") as fh:
            before_sentinel = fh.read()
        env = dict(os.environ)
        for key in list(env):
            if key.startswith("MPOOL_"):
                del env[key]
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-B", "-c", PROBE_SCRIPT, repo],
            cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        after_repo = tree_snapshot(repo)
        after_cwd = tree_snapshot(cwd)
        return {
            "proc": proc,
            "repo_changed": snapshot_diff(before_repo, after_repo),
            "cwd_changed": snapshot_diff(before_cwd, after_cwd),
            "sentinel_unchanged": before_sentinel == _read_bytes(
                os.path.join(repo, ".env")),
        }
