#!/bin/bash
# mihomo-pool 一键部署：新服务器上只需要本目录 + python3
# 用法: ./deploy.sh   (可先编辑 .env 改 Token/端口)
set -e
cd "$(dirname "$0")"

echo "[1/3] python venv + pyyaml"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
if ! .venv/bin/python -c "import yaml" 2>/dev/null; then
  .venv/bin/pip install -q pyyaml -i "${PIP_INDEX:-https://pypi.tuna.tsinghua.edu.cn/simple}" \
    || .venv/bin/pip install -q pyyaml
fi

echo "[2/3] mihomo binary"
if [ ! -x bin/mihomo ]; then
  mkdir -p bin
  URL=$(.venv/bin/python - <<'EOF'
import json, urllib.request
d = json.load(urllib.request.urlopen("https://api.github.com/repos/MetaCubeX/mihomo/releases/latest", timeout=30))
print([a["browser_download_url"] for a in d["assets"]
       if a["name"].startswith("mihomo-linux-amd64-compatible-") and a["name"].endswith(".gz")][0])
EOF
)
  curl -sL -m 300 -o bin/mihomo.gz "$URL"
  gunzip -f bin/mihomo.gz
  chmod 755 bin/mihomo
fi
./bin/mihomo -v | head -1

echo "[2.5/3] sing-box binary (本地节点 CF-WS 入站用)"
if [ ! -x bin/sing-box ]; then
  mkdir -p bin
  URL=$(.venv/bin/python - <<'EOF'
import json, urllib.request
d = json.load(urllib.request.urlopen("https://api.github.com/repos/SagerNet/sing-box/releases/latest", timeout=30))
print([a["browser_download_url"] for a in d["assets"]
       if a["name"].startswith("sing-box-") and "linux-amd64" in a["name"] and a["name"].endswith(".tar.gz")
       and "legacy" not in a["name"]][0])
EOF
)
  curl -sL -m 300 -o bin/sing-box.tar.gz "$URL"
  tar xzf bin/sing-box.tar.gz -C bin/
  mv -f bin/sing-box-*/sing-box bin/sing-box
  rm -rf bin/sing-box-*/ bin/sing-box.tar.gz
fi
./bin/sing-box version | head -1

echo "[2.8/3] geo databases (GEOSITE/GEOIP 规则用；缺了会让带 GEOSITE 的订阅整份加载失败)"
mkdir -p runtime
for f in geoip.metadb geosite.dat; do
  if [ -s "runtime/$f" ]; then
    echo "  runtime/$f 已存在，跳过"
    continue
  fi
  echo "  下载 $f ..."
  curl -sL -m 600 -o "runtime/$f" \
    "https://github.com/MetaCubeX/meta-rules-dat/releases/download/latest/$f" || true
  if [ ! -s "runtime/$f" ]; then
    echo "  !! $f 没下下来：离线环境请手动放到 runtime/，否则带 GEOSITE 规则的订阅会让 mihomo 400" >&2
    rm -f "runtime/$f"
  fi
done

echo "[3/3] start"
if [ ! -f .env ]; then
  printf 'MPOOL_PORT=8006\nMPOOL_TOKEN=changeme\nMPOOL_CONTROLLER=127.0.0.1:9090\nMPOOL_PORT_RANGE=20000-20999\nMPOOL_LOCAL_PORT=7893\nMPOOL_LOCAL_VLESS_PORT=17990\nMPOOL_CFWS_PORT=8443\nMPOOL_IPQ_PORT=7894\n' > .env
  echo "已生成默认 .env，请修改 MPOOL_TOKEN！"
fi
./start.sh
sleep 3

PORT=""
[ -f .env ] && PORT=$(sed -n 's/^MPOOL_PORT=//p' .env | tr -d '\"'"'" | head -1)
PORT="${MPOOL_PORT:-${PORT:-8006}}"
IP=$(curl -s -m 5 https://ifconfig.me/ip || curl -s -m 5 https://ipinfo.io/ip || echo "<服务器IP>")
echo
echo "部署完成："
echo "  面板:     http://$IP:$PORT/          (Token 在 .env)"
echo "  节点订阅: http://$IP:$PORT/local-node.yaml   (clash 配置→新建→URL)"
echo "  端口条目: 面板「端口」页新建，端口只允许 ${MPOOL_PORT_RANGE:-20000-20999}（改 configs/ports.conf 的 range）"
echo "  测试:     curl -x http://$IP:${MPOOL_LOCAL_PORT:-7893} http://api.ipify.org"
echo "            （走代理出口请用端口条目里建的端口，不再有 7890/7891/7892）"
echo "  守护:     ./deploy/install-unit.sh   (交给 systemd，面板退出自动拉起；只 nohup 起的进程没人管)"
