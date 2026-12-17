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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

modules = ["test_mgr", "test_api", "test_import_convert", "test_controller", "test_systemd",
           "test_docs", "test_env", "test_docker", "test_panel_js", "test_listeners_watch",
           "test_portpool", "test_contract", "test_architecture", "test_skill_contract",
           "test_prod_postcheck", "test_composition_root", "test_domain_m1_2",
           "test_store_migration", "test_store_sidecars"]
loader = unittest.TestLoader()
suite = unittest.TestSuite()

# 模块加载不再写 runtime/ 或持 import flock：server.py / mihomo_pool.* import 都无副作用。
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
