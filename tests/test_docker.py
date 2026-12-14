"""Docker 部署件的门禁：镜像、compose、CI 里的关键约定别在改代码时被悄悄改坏。

2026-12-12 加 Docker 支持时立的两条真教训，恰好都是「文件本身没问题、少了/多了别的东西才出事」：
- `.env` 里有线上 token，`.dockerignore` 漏一条就把秘密打进镜像；
- geo 库必须在内核的 `-d` 目录里（订阅带 GEOSITE 规则时缺了整份配置 400），
  而 runtime 要挂卷、卷会盖掉镜像内容，只能靠入口脚本补——这条链断在哪一环都只在
  「导入订阅」那一步才炸，本地看不出。

判据只认文件里真的写了什么，不认注释里的说法。
"""
import json
import os
import re
import shlex
import subprocess
import tempfile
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
WATCH = os.path.join(ROOT, "tools", "listeners-watch.py")
NAS_DIR = os.path.join(ROOT, "deploy", "nas")
NAS_COMPOSE = os.path.join(NAS_DIR, "docker-compose.yml")
NAS_README = os.path.join(NAS_DIR, "README.md")
NAS_SYNC = os.path.join(NAS_DIR, "sync.sh")
GEO_FILES = ["geoip.metadb", "geosite.dat"]


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def shell_code(block):
    """去掉 shell 块里的注释行：门禁只认真会执行的那几行，不认注释里的说法。

    本文件开头那条原则（「判据只认文件里真的写了什么，不认注释里的说法」）对 workflow
    的 run 块同样成立：注释里出现 refs/heads/master 不等于它会推镜像。
    """
    return "\n".join(line for line in str(block).splitlines()
                      if line.strip() and not line.strip().startswith("#"))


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


FETCH = os.path.join(ROOT, "deploy", "fetch-asset.sh")

# 假 curl：把 URL 记进日志，命中 @FAILS@ 里的片段就按 curl -f 的语义退 22，其余落盘。
# 用占位符替换而不是 %-格式化：里面全是 shell 的 % 与引号，格式化只会把自己绕进去。
FAKE_CURL = r'''#!/bin/sh
out=""
url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out=$2; shift 2 ;;
    -*) shift ;;
    *) url=$1; shift ;;
  esac
done
printf '%s\n' "$url" >> "$FAKE_CURL_LOG"
case "$url" in
@FAILS@
  *) printf '%s' "$FAKE_CURL_PAYLOAD" > "$out"; exit 0 ;;
esac
exit 22
'''


