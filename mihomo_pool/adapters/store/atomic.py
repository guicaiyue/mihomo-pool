"""原子写/文件证据/哈希小工具。"""
import hashlib
import json
import os
import time


def ensure_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def ensure_private_dir(path, mode=0o700):
    if not os.path.isdir(path):
        os.makedirs(path, mode=mode, exist_ok=True)
    os.chmod(path, mode)
    return path


def fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(path, data, mode=0o600):
    """tmp + fsync + os.replace，失败不污染上一份。"""
    ensure_parent(path)
    tmp = "%s.tmp-%d-%d" % (path, os.getpid(), time.time_ns())
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    fsync_dir(os.path.dirname(os.path.abspath(path)))
    return True


def write_if_changed_bytes(path, data, mode=0o600):
    if os.path.isfile(path):
        try:
            with open(path, "rb") as fh:
                same = fh.read() == data
        except OSError:
            same = False
        if same:
            if (os.stat(path).st_mode & 0o777) != mode:
                os.chmod(path, mode)
            return False
    atomic_write_bytes(path, data, mode=mode)
    return True


def atomic_write_text(path, text, mode=0o600):
    return atomic_write_bytes(path, str(text).encode("utf-8"), mode=mode)


def atomic_write_json(path, data, *, indent=None, ensure_ascii=False,
                      mode=0o600, sort_keys=False):
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent,
                      sort_keys=sort_keys)
    return atomic_write_text(path, text, mode=mode)


def quarantine_file(path, ts):
    """把坏文件整份挪到 <name>.broken-<ts>[-n]，返回证据文件名或 None。"""
    if not os.path.exists(path):
        return None
    stamp = int(ts)
    for i in range(1000):
        suffix = "-%d" % i if i else ""
        candidate = "%s.broken-%d%s" % (path, stamp, suffix)
        if os.path.exists(candidate):
            continue
        try:
            os.replace(path, candidate)
        except OSError:
            return None
        return os.path.basename(candidate)
    return None


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()
