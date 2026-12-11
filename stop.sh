#!/bin/bash
cd "$(dirname "$0")" || exit 1
# 端口从 .env 读：面板端口在 .env 里改是文档写明的用法，
# 只认 shell 变量的话，start 会在错误的端口上判断「已经在跑」，stop 则找不到进程。
PORT="${MPOOL_PORT:-}"
if [ -z "$PORT" ] && [ -f .env ]; then
  PORT=$(sed -n 's/^MPOOL_PORT=//p' .env | tr -d '\"'"'" | head -1)
fi
PORT="${PORT:-8006}"

# 面板交给 systemd 管时（.systemd-unit 由 deploy/install-unit.sh 写），必须用
# systemctl stop：只 kill 面板进程的话 Restart=always 会把它立刻拉回来。
if [ -f .systemd-unit ]; then
  UNIT=$(head -1 .systemd-unit)
  if systemctl --user is-active --quiet "$UNIT" 2>/dev/null; then
    systemctl --user stop "$UNIT" && echo "stopped via systemd: $UNIT"
  fi
fi

PIDS=$(ss -tlnp 2>/dev/null | grep ":$PORT " | grep -oE "pid=[0-9]+" | cut -d= -f2 | sort -u)
for pid in $PIDS; do kill "$pid" 2>/dev/null; done
pkill -f "bin/mihomo -d .*mihomo-pool/runtime" 2>/dev/null
sleep 1
echo "stopped mihomo-pool"
pkill -f "sing-box run -c .*mihomo-pool/runtime" 2>/dev/null
pkill -f "bin/subconverter/.*/subconverter" 2>/dev/null