class TestBuildDownloadsSurviveAnUpstreamBlip(unittest.TestCase):
    """构建期的下载要熬得过 GitHub 的短暂 5xx。

    2026-12-13 实录：PR 的 build job 从 GitHub releases 取内核连续 4 次拿到 504
    （11s/12s/14s/18s —— `curl --retry 3` 的默认退避只有 1/2/4 秒），镜像构建失败；
    重跑同一条 job 39s 就绿，代码没问题、是上游瞬断。可打 tag 上线时同一次抖动换来的
    是「上线失败 + NAS 自动回滚」，所以这一步要能自己熬过几十秒。

    判据是**真跑那个脚本**：造一个假 curl 放进 PATH，按 URL 决定成功还是 504，
    然后看它先试代理再试直连、退避了几轮、半截文件有没有留下。
    """

    def _fake_curl(self, d, fail_suffixes=()):
        path = os.path.join(d, "curl")
        fails = "\n".join('  *%s*) exit 22 ;;' % x for x in fail_suffixes)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(FAKE_CURL.replace("@FAILS@", fails))
        os.chmod(path, 0o755)
        return path

    def _run(self, d, fail_suffixes=(), proxy="", tries="2", backoff="0"):
        log = os.path.join(d, "curl.log")
        env = dict(os.environ)
        env["PATH"] = d + os.pathsep + env["PATH"]
        env["FAKE_CURL_LOG"] = log
        env["FAKE_CURL_PAYLOAD"] = "asset"
        env["GITHUB_PROXY"] = proxy
        env["FETCH_TRIES"] = tries
        env["FETCH_BACKOFF"] = backoff
        out = os.path.join(d, "asset.gz")
        proc = subprocess.run([FETCH, out, "https://github.com/x/y/v1/y.gz"],
                              capture_output=True, text=True, env=env)
        calls = []
        if os.path.exists(log):
            with open(log, encoding="utf-8") as fh:
                calls = [x.strip() for x in fh if x.strip()]
        return proc, out, calls

    def test_script_is_executable_and_documented(self):
        self.assertTrue(os.access(FETCH, os.X_OK), "fetch-asset.sh 要可执行（Dockerfile 只 chmod 一次）")
        self.assertTrue(read(FETCH).startswith("#!/bin/sh"))
        self.assertIn("504", read(FETCH), "把那次 504 的实录留在文件里，别让人再踩一遍")

    def test_dockerfile_uses_the_fetcher_for_kernel_and_geo(self):
        src = read(DOCKERFILE)
        self.assertIn("COPY deploy/fetch-asset.sh /tmp/fetch-asset.sh", src)
        self.assertIn("/tmp/fetch-asset.sh /tmp/mihomo.gz", src)
        self.assertIn('/tmp/fetch-asset.sh "/app/geo/$f"', src)
        # 不许再直接 curl 下载资产：那正是退避太短、一抖就整轮失败的那段
        self.assertNotIn("curl -fsSL --retry 3", src)

    def test_proxy_prefix_is_tried_first_then_the_official_url(self):
        with tempfile.TemporaryDirectory() as d:
            self._fake_curl(d, fail_suffixes=("gh-proxy.acme/",))
            proc, out, calls = self._run(d, proxy="https://gh-proxy.acme/")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(calls, ["https://gh-proxy.acme/https://github.com/x/y/v1/y.gz",
                                     "https://github.com/x/y/v1/y.gz"],
                             "代理前缀失败要接着试官方地址")
            with open(out, "rb") as fh:
                self.assertEqual(fh.read(), b"asset")

    def test_every_source_is_retried_before_giving_up(self):
        # 全都不通：两个来源 × 两轮，非 0 退出，且不留 .part（半截文件骗得过 test -s）
        with tempfile.TemporaryDirectory() as d:
            self._fake_curl(d, fail_suffixes=("y.gz",))
            proc, out, calls = self._run(d, proxy="https://gh-proxy.acme/", tries="2")
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(len(calls), 4, "代理 + 直连，各试 2 轮 → %r" % (calls,))
            self.assertIn("下载失败", proc.stderr)
            self.assertFalse(os.path.exists(out))
            self.assertFalse(os.path.exists(out + ".part"), "半截文件要清掉")

    def test_without_a_proxy_only_the_official_url_is_tried(self):
        with tempfile.TemporaryDirectory() as d:
            self._fake_curl(d)
            proc, out, calls = self._run(d, proxy="", tries="3")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(calls, ["https://github.com/x/y/v1/y.gz"], "没给代理就别拼空前缀")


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

    def test_container_logs_are_capped_in_both_sample_compose_files(self):
        # 「面板日志按天写满磁盘」是部署机的经典事故（NAS 那份 compose 早就封了，
        # 仓库根这份一直没有）。两份示例的 stdout/stderr 都要有上限，缺一份就红。
        # 内核日志不在这条路上：它在 runtime/mihomo.log，由面板自己轮转。
        for path, where in ((COMPOSE, "仓库根 docker-compose.yml"),
                            (NAS_COMPOSE, "NAS 的 deploy/nas/docker-compose.yml")):
            svc = yaml.safe_load(read(path))["services"]["mihomo-pool"]
            log = svc.get("logging")
            self.assertIsNotNone(log, "%s 缺 logging：容器日志会一直涨到写满盘" % where)
            self.assertEqual("json-file", log.get("driver"), where)
            self.assertEqual("20m", str(log["options"]["max-size"]),
                             "%s 的 max-size 不是 20m" % where)
            self.assertEqual("3", str(log["options"]["max-file"]),
                             "%s 的 max-file 不是 3" % where)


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

    def test_script_makes_the_image_say_which_build_it_is(self):
        """tag 是 40 位提交号时，容器自报的版本必须等于 tag 前 12 位。

        只有这样「线上跑的是哪一版」才能从生产里读回来；少了这一步，构建参数断了
        没人发现，镜像照样上线。
        """
        src = read(SMOKE)
        self.assertIn("status.panel_version.commit", src)
        self.assertIn("[0-9a-f]{40}", src)          # tag 是不是提交号，先判再说
        self.assertIn("MPOOL_BUILD_COMMIT", src)    # 失败信息要指向真正的原因
        self.assertIn("cut -c1-12", src)            # 与部署回执 / status 的前 12 位对齐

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

    def test_response_bodies_go_into_this_runs_own_tmp_dir(self):
        """四个响应体不许写宿主机共享 /tmp 的固定名，跑完也不许留在那里。

        判据是**中间文件名的唯一性范围 = 共享同一个 /tmp 的进程集合**，不是「同一个
        进程 / 同一个用例」。这个仓库已经把这条用在端口（`tests/portpool.py`）与用例
        文件名（item 104/106）上；冒烟脚本还留着四处固定名 `/tmp/smoke-health.json`、
        `smoke-import.json`、`smoke-entry.json`、`smoke-off.json`。同一台机器上并发跑
        两套门禁时，对方的 `curl -o` 会把这边刚要 `cat` 的文件截断：实测 8 轮 2 红，
        两份都是 `/health 没回 ok：` 后面**空体**——红在错的一步，读起来像改动坏了。

        这里按形态查（`curl -o` / 重定向 / `cat` 的目标），不误伤容器内的路径：
        `docker cp ... "$NAME:/tmp/sub.yaml"` 与 `-d '{"path":"/tmp/sub.yaml"}'` 都不是
        这三种形态，它们说的是容器里那份订阅。
        """
        code = shell_code(read(SMOKE))
        host_targets = []
        for line in code.splitlines():
            for m in re.finditer(r"""(?:-o\s+|>>?\s*|cat\s+)("([^"]*)"|'([^']*)'|(\S+))""", line):
                target = m.group(2) or m.group(3) or m.group(4) or ""
                if target.startswith("/tmp/") or target.startswith("${SMOKE_TMP"):
                    host_targets.append((target, line.strip()))
        self.assertEqual(host_targets, [],
                         "中间文件写到宿主机固定名上，并发的那套门禁会把它截断：%r" % (host_targets,))
        # 反过来钉正面形态：四个响应体都必须落在这次运行自己的目录里
        for name in ("health.json", "import.json", "entry.json", "off.json"):
            self.assertIn('"$WORK/%s"' % name, code,
                          "%s 没写进这次运行自己的临时目录（不是同一个进程共用一个名字）" % name)

    def test_the_tmp_dir_is_per_run_and_removed_on_exit(self):
        src = read(SMOKE)
        self.assertIn('WORK=$(mktemp -d "$TMPROOT/smoke.XXXXXX"', src,
                      "临时目录要用 mktemp -d 现建，名字里不许有写死的部分")
        self.assertIn("SMOKE_TMP", src, "临时目录的父目录要能覆盖（不可写的 /tmp 才验得出来）")
        cleanup = src[src.index("cleanup()"):src.index("trap cleanup EXIT")]
        # 删目录要和删容器在同一处收尾：只删容器就是「每跑一次在 /tmp 留 4 个文件」
        self.assertIn('rm -rf "$WORK"', cleanup)
        # 建不起来要说清是临时目录的问题，不能让它长成「/health 超时」
        self.assertIn("临时目录建不起来", src)

    def test_wait_limits_are_overridable_and_defaults_stay_put(self):
        """三处等待上限要能覆盖（红用例才等得起），**默认值一个都不许调小**。

        为了跑得快把默认值压小，换来的就是「面板慢一点就红」——那种红只会被当成
        环境抖动重跑掉。要调短只在验别的环时用环境变量。
        """
        src = read(SMOKE)
        expected = [("SMOKE_WAIT", 60), ("SMOKE_WAIT_LISTENER", 20), ("SMOKE_WAIT_HEALTHY", 90)]
        for knob, default in expected:
            match = re.search(r"%s:-\s*(\d+)" % knob, src)
            self.assertIsNotNone(match, "%s 要能用环境变量覆盖" % knob)
            self.assertEqual(int(match.group(1)), default,
                             "%s 的默认值不许调小（原来是 %d 秒）" % (knob, default))
        # 循环真的拿变量比，而不是只把变量算出来摆在那儿
        self.assertIn('-ge "$WAIT"', src)
        self.assertIn('-ge "$WAIT_LISTENER"', src)
        self.assertIn('-ge "$WAIT_HEALTHY"', src)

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


