# mihomo-pool 面板镜像：面板（python）+ mihomo 内核 + geo 数据库，一个容器把池子跑起来。
#
# 三条硬约定（有门禁在测试里盯着，见 tests/test_docker.py）：
# 1. geo 库放 `/app/geo`，**不能**放 `/app/runtime`——那个目录要挂卷，卷会盖掉镜像内容；
#    容器启动时由 `deploy/docker-entrypoint.sh` 补进 runtime，且只补不覆盖。
# 2. 内核与 geo 库在构建期下载并校验：运行期再下会变成「容器起来了但内核起不来」。
# 3. 基础镜像 python:3.12-alpine：本机 Docker 走 registry 镜像（daocloud/1panel/rat.dev），
#    alpine 系能拉、Debian 系不稳定（story 那边同样的经验）。
FROM python:3.12-alpine

# 版本戳：CI 构建时传 `--build-arg GIT_SHA=<commit sha>`，在镜像里写成 OCI 标签。
# NAS 上的版本漂移监控读 revision 标签判断「容器跑的是不是 master 最新那一版」——
# 只有标签没有 ARG 时它恒为空，看起来有、其实问不出任何东西。
ARG GIT_SHA=
LABEL org.opencontainers.image.title="mihomo-pool" \
      org.opencontainers.image.source="https://github.com/guicaiyue/mihomo-pool" \
      org.opencontainers.image.revision="${GIT_SHA}"

ARG MIHOMO_VERSION=v1.19.34
ARG MIHOMO_BASE=https://github.com/MetaCubeX/mihomo/releases/download
ARG GEO_BASE=https://github.com/MetaCubeX/meta-rules-dat/releases/download/latest
# 被墙环境构建时用镜像前缀（本机实测直连 GitHub release 会 exit 35/56）：
#   docker build --build-arg GITHUB_PROXY=https://gh-proxy.com/ .
ARG GITHUB_PROXY=

RUN apk add --no-cache ca-certificates tzdata curl \
 && cp /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
 && echo "Asia/Shanghai" > /etc/timezone

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 下载器单独拷进来（不跟 `COPY . /app` 走）：改一行代码不该重下内核与 geo。
# 它负责「代理前缀 → 直连、多轮退避」——GitHub releases 偶尔整段 504，而 `curl --retry 3`
# 的默认退避只有 1/2/4 秒，扛不住。见 deploy/fetch-asset.sh 里的实录。
COPY deploy/fetch-asset.sh /tmp/fetch-asset.sh
RUN chmod +x /tmp/fetch-asset.sh

# 内核：官方 release 的 linux-amd64-compatible 包（静态、体积小）。
RUN set -eux; \
    mkdir -p /app/bin; \
    GITHUB_PROXY="${GITHUB_PROXY}" /tmp/fetch-asset.sh /tmp/mihomo.gz \
        "${MIHOMO_BASE}/${MIHOMO_VERSION}/mihomo-linux-amd64-compatible-${MIHOMO_VERSION}.gz"; \
    gunzip -c /tmp/mihomo.gz > /app/bin/mihomo; \
    chmod 755 /app/bin/mihomo; \
    rm -f /tmp/mihomo.gz; \
    /app/bin/mihomo -v

# geo 库：落到 /app/geo（不在卷里），由入口脚本在容器启动时补进 runtime。
RUN set -eux; \
    mkdir -p /app/geo /app/runtime; \
    for f in geoip.metadb geosite.dat; do \
      GITHUB_PROXY="${GITHUB_PROXY}" /tmp/fetch-asset.sh "/app/geo/$f" "${GEO_BASE}/$f"; \
      test -s "/app/geo/$f"; \
    done

# 同一个 sha 再写成运行时环境变量：LABEL 只有 `docker inspect` 看得到，而运维、
# 部署回执与 `GET /api/v1/status` 的 `panel_version` 只能问**容器里跑着的那个进程**
# 「你是哪一版」。容器里没有 .git，没有这一行时线上只能报 index.html 的 mtime。
# 放在 COPY 之前、下载类 RUN 之后：改 sha 只重建尾部两层，内核与 geo 照旧命中缓存。
ENV MPOOL_BUILD_COMMIT=${GIT_SHA}

COPY . /app
RUN chmod +x /app/deploy/docker-entrypoint.sh /app/start.sh /app/stop.sh /app/deploy.sh

EXPOSE 8006
VOLUME ["/app/runtime", "/app/configs"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${MPOOL_PORT:-8006}/health" || exit 1

ENTRYPOINT ["/app/deploy/docker-entrypoint.sh"]
CMD ["python", "-u", "server.py"]
