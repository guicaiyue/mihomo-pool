"""跨进程启动/迁移互斥锁（flock，不删除锁文件避免 inode 竞争）。"""
import contextlib
import fcntl
import os
import threading
import time

from . import atomic
from .errors import StoreBusyError

_HELD = {}


def _held_for_thread():
    ident = threading.get_ident()
    if ident not in _HELD:
        _HELD[ident] = set()
    return _HELD[ident]


@contextlib.contextmanager
def startup_lock(paths, *, timeout=30.0, poll=0.05):
    """独占 runtime/state.lock；同线程嵌套可重入，跨进程等待超时报错。"""
    lock_path = paths.lock_path
    key = os.path.abspath(lock_path)
    held = _held_for_thread()
    if key in held:
        yield lock_path
        return
    atomic.ensure_private_dir(os.path.dirname(lock_path), 0o700)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        deadline = time.monotonic() + float(timeout)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise StoreBusyError(
                        "另一进程正在启动/迁移 state（锁 %s 等待 %.1fs 超时）；"
                        "请等待其结束后重试" % (lock_path, float(timeout))
                    ) from None
                time.sleep(poll)
        os.ftruncate(fd, 0)
        os.write(fd, ("pid=%d\n" % os.getpid()).encode("ascii"))
        os.fsync(fd)
        os.chmod(lock_path, 0o600)
        held.add(key)
        yield lock_path
    finally:
        held.discard(key)
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)