class TestSmokeUsesTheDeployRuler(unittest.TestCase):
    """镜像冒烟最后那句结论，必须和上线核对是**同一把尺**。

    「能 connect」只能证明那个口开着了。这个项目为这一句修了十几处：端口被别人的服务
    占着时内核照样把配置收下、回 204，bind 失败只在 ``runtime/mihomo.log`` 里打一行
    ``listen err``——2026-12-13 起，面板每一处、``pick``、``/api/v1/listeners`` 与
    ``tools/listeners-watch.py`` 都改成「去那个口上问一句谁在应答」，只有镜像冒烟还在
    用最弱的那条判据收工。于是：镜像里这条路断掉（路由没接上、探测写错、容器网络里
    握手失败）也照样全绿，而它正是要上线的那一份。

    现在冒烟跑的就是核对脚本本身，退出码是判据。顺带这也是那份脚本唯一一次真跑在
    容器上——它以前只有单元测试，和线上那一次只读核对。
    """

    def test_script_runs_the_same_tool_as_the_deploy_check(self):
        src = read(SMOKE)
        self.assertIn("tools/listeners-watch.py", src,
                      "冒烟得跑上线核对那个脚本，别自己另写一套判据")
        self.assertTrue(os.path.exists(WATCH), "核对脚本不在仓库里，冒烟跑什么？")
        # 退出码要真的判：只看它打印了什么，等于又回到「日志里有字就算过」
        self.assertIn("wt=$?", src)
        self.assertIn('[ "$wt" = "0" ]', src)

    def test_script_checks_the_build_identity_the_same_way(self):
        """tag 是提交号时连版本一起核——与上线后那条命令一字不差。"""
        src = read(SMOKE)
        self.assertIn('--expect-commit "$tag"', src,
                      "冒烟里那条核对要按 tag 核版本（本地构建没有身份时才跳过）")
        # 先判 tag 是不是 40 位提交号，再决定核不核版本：本地 build 的 tag 核不了
        self.assertLess(src.index("[0-9a-f]{40}"), src.index('--expect-commit "$tag"'))

    def test_script_puts_a_disabled_entry_in_front_of_the_ruler(self):
        """停用的条目该被认成「已停用」，不是故障——这条也得在真容器里验一次。

        停用的口本来就不该在。把「条目还在、只是这一轮没生成」读成「坏了 / 没了」，
        会让人去查一个没问题的端口（这一类措辞这个项目修过：``skipped`` 里的条目
        被监控脚本说成「条目没了」）。
        """
        src = read(SMOKE)
        compact = src.replace(" ", "")
        self.assertIn('"port":20001', compact)
        self.assertIn('"enabled":false', compact)
        self.assertIn("另有 1 条条目已停用", src,
                      "核对脚本的输出里要能看见那条停用的条目（看不见 = 它被静默丢掉了）")


# 假 docker：容器里发生的事不在这些用例的范围（真容器由 docker workflow 跑），
# 这里只需要它回答冒烟脚本会问的那几句，让「怎么下结论」这一段可以脱离 Docker 真跑。
FAKE_DOCKER = """#!/bin/sh
case "$1" in
    inspect) echo healthy ;;
    *) : ;;
esac
exit 0
"""

# 冒烟里那条核对要按 tag 核版本，所以用一个 40 位的假提交号当镜像 tag
SMOKE_SHA40 = "0123456789abcdef0123456789abcdef01234567"
SMOKE_IMAGE = "xirizhi/mihomo-pool:" + SMOKE_SHA40


def _listeners_payload(listeners, skipped=(), problems=None, unchecked=(), core_up=True):
    return {
        "ok": True, "checked_at": 1, "budget_s": 10.0, "core_up": core_up,
        "range": {"first": 20000, "last": 20999, "source": "default"},
        "count": len(listeners), "listeners": list(listeners),
        "problems": list(problems or []), "unchecked": list(unchecked),
        "skipped": list(skipped),
    }


OK_ENTRY = {"port": 20000, "state": "ok", "note": ""}
DISABLED_SKIP = {"port": 20001, "kind": "disabled", "reason": "已停用"}


class _StubPanel:
    """一个只回答冒烟会问的那几条路由的面板（真 HTTP，不是 mock 对象）。

    核对脚本自己用 urllib 发请求，所以这里必须是能连的真端口：拿假 curl 糊不过去，
    那正是「拿别人的口径替代自己的判据」。
    """

    def __init__(self, listeners=None, skipped=None, listeners_status=200,
                 commit=SMOKE_SHA40[:12], source="image"):
        self.listeners = listeners if listeners is not None else [OK_ENTRY]
        # 冒烟会先放一条已停用的条目：默认场景里它就该在 skipped 里
        self.skipped = [DISABLED_SKIP] if skipped is None else list(skipped)
        self.listeners_status = listeners_status
        self.commit = commit
        self.source = source
        self._srv = None
        self._thread = None

    # — HTTP ————————————————————————————————————————————————
    def _handler(self):
        import http.server

        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # 静音：门禁输出里不需要访问日志
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                import urllib.parse
                path = urllib.parse.urlsplit(self.path).path
                if path == "/health":
                    return self._send(200, {"ok": True, "runtime_ok": True, "nodes": 2, "ts": 1})
                if path == "/api/v1/status":
                    return self._send(200, {"ok": True, "status": {
                        "runtime_ok": True, "core_alive": True,
                        "panel_version": {"commit": stub.commit, "source": stub.source,
                                          "dirty": False}}})
                if path == "/api/v1/listeners":
                    if stub.listeners_status != 200:
                        return self._send(stub.listeners_status, {"ok": False, "error": "not found"})
                    return self._send(200, _listeners_payload(stub.listeners, stub.skipped))
                return self._send(404, {"ok": False, "error": "not found"})

            def do_POST(self):
                import urllib.parse
                path = urllib.parse.urlsplit(self.path).path
                if path in ("/api/v1/config/import_path", "/api/v1/portentries/save"):
                    return self._send(200, {"ok": True, "nodes": 2})
                return self._send(404, {"ok": False, "error": "not found"})

        return Handler

    def __enter__(self):
        import http.server
        import threading
        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._srv.shutdown()
        self._srv.server_close()


