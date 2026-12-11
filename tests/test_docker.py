"""Docker 部署件的门禁：镜像、compose、CI 里的关键约定别在改代码时被悄悄改坏。

2026-12-12 加 Docker 支持时立的两条真教训，恰好都是「文件本身没问题、少了/多了别的东西才出事」：
- `.env` 里有线上 token，`.dockerignore` 漏一条就把秘密打进镜像；
- geo 库必须在内核的 `-d` 目录里（订阅带 GEOSITE 规则时缺了整份配置 400），
  而 runtime 要挂卷、卷会盖掉镜像内容，只能靠入口脚本补——这条链断在哪一环都只在
  「导入订阅」那一步才炸，本地看不出。

判据只认文件里真的写了什么，不认注释里的说法。
"""
import os
import re
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCKERFILE = os.path.join(ROOT, "Dockerfile")
DOCKERIGNORE = os.path.join(ROOT, ".dockerignore")
ENTRYPOINT = os.path.join(ROOT, "deploy", "docker-entrypoint.sh")
COMPOSE = os.path.join(ROOT, "docker-compose.yml")
CI = os.path.join(ROOT, ".github", "workflows", "ci.yml")
DOCKER_CI = os.path.join(ROOT, ".github", "workflows", "docker.yml")
README = os.path.join(ROOT, "README.md")
GEO_FILES = ["geoip.metadb", "geosite.dat"]


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def ignore_entries():
    out = []
    for line in read(DOCKERIGNORE).splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


class TestDockerfile(unittest.TestCase):
    def test_exists_and_pins_kernel_version(self):
        src = read(DOCKERFILE)
        self.assertRegex(src, r"(?m)^ARG MIHOMO_VERSION=v\d+\.\d+\.\d+")
        # CI 从这一行取内核版本，改格式会让 CI 拿不到版本
        self.assertRegex(src, r"(?m)^ARG MIHOMO_VERSION=")

    def test_geo_lives_outside_the_volume(self):
        src = read(DOCKERFILE)
        # geo 库不能落在 /app/runtime：那个目录被挂成卷，挂上就没了
        self.assertIn("/app/geo", src)
        self.assertNotRegex(src, r"mkdir -p /app/runtime\n\s*for f in geoip")
        self.assertIn('VOLUME ["/app/runtime", "/app/configs"]', src)

    def test_healthcheck_and_entrypoint(self):
        src = read(DOCKERFILE)
        self.assertIn("HEALTHCHECK", src)
        self.assertIn("/health", src)
        self.assertIn('ENTRYPOINT ["/app/deploy/docker-entrypoint.sh"]', src)

    def test_kernel_and_geo_are_fetched_at_build_time(self):
        src = read(DOCKERFILE)
        self.assertIn("mihomo-linux-amd64-compatible", src)
        self.assertIn("meta-rules-dat/releases/download", src)
        for name in GEO_FILES:
            self.assertIn(name, src)


class TestDockerignore(unittest.TestCase):
    def test_secrets_and_runtime_stay_out(self):
        entries = ignore_entries()
        for needle in [".env", "runtime", "configs", "bin", ".git", ".venv"]:
            self.assertIn(needle, entries, ".dockerignore 少了 %s" % needle)

    def test_code_needed_by_the_image_is_not_ignored(self):
        entries = ignore_entries()
        for needle in ["server.py", "static", "index.html", "mihomo_mgr.py", "requirements.txt"]:
            self.assertNotIn(needle, entries,
                             ".dockerignore 排除了 %s，镜像里会缺文件" % needle)


class TestEntrypoint(unittest.TestCase):
    def test_executable_with_shebang_and_exec(self):
        self.assertTrue(os.path.exists(ENTRYPOINT))
        self.assertTrue(os.access(ENTRYPOINT, os.X_OK), "入口脚本要可执行（chmod +x）")
        src = read(ENTRYPOINT)
        self.assertTrue(src.startswith("#!/bin/sh"))
        self.assertIn('exec "$@"', src)

    def test_seeds_same_geo_files_as_the_image(self):
        src = read(ENTRYPOINT)
        for name in GEO_FILES:
            self.assertIn(name, src)
        # 只补不覆盖：用户自己放的新版 geo 库不能被镜像里的旧文件盖掉
        self.assertRegex(src, r"if \[ ! -s ")
        self.assertIn("cp ", src)


class TestCompose(unittest.TestCase):
    def setUp(self):
        self.doc = yaml.safe_load(read(COMPOSE))

    def test_service_wiring(self):
        svc = self.doc["services"]["mihomo-pool"]
        env = svc["environment"]
        # token 必须由使用者给，不能有默认值：默认 token 等于没有 token
        self.assertIn("MPOOL_TOKEN", env)
        self.assertIn(":?", str(env["MPOOL_TOKEN"]))
        self.assertEqual(svc["restart"], "unless-stopped")
        joined = " ".join(svc["volumes"])
        self.assertIn("/app/runtime", joined)
        self.assertIn("/app/configs", joined)

    def test_dynamic_ports_use_host_network_by_default(self):
        # 端口条目是运行期动态开的，逐个 publish 没有意义
        svc = self.doc["services"]["mihomo-pool"]
        self.assertEqual(svc.get("network_mode"), "host")


class TestWorkflows(unittest.TestCase):
    def test_ci_runs_the_gate_and_fetches_the_kernel(self):
        doc = yaml.safe_load(read(CI))
        steps = doc["jobs"]["gate"]["steps"]
        runs = "\n".join(str(s.get("run", "")) for s in steps)
        self.assertIn("tests/run_all.py", runs)
        self.assertIn("tools/ui-audit.mjs", runs)
        # 缺 bin/mihomo 时内核测试会 skip，SKIP 不算通过
        self.assertIn("mihomo-linux-amd64-compatible", runs)
        self.assertIn("MIHOMO_VERSION", runs)
        self.assertIn("pull_request", doc[True] if True in doc else doc["on"])

    def test_docker_workflow_publishes_on_version_tags(self):
        src = read(DOCKER_CI)
        doc = yaml.safe_load(src)
        on = doc[True] if True in doc else doc["on"]
        self.assertIn("v*", on["push"]["tags"])
        steps = doc["jobs"]["build"]["steps"]
        joined = "\n".join(str(s.get("uses", "")) + str(s.get("run", "")) for s in steps)
        self.assertIn("build-push-action", joined)
        # 没有 secret 时不推、但要继续构建（tag 上至少证明 Dockerfile 还能用）
        self.assertIn("DOCKERHUB_TOKEN", src)
        # 缺 token 只告警、不失败：发版不该因为没配 secret 就红
        self.assertIn("::warning::", src)
        self.assertIn("docker push", src)


class TestReadmeDocumentsDocker(unittest.TestCase):
    def test_has_docker_section(self):
        readme = read(README)
        self.assertIn("## 用 Docker 部署", readme)
        self.assertIn("docker compose up", readme)
        # 坑要写给人看：geo 库与卷的关系、token 怎么给
        self.assertIn("MPOOL_TOKEN", readme)


if __name__ == "__main__":
    unittest.main()
