#!/bin/sh
# NAS 上的 compose 是手工副本：仓库里改了它不会自己过去。story 就漏同步过一次卷声明，
# 重拉镜像后页面配置丢了。这个脚本只干一件事——把仓库的 deploy/nas/docker-compose.yml 与
# NAS 上的 docker-compose.yaml 对齐：
#
#   deploy/nas/sync.sh             # 只打印 diff，不动 NAS（默认）
#   deploy/nas/sync.sh --apply     # 先备份 .bak-<时间戳> → 写入 → docker compose config -q 校验
#
# 只碰 docker-compose.yaml 这一个文件：不读不写 .env（线上 token）、不碰 runtime 与 configs
# 里的数据，也不重启容器——同步完容器仍按旧文件跑，要生效得人显式 `docker compose up -d`
# （或者等 NAS 上的上线流程做）。
#
# 走 ssh 别名（默认 xrznas，可用 NAS_HOST 覆盖），不写死 IP：换机器只改别名。
set -eu

HOST=${NAS_HOST:-xrznas}
DIR=${NAS_DIR:-/vol1/1000/docker/mihomo-pool}
REMOTE="$DIR/docker-compose.yaml"
LOCAL=$(CDPATH= cd "$(dirname "$0")" && pwd)/docker-compose.yml

APPLY=0
for arg in "$@"; do
    case "$arg" in
        --apply) APPLY=1 ;;
        -h|--help)
            printf '%s\n' \
                "用法：deploy/nas/sync.sh [--apply]" \
                "" \
                "  默认：打印 NAS 上的 docker-compose.yaml 与仓库这份的差异，不改任何东西。" \
                "  --apply：备份成 docker-compose.yaml.bak-<时间戳>，写入后用" \
                "           docker compose --env-file .env -f docker-compose.yaml config -q 校验；" \
                "           校验不过自动回滚到备份。" \
                "" \
                "环境变量：NAS_HOST（默认 xrznas，ssh 别名）、NAS_DIR（默认 /vol1/1000/docker/mihomo-pool）"
            exit 0 ;;
        *) printf 'sync: 不认识的参数：%s（只认 --apply）\n' "$arg" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
die() { printf 'sync: %s\n' "$*" >&2; exit 1; }

[ -f "$LOCAL" ] || die "找不到仓库里的 compose：$LOCAL"

ssh "$HOST" "test -d '$DIR'" || die "NAS 上没有部署目录 $DIR（先按 deploy/nas/README.md「首次部署」建目录）"

remote_file=$(mktemp)
diff_out=$(mktemp)
trap 'rm -f "$remote_file" "$diff_out"' EXIT INT TERM

if ssh "$HOST" "cat '$REMOTE'" > "$remote_file" 2>/dev/null; then
    exists=1
else
    exists=0
fi

changed=1
if [ "$exists" -eq 0 ]; then
    say "NAS 上还没有 $REMOTE"
else
    # diff 在本地跑：NAS 上不一定有 diff，而且本地跑输出直接对着人
    # 方向：- 是 NAS 上现在跑的，+ 是仓库里的。exit 1 = 有差异，exit 2 = diff 自己出错。
    status=0
    diff -u "$remote_file" "$LOCAL" > "$diff_out" || status=$?
    if [ "$status" -eq 0 ]; then
        say "已经一致：$HOST:$REMOTE"
        changed=0
    elif [ "$status" -eq 1 ]; then
        say "NAS 上的 compose 与仓库不一致（- NAS 现状 / + 仓库这份）："
        cat "$diff_out"
    else
        die "diff 失败（$LOCAL 与 $HOST:$REMOTE）"
    fi
fi

[ "$changed" -eq 1 ] || exit 0

if [ "$APPLY" -ne 1 ]; then
    say ""
    say "只看不改。确认要写上去就加 --apply：会先备份成 $REMOTE.bak-<时间戳>，再校验 compose。"
    exit 0
fi

stamp=$(date +%Y%m%d-%H%M%S)
say "写入 $HOST:$REMOTE（备份 docker-compose.yaml.bak-$stamp）"

# 先写同目录的临时文件再 mv：写一半断线不会留下半份 compose
ssh "$HOST" "cat > '$DIR/docker-compose.yaml.new.$stamp'" < "$LOCAL"

ssh "$HOST" "set -eu
    cd '$DIR'
    if [ -f docker-compose.yaml ]; then
        cp docker-compose.yaml 'docker-compose.yaml.bak-$stamp'
    fi
    mv 'docker-compose.yaml.new.$stamp' docker-compose.yaml
    if docker compose --env-file .env -f docker-compose.yaml config -q; then
        echo 'sync: compose 校验通过（docker compose config -q）'
    else
        rm -f 'docker-compose.yaml.new.$stamp'
        if [ -f 'docker-compose.yaml.bak-$stamp' ]; then
            mv 'docker-compose.yaml.bak-$stamp' docker-compose.yaml
            echo 'sync: 校验没过，已回滚到备份' >&2
        else
            echo 'sync: 校验没过，NAS 上原本没有 compose，没有可回滚的备份' >&2
        fi
        exit 1
    fi"

say "同步完成。容器还在按旧文件跑，要生效：cd $DIR && docker compose up -d"