class TestSmokeDecidesLikeTheDeployCheck(unittest.TestCase):
    """`deploy/docker-smoke.sh` 的**决策**能真跑、能红能绿（不依赖 Docker）。

    `TestDockerSmoke` 那几条只认脚本里写了什么，证明不了它在新判据上会不会真的红。
    这里把 docker 换成假的、面板换成一个真 HTTP 的桩，然后整跑那个脚本：绿的时候退出
    0，几个该红的场景各自退出 1 并说清是哪一环。真容器由 docker workflow 在 CI 里跑
    （它还会跑 tools/listeners-watch.py）。
    """

    def _run(self, scenario, env_extra=None):
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "docker")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write(FAKE_DOCKER)
            os.chmod(fake, 0o755)
            with _StubPanel(**scenario) as stub:
                env = dict(os.environ)
                env["PATH"] = d + os.pathsep + env["PATH"]
                env["SMOKE_PORT"] = str(stub.port)
                env["SMOKE_NAME"] = "smoke-gate-%d" % os.getpid()
                env["SMOKE_TOKEN"] = "smoke-token"
                env["SMOKE_SUB"] = SMOKE_SUB
                # 中间文件写进用例自己的目录：这一条本身就是「不碰共享区」的一半，
                # 顺带让用例之间不共享任何临时名（并发那套门禁也不共享）。
                env["SMOKE_TMP"] = d
                # 核对脚本走 urllib：本机若配了代理，别让它把 127.0.0.1 也甩给代理
                env["no_proxy"] = env["NO_PROXY"] = "127.0.0.1,localhost"
                for key, value in (env_extra or {}).items():
                    env[key] = value
                return subprocess.run(["sh", SMOKE, SMOKE_IMAGE], cwd=ROOT, env=env,
                                      capture_output=True, text=True, timeout=120)

    def test_every_port_ours_and_a_disabled_one_not_counted(self):
        proc = self._run({})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("每个端口条目都由本池在应答", proc.stdout)

    def test_a_port_answered_by_someone_else_turns_it_red(self):
        foreign = {"port": 20000, "state": "foreign", "note": "端口 20000 上是别人的服务在应答"}
        proc = self._run({"listeners": [foreign],
                          "skipped": [DISABLED_SKIP]})
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("全都由本池在应答", proc.stderr)
        self.assertIn("退出 1", proc.stderr, "失败信息要带上核对脚本自己的退出码：%s" % proc.stderr)
        self.assertIn("别人的服务在应答", proc.stderr, "别只说「不是全绿」，把原因带出来")

    def test_a_missing_route_is_not_read_as_green(self):
        """老镜像里没有 /api/v1/listeners：那是「问不到」，不是「都挺好」。"""
        proc = self._run({"listeners_status": 404, "skipped": [DISABLED_SKIP]})
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("退出 3", proc.stderr)

    def test_a_disabled_entry_that_disappears_from_the_report_is_caught(self):
        """停用的条目被静默丢掉（不说「已停用」）也要红：读的人会以为它没生成过。"""
        proc = self._run({"skipped": []})
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("已停用", proc.stderr)

    def test_an_image_that_cannot_say_which_build_it_is_fails(self):
        proc = self._run({"source": "git", "skipped": [DISABLED_SKIP]})
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("而不是 image", proc.stderr)
        # 认版本的这一步要自己说清原因（--build-arg GIT_SHA / MPOOL_BUILD_COMMIT），
        # 不能只是转发核对脚本那句泛泛的「问不出版本」
        self.assertIn("GIT_SHA", proc.stderr)
        # 而且要在起内核之前就问：镜像连自己是谁都答不出，后面那些都不用演了
        self.assertNotIn("端口条目 20000 的 listener 在听", proc.stdout)

    def test_an_unusable_smoke_tmp_is_reported_as_a_tmp_problem(self):
        """临时目录建不起来是可诊断的失败，不能长成「/health 超时」。

        两套门禁并发时最常见的长相是「/health 没回 ok：」后面空体；临时目录根本建不
        起来时如果也走到那一步，读的人会去查面板，而真正要改的是 SMOKE_TMP / 权限。
        """
        cases = []
        with tempfile.TemporaryDirectory() as d:
            blocker = os.path.join(d, "not-a-directory")
            with open(blocker, "w", encoding="utf-8") as fh:
                fh.write("x")
            # 模板的父路径是个普通文件：不管是不是 root，mktemp -d 都建不出来
            cases.append(blocker)
            ro = os.path.join(d, "readonly")
            os.mkdir(ro)
            os.chmod(ro, 0o500)
            if os.geteuid() != 0:
                # root 会绕过权限位，只在普通用户下才有意义（CI 与本地门禁都是普通用户）
                cases.append(ro)
            for tmp in cases:
                proc = self._run({}, env_extra={"SMOKE_TMP": tmp})
                self.assertEqual(proc.returncode, 1, "SMOKE_TMP=%s：%s" % (tmp, proc.stdout + proc.stderr))
                self.assertIn("临时目录建不起来", proc.stderr,
                              "SMOKE_TMP=%s 没被说成临时目录的问题：%s" % (tmp, proc.stderr))
                self.assertNotIn("/health 没回 ok", proc.stderr,
                                 "临时目录建不起来不该读成面板不健康：%s" % proc.stderr)
                self.assertNotIn("容器起来了", proc.stdout,
                                 "临时目录都建不起来时不该先起容器：%s" % proc.stdout)

    def test_every_run_gets_its_own_tmp_dir_and_leaves_none_behind(self):
        """两次运行不许共用一个中间文件名，跑完也不许在临时区留东西。

        这就是判据本身：唯一性的范围是「共享同一个 /tmp 的进程集合」。父提交上两次
        运行都往 `/tmp/smoke-health.json` 写——第二个进程的 `curl -o` 会把第一个刚要
        `cat` 的文件截断（并发 8 轮 2 红就是这么来的），而且两次跑完各留四个文件。
        """
        with tempfile.TemporaryDirectory() as d:
            spot = os.path.join(d, "tmp")
            os.mkdir(spot)
            dirs = []
            for _ in range(2):
                proc = self._run({}, env_extra={"SMOKE_TMP": spot})
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                match = re.search(r"临时目录：(\S+)", proc.stdout)
                self.assertIsNotNone(match, "脚本要说出自己这次用的临时目录：%s" % proc.stdout)
                work = match.group(1)
                self.assertEqual(os.path.dirname(work), spot,
                                 "临时目录要建在 SMOKE_TMP 下，别退回共享 /tmp：%s" % work)
                self.assertFalse(os.path.exists(work), "跑完要把自己的临时目录删掉：%s" % work)
                dirs.append(work)
            self.assertNotEqual(dirs[0], dirs[1],
                                "两次运行共用一个名字 = 并发的那套门禁会互相截断")
            self.assertEqual(os.listdir(spot), [], "跑完不在临时区留东西：%s" % os.listdir(spot))


