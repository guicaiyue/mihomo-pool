#!/usr/bin/env python3
"""门禁总入口：单测 + 面板冒烟 + 样式自查。

两条硬规矩（都是吃过亏换来的）：

1. **SKIP 不算通过**。`unittest` 把 `skipTest` 的用例算进 testsRun 却不算失败，
   于是一份缺 `bin/mihomo`（内核用例）或没有 node（面板用例）的环境跑出来照样是
   绿的——2026-12-11 在干净 worktree 里就这么「全绿」过一次。现在跳过的用例会
   单独列出来，并让门禁失败；确知是环境限制时用 `MPOOL_ALLOW_SKIP=1` 显式豁免。
2. **判据只能是导出码**。本文件只负责加载用例，退出码 1 = 不能合。
"""
import os
import sys
import unittest
from contextlib import contextmanager

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

modules = ["test_mgr", "test_api", "test_controller", "test_systemd", "test_docs",
           "test_env", "test_docker", "test_panel_js", "test_listeners_watch"]


@contextmanager
def _state_writes_serialized():
    """并行跑两套门禁时，`import server` 会在同一份 runtime/ 里建 Pool 并重写状态文件。

    `Pool.__init__` 每次都会重写 `local.json` 与 `secret`，而 `_write_state_text` 的
    临时文件名固定是 `<path>.tmp`：两个进程同时写，先完成的那个把 tmp rename 掉，
    后一个就 ENOENT——这与端口无关，是「同一个工作树里两套门禁」的第二处共享写。
    这里只在**加载测试模块**这一小段给两个写盘函数加一把跨进程文件锁（锁文件在
    runtime/ 下，同一工作树的两套门禁共用）；import 完立刻还原，产品实现在用例里
    一个字节都没变。
    """
    import fcntl
    import mihomo_mgr

    lock_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "runtime", ".state-write.lock")
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    lock = open(lock_path, "a+")

    def wrap(fn):
        def locked(*args, **kwargs):
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                return fn(*args, **kwargs)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        return locked

    orig_text = mihomo_mgr.Pool._write_state_text
    orig_bytes = mihomo_mgr.Pool._write_state_bytes
    mihomo_mgr.Pool._write_state_text = staticmethod(wrap(orig_text))
    mihomo_mgr.Pool._write_state_bytes = staticmethod(wrap(orig_bytes))
    try:
        yield
    finally:
        mihomo_mgr.Pool._write_state_text = staticmethod(orig_text)
        mihomo_mgr.Pool._write_state_bytes = staticmethod(orig_bytes)
        lock.close()


loader = unittest.TestLoader()
suite = unittest.TestSuite()
with _state_writes_serialized():
    for name in modules:
        suite.addTests(loader.loadTestsFromName(name))
runner = unittest.TextTestRunner(verbosity=1)
result = runner.run(suite)
total = result.testsRun
failed = len(result.failures) + len(result.errors)
skipped = list(result.skipped or [])
passed = total - failed - len(skipped)
print("mihomo-pool tests: %d/%d passed%s"
      % (passed, total, (", %d skipped" % len(skipped)) if skipped else ""))
if skipped:
    print("")
    print("SKIP 不算通过（%d 条没验）：" % len(skipped))
    for test, reason in skipped:
        print("  - %s :: %s" % (test.id(), reason))
    if os.environ.get("MPOOL_ALLOW_SKIP") == "1":
        print("MPOOL_ALLOW_SKIP=1：上面这些按豁免处理——这一轮它们没有验，别当绿。")
    else:
        print("装齐工具再跑（node、bin/mihomo、完整 git 检出），"
              "确知是环境限制就用 MPOOL_ALLOW_SKIP=1 显式豁免。")
        sys.exit(1)
sys.exit(1 if failed else 0)
