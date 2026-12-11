#!/bin/bash
cd "$(dirname "$0")" || exit 1
# 端口从 .env 读：面板端口在 .env 里改是文档写明的用法，
# 只认 shell 变量的话，start 会在错误的端口上判断「已经在跑」，stop 则找不到进程。
PORT="${MPOOL_PORT:-}"
if [ -z "$PORT" ] && [ -f .env ]; then
  PORT=$(sed -n 's/^MPOOL_PORT=//p' .env | tr -d '\"'"'" | head -1)
fi
PORT="${PORT:-8006}"
if ss -tln 2>/dev/null | grep -q ":$PORT "; then
  echo "mihomo-pool already listening on $PORT"
  exit 0
fi
mkdir -p configs/history runtime
# subconverter 可选：二进制放 bin/subconverter/ 时顺手起它，面板填 MPOOL_SUBCONVERTER 才用得上。
SUBCONV="$PWD/bin/subconverter/subconverter/subconverter"
if [ -x "$SUBCONV" ] && ! ss -tln 2>/dev/null | grep -q ":25500 "; then
  (cd "$(dirname "$SUBCONV")" && setsid nohup ./subconverter >> "$OLDPWD/runtime/subconverter.log" 2>&1 &)
  echo "started subconverter (127.0.0.1:25500)"
fi
setsid nohup .venv/bin/python server.py >> runtime/service.log 2>&1 &
echo "started mihomo-pool pid=$!"