class TestImageRevisionLabel(unittest.TestCase):
    """镜像得能被问出「我是哪个 commit 变的」：NAS 上的版本漂移监控读 revision 标签。

    2026-12-13 迁 NAS 时补的。只有 LABEL 没有 ARG 的话标签恒为空——文件里看着写了、
    实际问不出任何东西，而这条链只有到「容器跑的版本对不上」时才发现。所以 ARG 与
    标签的接线一起钉。
    """

    def test_takes_the_commit_sha_as_build_arg(self):
        self.assertRegex(read(DOCKERFILE), r"(?m)^ARG GIT_SHA=")

    def test_the_running_process_can_name_its_build(self):
        # LABEL 只有 `docker inspect` 看得到；容器里跑着的进程、部署回执、面板 status
        # 都只能读环境变量。缺了这一行，线上 `panel_version` 退化成 index.html 的 mtime，
        # 「线上跑的是哪一版」只能翻部署日志。
        self.assertRegex(read(DOCKERFILE), r"(?m)^ENV MPOOL_BUILD_COMMIT=\$\{GIT_SHA\}$")
        # 必须是运行时 ENV，不能只写进 LABEL（那是两回事，这正是本次修的坑）
        self.assertNotRegex(read(DOCKERFILE), r"(?m)^LABEL[^\n]*MPOOL_BUILD_COMMIT")

    def test_writes_the_oci_labels(self):
        src = read(DOCKERFILE)
        # revision 必须真的接在 GIT_SHA 上，不是写死的字面量
        self.assertRegex(src, r'org\.opencontainers\.image\.revision="\$\{GIT_SHA\}"')
        # source 指向本 fork：从镜像反查代码时不该跑到别人的仓库
        self.assertIn('org.opencontainers.image.source="https://github.com/guicaiyue/mihomo-pool"', src)
        self.assertIn("org.opencontainers.image.title=", src)


class TestNasCompose(unittest.TestCase):
    """NAS 生产部署件：合并 master 之后真正落到线上的就是这份文件。

    每一条都对应一次「文件看起来对、线上照样出事」：
    - 镜像 tag 必须来自 .env 的 MPOOL_TAG：回滚的全部操作就是改这一个值；
    - 只能 host 网络：端口条目是运行期动态开的（22000-22999），publish 不出这一千个口；
    - runtime/configs 必须 bind：匿名卷一删容器，订阅与端口条目就跟着没了；
    - token 必填：默认 token 等于没有 token；
    - 端口段默认 22000-22999：NAS 上 20000-20031 被另一个 mihomo 占着、21063 被 Home Assistant 占着。
    """

    def setUp(self):
        self.src = read(NAS_COMPOSE)
        self.doc = yaml.safe_load(self.src)
        self.svc = self.doc["services"]["mihomo-pool"]

    def test_image_tag_is_the_rollback_knob(self):
        self.assertEqual(self.doc["name"], "mihomo-pool")
        self.assertTrue(self.svc["image"].startswith("xirizhi/mihomo-pool:"))
        # `${MPOOL_TAG:?…}`：没设就报错退出，不会静默起一个错的版本
        self.assertIn("${MPOOL_TAG", self.svc["image"])
        self.assertIn(":?", self.svc["image"])
        self.assertNotIn(":latest", self.svc["image"])

    def test_dynamic_ports_need_host_network(self):
        self.assertEqual(self.svc["network_mode"], "host")
        # host 网络下 publish 端口没意义，还容易被读成「只开这些口」
        self.assertNotIn("ports", self.svc)

    def test_environment_contract(self):
        env = self.svc["environment"]
        self.assertIn(":?", str(env["MPOOL_TOKEN"]))
        self.assertEqual(str(env["MPOOL_PORT"]), "8006")
        self.assertEqual(str(env["MPOOL_CONTROLLER"]), "127.0.0.1:9095")
        # 默认值就得是 22000-22999，不能沿用 20000-20999
        self.assertIn("${MPOOL_PORT_RANGE:-22000-22999}", str(env["MPOOL_PORT_RANGE"]))
        self.assertIn("MPOOL_SUBCONVERTER", env)

    def test_persistence_is_bind_mounts(self):
        vols = self.svc["volumes"]
        self.assertIn("./runtime:/app/runtime", vols)
        self.assertIn("./configs:/app/configs", vols)
        # 命名卷/匿名卷不行：容器重建就丢订阅、端口条目与设置，而且旧机搬过来是往目录里放文件
        self.assertNotIn("volumes", self.doc, "NAS 部署不许用命名卷，必须 bind 到部署目录")

    def test_restart_healthcheck_and_log_rotation(self):
        self.assertEqual(self.svc["restart"], "unless-stopped")
        self.assertIn("/health", " ".join(self.svc["healthcheck"]["test"]))
        log = self.svc["logging"]
        self.assertEqual(log["driver"], "json-file")
        self.assertEqual(str(log["options"]["max-size"]), "20m")
        self.assertEqual(str(log["options"]["max-file"]), "3")


