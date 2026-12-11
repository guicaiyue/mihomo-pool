#!/bin/sh
# 容器启动前把镜像里的 geo 库补进 runtime（运行时目录是卷，卷会盖掉镜像内容）。
# 只补不覆盖：使用者自己放的新版 geo 库不能被镜像里的旧文件盖掉。
set -eu
mkdir -p /app/runtime /app/configs/history
for f in geoip.metadb geosite.dat; do
  if [ ! -s "/app/runtime/$f" ] && [ -s "/app/geo/$f" ]; then
    cp "/app/geo/$f" "/app/runtime/$f"
  fi
done
exec "$@"
