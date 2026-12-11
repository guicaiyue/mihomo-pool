"""systemd 守护相关文件的门禁：unit 模板、安装脚本、start/stop 的委派。

2026-12-11 线上：面板和内核跑在一个 agent 命令的 transient scope 里，
机器上没有 unit 也没有 cron，会话一结束就没人管了。这里守住三件事：
unit 直接跑前台进程（不是 start.sh）、安装脚本能渲染绝对路径、start/stop 认委派。
"""
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIT = os.path.join(ROOT, "deploy", "mihomo-pool.service")
INSTALL = os.path.join(ROOT, "deploy", "install-unit.sh")


class TestSystemdUnit(unittest.TestCase):
    def test_unit_runs_server_in_foreground(self):
        with open(UNIT, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("Type=simple", text)
        self.assertIn("Restart=always", text)
        self.assertIn("ExecStart=__PROJECT_DIR__/.venv/bin/python __PROJECT_DIR__/server.py", text)
        self.assertIn("WantedBy=default.target", text)
        # start.sh 是 setsid nohup 起完就退出的：拿它当 ExecStart，systemd 会当服务已结束。
        exec_lines = [ln for ln in text.splitlines() if ln.startswith("ExecStart=")]
        self.assertEqual(len(exec_lines), 1, "unit 里应该只有一条 ExecStart")
        self.assertNotIn("start.sh", exec_lines[0])
        # 面板是内核父进程：停服务要整组收掉，别留孤儿 mihomo。
        self.assertIn("KillMode=control-group", text)
        self.assertNotIn("Restart=on-failure", text)

    def test_install_renders_absolute_paths(self):
        with tempfile.TemporaryDirectory() as d:
            out = subprocess.run(
                ["bash", INSTALL, "--dir", d, "--name", "mp-unit-test", "--print"],
                capture_output=True, text=True, check=True,
            ).stdout
        self.assertIn("WorkingDirectory=%s" % d, out)
        self.assertIn("ExecStart=%s/.venv/bin/python %s/server.py" % (d, d), out)
        self.assertNotIn("__PROJECT_DIR__", out)

    def test_scripts_are_syntactically_valid(self):
        for name in ("deploy/install-unit.sh", "start.sh", "stop.sh"):
            path = os.path.join(ROOT, name)
            proc = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, "%s 语法错误: %s" % (name, proc.stderr))
        self.assertTrue(os.access(INSTALL, os.X_OK), "安装脚本要可执行")

    def test_start_and_stop_delegate_to_systemd(self):
        for name in ("start.sh", "stop.sh"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn(".systemd-unit", text, "%s 没认安装脚本写的 unit 名" % name)
            self.assertIn("systemctl --user", text, "%s 没转给 systemctl" % name)


if __name__ == "__main__":
    unittest.main()
