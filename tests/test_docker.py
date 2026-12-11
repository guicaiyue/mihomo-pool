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
SMOKE = os.path.join(ROOT, "deploy", "docker-smoke.sh")
SMOKE_SUB = os.path.join(ROOT, "tests", "fixtures", "smoke-sub.yaml")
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


NODE24_MIN_MAJOR = {
    # GitHub 从 2025 年底起把 node20 的 action 强制塞进 node24 跑，Annotations 一直警告、
    # 将来会直接不跑。这张表是「已经原生用 node24」的最低大版本，每个数字都按该 tag 的
    # action.yml `runs.using` 核过（actions/checkout v4=node20 v5=node24；setup-python
    # v5=node20 v6=node24；setup-node v4=node20 v5=node24；setup-buildx-action
    # v3=node20 v4=node24；build-push-action v6=node20 v7=node24）。
    "actions/checkout": 5,
    "actions/setup-python": 6,
    "actions/setup-node": 5,
    "docker/setup-buildx-action": 4,
    "docker/build-push-action": 7,
}


class TestWorkflowRuntimes(unittest.TestCase):
    """workflow 里每个第三方 action 都得跑在 node24 上，不然迟早整套 CI 停摆。"""

    def steps(self, path):
        doc = yaml.safe_load(read(path))
        for job in doc["jobs"].values():
            for step in job["steps"]:
                if step.get("uses"):
                    yield path, step["uses"]

    def test_all_actions_run_on_node24(self):
        seen = set()
        for path in (CI, DOCKER_CI):
            for path, uses in self.steps(path):
                name, _, ref = uses.partition("@")
                where = "%s: %s" % (os.path.basename(path), uses)
                self.assertIn(name, NODE24_MIN_MAJOR, "新加的 action 没登记运行时：" + where)
                match = re.match(r"^v(\d+)(\.\d+)*$", ref)
                self.assertIsNotNone(match, "action 版本要写 vN 或 vN.N.N：" + where)
                self.assertGreaterEqual(
                    int(match.group(1)), NODE24_MIN_MAJOR[name],
                    "该 action 从 v%d 起才原生跑 node24：%s" % (NODE24_MIN_MAJOR[name], where))
                seen.add(name)
        # 表里登记过、但 workflow 里已经不用了的，顺手清掉，别让表自己发霉
        self.assertEqual(seen, set(NODE24_MIN_MAJOR), "NODE24_MIN_MAJOR 与实际使用的 action 不一致")


class TestReadmeDocumentsDocker(unittest.TestCase):
    def test_has_docker_section(self):
        readme = read(README)
        self.assertIn("## 用 Docker 部署", readme)
        self.assertIn("docker compose up", readme)
        # 坑要写给人看：geo 库与卷的关系、token 怎么给
        self.assertIn("MPOOL_TOKEN", readme)


class TestDockerSmoke(unittest.TestCase):
    """镜像可以被 grep 得很漂亮、一跑就废——上面那几组只认文件里写了什么。

    `deploy/docker-smoke.sh` 是唯一会真把镜像启动起来的东西（CI 的 docker workflow 调它），
    所以它自己也得钉住：少验一环就等于那一环没人管。
    """

    def test_script_is_runnable(self):
        self.assertTrue(os.path.exists(SMOKE), "缺 deploy/docker-smoke.sh")
        self.assertTrue(os.access(SMOKE, os.X_OK), "冒烟脚本要可执行（chmod +x）")
        self.assertTrue(read(SMOKE).startswith("#!/bin/sh"))

    def test_script_actually_boots_the_panel(self):
        src = read(SMOKE)
        # 起容器，且映射到一个不占宿主机 8006 的端口：CI 与本机都能跑
        self.assertIn("docker run -d", src)
        self.assertIn('"$PORT:8006"', src)
        self.assertIn("/health", src)
        # 只求 /health 回 200 不够：面板活着但内部坏掉也是假绿
        self.assertIn('"ok": true', src)
        # 内核要真被订阅拉起来
        self.assertIn("/api/v1/config/import_path", src)
        self.assertIn("core_alive", src)

    def test_script_proves_the_listener_and_healthcheck(self):
        src = read(SMOKE)
        # 「端口条目存成功」不等于「内核把这个口开出来了」，要在容器里真连一次
        self.assertIn("/api/v1/portentries/save", src)
        self.assertIn("connect_ex", src)
        # HEALTHCHECK 的命令自己通不通，只有看容器自检状态才知道
        self.assertIn("State.Health.Status", src)

    def test_script_cleans_up_and_fails_loudly(self):
        src = read(SMOKE)
        self.assertIn("docker rm -f", src)
        self.assertIn("trap cleanup EXIT", src)
        # 失败要能定位：带上容器状态与面板日志，别只留一个 exit 1
        self.assertIn("exit 1", src)
        self.assertIn(".State.ExitCode", src)
        self.assertIn("docker logs", src)
        # .env 有线上 token，绝不能进镜像
        self.assertIn("/app/.env", src)

    def test_fixture_and_members_agree(self):
        doc = yaml.safe_load(read(SMOKE_SUB))
        names = {p["name"] for p in doc["proxies"]}
        self.assertGreaterEqual(len(names), 2, "冒烟订阅至少要有两个节点")
        match = re.search(r'"members":\s*\[([^\]]*)\]', read(SMOKE))
        self.assertIsNotNone(match, "冒烟脚本里没有端口条目的 members")
        used = set(re.findall(r'"([^"]+)"', match.group(1)))
        self.assertTrue(used, "冒烟脚本的 members 是空的")
        self.assertLessEqual(used, names, "冒烟脚本引用了订阅里没有的节点：%s" % sorted(used - names))

    def test_workflow_runs_the_smoke_on_the_built_image(self):
        doc = yaml.safe_load(read(DOCKER_CI))
        steps = doc["jobs"]["build"]["steps"]
        runs = "\n".join(str(s.get("run", "")) for s in steps)
        self.assertIn("deploy/docker-smoke.sh", runs)
        # 面板代码改了也得跑镜像冒烟，否则「文件全绿、容器一跑就废」还会回来
        on = doc[True] if True in doc else doc["on"]
        paths = on["pull_request"]["paths"]
        for needle in ["server.py", "mihomo_mgr.py", "deploy/**"]:
            self.assertIn(needle, paths, "docker workflow 的 paths 少了 %s" % needle)


if __name__ == "__main__":
    unittest.main()
