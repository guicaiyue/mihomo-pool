"""环境变量优先于 .env 的门禁（Docker 部署靠它）。

2026-12-12 做 Docker 支持时改的：面板原来只认根目录的 `.env`，容器里得挂一个文件进去；
现在先读 `.env`、再用真实环境变量覆盖，`docker run -e MPOOL_TOKEN=...` 直接可用。
这条行为没有门禁的话，下一个人「顺手把 load_env 改回只读文件」不会有人发现——
容器起来后 token 是空的，面板对所有人 401，看起来像「容器坏了」。
"""
import os
import re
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


class TestControllerPortDefault(unittest.TestCase):
    """控制口默认值只能有一个答案：`127.0.0.1:9095`。

    2026-12-13 的实际状态是两套：NAS 部署件（`deploy/nas/docker-compose.yml`、`deploy/nas/README.md`）
    与线上跑的都是 9095，而仓库根的 `server.py` 兜底、`mihomo_mgr.py` 的 fallback、`.env.example`、
    `deploy.sh` 生成的 `.env`、README 端口表全都还是 9090。照 README 装一台新机器，控制口就和线上
    不是一个口（9090 在开发机上还常被另一个 mihomo 占着，撞上就是「内核起了但面板连不上」）。
    这类「文件看着对、跑起来对不上」的问题靠人记不住，得由门禁把它们绑在一起。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    PORT = "127.0.0.1:9095"

    def read(self, *parts):
        with open(os.path.join(self.ROOT, *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_server_fallback_is_9095(self):
        src = self.read("server.py")
        hit = re.search(r'ENV\.get\("MPOOL_CONTROLLER"\)\s+or\s+"([^"]+)"', src)
        self.assertIsNotNone(hit, "server.py 里找不到控制口兜底值")
        self.assertEqual(hit.group(1), self.PORT)

    def test_kernel_launch_fallback_is_9095(self):
        # 端口那一截读不出来时用它去探控制口；和 server.py 对不上就会出现
        # 「面板按 9095 探、内核按 9090 起」这种各自为政。
        src = self.read("mihomo_mgr.py")
        self.assertIn("port = 9095", src)

    def test_env_example_and_deploy_sh_agree(self):
        self.assertIn("MPOOL_CONTROLLER=%s" % self.PORT, self.read(".env.example"))
        self.assertIn("MPOOL_CONTROLLER=%s" % self.PORT, self.read("deploy.sh"))

    def test_readme_documents_the_same_port(self):
        readme = self.read("README.md")
        self.assertIn("| 9095 | mihomo external-controller", readme)
        self.assertIn("| `MPOOL_CONTROLLER` | %s | mihomo 控制器 |" % self.PORT, readme)

    def test_nas_deploy_uses_the_same_port(self):
        self.assertIn('MPOOL_CONTROLLER: "%s"' % self.PORT,
                      self.read("deploy", "nas", "docker-compose.yml"))
        self.assertIn("MPOOL_CONTROLLER=%s" % self.PORT, self.read("deploy", "nas", "README.md"))

    def test_no_stray_9090_left(self):
        # 逐个文件点名而不是全仓扫：测试自己会提到 9090，历史记录也不该被这条门禁管。
        for parts in (("server.py",), ("mihomo_mgr.py",), (".env.example",), ("deploy.sh",),
                      ("README.md",), ("docker-compose.yml",),
                      ("deploy", "nas", "docker-compose.yml"), ("deploy", "nas", "README.md")):
            body = self.read(*parts)
            self.assertNotIn("9090", body, "%s 里还有 9090：控制口默认值必须全仓对齐到 9095" % "/".join(parts))
