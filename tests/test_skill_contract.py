"""item 215：三个 mihomopool 项目 skill 的契约守卫。

项目治理把退回边界写进 skill，但文本文档最容易「写漏/被改没」而门禁看不出来。
这里用静态关键词断言把必填章节钉住，并给 helper 配一条负例自测，确保缺项时
真的会失败而不是静默通过。
"""
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS = os.path.join(ROOT, ".dsh", "skills")

# 四类边界（dev / check 两个 skill 都必须点到，防止只剩口号）。
BOUNDARY_MARKERS = (
    "历史恢复",
    "ipq_enabled=0",
    "info_ts",
    "last_ok_ts",
    "diff.analysis",
    "cron",
    "0 0 31 2 *",
)

REQUIRED = {
    "mihomopool-dev": (
        "影响面清单",
        "负例测试",
        "已加载",
        "开工前",
        "修复前必须红",
        "修复后转绿",
    ) + BOUNDARY_MARKERS,
    "mihomopool-check": (
        "不变量",
        "反例实验",
        "已加载",
        "独立从 diff",
        "必查四类边界",
        "退回",
    ) + BOUNDARY_MARKERS,
    "mihomopool-release": (
        "隔离前置",
        "18077",
        "iso/code",
        "iso-build-commit",
        "iso-reset.sh",
        "RC=0",
        "panel_version",
        "iso/fixtures_server.py",
        "21010",
        "sub-29",
        "cron-diff",
        "worker",
        "重试",
        "接管",
        "rules.mjs runs",
        "agent-autoloop why",
        "item-owner.py",
        "release",
        "reclaim",
        "并行",
        "不占 8006",
        "prod_postcheck.py",
    ),
}


def missing_markers(path, markers):
    """返回文件里缺失的必填关键词；文件读不到时抛出，避免把缺文件当通过。"""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    return [m for m in markers if m not in text]


def skill_path(name):
    return os.path.join(SKILLS, name, "SKILL.md")


class TestSkillContractGuard(unittest.TestCase):
    def test_helper_flags_missing_markers_and_missing_file(self):
        # helper 负例自测：少一个关键词必须能报出来，文件不存在必须抛错。
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "SKILL.md")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("只有一句占位说明")
            self.assertEqual(["影响面清单", "已加载"],
                             missing_markers(path, ["影响面清单", "已加载"]))
            with self.assertRaises(FileNotFoundError):
                missing_markers(os.path.join(d, "nope.md"), ["x"])

    def test_supported_skill_files_exist(self):
        for name in REQUIRED:
            path = skill_path(name)
            self.assertTrue(os.path.isfile(path),
                            "缺少项目 skill：%s" % os.path.relpath(path, ROOT))

    def test_dev_skill_requires_impact_list_negative_tests_and_loaded_line(self):
        path = skill_path("mihomopool-dev")
        missing = missing_markers(path, REQUIRED["mihomopool-dev"])
        self.assertEqual([], missing,
                         "mihomopool-dev 缺必填章节/关键词：%s" % ", ".join(missing))

    def test_check_skill_requires_invariant_counterexample_and_four_boundaries(self):
        path = skill_path("mihomopool-check")
        missing = missing_markers(path, REQUIRED["mihomopool-check"])
        self.assertEqual([], missing,
                         "mihomopool-check 缺必填章节/关键词：%s" % ", ".join(missing))

    def test_release_skill_requires_isolation_prereq_and_worker_takeover(self):
        path = skill_path("mihomopool-release")
        missing = missing_markers(path, REQUIRED["mihomopool-release"])
        self.assertEqual([], missing,
                         "mihomopool-release 缺必填章节/关键词：%s" % ", ".join(missing))


if __name__ == "__main__":
    unittest.main(verbosity=1)
