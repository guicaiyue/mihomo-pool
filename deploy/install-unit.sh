#!/bin/bash
# 把面板交给 systemd（user unit）守护。用法：
#   deploy/install-unit.sh                        # 本目录装成 mihomo-pool.service 并启动
#   deploy/install-unit.sh --dir /path --name mihomo-pool-2   # 第二个实例用别的 unit 名
#   deploy/install-unit.sh --print                # 只打印渲染后的 unit，不安装
#   deploy/install-unit.sh --no-start             # 安装但不启动
set -euo pipefail
SELF_DIR=$(cd "$(dirname "$0")" && pwd)
DIR=$(cd "$SELF_DIR/.." && pwd)
NAME=mihomo-pool
START=1
PRINT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dir)
      [ -d "${2:-}" ] || { echo "--dir 要一个存在的目录: ${2:-}" >&2; exit 2; }
      DIR=$(cd "$2" && pwd); shift 2 ;;
    --name) NAME=${2:?--name 要 unit 名}; shift 2 ;;
    --no-start) START=0; shift ;;
    --print) PRINT=1; shift ;;
    -h|--help)
      printf '%s\n' \
        '用法: deploy/install-unit.sh [--dir 项目目录] [--name unit名] [--no-start] [--print]' \
        '  默认把本目录装成 mihomo-pool.service 并 enable --now。'
      exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

TEMPLATE="$SELF_DIR/mihomo-pool.service"
[ -f "$TEMPLATE" ] || { echo "找不到 unit 模板: $TEMPLATE" >&2; exit 1; }
RENDERED=$(sed -e "s#__PROJECT_DIR__#$DIR#g" "$TEMPLATE")
if [ "$PRINT" = 1 ]; then
  printf '%s\n' "$RENDERED"
  exit 0
fi

# 面板要用项目自己的 venv 和 bin/mihomo：没装就别装 unit，先跑 ./deploy.sh。
[ -x "$DIR/.venv/bin/python" ] || { echo "没有 $DIR/.venv/bin/python，先跑 ./deploy.sh" >&2; exit 1; }

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$UNIT_DIR"
printf '%s\n' "$RENDERED" > "$UNIT_DIR/$NAME.service"
systemctl --user daemon-reload
# start.sh / stop.sh 认这一行，看到就把起停转给 systemctl（直接起进程没人守护）。
printf '%s\n' "$NAME" > "$DIR/.systemd-unit"
if [ "$START" = 1 ]; then
  systemctl --user enable --now "$NAME.service"
fi
echo "installed $UNIT_DIR/$NAME.service  (WorkingDirectory=$DIR)"
systemctl --user --no-pager --lines=0 status "$NAME.service" 2>&1 | head -4 || true
if ! loginctl show-user "$(id -u)" -p Linger 2>/dev/null | grep -q 'Linger=yes'; then
  echo "提示：没开 linger，注销登录后这个 unit 会停；要长期跑：sudo loginctl enable-linger $(id -u)"
fi
