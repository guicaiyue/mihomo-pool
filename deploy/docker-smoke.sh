#!/bin/sh
# 镜像冒烟：把镜像真的当服务跑起来，走一遍「起得来 + 能干活」。
#
# 为什么不能只查文件：`tests/test_docker.py` 那套只认文件里写了什么，证明不了镜像能跑。
# 真会出事的都是运行时那几环——入口脚本、geo 补进卷、内核在容器里能不能起、
# listener 能不能开出来、**开出来的那个口上应答的是不是本池**、HEALTHCHECK 的命令
# 自己通不通。任何一环断，文件层面全绿、容器一起就废。最后那一环用的是和上线核对
# 同一个脚本、同一份判据（tools/listeners-watch.py），不另立一套说法。
#
# 用法（在仓库根目录跑：冒烟订阅和核对脚本都是相对路径）：
#   deploy/docker-smoke.sh [镜像]        # 默认 mihomo-pool:smoke
#   SMOKE_PORT=18076 deploy/docker-smoke.sh xirizhi/mihomo-pool:latest
#
# 中间文件（四个响应体）都写进**这次运行自己的**临时目录，不写共享 /tmp 的固定名：
# 同一台机器上两套门禁并发时，固定名会被对方 `curl -o` 截断，于是红在错的一步
# （「/health 没回 ok：」后面什么都没有）。跑完连目录一起删，不留东西。
#   SMOKE_TMP=/some/writable/dir deploy/docker-smoke.sh     # 临时目录的父目录，默认 /tmp
#   SMOKE_WAIT=60 SMOKE_WAIT_LISTENER=20 SMOKE_WAIT_HEALTHY=90   # 各处等待上限（秒），默认不调小
#
# 只用 18076→8006 一个映射，不碰宿主机上的生产面板（8006）。
set -eu

IMAGE=${1:-mihomo-pool:smoke}
NAME=${SMOKE_NAME:-mpool-smoke}
PORT=${SMOKE_PORT:-18076}
TOKEN=${SMOKE_TOKEN:-smoke-token-abc123}
SUB=${SMOKE_SUB:-tests/fixtures/smoke-sub.yaml}
TMPROOT=${SMOKE_TMP:-/tmp}
# 等多久由环境变量给：默认值与原来一样，红用例要验别的环时才把某一段调短
WAIT=${SMOKE_WAIT:-60}                  # 面板起来（/health 200）
WAIT_LISTENER=${SMOKE_WAIT_LISTENER:-20}  # 端口条目的 listener 在听
WAIT_HEALTHY=${SMOKE_WAIT_HEALTHY:-90}    # 容器自检变 healthy
BASE="http://127.0.0.1:$PORT"
AUTH="Authorization: Bearer $TOKEN"

say() { echo "  $*"; }

logs() { docker logs "$NAME" 2>&1 | tail -40 || true; }

fail() {
    echo "::error::docker 冒烟失败：$*" >&2
    # 容器自己是死是活比日志先看：起不来时日志常常是空的
    docker inspect --format '容器状态：{{.State.Status}} exit={{.State.ExitCode}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$NAME" >&2 2>/dev/null || true
    echo "--- 面板日志（尾 40 行）---" >&2
    logs >&2
    exit 1
}

# 取 JSON 里一个字段，支持点号路径（镜像和宿主机都不保证有 jq，python3 两边都有）
json_get() {
    python3 -c '
import json, sys
d = json.load(sys.stdin)
for part in sys.argv[1].split("."):
    d = d.get(part) if isinstance(d, dict) else None
print(d)
' "$1"
}

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    if [ -n "${WORK:-}" ]; then rm -rf "$WORK"; fi
}
trap cleanup EXIT

# 这次运行自己的临时目录。唯一性范围是「共享同一个 /tmp 的进程集合」——不是同一个
# 进程/同一个用例：同一台机器上并发跑两套门禁时，固定名会被对方截断（跑完还会留下
# 四个文件）。建不起来要说清是临时目录的问题，别让它长成「/health 超时」。
if ! WORK=$(mktemp -d "$TMPROOT/smoke.XXXXXX" 2>/dev/null); then
    echo "::error::docker 冒烟失败：临时目录建不起来（模板 $TMPROOT/smoke.XXXXXX）：$TMPROOT 不存在、不是目录或不可写；用 SMOKE_TMP 指一个可写的目录" >&2
    exit 1
fi
say "临时目录：$WORK"

# 1. 起容器：面板必须自己起来，不靠宿主机任何东西
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -p "$PORT:8006" -e "MPOOL_TOKEN=$TOKEN" "$IMAGE" >/dev/null
say "容器起来了：$IMAGE → 127.0.0.1:$PORT"

