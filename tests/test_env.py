"""环境变量优先于 .env 的门禁（Docker 部署靠它）。

2026-12-12 做 Docker 支持时改的：面板原来只认根目录的 `.env`，容器里得挂一个文件进去；
现在先读 `.env`、再用真实环境变量覆盖，`docker run -e MPOOL_TOKEN=...` 直接可用。
这条行为没有门禁的话，下一个人「顺手把 load_env 改回只读文件」不会有人发现——
容器起来后 token 是空的，面板对所有人 401，看起来像「容器坏了」。
"""
import os
import tempfile
import unittest
from unittest import mock

import server


class TestEnvOverridesDotEnv(unittest.TestCase):
    def setUp(self):
        self._old_root = server.ROOT
        self._old_env = dict(server.ENV)
        self._tmp = tempfile.TemporaryDirectory()
        server.ROOT = self._tmp.name
        server.ENV.clear()
        with open(os.path.join(self._tmp.name, ".env"), "w", encoding="utf-8") as fh:
            fh.write("# 注释\nMPOOL_TOKEN=from-file\nMPOOL_PORT=8006\n")

    def tearDown(self):
        server.ROOT = self._old_root
        server.ENV.clear()
        server.ENV.update(self._old_env)
        self._tmp.cleanup()

    def test_dotenv_values_load(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in list(os.environ):
                if key.startswith("MPOOL_"):
                    del os.environ[key]
            server.load_env()
        self.assertEqual(server.ENV.get("MPOOL_TOKEN"), "from-file")
        self.assertEqual(server.ENV.get("MPOOL_PORT"), "8006")

    def test_real_env_wins(self):
        with mock.patch.dict(os.environ, {"MPOOL_TOKEN": "from-env"}, clear=False):
            server.load_env()
        self.assertEqual(server.ENV.get("MPOOL_TOKEN"), "from-env")
        # 没被环境变量覆盖的仍然来自文件
        self.assertEqual(server.ENV.get("MPOOL_PORT"), "8006")

    def test_env_only_without_dotenv_file(self):
        os.unlink(os.path.join(self._tmp.name, ".env"))
        with mock.patch.dict(os.environ, {"MPOOL_TOKEN": "only-env"}, clear=False):
            server.load_env()
        self.assertEqual(server.ENV.get("MPOOL_TOKEN"), "only-env")

    def test_non_mpool_vars_do_not_leak(self):
        # 只收 MPOOL_ 前缀：容器里 PATH/HOME/TZ 一大堆，混进 ENV 会被当成配置项
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin", "TZ": "Asia/Shanghai"}, clear=False):
            server.load_env()
        self.assertNotIn("PATH", server.ENV)
        self.assertNotIn("TZ", server.ENV)


if __name__ == "__main__":
    unittest.main()
