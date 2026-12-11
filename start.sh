#!/bin/bash
cd "$(dirname "$0")" || exit 1
if ss -tln 2>/dev/null | grep -q ":${MPOOL_PORT:-8006} "; then
  echo "mihomo-pool already listening on ${MPOOL_PORT:-8006}"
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