# 2. /health 要自己 200（HEALTHCHECK 判的就是这条，写错了容器永远 unhealthy）
i=0
while :; do
    code=$(curl -s -o "$WORK/health.json" -w '%{http_code}' --max-time 3 "$BASE/health" || true)
    [ "$code" = "200" ] && break
    i=$((i + 1))
    [ "$i" -ge "$WAIT" ] && fail "${WAIT}s 内面板没有 /health 200（最后 code=$code）"
    sleep 1
done
say "/health 200（等了 ${i}s）"

# 3. 不只是 200：进程活着但内部状态坏掉也是假绿
health=$(cat "$WORK/health.json")
echo "$health" | grep -q '"ok": true' || fail "/health 没回 ok：$health"

# 3.5 镜像得能自报版本：容器里没有 .git，能答「我是哪个 commit 变的」只能靠构建期
#     塞进去的 MPOOL_BUILD_COMMIT（Dockerfile 从 GIT_SHA 这个 build-arg 写成 ENV）。
#     CI 打的 tag 就是 40 位提交号，两边对不上 = 构建参数没传或没接上——那种镜像
#     上线以后，「线上跑的是哪一版」只能翻部署日志，问不到容器自己。
tag=${IMAGE##*:}
case "$IMAGE" in
    *:*) ;;
    *) tag="" ;;
esac
if printf '%s' "$tag" | grep -Eq '^[0-9a-f]{40}$'; then
    version=$(curl -s --max-time 5 "$BASE/api/v1/status" -H "$AUTH" || true)
    said=$(printf '%s' "$version" | json_get status.panel_version.commit || true)
    src=$(printf '%s' "$version" | json_get status.panel_version.source || true)
    want=$(printf '%s' "$tag" | cut -c1-12)
    # 版本对不对，还得看它是**怎么知道的**：只有 source=image（构建期塞进 ENV 的那个
    # sha）才是「镜像自报」。source=mtime / 空说明容器里没有这份身份，那种镜像上线后
    # 既问不出跑的是哪一版，tools/listeners-watch.py --expect-commit 也会直接拒认。
    [ "$src" = "image" ] || fail "镜像说自己是哪一版，但来源是 '$src' 而不是 image：构建时少了 --build-arg GIT_SHA，或 Dockerfile 没把 GIT_SHA 写成 MPOOL_BUILD_COMMIT"
    [ "$said" = "$want" ] || fail "镜像报不出自己的构建版本：tag 是 $want，容器自报 '$said'（构建时少了 --build-arg GIT_SHA，或 Dockerfile 没把它写成 MPOOL_BUILD_COMMIT）"
    say "镜像自报版本 = tag 前 12 位（$said，来源 image）"
else
    say "镜像 tag '$tag' 不是 40 位提交号（本地构建），跳过版本自报核对"
fi

# 4. geo 库必须已经从镜像补进 runtime 卷（订阅带 GEOSITE 时缺了整份配置 400）
docker exec "$NAME" sh -c 'test -s /app/runtime/geoip.metadb && test -s /app/runtime/geosite.dat' \
    || fail "入口脚本没把 geo 库补进 /app/runtime"
say "geo 库已补进 runtime"

# 5. .env 绝不能进镜像（里面有线上 token）
docker exec "$NAME" sh -c 'test ! -e /app/.env' || fail "镜像里有 .env"

# 6. 导一份订阅：这一步才会起内核，是「镜像能不能干活」的关键
docker cp "$SUB" "$NAME:/tmp/sub.yaml" >/dev/null
code=$(curl -s -o "$WORK/import.json" -w '%{http_code}' --max-time 90 \
    -X POST "$BASE/api/v1/config/import_path" -H "$AUTH" -H 'Content-Type: application/json' \
    -d '{"path":"/tmp/sub.yaml","name":"smoke"}' || true)
[ "$code" = "200" ] || fail "导入订阅失败：HTTP $code $(cat "$WORK/import.json" 2>/dev/null)"

i=0
while :; do
    status=$(curl -s --max-time 5 "$BASE/api/v1/status" -H "$AUTH" || true)
    run_ok=$(echo "$status" | json_get status.runtime_ok || echo "")
    core_ok=$(echo "$status" | json_get status.core_alive || echo "")
    [ "$run_ok" = "True" ] && [ "$core_ok" = "True" ] && break
    i=$((i + 1))
    [ "$i" -ge 30 ] && fail "30s 内内核没起来：runtime_ok=$run_ok core_alive=$core_ok"
    sleep 1
done
say "导订阅后内核在跑：runtime_ok=true core_alive=true（等了 ${i}s）"

