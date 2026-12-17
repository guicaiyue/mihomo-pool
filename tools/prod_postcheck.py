#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prod_postcheck — 上线后、交接产品体验前的生产只读 postcheck。

只做 GET、只读、零依赖（Python stdlib）。它回答的是「线上这一版现在的
只读事实是否还满足上线基线」：任何不一致、缺字段、未知值、超时、401、
坏 JSON、坏基线都 FAIL（exit 1；参数/配置错误 exit 2），不自动修复，
绝不写生产、不触发刷新/测速/reload、不读不写 runtime/ 或 configs/。

用法（token 只从环境变量读，不打印、不落盘、不进 URL）::

    MPOOL_TOKEN=... python3 tools/prod_postcheck.py \\
        --base-url http://192.168.1.4:8006 \\
        --expect-commit <40 位或前 12 位 sha> \\
        --baseline tools/prod_postcheck_baseline.json

输出：每项一行 ``PASS/FAIL <id> <证据摘要>``，末尾 ``N passed, M failed``。
"""
import argparse
import datetime
import json
import math
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2

MISSING = object()
MAX_BODY_BYTES = 32 * 1024 * 1024

# 默认 profile：endpoint 与字段路径都可被 --profile-json / --field-map 覆盖。
# 字段路径相对对应响应根（行字段相对每一行对象）。
DEFAULT_PROFILE = {
    "name": "mihomo-pool",
    "endpoints": {
        "health": "/health",
        "status": "/api/v1/status",
        "sources": "/api/v1/sources",
        "nodes": "/api/v1/nodes?dedupe=0",
        "listeners": "/api/v1/listeners",
        "portentries": "/api/v1/portentries",
    },
    "fields": {
        "health": {
            "ok": "ok",
            "runtime_ok": "runtime_ok",
            "nodes": "nodes",
        },
        "status": {
            "ok": "ok",
            "object": "status",
            "runtime_ok": "status.runtime_ok",
            "core_alive": "status.core_alive",
            "state_errors": "status.state_errors",
            "node_count": "status.node_count",
            "port_entries": "status.port_entries",
            "port_range": "status.port_range",
            "panel_version": "status.panel_version",
            "panel_source": "status.panel_version.source",
            "panel_commit": "status.panel_version.commit",
            "panel_dirty": "status.panel_version.dirty",
            "settings": "status.settings",
            "ipq_enabled": "status.settings.ipq_enabled",
            "ipq_health": "status.ipq_health",
            "ipq_enabled_flag": "status.ipq_health.enabled",
            "ipq_geo_enabled": "status.ipq_health.geo_enabled",
            "ipq_quality_records": "status.ipq_health.quality_records",
            "geo": "status.ipq_health.geo",
            "geo_last_status": "status.ipq_health.geo.last_status",
            "geo_last_run": "status.ipq_health.geo.last_run",
            "geo_run_status": "status.ipq_health.geo.last_run.status",
            "geo_run_reason": "status.ipq_health.geo.last_run.reason",
            "geo_run_quality_updated": "status.ipq_health.geo.last_run.quality_updated",
            "geo_records": "status.ipq_health.geo.records",
            "geo_failures": "status.ipq_health.geo.failures",
            "geo_last_fail": "status.ipq_health.geo.last_fail",
            "geo_node_failures": "status.ipq_health.geo.node_failures",
        },
        "sources": {
            "ok": "ok",
            "list": "sources",
            "runtime_node_count": "runtime_node_count",
            "merged_total": "merged_total",
            "count_diff": "count_diff",
            "top_diff": "diff",
            "top_diff_added": "diff.added_count",
            "top_diff_removed": "diff.removed_count",
            "top_diff_unchanged": "diff.unchanged_count",
            "top_diff_requested": "diff.analysis.requested",
            "top_diff_analyzed": "diff.analysis.analyzed",
            "top_diff_failed": "diff.analysis.failed",
            "top_diff_status": "diff.analysis.status",
            "top_diff_reason": "diff.analysis.reason",
            "top_diff_budget": "diff.analysis.skipped_budget",
            "top_diff_cap": "diff.analysis.skipped_cap",
            "row_id": "id",
            "row_enabled": "enabled",
            "row_file_state": "file_state",
            "row_file_error": "file_error",
            "row_nodes": "nodes",
            "row_loaded": "loaded_count",
            "row_merged": "merged_count",
            "row_cron": "cron",
            "row_next_run": "next_run",
            "row_last_status": "last_status",
            "row_last_diff": "last_diff",
            "diff_added": "last_diff.added_count",
            "diff_removed": "last_diff.removed_count",
            "diff_unchanged": "last_diff.unchanged_count",
            "diff_requested": "last_diff.analysis.requested",
            "diff_analyzed": "last_diff.analysis.analyzed",
            "diff_failed": "last_diff.analysis.failed",
            "diff_status": "last_diff.analysis.status",
            "diff_reason": "last_diff.analysis.reason",
            "diff_budget": "last_diff.analysis.skipped_budget",
            "diff_cap": "last_diff.analysis.skipped_cap",
        },
        "nodes": {
            "ok": "ok",
            "list": "nodes",
            "node_count": "node_count",
            "row_name": "name",
            "row_delay_ms": "delay_ms",
            "row_availability": "availability",
            "row_ip": "ip",
            "row_country": "country",
            "row_city": "city",
            "row_lat": "lat",
            "row_lon": "lon",
            "row_geo": "geo",
            "row_geo_source": "geo_source",
            "row_ip_ts": "ip_ts",
            "row_info_ts": "info_ts",
            "row_quality": "quality",
            "row_quality_ts": "quality.ts",
            "row_quality_info_ts": "quality.info_ts",
            "row_quality_score": "quality.score",
        },
        "listeners": {
            "ok": "ok",
            "list": "listeners",
            "range": "range",
            "count": "count",
            "core_up": "core_up",
            "listener_ok": "listener_ok",
            "listener_unknown": "listener_unknown",
            "problems": "problems",
            "unchecked": "unchecked",
            "skipped": "skipped",
            "row_port": "port",
            "row_state": "state",
        },
        "portentries": {
            "ok": "ok",
            "list": "entries",
            "range": "range",
            "row_port": "port",
            "row_name": "name",
            "row_mode": "mode",
            "row_enabled": "enabled",
            "row_alive": "alive",
            "row_members": "members",
            "row_listener_ok": "listener_ok",
            "row_listener_state": "listener_state",
            "row_probe": "probe",
            "row_probe_ok": "probe.ok",
        },
    },
}

# ── cron 5 段解析与可调度性（与 mihomo_mgr.parse_cron/cron_next_run 同口径） ──
CRON_FIELD_NAMES = ("分钟", "小时", "日", "月", "周")
CRON_FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _cron_field(text, name, lo, hi):
    text = str(text if text is not None else "")
    if not text:
        raise ValueError("%s字段不能为空" % name)
    values = set()
    for part in text.split(","):
        if not part:
            raise ValueError("%s字段有空的列表项：%r" % (name, text))
        if "/" in part:
            base, _sep, step_text = part.partition("/")
            if "/" in step_text or not base or not step_text:
                raise ValueError("%s字段步长写法不对：%s" % (name, part))
            if not re.fullmatch(r"\d+", step_text):
                raise ValueError("%s字段步长需为正整数：%s" % (name, part))
            step = int(step_text)
            if step <= 0:
                raise ValueError("%s字段步长需大于 0：%s" % (name, part))
            has_step = True
        else:
            base = part
            step = 1
            has_step = False
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            left, _sep, right = base.partition("-")
            if (not left or not right or "-" in right
                    or not re.fullmatch(r"\d+", left)
                    or not re.fullmatch(r"\d+", right)):
                raise ValueError("%s字段范围写法不对：%s" % (name, part))
            start, end = int(left), int(right)
            if start > end:
                raise ValueError("%s字段范围起点大于终点：%s" % (name, part))
        else:
            if not re.fullmatch(r"\d+", base):
                raise ValueError("%s字段含不支持的写法：%s" % (name, part))
            start = int(base)
            end = hi if has_step else start
        if not (lo <= start <= hi and lo <= end <= hi):
            raise ValueError("%s字段超出范围 %d-%d：%s" % (name, lo, hi, part))
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError("%s字段没有匹配值：%r" % (name, text))
    return values


def parse_cron(expr):
    if not isinstance(expr, str):
        raise ValueError("cron 需为字符串（5 段：分 时 日 月 周）")
    raw = expr.strip()
    if not raw:
        raise ValueError("cron 不能为空")
    if raw.startswith("@"):
        raise ValueError("不支持 %s 这类快捷语法，请写 5 段 cron" % raw.split()[0])
    parts = raw.split()
    if len(parts) != 5:
        raise ValueError("cron 需为 5 段（分 时 日 月 周），当前是 %d 段" % len(parts))
    parsed = []
    for text, name, (lo, hi) in zip(parts, CRON_FIELD_NAMES, CRON_FIELD_RANGES):
        parsed.append(_cron_field(text, name, lo, hi))
    weekdays = set(parsed[4])
    if 7 in weekdays:
        weekdays.discard(7)
        weekdays.add(0)
    if not weekdays:
        weekdays = {0}
    return {
        "expr": " ".join(parts),
        "minutes": sorted(parsed[0]),
        "hours": sorted(parsed[1]),
        "days": parsed[2],
        "months": parsed[3],
        "weekdays": weekdays,
        "dom_star": parts[2] == "*",
        "dow_star": parts[4] == "*",
    }


def cron_next_run(expr, after_ts):
    spec = parse_cron(expr)
    if isinstance(after_ts, bool) or not isinstance(after_ts, (int, float)):
        raise ValueError("cron_next_run 需要数字时刻 after_ts")
    origin = float(after_ts)
    start = datetime.date(*time.localtime(origin)[:3])
    for offset in range(0, 366 * 12 + 2):
        day = start + datetime.timedelta(days=offset)
        if day.month not in spec["months"]:
            continue
        dom_ok = day.day in spec["days"]
        dow = (day.weekday() + 1) % 7
        dow_ok = dow in spec["weekdays"]
        if spec["dom_star"] and spec["dow_star"]:
            day_ok = True
        elif spec["dom_star"]:
            day_ok = dow_ok
        elif spec["dow_star"]:
            day_ok = dom_ok
        else:
            day_ok = dom_ok or dow_ok
        if not day_ok:
            continue
        for hour in spec["hours"]:
            for minute in spec["minutes"]:
                ts = time.mktime((day.year, day.month, day.day,
                                  hour, minute, 0, 0, 0, -1))
                if ts > origin:
                    return float(ts)
    raise ValueError("cron 在可预见范围内没有匹配时刻（永不匹配）：%s" % spec["expr"])


# ── 小工具 ──────────────────────────────────────────────────────────────

class ConfigError(Exception):
    """参数/配置错误：exit 2，不进入检查。"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ConfigError(message)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return math.isfinite(float(v))


