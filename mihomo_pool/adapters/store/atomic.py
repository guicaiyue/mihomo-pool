"""原子写/文件证据/哈希小工具。"""
import hashlib
import json
import os
import time

from .errors import StoreError


def ensure_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def ensure_private_dir(path, mode=0o700):
    if os.path.islink(path):
        raise StoreError(
            "拒绝把符号链接当私有目录（不跟随 chmod）：%s" % path)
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


def _open_private_tmp(path, mode):
    ensure_parent(path)
    for attempt in range(50):
        tmp = "%s.tmp-%d-%d" % (path, os.getpid(),
                                time.time_ns() + attempt)
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            return tmp, fd
        except FileExistsError:
            continue
    raise StoreError("无法创建唯一临时文件：%s" % path)


def atomic_write_bytes(path, data, mode=0o600):
    """唯一 tmp（创建即 mode）+ fsync + os.replace；拒绝符号链接。"""
    if os.path.islink(path):
        raise StoreError("拒绝写入符号链接状态文件：%s" % path)
    tmp, fd = _open_private_tmp(path, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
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
    if os.path.islink(path):
        raise StoreError("拒绝改写符号链接状态文件：%s" % path)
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
        if not os.path.islink(candidate):
            try:
                os.chmod(candidate, 0o600)
            except OSError:
                pass
        return os.path.basename(candidate)
    return None


def write_evidence_bytes(path, data, ts):
    """把内存里的原始字节写成 ``<path>.broken-<ts>[-n]`` 证据（0600、不覆盖）。"""
    stamp = int(ts)
    for i in range(1000):
        suffix = "-%d" % i if i else ""
        candidate = "%s.broken-%d%s" % (path, stamp, suffix)
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        except OSError:
            return None
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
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