# 7. 开一条端口条目：listener 真绑上了才算「能干活」
code=$(curl -s -o "$WORK/entry.json" -w '%{http_code}' --max-time 30 \
    -X POST "$BASE/api/v1/portentries/save" -H "$AUTH" -H 'Content-Type: application/json' \
    -d '{"port":20000,"name":"smoke","mode":"random","members":["SMOKE-HK","SMOKE-JP"],"enabled":true}' || true)
[ "$code" = "200" ] || fail "保存端口条目失败：HTTP $code $(cat "$WORK/entry.json" 2>/dev/null)"

# 在容器里自己连自己：口开着是后面那些判断的前提（连都连不上就别谈是谁在应答）
i=0
while :; do
    if docker exec "$NAME" python3 -c 'import socket,sys; s=socket.socket(); s.settimeout(3); sys.exit(0 if s.connect_ex(("127.0.0.1", 20000)) == 0 else 1)' 2>/dev/null; then
        break
    fi
    i=$((i + 1))
    [ "$i" -ge "$WAIT_LISTENER" ] && fail "端口条目 20000 的 listener ${WAIT_LISTENER}s 内没在听"
    sleep 1
done
say "端口条目 20000 的 listener 在听（等了 ${i}s）"

# 7.5 「口开着」不等于「这个口是本池在应答」——这条判据在这个项目里修了十几处
#     （端口被别人的服务占着时内核照样回 204、照旧 bind 失败，只在 runtime/mihomo.log
#     里打一行 listen err），镜像冒烟不能还用最弱的「能 connect」当结论。
#
#     这里直接跑上线核对用的**同一把尺**：tools/listeners-watch.py（只用标准库）去
#     每个口做一次 SOCKS5 握手，全都由本池应答才算过。退出码本身就是判据：0 全绿、
#     1 确凿故障（别人的服务 / 没人听 / 条目没生成）、2 没查到（别读成健康）、
#     3 问不到（这个镜像里 /api/v1/listeners 根本没接上）、4 内核不在、5 版本对不上。
#     顺带这也是那份脚本唯一一次真的跑在容器上——它以前只有单元测试和线上那一次。
#
#     再放一条**已停用**的条目：停用的口本来就不该在，它该落在 skipped 里被认成
#     「已停用」而不是故障。把「条目还在、只是这一轮没生成」读成「条目没了 / 坏了」，
#     会让人去查一个没问题的端口。
code=$(curl -s -o "$WORK/off.json" -w '%{http_code}' --max-time 30 \
    -X POST "$BASE/api/v1/portentries/save" -H "$AUTH" -H 'Content-Type: application/json' \
    -d '{"port":20001,"name":"smoke-off","mode":"random","members":["SMOKE-HK","SMOKE-JP"],"enabled":false}' || true)
[ "$code" = "200" ] || fail "保存已停用的端口条目失败：HTTP $code $(cat "$WORK/off.json" 2>/dev/null)"

# tag 是提交号时连版本一起核（跟上线后那条命令完全一样）；本地构建没有身份，跳过版本那段
if printf '%s' "$tag" | grep -Eq '^[0-9a-f]{40}$'; then
    wt=0
    watch_out=$(python3 tools/listeners-watch.py --base-url "$BASE" --token "$TOKEN" \
        --budget 10 --expect-commit "$tag" 2>&1) || wt=$?
else
    wt=0
    watch_out=$(python3 tools/listeners-watch.py --base-url "$BASE" --token "$TOKEN" \
        --budget 10 2>&1) || wt=$?
fi
[ "$wt" = "0" ] || fail "端口条目不是「全都由本池在应答」（tools/listeners-watch.py 退出 $wt）：$(printf '%s' "$watch_out" | tail -8)"
printf '%s' "$watch_out" | grep -q '另有 1 条条目已停用' \
    || fail "已停用的条目没被认成「已停用」（停用的口不该读成故障）：$(printf '%s' "$watch_out" | tail -8)"
say "每个端口条目都由本池在应答（tools/listeners-watch.py 退出 0，已停用的那条不算故障）"

# 8. 容器自检得是 healthy：HEALTHCHECK 命令本身写错，这里会红
i=0
while :; do
    hs=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$NAME")
    [ "$hs" = "healthy" ] && break
    [ "$hs" = "unhealthy" ] && fail "容器被判为 unhealthy（HEALTHCHECK 自己不通）"
    i=$((i + 1))
    [ "$i" -ge "$WAIT_HEALTHY" ] && fail "${WAIT_HEALTHY}s 内容器没变成 healthy，当前：$hs"
    sleep 1
done
say "容器自检 healthy"

# 9. 起来之后面板日志里不该有整份配置加载失败
if logs | grep -qiE 'level=error.*(config|geosite|geoip)'; then
    fail "面板/内核日志里有配置或 geo 相关报错"
fi

echo "镜像冒烟通过：$IMAGE"