class TestNasReadme(unittest.TestCase):
    """NAS 部署说明必须写下迁移时踩到的两个坑，否则下一个人搬完目录起容器会踩回去。

    两个坑都是「配置写对了、实际没生效」：
    - `configs/ports.conf` 的 range 优先级高于 `MPOOL_PORT_RANGE`，旧机那份会把 .env 里的值静默盖掉；
    - `runtime/port_entries.json` 里是绝对端口号，旧机的 20001-20003 撞 NAS 上别人的 20000-20031。
    """

    def setUp(self):
        self.src = read(NAS_README)

    def test_first_deploy_is_documented(self):
        for needle in ["/vol1/1000/docker/mihomo-pool", "docker-compose.yaml", "MPOOL_TAG",
                       "MPOOL_TOKEN", "MPOOL_PORT_RANGE", "MPOOL_CONTROLLER", "runtime", "configs"]:
            self.assertIn(needle, self.src)

    def test_migration_traps_are_documented(self):
        self.assertIn("configs/ports.conf", self.src)
        self.assertIn("port_entries.json", self.src)
        self.assertIn("22000-22999", self.src)

    def test_manual_release_and_rollback_are_documented(self):
        self.assertIn("回滚", self.src)
        self.assertIn("docker compose up -d", self.src)
        # 新增的触发点要写在部署文档里，不能只写在 workflow 注释里：
        # 打 tag 才上线、合并 master 只构建验证
        self.assertIn("打 v* tag 才上线", self.src)
        self.assertIn("合并 master", self.src)