def get_path(obj, path):
    if not isinstance(path, str) or not path:
        return MISSING
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return cur


def need(obj, path, label, missing):
    val = get_path(obj, path)
    if val is MISSING:
        missing.append(label)
    return val


def _short(text, limit=120):
    s = str(text).replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[:limit - 1] + "…"
    return s


def _decode_json_file(value, what):
    """value 可以是路径或内联 JSON（--field-map 支持两者，便于脚本化）。"""
    text = None
    if isinstance(value, str) and value.strip().startswith("{"):
        text = value
    else:
        try:
            with open(value, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise ConfigError("%s 读不到：%s" % (what, exc.strerror or "IO 错误"))
    try:
        data = json.loads(text)
    except Exception:
        raise ConfigError("%s 不是合法 JSON" % what)
    return data


def _merge_profile(base, override, path):
    if isinstance(base, dict):
        if not isinstance(override, dict):
            raise ConfigError("profile 字段 %s 需为对象" % path)
        out = dict(base)
        for key, val in override.items():
            if key not in base:
                raise ConfigError("profile 含未知字段 %s.%s" % (path, key))
            out[key] = _merge_profile(base[key], val, "%s.%s" % (path, key))
        return out
    if not isinstance(override, str) or not override.strip():
        raise ConfigError("profile 字段 %s 需为非空字符串" % path)
    return override


def load_profile(args):
    profile = json.loads(json.dumps(DEFAULT_PROFILE, ensure_ascii=False))
    for value, what in ((args.profile_json, "--profile-json"),
                        (args.field_map, "--field-map")):
        if not value:
            continue
        override = _decode_json_file(value, what)
        if not isinstance(override, dict):
            raise ConfigError("%s 需为 JSON 对象" % what)
        profile = _merge_profile(profile, override, "profile")
    endpoints = profile.get("endpoints") or {}
    for name, path in endpoints.items():
        if not isinstance(path, str) or not path.startswith("/"):
            raise ConfigError("profile endpoint %s 需为以 / 开头的路径" % name)
        if "://" in path or re.search(r"(?i)(?:[?&])token=", path) or "\n" in path:
            raise ConfigError("profile endpoint %s 不允许包含 URL/token" % name)
    if not isinstance(profile.get("fields"), dict):
        raise ConfigError("profile 缺少 fields")
    return profile


def validate_base_url(base_url):
    base_url = str(base_url or "").strip()
    if not base_url:
        raise ConfigError("缺少 --base-url 或 MPOOL_BASE_URL")
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError("base URL 需形如 http://host:port")
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError("base URL 不允许包含用户信息或凭据")
    for key, _val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() == "token":
            raise ConfigError("base URL 不允许包含 token 参数（token 只从环境变量读）")
    return base_url.rstrip("/")


def validate_commit(value, what):
    text = str(value or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{12}|[0-9a-f]{40}", text):
        raise ConfigError("%s 需为 40 位或前 12 位十六进制提交号" % what)
    return text


def load_baseline(path):
    if not path:
        raise ConfigError("缺少基线文件")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        raise ConfigError("基线文件读不到：%s" % (exc.strerror or "IO 错误"))
    try:
        data = json.loads(raw)
    except Exception:
        raise ConfigError("基线不是合法 JSON")
    if not isinstance(data, dict):
        raise ConfigError("基线需为 JSON 对象")
    allowed_top = {"schema", "description", "source", "port_range", "listeners", "port_entries"}
    unknown = sorted(set(data) - allowed_top)
    if unknown:
        raise ConfigError("基线含未知字段：%s" % ",".join(unknown))
    if data.get("schema") != 1 or isinstance(data.get("schema"), bool):
        raise ConfigError("基线 schema 需为 1")
    pr = data.get("port_range")
    if not isinstance(pr, dict) or set(pr) != {"first", "last", "source"}:
        raise ConfigError("基线 port_range 需含 first/last/source")
    if (not is_int(pr.get("first")) or not is_int(pr.get("last"))
            or pr["first"] > pr["last"] or not isinstance(pr.get("source"), str)
            or not pr["source"]):
        raise ConfigError("基线 port_range 值非法")
    for key in ("listeners", "port_entries"):
        rows = data.get(key)
        if not isinstance(rows, list) or not rows:
            raise ConfigError("基线 %s 需为非空数组" % key)
    lkeys = {"port", "state"}
    seen = set()
    for i, row in enumerate(data["listeners"]):
        if not isinstance(row, dict) or set(row) != lkeys:
            raise ConfigError("基线 listeners[%d] 需恰好含 port/state" % i)
        if not is_int(row["port"]) or not isinstance(row["state"], str) or not row["state"]:
            raise ConfigError("基线 listeners[%d] 值非法" % i)
        if row["port"] in seen:
            raise ConfigError("基线 listeners 端口重复：%s" % row["port"])
        seen.add(row["port"])
    ekeys = {"port", "name", "mode", "enabled", "member_count",
             "listener_ok", "listener_state", "probe_ok"}
    erequired = ekeys - {"probe_ok"}
    seen_e = set()
    for i, row in enumerate(data["port_entries"]):
        if (not isinstance(row, dict)
                or not erequired <= set(row) <= ekeys):
            raise ConfigError("基线 port_entries[%d] 字段不符合约定" % i)
        if (not is_int(row["port"]) or not isinstance(row["name"], str)
                or not isinstance(row["mode"], str)
                or not isinstance(row["enabled"], bool)
                or not is_int(row["member_count"]) or row["member_count"] < 0
                or not isinstance(row["listener_ok"], bool)
                or not isinstance(row["listener_state"], str)
                or ("probe_ok" in row
                    and not isinstance(row["probe_ok"], bool))):
            raise ConfigError("基线 port_entries[%d] 值非法" % i)
        if row["port"] in seen_e:
            raise ConfigError("基线 port_entries 端口重复：%s" % row["port"])
        seen_e.add(row["port"])
    if seen != seen_e:
        raise ConfigError("基线 listeners 与 port_entries 端口集合不一致")
    return data


def load_tag_map(path):
    if not path:
        return None
    data = _decode_json_file(path, "--tag-commit-map")
    if not isinstance(data, dict) or not data:
        raise ConfigError("--tag-commit-map 需为非空 JSON 对象（tag -> 40/12 位 sha）")
    out = {}
    for tag, sha in data.items():
        if not isinstance(tag, str) or not tag:
            raise ConfigError("--tag-commit-map 含非法 tag")
        out[tag] = validate_commit(sha, "tag %s 对应提交" % tag)
    return out


# ── 只读 HTTP ───────────────────────────────────────────────────────────

def fetch_json(opener, base_url, path, token, timeout):
    url = base_url + path
    headers = {"Accept": "application/json",
               "User-Agent": "mihomo-pool-prod-postcheck/1"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", None)
            if code is None:
                code = resp.getcode()
            raw = resp.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        return {"ok": False, "error": "HTTP %s" % code}
    except (socket.timeout, TimeoutError):
        return {"ok": False, "error": "请求超时"}
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return {"ok": False, "error": "请求超时"}
        return {"ok": False, "error": "请求失败：%s" % _short(reason, 100)}
    except Exception as exc:  # noqa: BLE001 - 不吐 traceback
        return {"ok": False,
                "error": "请求异常：%s %s" % (type(exc).__name__, _short(exc, 100))}
    if code != 200:
        return {"ok": False, "error": "HTTP %s" % code}
    if len(raw) > MAX_BODY_BYTES:
        return {"ok": False, "error": "响应过大"}
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return {"ok": False, "error": "JSON 解析失败"}
    return {"ok": True, "data": data, "error": ""}


def fetch_ctx(ctx, name):
    res = ctx["fetch"].get(name)
    if not res or not res.get("ok"):
        return None, (res or {}).get("error") or "未请求"
    data = res.get("data")
    if not isinstance(data, dict):
        return None, "响应不是 JSON 对象"
    return data, ""


def status_doc(ctx):
    resp, err = fetch_ctx(ctx, "status")
    if resp is None:
        return None, "status 请求失败：%s" % err
    f = ctx["fields"]["status"]
    okv = get_path(resp, f["ok"])
    if okv is not True:
        return None, "status 响应 ok 不为 true"
    obj = get_path(resp, f["object"])
    if not isinstance(obj, dict):
        return None, "缺少字段：status 对象"
    return resp, ""


def sources_doc(ctx):
    resp, err = fetch_ctx(ctx, "sources")
    if resp is None:
        return None, None, "sources 请求失败：%s" % err
    f = ctx["fields"]["sources"]
    if get_path(resp, f["ok"]) is not True:
        return None, None, "sources 响应 ok 不为 true"
    rows = get_path(resp, f["list"])
    if not isinstance(rows, list):
        return None, None, "缺少字段：sources 列表"
    return resp, rows, ""


def nodes_doc(ctx):
    resp, err = fetch_ctx(ctx, "nodes")
    if resp is None:
        return None, None, "nodes 请求失败：%s" % err
    f = ctx["fields"]["nodes"]
    if get_path(resp, f["ok"]) is not True:
        return None, None, "nodes 响应 ok 不为 true"
    rows = get_path(resp, f["list"])
    if not isinstance(rows, list):
        return None, None, "缺少字段：nodes 列表"
    return resp, rows, ""


# ── 检查项 ──────────────────────────────────────────────────────────────

def check_health(ctx):
    resp, err = fetch_ctx(ctx, "health")
    if resp is None:
        return False, "health 请求失败：%s" % err
    f = ctx["fields"]["health"]
    missing = []
    okv = need(resp, f["ok"], "ok", missing)
    runtime_ok = need(resp, f["runtime_ok"], "runtime_ok", missing)
    nodes = need(resp, f["nodes"], "nodes", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if okv is not True:
        return False, "health ok=%r（要求 true）" % (okv,)
    if runtime_ok is not True:
        return False, "health runtime_ok=%r（要求 true）" % (runtime_ok,)
    if not is_int(nodes) or nodes < 0:
        return False, "health nodes=%r 不是非负整数" % (nodes,)
    return True, "ok=true runtime_ok=true nodes=%d" % nodes


def check_version(ctx):
    resp, err = status_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["status"]
    missing = []
    source = need(resp, f["panel_source"], "panel_version.source", missing)
    commit = need(resp, f["panel_commit"], "panel_version.commit", missing)
    dirty = need(resp, f["panel_dirty"], "panel_version.dirty", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if source != "image":
        return False, "panel_version.source=%r（要求 image）" % (source,)
    if not isinstance(commit, str) or commit.lower()[:12] != ctx["expected12"]:
        return False, "panel_version.commit=%r 不等于期望提交前 12 位 %s" % (
            commit, ctx["expected12"])
    if dirty is not False:
        return False, "panel_version.dirty=%r（要求 false）" % (dirty,)
    ev = "source=image commit=%s dirty=false" % commit.lower()[:12]
    tag = ctx.get("expect_tag")
    if tag:
        ev += " tag=%s" % tag
        mapping = ctx.get("tag_map")
        if mapping is not None:
            if tag not in mapping:
                return False, "tag %s 不在 tag-commit 映射中" % tag
            if mapping[tag][:12] != ctx["expected12"]:
                return False, "tag %s 映射提交 %s 与期望提交 %s 不一致" % (
                    tag, mapping[tag][:12], ctx["expected12"])
            ev += "(tag-commit 已核)"
        else:
            ev += "(仅记录；未提供 tag-commit-map)"
    return True, ev


def check_status_runtime(ctx):
    resp, err = status_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["status"]
    missing = []
    runtime_ok = need(resp, f["runtime_ok"], "runtime_ok", missing)
    core_alive = need(resp, f["core_alive"], "core_alive", missing)
    state_errors = need(resp, f["state_errors"], "state_errors", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if runtime_ok is not True:
        return False, "runtime_ok=%r（要求 true）" % (runtime_ok,)
    if core_alive is not True:
        return False, "core_alive=%r（要求 true）" % (core_alive,)
    if not isinstance(state_errors, list):
        return False, "state_errors 不是数组（%r）" % (type(state_errors).__name__,)
    if state_errors:
        return False, "state_errors 非空（%d 条：%s）" % (
            len(state_errors), _short(state_errors[0], 80))
    return True, "runtime_ok=true core_alive=true state_errors=0"


def check_sources_counts(ctx):
    resp, rows, err = sources_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["sources"]
    missing = []
    runtime = need(resp, f["runtime_node_count"], "runtime_node_count", missing)
    merged = need(resp, f["merged_total"], "merged_total", missing)
    diff = need(resp, f["count_diff"], "count_diff", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if not rows:
        return False, "sources 列表为空"
    if not is_int(runtime) or runtime < 0:
        return False, "runtime_node_count=%r 不是非负整数" % (runtime,)
    if not is_int(merged) or merged < 0:
        return False, "merged_total=%r 不是非负整数" % (merged,)
    if not is_int(diff):
        return False, "count_diff=%r 不是整数" % (diff,)
    enabled_merged = 0
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return False, "sources[%d] 不是对象" % i
        enabled = get_path(row, f["row_enabled"])
        merged_count = get_path(row, f["row_merged"])
        rid = get_path(row, f["row_id"])
        label = str(rid) if isinstance(rid, str) and rid else "#%d" % i
        if enabled is True:
            if not is_int(merged_count) or merged_count < 0:
                return False, "来源 %s 缺 merged 计数" % label
            enabled_merged += merged_count
        elif enabled is not False:
            return False, "来源 %s enabled 字段非法" % label
    if diff != runtime - merged:
        return False, ("count_diff=%d != runtime_node_count(%d) - merged_total(%d)"
                       % (diff, runtime, merged))
    if not (runtime == merged == enabled_merged):
        return False, ("计数不一致 runtime_node_count=%d merged_total=%d "
                       "sum(启用来源 merged)=%d" % (runtime, merged, enabled_merged))
    if diff != 0:
        return False, "count_diff=%d（要求 0）" % diff
    return True, ("runtime_node_count=%d merged_total=%d count_diff=0 "
                  "sum_enabled_merged=%d rows=%d" % (runtime, merged, enabled_merged, len(rows)))


def check_source_integrity(ctx):
    resp, rows, err = sources_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["sources"]
    if not rows:
        return False, "sources 列表为空"
    bad = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            bad.append("#%d 不是对象" % i)
            continue
        rid = get_path(row, f["row_id"])
        label = str(rid) if isinstance(rid, str) and rid else "#%d" % i
        if not isinstance(rid, str) or not rid:
            bad.append("%s 缺 id" % label)
        enabled = get_path(row, f["row_enabled"])
        if not isinstance(enabled, bool):
            bad.append("%s enabled 缺/非法" % label)
        for key, name in (("row_file_state", "file_state"),
                          ("row_file_error", "file_error"),
                          ("row_nodes", "nodes"),
                          ("row_loaded", "loaded_count"),
                          ("row_merged", "merged_count"),
                          ("row_last_status", "last_status")):
            if get_path(row, f[key]) is MISSING:
                bad.append("%s 缺字段 %s" % (label, name))
        if get_path(row, f["row_file_state"]) is not MISSING and get_path(row, f["row_file_state"]) != "ok":
            bad.append("%s file_state=%r（要求 ok）" % (
                label, get_path(row, f["row_file_state"])))
        fe = get_path(row, f["row_file_error"])
        if fe is not MISSING and fe != "":
            bad.append("%s file_error 非空：%s" % (label, _short(fe, 60)))
        nodes = get_path(row, f["row_nodes"])
        loaded = get_path(row, f["row_loaded"])
        merged = get_path(row, f["row_merged"])
        if not is_int(nodes) or nodes < 0:
            if nodes is not MISSING:
                bad.append("%s nodes 非法" % label)
        elif not is_int(loaded) or loaded <= 0:
            if loaded is not MISSING:
                bad.append("%s loaded_count=%r（要求正整数）" % (label, loaded))
        elif not is_int(merged) or merged < 0:
            if merged is not MISSING:
                bad.append("%s merged_count 非法" % label)
        elif not (merged <= loaded <= nodes):
            bad.append("%s 计数违反 merged<=loaded<=nodes（%d/%d/%d）"
                       % (label, merged, loaded, nodes))
        status = get_path(row, f["row_last_status"])
        if status is not MISSING and status not in ("never", "ok", "failed"):
            bad.append("%s last_status=%r（未知状态）" % (label, status))
        if len(bad) >= 6:
            break
    if bad:
        return False, "；".join(bad[:6])
    return True, ("sources=%d 全部 file_state=ok file_error 为空 loaded>0 "
                  "merged<=loaded<=nodes last_status 合法" % len(rows))


def check_cron_schedule(ctx):
    resp, rows, err = sources_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["sources"]
    if not rows:
        return False, "sources 列表为空"
    now = ctx["now"]
    configured = 0
    bad = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            bad.append("#%d 不是对象" % i)
            continue
        rid = get_path(row, f["row_id"])
        label = str(rid) if isinstance(rid, str) and rid else "#%d" % i
        cron = get_path(row, f["row_cron"])
        next_run = get_path(row, f["row_next_run"])
        if cron is MISSING or next_run is MISSING:
            bad.append("%s 缺 cron/next_run 字段" % label)
            continue
        if not isinstance(cron, str):
            bad.append("%s cron 不是字符串" % label)
            continue
        cron = cron.strip()
        if not cron:
            if next_run is not None:
                bad.append("%s cron 为空但 next_run=%r" % (label, next_run))
            continue
        configured += 1
        try:
            cron_next_run(cron, now)
        except ValueError as exc:
            bad.append("%s cron 不可调度（%s）：%s" % (label, cron, _short(exc, 80)))
            continue
        if not is_num(next_run) or next_run <= 0:
            bad.append("%s cron=%s 但 next_run=%r 非未来数值" % (label, cron, next_run))
    if bad:
        return False, "；".join(bad[:5])
    return True, ("cron 配置=%d empty=%d 全部语法合法且可调度 next_run 为数值"
                  % (configured, len(rows) - configured))


def _validate_diff(vals, added_count, label, missing_keys):
    """vals 是 (added, removed, unchanged, requested, analyzed, failed, status,
    reason, budget, cap)。返回错误字符串或空串。"""
    (added, removed, unchanged, requested, analyzed, failed, status, reason,
     budget, cap) = vals
    if missing_keys:
        return "%s 缺字段：%s" % (label, ",".join(missing_keys))
    for name, v in (("added_count", added), ("removed_count", removed),
                    ("unchanged_count", unchanged), ("requested", requested),
                    ("analyzed", analyzed), ("failed", failed),
                    ("skipped_budget", budget), ("skipped_cap", cap)):
        if not is_int(v) or v < 0:
            return "%s %s=%r 不是非负整数" % (label, name, v)
    if not isinstance(status, str) or status not in (
            "none", "ok", "partial", "fail", "error"):
        return "%s analysis.status=%r 未知" % (label, status)
    if not isinstance(reason, str):
        return "%s analysis.reason 不是字符串" % label
    if requested > added_count:
        return "%s analysis.requested=%d > added_count=%d（越出来源自身新增）" % (
            label, requested, added_count)
    if analyzed > requested:
        return "%s analyzed=%d > requested=%d" % (label, analyzed, requested)
    if failed != requested - analyzed:
        return "%s failed=%d != requested-analyzed=%d" % (
            label, failed, requested - analyzed)
    if status == "none":
        if requested != 0 or analyzed != 0 or failed != 0:
            return "%s status=none 但 requested/analyzed/failed 非零" % label
        if reason != "":
            return "%s status=none 但 reason 非空" % label
    else:
        if requested == 0:
            return "%s status=%s 但 requested=0" % (label, status)
        if failed == 0:
            if status not in ("ok", "error"):
                return "%s failed=0 但 status=%s" % (label, status)
        elif analyzed == 0:
            if status not in ("fail", "error"):
                return "%s analyzed=0 failed>0 但 status=%s" % (label, status)
        else:
            if status not in ("partial", "error"):
                return "%s 部分失败但 status=%s" % (label, status)
        if status == "error" and not reason:
            return "%s status=error 但 reason 为空" % label
    return ""


def check_source_diff(ctx):
    resp, rows, err = sources_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["sources"]
    if not rows:
        return False, "sources 列表为空"
    rows_with_diff = 0
    total_requested = 0
    bad = []
    row_sums = {"added": 0, "removed": 0, "unchanged": 0,
                "requested": 0, "analyzed": 0, "failed": 0}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            bad.append("#%d 不是对象" % i)
            continue
        rid = get_path(row, f["row_id"])
        label = str(rid) if isinstance(rid, str) and rid else "#%d" % i
        last_diff = get_path(row, f["row_last_diff"])
        if last_diff is MISSING:
            bad.append("%s 缺 last_diff 字段" % label)
            continue
        if last_diff is None:
            continue
        if not isinstance(last_diff, dict):
            bad.append("%s last_diff 不是对象" % label)
            continue
        rows_with_diff += 1
        keys = [
            ("diff_added", "added_count"), ("diff_removed", "removed_count"),
            ("diff_unchanged", "unchanged_count"),
            ("diff_requested", "analysis.requested"),
            ("diff_analyzed", "analysis.analyzed"),
            ("diff_failed", "analysis.failed"),
            ("diff_status", "analysis.status"),
            ("diff_reason", "analysis.reason"),
            ("diff_budget", "analysis.skipped_budget"),
            ("diff_cap", "analysis.skipped_cap"),
        ]
        missing_keys = []
        vals = []
        for key, name in keys:
            v = get_path(row, f[key])
            if v is MISSING:
                missing_keys.append(name)
            vals.append(v)
        added = vals[0]
        if is_int(added):
            row_sums["added"] += added
        for idx, key in ((1, "removed"), (2, "unchanged")):
            if is_int(vals[idx]):
                row_sums[key] += vals[idx]
        if is_int(vals[3]):
            row_sums["requested"] += vals[3]
            total_requested += vals[3]
        if is_int(vals[4]):
            row_sums["analyzed"] += vals[4]
        if is_int(vals[5]):
            row_sums["failed"] += vals[5]
        if missing_keys:
            bad.append("%s 缺字段：%s" % (label, ",".join(missing_keys)))
            continue
        msg = _validate_diff(vals, vals[0], label, [])
        if msg:
            bad.append(msg)
    top = get_path(resp, f["top_diff"])
    top_used = False
    if top is not MISSING and top is not None:
        top_used = True
        if not isinstance(top, dict):
            bad.append("顶层 diff 不是对象")
        else:
            keys = [
                ("top_diff_added", "added_count"),
                ("top_diff_removed", "removed_count"),
                ("top_diff_unchanged", "unchanged_count"),
                ("top_diff_requested", "analysis.requested"),
                ("top_diff_analyzed", "analysis.analyzed"),
                ("top_diff_failed", "analysis.failed"),
                ("top_diff_status", "analysis.status"),
                ("top_diff_reason", "analysis.reason"),
                ("top_diff_budget", "analysis.skipped_budget"),
                ("top_diff_cap", "analysis.skipped_cap"),
            ]
            missing_keys = []
            vals = []
            for key, name in keys:
                v = get_path(resp, f[key])
                if v is MISSING:
                    missing_keys.append("diff." + name)
                vals.append(v)
            if missing_keys:
                bad.append("顶层 diff 缺字段：%s" % ",".join(missing_keys))
            else:
                msg = _validate_diff(vals, vals[0], "顶层 diff", [])
                if msg:
                    bad.append(msg)
                else:
                    for idx, name in ((0, "added"), (1, "removed"),
                                      (2, "unchanged")):
                        if vals[idx] != row_sums[name]:
                            bad.append("顶层 diff.%s=%d != 各来源之和 %d"
                                       % (name if name != "added" else "added_count",
                                          vals[idx], row_sums[name]))
                    for idx, name in ((3, "requested"), (4, "analyzed"),
                                      (5, "failed")):
                        if vals[idx] != row_sums[name]:
                            bad.append("顶层 diff.analysis.%s=%d != 各来源之和 %d"
                                       % (name, vals[idx], row_sums[name]))
    if bad:
        return False, "；".join(bad[:5])
    ev = "rows_with_diff=%d total_requested=%d" % (rows_with_diff, total_requested)
    if top_used:
        ev += " 顶层聚合=各来源之和"
    return True, ev


def check_nodes_counts(ctx):
    resp, rows, err = nodes_doc(ctx)
    if err:
        return False, err
    sresp, serr = status_doc(ctx)
    if serr:
        return False, serr
    src, src_rows, src_err = sources_doc(ctx)
    if src_err:
        return False, src_err
    hresp, herr = fetch_ctx(ctx, "health")
    if hresp is None:
        return False, "health 请求失败：%s" % herr
    fn = ctx["fields"]["nodes"]
    fs = ctx["fields"]["status"]
    fsrc = ctx["fields"]["sources"]
    fh = ctx["fields"]["health"]
    missing = []
    node_count = need(resp, fn["node_count"], "nodes.node_count", missing)
    status_count = need(sresp, fs["node_count"], "status.node_count", missing)
    src_runtime = need(src, fsrc["runtime_node_count"], "sources.runtime_node_count", missing)
    health_nodes = need(hresp, fh["nodes"], "health.nodes", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    vals = [len(rows), node_count, status_count, src_runtime, health_nodes]
    for name, v in (("nodes 行数", len(rows)), ("nodes.node_count", node_count),
                    ("status.node_count", status_count),
                    ("sources.runtime_node_count", src_runtime),
                    ("health.nodes", health_nodes)):
        if not is_int(v) or v < 0:
            return False, "%s=%r 不是非负整数" % (name, v)
    if len(set(vals)) != 1:
        return False, ("节点总数不一致：len(nodes)=%d nodes.node_count=%d "
                       "status.node_count=%d sources.runtime=%d health.nodes=%d"
                       % (len(rows), node_count, status_count, src_runtime, health_nodes))
    names = set()
    dup = None
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return False, "nodes[%d] 不是对象" % i
        name = get_path(row, fn["row_name"])
        if not isinstance(name, str) or not name:
            return False, "nodes[%d] 缺 name" % i
        if name in names:
            dup = name
            break
        names.add(name)
    if dup is not None:
        return False, "nodes 出现重复节点名：%s" % _short(dup, 60)
    return True, ("len(nodes)=%d nodes.node_count=%d status.node_count=%d "
                  "sources.runtime=%d health.nodes=%d unique_names=%d"
                  % (len(rows), node_count, status_count, src_runtime,
                     health_nodes, len(names)))


def check_geo_delayed(ctx):
    resp, rows, err = nodes_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["nodes"]
    delayed = 0
    bad = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            bad.append("#%d 不是对象" % i)
            continue
        name = get_path(row, f["row_name"])
        label = str(name) if isinstance(name, str) and name else "#%d" % i
        delay = get_path(row, f["row_delay_ms"])
        if delay is MISSING:
            bad.append("%s 缺 delay_ms 字段" % label)
            continue
        if not is_int(delay):
            if delay is not None:
                bad.append("%s delay_ms=%r 非整数/非空" % (label, delay))
            continue
        if delay < 0:
            bad.append("%s delay_ms=%d 为负" % (label, delay))
            continue
        delayed += 1
        reasons = []
        ip = get_path(row, f["row_ip"])
        if not isinstance(ip, str) or not ip.strip():
            reasons.append("ip 为空")
        for key, nm in (("row_country", "country"), ("row_city", "city")):
            v = get_path(row, f[key])
            if not isinstance(v, str) or not v.strip():
                reasons.append("%s 为空" % nm)
        lat = get_path(row, f["row_lat"])
        lon = get_path(row, f["row_lon"])
        if not is_num(lat) or not (-90 <= float(lat) <= 90):
            reasons.append("lat 非法")
        if not is_num(lon) or not (-180 <= float(lon) <= 180):
            reasons.append("lon 非法")
        geo_source = get_path(row, f["row_geo_source"])
        if geo_source != "measured":
            reasons.append("geo_source=%r 非实测" % (geo_source,))
        geo = get_path(row, f["row_geo"])
        if geo is MISSING:
            reasons.append("缺 geo 字段")
        elif isinstance(geo, str):
            reasons.append("geo 为字符串估算(%s)" % _short(geo, 30))
        elif isinstance(geo, dict):
            glat = geo.get("lat")
            glon = geo.get("lon")
            if not is_num(glat) or not is_num(glon):
                reasons.append("geo 缺 lat/lon")
            elif is_num(lat) and is_num(lon) and (
                    abs(float(glat) - float(lat)) > 0.01
                    or abs(float(glon) - float(lon)) > 0.01):
                reasons.append("geo 与 lat/lon 不一致")
        elif isinstance(geo, (list, tuple)):
            if (len(geo) < 2 or not is_num(geo[0]) or not is_num(geo[1])):
                reasons.append("geo 不是 [lat,lon] 数值对")
            elif is_num(lat) and is_num(lon) and (
                    abs(float(geo[0]) - float(lat)) > 0.01
                    or abs(float(geo[1]) - float(lon)) > 0.01):
                reasons.append("geo 与 lat/lon 不一致")
        else:
            reasons.append("geo 缺失/类型非法")
        for key, nm in (("row_ip_ts", "ip_ts"), ("row_info_ts", "info_ts")):
            v = get_path(row, f[key])
            if not is_num(v) or v <= 0:
                reasons.append("%s 缺/不可解析" % nm)
        if reasons:
            bad.append("%s(%s)" % (label, "、".join(reasons)))
    if bad:
        return False, ("delayed=%d 不合格=%d：%s" % (
            delayed, len(bad), "；".join(_short(x, 90) for x in bad[:5])))
    return True, ("delayed=%d（含 availability=timeout 的整数延迟节点）"
                  " ip/geo/经纬度/ip_ts/info_ts 全为实测" % delayed)


def check_geo_health(ctx):
    resp, err = status_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["status"]
    missing = []
    geo_enabled = need(resp, f["ipq_geo_enabled"], "ipq_health.geo_enabled", missing)
    last_status = need(resp, f["geo_last_status"], "geo.last_status", missing)
    last_run = need(resp, f["geo_last_run"], "geo.last_run", missing)
    run_status = need(resp, f["geo_run_status"], "geo.last_run.status", missing)
    run_reason = need(resp, f["geo_run_reason"], "geo.last_run.reason", missing)
    failures = need(resp, f["geo_failures"], "geo.failures", missing)
    records = need(resp, f["geo_records"], "geo.records", missing)
    q_records = need(resp, f["ipq_quality_records"], "ipq_health.quality_records", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if geo_enabled is not True:
        return False, "ipq_health.geo_enabled=%r（要求 true）" % (geo_enabled,)
    last_fail = get_path(resp, f["geo_last_fail"])
    fail_reason = ""
    if isinstance(last_fail, dict):
        fail_reason = str(last_fail.get("reason") or "")
    if last_status != "ok":
        return False, "geo.last_status=%r%s" % (
            last_status, ("；last_fail.reason=%s" % _short(fail_reason, 80)) if fail_reason else "")
    if not isinstance(last_run, dict):
        return False, "geo.last_run 不是对象"
    if run_status != "ok":
        return False, "geo.last_run.status=%r%s" % (
            run_status, ("；reason=%s" % _short(run_reason, 80)) if run_reason else "")
    if run_reason != "":
        return False, "geo.last_run.reason 非空：%s" % _short(run_reason, 80)
    if not is_int(failures) or failures != 0:
        return False, "geo.failures=%r%s" % (
            failures, ("；last_fail.reason=%s" % _short(fail_reason, 80)) if fail_reason else "")
    nf = get_path(resp, f["geo_node_failures"])
    if nf is not MISSING and nf is not None:
        if not isinstance(nf, dict):
            return False, "geo.node_failures 不是对象"
        if nf:
            first_name, first_info = next(iter(nf.items()))
            rsn = first_info.get("reason") if isinstance(first_info, dict) else first_info
            return False, "geo.node_failures 非空（%d 个：%s=%s）" % (
                len(nf), _short(first_name, 40), _short(rsn, 60))
    nresp, rows, nerr = nodes_doc(ctx)
    if nerr:
        return False, "无法交叉核对节点列表：%s" % nerr
    fn = ctx["fields"]["nodes"]
    quality_rows = 0
    measured_rows = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        if isinstance(get_path(row, fn["row_quality"]), dict):
            quality_rows += 1
        if get_path(row, fn["row_geo_source"]) == "measured":
            measured_rows += 1
    if not is_int(records) or not is_int(q_records):
        return False, "geo.records/quality_records 非整数"
    if not (records == q_records == quality_rows == measured_rows):
        return False, ("geo/节点计数不一致：geo.records=%d quality_records=%d "
                       "quality_rows=%d measured_geo_rows=%d"
                       % (records, q_records, quality_rows, measured_rows))
    return True, ("geo.last_status=ok failures=0 records=%d=quality_records=%d "
                  "measured_nodes=%d node_failures=0" % (records, q_records, measured_rows))


def check_ipq_decoupled(ctx):
    resp, err = status_doc(ctx)
    if err:
        return False, err
    f = ctx["fields"]["status"]
    missing = []
    ipq_enabled = need(resp, f["ipq_enabled"], "settings.ipq_enabled", missing)
    enabled_flag = need(resp, f["ipq_enabled_flag"], "ipq_health.enabled", missing)
    geo_enabled = need(resp, f["ipq_geo_enabled"], "ipq_health.geo_enabled", missing)
    quality_updated = need(resp, f["geo_run_quality_updated"],
                           "geo.last_run.quality_updated", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if isinstance(ipq_enabled, bool):
        purity_on = ipq_enabled
    elif is_int(ipq_enabled) and ipq_enabled in (0, 1):
        purity_on = bool(ipq_enabled)
    else:
        return False, "settings.ipq_enabled=%r 非法（应为 0/1）" % (ipq_enabled,)
    if not isinstance(enabled_flag, bool):
        return False, "ipq_health.enabled=%r 不是布尔" % (enabled_flag,)
    if enabled_flag != purity_on:
        return False, "ipq_health.enabled=%r 与 settings.ipq_enabled=%r 不一致" % (
            enabled_flag, ipq_enabled)
    if geo_enabled is not True:
        return False, "ipq_health.geo_enabled=%r（要求 true）" % (geo_enabled,)
    if not purity_on:
        if quality_updated is not False:
            return False, ("ipq_enabled=0 但 geo.last_run.quality_updated=%r"
                           "（地理刷新不得改写纯度账本）" % (quality_updated,))
        # 旧纯度记录可以保留旧 score；缺 info_ts 时必须有旧 ts（按 ts 语义保留），
        # 不因旧纯度账本字段而判失败。
        nresp, rows, nerr = nodes_doc(ctx)
        if nerr == "":
            fn = ctx["fields"]["nodes"]
            for i, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                q = get_path(row, fn["row_quality"])
                if not isinstance(q, dict):
                    continue
                q_info_ts = get_path(row, fn["row_quality_info_ts"])
                q_ts = get_path(row, fn["row_quality_ts"])
                if not is_num(q_info_ts) and not is_num(q_ts):
                    nm = get_path(row, fn["row_name"])
                    return False, ("旧纯度记录 %s 缺 info_ts 且无可用 ts"
                                   % _short(nm if isinstance(nm, str) else "#%d" % i, 50))
        return True, ("ipq_enabled=0 ipq_health.enabled=false geo_enabled=true "
                      "geo.last_run.quality_updated=false（旧纯度账本字段不参与判据）")
    return True, ("ipq_enabled=1 ipq_health.enabled=true geo_enabled=true "
                  "geo.last_run.quality_updated=%r" % (quality_updated,))


def check_listeners_baseline(ctx):
    resp, err = fetch_ctx(ctx, "listeners")
    if resp is None:
        return False, "listeners 请求失败：%s" % err
    f = ctx["fields"]["listeners"]
    missing = []
    okv = need(resp, f["ok"], "ok", missing)
    core_up = need(resp, f["core_up"], "core_up", missing)
    listener_ok = need(resp, f["listener_ok"], "listener_ok", missing)
    unknown = need(resp, f["listener_unknown"], "listener_unknown", missing)
    problems = need(resp, f["problems"], "problems", missing)
    unchecked = need(resp, f["unchecked"], "unchecked", missing)
    skipped = need(resp, f["skipped"], "skipped", missing)
    count = need(resp, f["count"], "count", missing)
    rng = need(resp, f["range"], "range", missing)
    rows = need(resp, f["list"], "listeners", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if okv is not True:
        return False, "listeners 响应 ok 不为 true"
    if core_up is not True:
        return False, "core_up=%r（要求 true）" % (core_up,)
    for name, val in (("listener_unknown", unknown), ("problems", problems),
                      ("unchecked", unchecked), ("skipped", skipped)):
        if not isinstance(val, list):
            return False, "%s 不是数组" % name
        if val:
            return False, "%s 非空（%d 项：%s）" % (
                name, len(val), _short(val[0], 80))
    if not isinstance(rows, list):
        return False, "listeners 列表不是数组"
    if not is_int(listener_ok):
        return False, "listener_ok=%r 不是整数（内核未应答时为 null）" % (listener_ok,)
    if not is_int(count) or count != len(rows):
        return False, "count=%r 与 listeners 行数 %d 不一致" % (count, len(rows))
    baseline = ctx["baseline"]
    br = baseline["port_range"]
    if not isinstance(rng, dict) or (rng.get("first"), rng.get("last"), rng.get("source")) != (
            br["first"], br["last"], br["source"]):
        return False, "listeners.range=%r 与基线 %r 不一致" % (rng, br)
    sresp, serr = status_doc(ctx)
    if serr:
        return False, "无法核对 status.port_range：%s" % serr
    srange = get_path(sresp, ctx["fields"]["status"]["port_range"])
    if not isinstance(srange, dict) or (
            srange.get("first"), srange.get("last"), srange.get("source")) != (
            br["first"], br["last"], br["source"]):
        return False, "status.port_range=%r 与基线 %r 不一致" % (srange, br)
    expected = {row["port"]: row["state"] for row in baseline["listeners"]}
    actual = {}
    ok_count = 0
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return False, "listeners[%d] 不是对象" % i
        port = get_path(row, f["row_port"])
        state = get_path(row, f["row_state"])
        if not is_int(port):
            return False, "listeners[%d] 缺/非法 port" % i
        if state is MISSING:
            return False, "listeners[%d] 缺 state" % i
        if state not in ("ok", "foreign", "none", "unknown"):
            return False, "listeners 端口 %s state=%r 未知" % (port, state)
        if state == "unknown":
            return False, "listeners 端口 %s state=unknown（没判出来不能算绿）" % port
        if state == "ok":
            ok_count += 1
        actual[port] = state
    if set(actual) != set(expected):
        return False, "listener 端口集合不符：实际 %s 基线 %s" % (
            sorted(actual), sorted(expected))
    bad = []
    for port in sorted(expected):
        if actual[port] != expected[port]:
            bad.append("%s 实际=%s 基线=%s" % (port, actual[port], expected[port]))
    if bad:
        return False, "listener 状态与基线不符：%s" % "；".join(bad[:5])
    if listener_ok != ok_count or ok_count != len(rows):
        return False, "listener_ok=%d 与状态 ok 数=%d（总行数=%d）不一致" % (
            listener_ok, ok_count, len(rows))
    return True, ("listeners=%d 全部 ok core_up=true range=%d-%d baseline 匹配"
                  % (len(rows), br["first"], br["last"]))


def check_portentries_baseline(ctx):
    resp, err = fetch_ctx(ctx, "portentries")
    if resp is None:
        return False, "portentries 请求失败：%s" % err
    f = ctx["fields"]["portentries"]
    missing = []
    okv = need(resp, f["ok"], "ok", missing)
    rows = need(resp, f["list"], "entries", missing)
    rng = need(resp, f["range"], "range", missing)
    if missing:
        return False, "缺少字段：" + ",".join(missing)
    if okv is not True:
        return False, "portentries 响应 ok 不为 true"
    if not isinstance(rows, list) or not rows:
        return False, "entries 为空或不是数组"
    baseline = ctx["baseline"]
    br = baseline["port_range"]
    if not isinstance(rng, dict) or (rng.get("first"), rng.get("last"), rng.get("source")) != (
            br["first"], br["last"], br["source"]):
        return False, "portentries.range=%r 与基线 %r 不一致" % (rng, br)
    expected = {row["port"]: row for row in baseline["port_entries"]}
    actual = {}
    enabled_count = 0
    probe_ok_count = 0
    probe_unprobed_count = 0
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            return False, "entries[%d] 不是对象" % i
        for key, name in (("row_port", "port"), ("row_name", "name"),
                          ("row_mode", "mode"), ("row_enabled", "enabled"),
                          ("row_alive", "alive"), ("row_members", "members"),
                          ("row_listener_ok", "listener_ok"),
                          ("row_listener_state", "listener_state"),
                          ("row_probe", "probe")):
            if get_path(row, f[key]) is MISSING:
                return False, "entries[%d] 缺字段 %s" % (i, name)
        port = get_path(row, f["row_port"])
        if not is_int(port):
            return False, "entries[%d] port 非整数" % i
        if port in actual:
            return False, "entries 端口重复：%s" % port
        actual[port] = row
        enabled = get_path(row, f["row_enabled"])
        if not isinstance(enabled, bool):
            return False, "entries 端口 %s enabled 非布尔" % port
        if enabled:
            enabled_count += 1
        members = get_path(row, f["row_members"])
        if not isinstance(members, list):
            return False, "entries 端口 %s members 不是数组" % port
        alive = get_path(row, f["row_alive"])
        if not is_int(alive) or alive < 0:
            return False, "entries 端口 %s alive=%r 非法" % (port, alive)
        if get_path(row, f["row_listener_ok"]) is not True:
            return False, "entries 端口 %s listener_ok 不为 true" % port
        lstate = get_path(row, f["row_listener_state"])
        if lstate == "unknown" or lstate not in ("ok", "foreign", "none", "unknown"):
            return False, "entries 端口 %s listener_state=%r 未知/不可用" % (port, lstate)
        probe = get_path(row, f["row_probe"])
        if not isinstance(probe, dict):
            return False, "entries 端口 %s 缺 probe 或 probe 非对象" % port
        probe_ok = get_path(row, f["row_probe_ok"])
        if probe_ok is MISSING:
            # 进程内缓存尚未 probe（新部署/重启后 probe={}）；是否允许交给
            # 下面的基线逐条判定（基线未要求 probe_ok 才可缺）。
            probe_unprobed_count += 1
        elif not isinstance(probe_ok, bool):
            return False, "entries 端口 %s probe.ok 非布尔" % port
        elif probe_ok is False:
            return False, "entries 端口 %s probe.ok=False（真实探测失败）" % port
        else:
            probe_ok_count += 1
    if set(actual) != set(expected):
        return False, "端口条目集合不符：实际 %s 基线 %s" % (
            sorted(actual), sorted(expected))
    for port in sorted(expected):
        row = actual[port]
        exp = expected[port]
        if get_path(row, f["row_name"]) != exp["name"]:
            return False, "条目 %s name=%r != 基线 %r" % (
                port, get_path(row, f["row_name"]), exp["name"])
        if get_path(row, f["row_mode"]) != exp["mode"]:
            return False, "条目 %s mode=%r != 基线 %r" % (
                port, get_path(row, f["row_mode"]), exp["mode"])
        if get_path(row, f["row_enabled"]) != exp["enabled"]:
            return False, "条目 %s enabled=%r != 基线 %r" % (
                port, get_path(row, f["row_enabled"]), exp["enabled"])
        members = get_path(row, f["row_members"])
        if len(members) != exp["member_count"]:
            return False, "条目 %s 成员数=%d != 基线 %d" % (
                port, len(members), exp["member_count"])
        if len(members) < 0 or get_path(row, f["row_alive"]) > len(members):
            return False, "条目 %s alive=%r 超过成员数 %d" % (
                port, get_path(row, f["row_alive"]), len(members))
        if get_path(row, f["row_listener_ok"]) != exp["listener_ok"]:
            return False, "条目 %s listener_ok=%r != 基线 %r" % (
                port, get_path(row, f["row_listener_ok"]), exp["listener_ok"])
        if get_path(row, f["row_listener_state"]) != exp["listener_state"]:
            return False, "条目 %s listener_state=%r != 基线 %r" % (
                port, get_path(row, f["row_listener_state"]), exp["listener_state"])
        actual_probe_ok = get_path(row, f["row_probe_ok"])
        if "probe_ok" in exp:
            if actual_probe_ok is MISSING:
                return False, "条目 %s 基线要求 probe_ok=%r 但实际缺 probe.ok" % (
                    port, exp["probe_ok"])
            if not isinstance(actual_probe_ok, bool):
                return False, "条目 %s probe.ok 非布尔" % port
            if actual_probe_ok != exp["probe_ok"]:
                return False, "条目 %s probe.ok=%r != 基线 %r" % (
                    port, actual_probe_ok, exp["probe_ok"])
        if get_path(row, f["row_listener_state"]) != "ok":
            return False, "条目 %s listener_state=%r（要求 ok）" % (
                port, get_path(row, f["row_listener_state"]))
    sresp, serr = status_doc(ctx)
    if serr:
        return False, "无法核对 status.port_entries：%s" % serr
    st_entries = get_path(sresp, ctx["fields"]["status"]["port_entries"])
    if not is_int(st_entries) or st_entries != enabled_count:
        return False, "status.port_entries=%r 与启用条目数 %d 不一致" % (
            st_entries, enabled_count)
    return True, ("entries=%d 与基线一致（端口/名称/模式/成员数/listener/probe）"
                  " probe_ok=%d 未probe=%d status.port_entries=%d"
                  % (len(rows), probe_ok_count, probe_unprobed_count,
                     st_entries))


CHECKS = (
    ("health", check_health),
    ("version", check_version),
    ("status_runtime", check_status_runtime),
    ("sources_counts", check_sources_counts),
    ("source_integrity", check_source_integrity),
    ("cron_schedule", check_cron_schedule),
    ("source_diff", check_source_diff),
    ("nodes_counts", check_nodes_counts),
    ("geo_delayed", check_geo_delayed),
    ("geo_health", check_geo_health),
    ("ipq_decoupled", check_ipq_decoupled),
    ("listeners_baseline", check_listeners_baseline),
    ("portentries_baseline", check_portentries_baseline),
)


# ── 入口 ────────────────────────────────────────────────────────────────

def build_parser():
    p = _Parser(description="mihomo-pool 上线后生产只读 postcheck（只发 GET，不写生产）")
    p.add_argument("--base-url", default=None)
    p.add_argument("--token-env", default="MPOOL_TOKEN",
                   help="只从这个环境变量读 token（默认 MPOOL_TOKEN），不打印")
    p.add_argument("--expect-commit", default=None,
                   help="期望线上提交（40 位或前 12 位，默认读 MPOOL_EXPECT_COMMIT）")
    p.add_argument("--expect-tag", default=None)
    p.add_argument("--tag-commit-map", default=None,
                   help="可选 JSON 文件：tag -> 提交 sha（只读本地，不联网）")
    p.add_argument("--baseline", default=None,
                   help="基线 JSON（默认 tools/prod_postcheck_baseline.json）")
    p.add_argument("--timeout", default=None, help="单请求超时秒数（默认 10）")
    p.add_argument("--profile-json", default=None)
    p.add_argument("--field-map", default=None)
    return p


def main(argv=None):
    secrets = set()

    def safe(text):
        s = str(text).replace("\r", " ").replace("\n", " ")
        for sec in secrets:
            if sec:
                s = s.replace(sec, "***")
        s = re.sub(r"(?i)(authorization\s*[:=]\s*bearer\s+)\S+", r"\1***", s)
        s = re.sub(r"(?i)([?&]token=)[^&\s]*", r"\1***", s)
        return s

    def out(line):
        print(safe(line), flush=True)

    token = ""
    try:
        args = build_parser().parse_args(argv)
        token_env = args.token_env or "MPOOL_TOKEN"
        token = os.environ.get(token_env, "") or ""
        if token:
            secrets.add(token)
        base_url = validate_base_url(args.base_url or os.environ.get("MPOOL_BASE_URL"))
        expect_raw = args.expect_commit or os.environ.get("MPOOL_EXPECT_COMMIT")
        if not expect_raw:
            raise ConfigError("缺少 --expect-commit 或 MPOOL_EXPECT_COMMIT")
        expect_commit = validate_commit(expect_raw, "--expect-commit")
        expect_tag = (args.expect_tag or os.environ.get("MPOOL_EXPECT_TAG") or "").strip()
        tag_map_path = args.tag_commit_map or os.environ.get("MPOOL_TAG_COMMIT_MAP")
        if tag_map_path and not expect_tag:
            raise ConfigError("给了 --tag-commit-map 但没有 --expect-tag")
        tag_map = load_tag_map(tag_map_path)
        timeout_raw = args.timeout
        if timeout_raw is None:
            timeout_raw = os.environ.get("MPOOL_POSTCHECK_TIMEOUT", "10")
        try:
            timeout = float(timeout_raw)
        except (TypeError, ValueError):
            raise ConfigError("--timeout 需为数字秒数")
        if not math.isfinite(timeout) or timeout <= 0 or timeout > 300:
            raise ConfigError("--timeout 需在 0-300 秒之间")
        profile = load_profile(args)
        default_baseline = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "prod_postcheck_baseline.json")
        baseline_path = (args.baseline or os.environ.get("MPOOL_BASELINE")
                         or default_baseline)
        try:
            baseline = load_baseline(baseline_path)
        except ConfigError as exc:
            out("FAIL baseline %s" % exc)
            out("0 passed, 1 failed")
            return EXIT_CONFIG
    except ConfigError as exc:
        out("FAIL config %s" % exc)
        out("0 passed, 1 failed")
        return EXIT_CONFIG
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        out("FAIL config %s %s" % (type(exc).__name__, exc))
        out("0 passed, 1 failed")
        return EXIT_CONFIG

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    fetched = {}
    for name, path in profile["endpoints"].items():
        fetched[name] = fetch_json(opener, base_url, path, token, timeout)

    ctx = {
        "fetch": fetched,
        "fields": profile["fields"],
        "baseline": baseline,
        "expected12": expect_commit[:12],
        "expected40": expect_commit if len(expect_commit) == 40 else None,
        "expect_tag": expect_tag,
        "tag_map": tag_map,
        "now": time.time(),
    }
    passed = 0
    failed = 0
    for cid, fn in CHECKS:
        try:
            ok, evidence = fn(ctx)
        except Exception as exc:  # noqa: BLE001 - 任何内部错误都 fail-closed
            ok, evidence = False, "内部异常：%s %s" % (type(exc).__name__, _short(exc, 100))
        if ok:
            passed += 1
            out("PASS %s %s" % (cid, evidence))
        else:
            failed += 1
            out("FAIL %s %s" % (cid, evidence))
    out("%d passed, %d failed" % (passed, failed))
    return EXIT_OK if failed == 0 else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
