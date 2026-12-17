"""跨进程启动/迁移互斥锁（flock，不删除锁文件避免 inode 竞争）。"""
import fcntl
import os
import threading
import time

from . import atomic
from .errors import StoreBusyError

# (thread_ident, 绝对锁路径) 元组：只重绑定、不就地改，保持 import 期无可变单例。
_HELD = ()


def _held_key(paths):
    return (threading.get_ident(), os.path.abspath(paths.lock_path))


def _mark_held(key):
    global _HELD
    _HELD = _HELD + (key,)


def _unmark_held(key):
    global _HELD
    _HELD = tuple(item for item in _HELD if item != key)


class _StartupLock:
    """``with startup_lock(paths)``：独占 ``runtime/state.lock``。

    同线程嵌套可重入（迁移里再调 startup_lock 不会自锁），跨进程 poll 等待到
    ``timeout`` 秒后抛 ``StoreBusyError``（明确的可恢复错误，不是静默继续）。
    """

    def __init__(self, paths, *, timeout=30.0, poll=0.05):
        self.paths = paths
        self.timeout = float(timeout)
        self.poll = float(poll)
        self.lock_path = paths.lock_path
        self.key = _held_key(paths)
        self.fd = None
        self.reentrant = False

    def __enter__(self):
        if self.key in _HELD:
            self.reentrant = True
            return self.lock_path
        atomic.ensure_private_dir(os.path.dirname(self.lock_path), 0o700)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            self._acquire(fd)
            os.ftruncate(fd, 0)
            os.write(fd, ("pid=%d\n" % os.getpid()).encode("ascii"))
            os.fsync(fd)
            os.chmod(self.lock_path, 0o600)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        _mark_held(self.key)
        return self.lock_path

    def _acquire(self, fd):
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise StoreBusyError(
                        "另一进程正在启动/迁移 state（锁 %s 等待 %.1fs 超时）；"
                        "请等待其结束后重试"
                        % (self.lock_path, self.timeout)) from None
                time.sleep(self.poll)

    def __exit__(self, exc_type, exc, tb):
        if self.reentrant:
            return False
        _unmark_held(self.key)
        try:
            if self.fd is not None:
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
        return False


def startup_lock(paths, *, timeout=30.0, poll=0.05):
    """返回 ``runtime/state.lock`` 的独占锁上下文。"""
    return _StartupLock(paths, timeout=timeout, poll=poll)