class TestTagPushDeploys(unittest.TestCase):
    """打 v* tag 才上线：docker workflow 是 CI 与 NAS 之间唯一的契约。

    2026-12-13 定的触发点（story 2026-12-01 的实测）：合并 master 只构建 + 冒烟，
    **不推镜像、不发事件**——否则串行合并会把生产推着走，人也没有「这一版可以发」的决定点，
    纯文档合并还会顺带重启生产。打 v* tag（或手动勾 publish）才是那个决定点。
    这几件事缺一条就回到「CI 绿、生产没上线」：
    - tag 要真的推镜像，不然 NAS 拉不到那个 tag；
    - 事件 id 与 detail 字段是 NAS 侧唯一的信息来源（detail.sha 就是 MPOOL_TAG）；
    - 判成功只能看摘要首行：NAS 侧失败时回「没上线：…」，中台把那一轮 state 判成 done。
    """

    def setUp(self):
        self.src = read(DOCKER_CI)
        self.doc = yaml.safe_load(self.src)
        self.on = self.doc[True] if True in self.doc else self.doc["on"]
        self.jobs = self.doc["jobs"]

    def step(self, job, needle):
        for step in self.jobs[job]["steps"]:
            if step.get("id") == needle or needle in str(step.get("name", "")):
                return step
        self.fail("%s 里找不到步骤 %r" % (job, needle))

    def test_master_push_only_builds(self):
        # 合并 master 要跑（尽早发现 Dockerfile 坏掉），但只到冒烟为止
        self.assertIn("master", self.on["push"]["branches"])
        meta = self.step("build", "meta")
        self.assertNotIn("refs/heads/master", shell_code(meta["run"]),
                         "合并 master 不该推镜像：上线是打 tag 那个决定点")
        self.assertIn("refs/tags/v*", meta["run"])

    def test_tag_push_pushes_the_image(self):
        # v* tag 是唯一的自动上线触发点
        self.assertIn("v*", self.on["push"]["tags"])
        push = self.step("build", "push")
        self.assertIn("docker push", push["run"])
        self.assertIn("steps.meta.outputs.push", str(push.get("if")))
        # 缺 Docker secret 时只告警并退出 0：没配 secret 的仓库不能因为推不了镜像就红
        self.assertRegex(push["run"], r"::warning::[^\n]*\n\s*exit 0")

    def test_manual_publish_is_equivalent_to_a_tag(self):
        # 手动跑时要有个「等价于打 tag」的口子：story 也有，重推某一版/演练都靠它
        wd = self.on["workflow_dispatch"]
        self.assertIn("publish", wd["inputs"])
        self.assertEqual(wd["inputs"]["publish"]["type"], "boolean")
        meta = self.step("build", "meta")
        self.assertIn("inputs.publish", str(meta.get("env")))
        code = shell_code(meta["run"])
        self.assertIn("workflow_dispatch", code)
        self.assertIn("PUBLISH", code)

    def test_build_carries_the_commit_sha(self):
        build = self.step("build", "构建")
        self.assertIn("GIT_SHA=${{ github.sha }}", str(build.get("with")))

    def test_image_tag_is_the_full_commit_sha(self):
        """镜像 tag 必须是完整 40 位提交号：截短会让 NAS 的版本漂移监控永远对不上。

        NAS 侧用 `tag-sha` 取目标版本（= 最新 `v*` tag 指向的 40 位提交号），再和 `image:` 里的
        tag 比。CI 推 12 位 tag 时两者永不相等：每打一个 tag 就问一张「有新版本，升级？」，
        答完部署又回「没事可做」，监控从此一直在响。
        """
        meta = self.step("build", "meta")
        self.assertIn('echo "sha=${GITHUB_SHA}"', shell_code(meta["run"]))
        self.assertNotIn("GITHUB_SHA:0:12", self.src, "镜像 tag 不许截成 12 位")
        # 构建、推送、冒烟读的都是同一个 output：tag 变 40 位，三处一起变
        build = self.step("build", "构建")
        self.assertIn("steps.meta.outputs.sha", str(build.get("with")))
        smoke = self.step("build", "冒烟")
        self.assertIn("steps.meta.outputs.sha", smoke["run"])
        push = self.step("build", "push")
        self.assertIn("${{ steps.meta.outputs.sha }}", push["run"])

    def test_emits_the_deploy_event_with_the_nas_contract(self):
        run = self.step("deploy", "mihomopool.deploy")["run"]
        self.assertIn("mihomopool.deploy:${REPO}:${SHA}", run)
        self.assertIn("/v1/events", run)
        # detail.sha 必须是完整 40 位提交号（NAS 拿它当 MPOOL_TAG，也就是推上去的镜像 tag）
        self.assertIn('--arg sha "$SHA"', run)
        self.assertNotIn('--arg sha "$short"', run, "detail.sha 不许用显示用的 12 位")
        for field in ["repo", "ref", "sha", "message", "paths"]:
            self.assertIn("%s:$%s" % (field, field), run, "detail 少了 %s" % field)
        # paths 是数组：拼成逗号串的话 NAS 侧 json.loads 后类型就不对了
        self.assertIn("--argjson paths", run)
        self.assertIn("https://github.com/${REPO}/commit/${SHA}", run)

    def test_detail_is_json_text_not_an_object(self):
        """detail 得是**一段 JSON 文本**，不是内联对象——这是 NAS 侧解析的前提。

        消费端 xrznas/mihomopool/deploy/run.sh：`ctx_field detail` 取到的就是这个字段本身，
        再 `json.load` 一次拿 ref/sha/repo。中台对对象字段打印的是 Python repr（单引号），
        于是 json.load 失败、SHA 为空，每一次上线都退成「事件 detail 里没有 sha」——而 CI 这边
        看起来一切正常（事件发出去了）。所以「用 --arg 传文本」要和字段名一起钉住。
        """
        run = self.step("deploy", "mihomopool.deploy")["run"]
        self.assertIn('--arg detail "$detail"', run,
                      "detail 要用 --arg 传 JSON 文本；换成 --argjson 会把事件字段变成对象，NAS 侧解不出来")
        self.assertNotIn("--argjson detail", run)

    def test_detail_text_parses_back_into_the_nas_side_fields(self):
        """真的跑一遍那两段 jq：detail 拼出来的文本必须能 json.load 成 dict，且字段类型对。

        上一条只钉写法，这条钉行为——把 run 块里构造 detail / payload 的那几行原样抽出来喂假值，
        看发出去的 JSON 里 detail 是不是字符串、解回来是不是带完整 40 位 sha 与数组 paths 的对象。
        """
        run = self.step("deploy", "mihomopool.deploy")["run"]
        start = run.index('detail=$(jq -cn')
        end = run.index("resp=$(curl")
        block = run[start:end]
        full = "0123456789abcdef0123456789abcdef01234567"
        script = "\n".join([
            "set -euo pipefail",
            "REPO=guicaiyue/mihomo-pool",
            "REF=refs/tags/v0.0.1",
            "SHA=" + full,
            'short="${SHA:0:12}"',
            "message=m",
            'paths=\'["README.md"]\'',
            'id="mihomopool.deploy:${REPO}:${SHA}"',
            block,
            'printf %s "$payload"',
        ])
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        payload = json.loads(out.stdout)
        for key in ["id", "type", "subject", "summary", "detail", "link"]:
            self.assertIn(key, payload, "事件少了 %s" % key)
        self.assertIsInstance(payload["detail"], str, "detail 必须是文本，不是对象")
        inner = json.loads(payload["detail"])
        self.assertEqual(inner["sha"], full)
        self.assertEqual(len(inner["sha"]), 40)
        self.assertEqual(inner["repo"], "guicaiyue/mihomo-pool")
        self.assertEqual(inner["ref"], "refs/tags/v0.0.1")
        self.assertIsInstance(inner["paths"], list)
        # summary 只是给人看的那一行：显示前 12 位，但不能拿它当 detail.sha
        self.assertIn(full[:12], payload["summary"])
        self.assertNotIn(full, payload["summary"])

    def test_duplicate_event_is_announced_instead_of_looking_like_a_fresh_run(self):
        """同一 sha 的重复事件要自证：中台只回放上一次结论，这次没有执行部署。

        2026-12-14 发 v2026.12.14 时 deploy 先因拉镜像失败判红；重跑后中台回
        `{"event":6674,"duplicate":true,...}`——事件 id 里的 sha 已经发过，所以没有重新执行。
        旧日志只有一行裸 JSON，看的人会以为重试也真的部署了一遍。这里同时钉住：重复时要打
        ::notice:: 并写 step summary（带上中台的 state）；老中台没有 duplicate 字段时照旧
        静默通过，不许被 set -e 判红。
        """
        run = self.step("deploy", "mihomopool.deploy")["run"]
        code = shell_code(run)
        # 判据必须真的读 .duplicate，取不到时显式落到 false（老中台）
        self.assertIn('has("duplicate")', code)
        self.assertIn("|| echo false", code)
        self.assertIn("::notice::", code)
        self.assertIn("GITHUB_STEP_SUMMARY", code)
        for phrase in ["重复事件", "本次没有执行部署", "上一次执行"]:
            self.assertIn(phrase, code, "重复事件的回执没写清：%s" % phrase)

        # 把那一段原样跑一遍，别只做字符串检查
        start = code.index('duplicate=$(echo "$resp"')
        end = code.index('echo "已发 ${id}', start)
        block = code[start:end]
        full = "0123456789abcdef0123456789abcdef01234567"
        event_id = "mihomopool.deploy:guicaiyue/mihomo-pool:" + full

        def run_block(resp):
            with tempfile.TemporaryDirectory() as tmp:
                summary = os.path.join(tmp, "summary.md")
                script = "\n".join([
                    "set -euo pipefail",
                    "id=%s" % shlex.quote(event_id),
                    "resp=%s" % shlex.quote(resp),
                    "GITHUB_STEP_SUMMARY=%s" % shlex.quote(summary),
                    block,
                ])
                out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
                body = read(summary) if os.path.exists(summary) else ""
            return out, body

        out, body = run_block(json.dumps(
            {"event": 6674, "duplicate": True, "state": "done"},
            ensure_ascii=False))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("::notice::", out.stdout)
        self.assertIn("本次没有执行部署", out.stdout)
        self.assertIn("上一次执行", out.stdout)
        self.assertIn(event_id, out.stdout)
        self.assertIn("本次没有执行部署", body)
        self.assertIn("上一次执行", body)
        self.assertIn("done", body, "summary 要附上中台回执里的 state")

        # 老中台回执没有 duplicate 字段：不告警、不写 summary，更不能非 0 退出
        out, body = run_block(json.dumps({"event": 6675}, ensure_ascii=False))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("::notice::", out.stdout)
        self.assertEqual("", body, "没有 duplicate 字段时不该写重复事件的 summary")

    def test_success_is_judged_by_the_first_line(self):
        run = self.step("deploy", "mihomopool.deploy")["run"]
        self.assertIn("head -n 1", run)
        # 只有这两句开头才算上线：story 2026-11-18 #236 就是回「没上线」却被判成 done，
        # CI 绿、生产停在旧版本上，只有一张 Telegram 卡片说真话
        self.assertIn("上线了*", run)
        # state=nothing（中台把「没事可做：…」的前缀吃掉了，summary 只剩后半句）必须直接算成功，
        # 不能再拿前缀去比——2026-12-13 第一次真上线就因此把一次正常的幂等判成了失败
        self.assertIn("nothing)", run)
        self.assertNotIn("没事可做*", run)
        self.assertIn("::error::", run)
        self.assertIn("exit 1", run)

    def test_deploy_waits_out_a_queued_hub_run(self):
        """等 NAS 的时间要压在 job 超时之内，而且按墙上时间截止、每次请求封顶。

        2026-12-13 实测：中台每个 Agent 同时只跑一轮，同机的「运维：ops 失败检修」占着执行槽，
        上线那轮排了 18 分钟队才轮到。旧写法是 225 次「sleep 4 + 一次不带 --max-time 的 curl」，
        请求耗时串在预算外面：900 秒的预算跑成 17.8 分钟，而日志里两百多行都是 state=queued，
        没人分得清「还在排队」和「部署失败」。
        """
        step = self.step("deploy", "mihomopool.deploy")
        wait = int(step["env"]["WAIT"])
        self.assertGreaterEqual(wait, 1200, "等 15 分钟不够：排队十几分钟是常态")
        self.assertGreaterEqual(self.jobs["deploy"]["timeout-minutes"] * 60, wait + 600,
                                "job 超时要给等待留 10 分钟余量，否则结论还没打印就被 cancel")
        code = shell_code(step["run"])
        self.assertIn("deadline=$(( $(date +%s) + WAIT ))", code)
        self.assertIn('while [ "$(date +%s)" -lt "$deadline" ]', code)
        for line in code.splitlines():
            if "curl " in line:
                self.assertIn("--max-time", line, "deploy 的每次请求都要 --max-time：" + line)
        # 排队不是失败：日志里要说出来，结尾也要说清「没轮到执行、生产没被碰过」
        self.assertIn("state=queued", code)
        self.assertIn("还在中台排队", code)

    def test_missing_secrets_warn_instead_of_failing(self):
        run = self.step("deploy", "mihomopool.deploy")["run"]
        self.assertIn("AUTOLOOP_HOOK_URL", run)
        self.assertIn("AUTOLOOP_SOURCE_KEY", run)
        self.assertRegex(run, r"::warning::[^\n]*\n\s*exit 0")

    def test_deploy_only_follows_a_real_push(self):
        deploy = self.jobs["deploy"]
        self.assertIn("build", deploy["needs"])
        # 推上去了才上线：没推（合并 master / PR / 缺 Docker secret）时整段跳过，
        # 而不是拿个不存在的 tag 去部署
        self.assertIn("pushed", str(deploy["if"]))
        self.assertNotIn("pull_request", str(deploy["if"]))


