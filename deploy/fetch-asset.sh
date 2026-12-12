#!/bin/sh
# 构建期下载一个 release 资产，扛得住上游的短暂 5xx：先试 GITHUB_PROXY 前缀，再直连官方，
# 每个来源轮流试 FETCH_TRIES 轮，失败按 5s/10s/15s 退避。
#
#   deploy/fetch-asset.sh <输出路径> <官方 URL>
#
#   GITHUB_PROXY=https://gh-proxy.com/  deploy/fetch-asset.sh /tmp/x.gz https://github.com/...
#
# 为什么要有这个脚本（2026-12-13 实录）：一次 PR 的 build job 从 GitHub releases 取内核
# 连续 4 次拿到 504——`curl --retry 3` 的默认退避只有 1/2/4 秒，十几秒的上游抖动就把它
# 打穿，镜像构建失败。重跑同一条 job 就绿了，说明代码没问题、是上游瞬断。可打 tag 上线时
# 同一次抖动换来的就是「上线失败 + NAS 自动回滚」，所以下载这一步要能自己熬过几十秒。
#
# 三条约定：
# · 先写 `.part` 再改名：半截文件不会被当成下好了（`test -s` 也骗不过它）。
# · 只重试「下载失败」，不吞别的错：退出码原样保留给构建日志。
# · 不引第三方镜像：`GITHUB_PROXY` 由构建方显式给（本机被墙时给 gh-proxy 前缀），
#   脚本自己不挑源，免得镜像构建依赖一个没人维护的加速站。
set -eu

OUT=${1:?用法: fetch-asset.sh <输出路径> <官方 URL>}
URL=${2:?用法: fetch-asset.sh <输出路径> <官方 URL>}
PROXY=${GITHUB_PROXY:-}
TRIES=${FETCH_TRIES:-3}
BACKOFF=${FETCH_BACKOFF:-5}

mkdir -p "$(dirname "$OUT")"
PART="$OUT.part"

# 一次尝试：成功就落盘并返回 0，失败清掉半截文件返回 1。
try_url() {
    _url=$1
    if curl -fsSL --connect-timeout 10 --retry 2 --retry-delay 2 --retry-all-errors \
            -o "$PART" "$_url"; then
        mv "$PART" "$OUT"
        printf 'fetch: %s ← %s\n' "$OUT" "$_url"
        return 0
    fi
    rm -f "$PART"
    return 1
}

attempt=1
while [ "$attempt" -le "$TRIES" ]; do
    if [ -n "$PROXY" ] && try_url "${PROXY}${URL}"; then
        exit 0
    fi
    if try_url "$URL"; then
        exit 0
    fi
    if [ "$attempt" -lt "$TRIES" ]; then
        wait_s=$((BACKOFF * attempt))
        printf 'fetch: 第 %s 轮失败，%s 秒后重试（%s）\n' "$attempt" "$wait_s" "$URL" >&2
        sleep "$wait_s"
    fi
    attempt=$((attempt + 1))
done

rm -f "$PART"
printf 'fetch: 下载失败：%s（代理前缀与直连各试了 %s 轮；上游 5xx 抖动或网络不通都长这样）\n' \
    "$URL" "$TRIES" >&2
exit 1
