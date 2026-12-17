#!/usr/bin/env python3
"""快速门禁：纯领域单测 + 架构/契约静态守卫（目标 ≤3s）。

**不是合并判据**，只给改代码的人一条秒级回路：动 `mihomo_pool/domain/*` 或改
`mihomo_mgr.py` 的委托层之后，先跑这个看判据有没有当场破掉，再跑 `run_all.py`。

只加三层，且每层都不碰网络、内核、子进程、真实 `runtime/`：

· ``test_domain_m1_2``：domain 的差分与红线（纯函数，毫秒级）；
· ``test_architecture``：AST 静态守卫（分层/规模/无 import 副作用/domain 无 IO）；
· ``test_contract``：接口/字段契约快照（纯读文件，不起服务、不连 controller）。

它和 `run_all.py` 守着同一条规矩：**SKIP 不算通过**——一个没验的用例在这条回路里
和失败一样红，否则「快速绿」会变成「什么都没验」。
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

modules = ["test_domain_m1_2", "test_architecture", "test_contract"]

started = time.time()
loader = unittest.TestLoader()
suite = unittest.TestSuite()
for name in modules:
    suite.addTests(loader.loadTestsFromName(name))
result = unittest.TextTestRunner(verbosity=1).run(suite)
elapsed = time.time() - started

total = result.testsRun
failed = len(result.failures) + len(result.errors)
skipped = list(result.skipped or [])
passed = total - failed - len(skipped)
print("mihomo-pool fast tests: %d/%d passed, %.2fs%s"
      % (passed, total, elapsed, (", %d skipped" % len(skipped)) if skipped else ""))
if skipped:
    print("")
    print("SKIP 不算通过（%d 条没验）：" % len(skipped))
    for test, reason in skipped:
        print("  - %s :: %s" % (test.id(), reason))
    if os.environ.get("MPOOL_ALLOW_SKIP") == "1":
        print("MPOOL_ALLOW_SKIP=1：按豁免处理——这一条回路没有验它们，别当绿。")
    else:
        print("装齐工具再跑（node、bin/mihomo），确知是环境限制就用 "
              "MPOOL_ALLOW_SKIP=1 显式豁免。")
        sys.exit(1)
# 目标是 ≤3s；超了要说出来（不因此判失败：判据是「验过没有」，不是快慢）。
if elapsed > 3.0:
    print("注意：run_fast 用时 %.2fs，超过 3s 目标——先看是不是新加了 IO 用例。" % elapsed)
sys.exit(1 if failed else 0)