class TestNasComposeSync(unittest.TestCase):
    """NAS 上那份 compose 是手工副本：仓库改了不会自己过去，story 漏同步过一个卷声明，
    重拉镜像后页面配置丢了。`deploy/nas/sync.sh` 就是这条同步链，所以它自己也得钉住：

    - 默认只看 diff，`--apply` 才写（误跑一次不能把线上 compose 改掉）；
    - 写之前备份、写之后用 docker compose 校验，校验不过要能回滚；
    - 只碰 docker-compose.yaml 一个文件：不读不写 .env，不碰 runtime/configs 里的数据。
    """

    def setUp(self):
        self.src = read(NAS_SYNC)

    def test_script_is_runnable(self):
        self.assertTrue(os.path.exists(NAS_SYNC), "缺 deploy/nas/sync.sh")
        self.assertTrue(os.access(NAS_SYNC, os.X_OK), "同步脚本要可执行（chmod +x）")
        self.assertTrue(self.src.startswith("#!/bin/sh"))

    def test_dry_run_by_default(self):
        self.assertIn("APPLY=0", self.src)
        # 只有 --apply 会把开关打开，而且「没给 --apply 就退出」必须挡在任何写入之前
        self.assertIn("--apply) APPLY=1 ;;", self.src)
        guard = '[ "$APPLY" -ne 1 ]'
        self.assertIn(guard, self.src)
        self.assertLess(self.src.index(guard), self.src.index('cat > '),
                        "默认只看：APPLY 的闸门必须在写 NAS 之前")
        self.assertIn("diff -u", self.src)

    def test_apply_backs_up_then_validates(self):
        # 备份 → 写入 → 校验的顺序不能反：先校验再写等于没校验
        self.assertIn(".bak-", self.src)
        self.assertIn("docker compose --env-file .env -f docker-compose.yaml config -q", self.src)
        self.assertLess(self.src.index(".bak-"), self.src.index("config -q"),
                        "备份要在校验之前（校验失败才有东西可回滚）")
        self.assertIn("mv ", self.src)

    def test_goes_through_the_ssh_alias(self):
        # 走 ssh 别名，不写死 IP：换机器只改别名
        self.assertIn("ssh ", self.src)
        self.assertIn("xrznas", self.src)
        self.assertNotRegex(self.src, r"\b\d{1,3}(\.\d{1,3}){3}\b", "脚本里不该出现 IP")
        self.assertIn("/vol1/1000/docker/mihomo-pool", self.src)

    def test_touches_only_the_compose_file(self):
        # 逐行看非注释行：.env 只许作为 --env-file 交给 compose，数据目录一个字都不许出现
        for line in shell_code(self.src).splitlines():
            code = line.strip()
            if not code or code.startswith("#"):
                continue
            if ".env" in code:
                self.assertIn("--env-file .env", code, ".env 只许交给 compose 校验，不许读写：%s" % code)
            for forbidden in ("runtime", "configs", "port_entries", "sources"):
                self.assertNotIn(forbidden, code, "同步脚本不该碰 %s：%s" % (forbidden, code))


if __name__ == "__main__":
    unittest.main()
