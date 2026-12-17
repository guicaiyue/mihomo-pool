"""来源视图纯派生（M1-2）：元信息三态、调度视图、来源行与合计。

`ts_source` 三态是本模块的核心承诺：时间只认两种有据可查的来源——
``runtime/source_meta.json`` 里导入/合并那一刻写下的记录（``record``）与
``source.yaml`` 自己的 mtime（``file``）；两者都给不出就是 ``None``，
``imported_ts``/``imported_age_s`` 也是 ``None``，**绝不写 0**（0 会被读成
「刚导入的」，正是这一路要修的那种假话）。

时间换算（epoch → 本地时间串、距今多少秒）一律由调用方按自己的时钟注入。
"""
import hashlib

# 来源调度视图的字段与顺序（面板/接口照抄，不自己补键）。
SOURCE_SCHEDULE_FIELDS = ("cron", "next_run", "last_attempt", "last_run",
                          "last_status", "last_error", "last_diff")
SOURCE_SCHEDULE_STATUSES = ("never", "running", "ok", "failed")


def content_meta(data, name):
    """只有「文件现在长什么样」：size / sha256 随时能重算，不冒充时间。"""
    return {
        "name": name,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest()[:16],
    }


def source_meta_record(data, meta_stamp, at_to_epoch):
    """``runtime/source_meta.json`` 的内容（已解析）→ 记录；可用的时间都没有就是 None。

    ``data`` 不是 dict = 没有记录（第一次跑 / 这一路还没写过，退回 mtime，不是坏状态）。
    老记录只有字符串 ``imported_at``：从这条记录自身换回 epoch（是记录里的事实，
    不是现编）；换不回来就只留字符串。
    """
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else None
    ts = data.get("imported_ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        ts = None
    at = data.get("imported_at")
    at = at.strip() if isinstance(at, str) and at.strip() else None
    if ts is None and at:
        ts = at_to_epoch(at)
    if at is None and ts is not None:
        at = meta_stamp(ts)
    if ts is None and at is None:
        return None
    return {"name": name,
            "imported_ts": float(ts) if ts is not None else None,
            "imported_at": at}


def source_meta(data, name, record, file_mtime, meta_stamp, age_since):
    """一份来源的元信息：内容按 ``data`` 现算，时间只从 ``record`` 或文件 mtime 拿。

    ``record`` 是导入/合并那一刻写下的记录（:func:`source_meta_record` 的形状）。
    没有记录时退回来源文件的 mtime；两者都给不出时刻时 ``imported_ts`` /
    ``imported_age_s`` 是 None，``ts_source`` 也照实说是哪种证据。
    """
    meta = content_meta(data, name)
    if isinstance(record, dict) and (record.get("imported_ts") is not None
                                     or record.get("imported_at")):
        meta["name"] = record.get("name") or meta["name"]
        meta["ts_source"] = "record"
        meta["imported_ts"] = record.get("imported_ts")
        meta["imported_at"] = record.get("imported_at") or meta_stamp(
            record.get("imported_ts"))
    else:
        meta["ts_source"] = "file" if file_mtime is not None else None
        meta["imported_ts"] = float(file_mtime) if file_mtime is not None else None
        meta["imported_at"] = meta_stamp(file_mtime)
    meta["imported_age_s"] = age_since(meta["imported_ts"])
    return meta


def source_meta_view(source_meta_state, age_since):
    """``status.source``：内容照 ``source_meta``，年龄由 ``imported_ts`` 现算。"""
    if not isinstance(source_meta_state, dict):
        return None
    view = dict(source_meta_state)
    view["imported_age_s"] = age_since(view.get("imported_ts"))
    return view


def source_schedule_view(src, num_or_none, epoch_text, cron_valid):
    """来源行/回执共用的调度视图字段：空值诚实 None/空，不编 0。"""
    cron = src.get("cron")
    cron = cron.strip() if isinstance(cron, str) else ""
    valid_cron = False
    if cron:
        valid_cron = bool(cron_valid(cron))
    next_run = num_or_none(src.get("next_run")) if valid_cron and cron else None
    last_attempt = num_or_none(src.get("last_attempt"))
    last_run = num_or_none(src.get("last_run"))
    status = src.get("last_status")
    if status not in SOURCE_SCHEDULE_STATUSES:
        status = "never"
    last_diff = src.get("last_diff") if isinstance(src.get("last_diff"), dict) else None
    return {
        "cron": cron,
        "next_run": next_run,
        "next_run_at": epoch_text(next_run),
        "last_attempt": last_attempt,
        "last_attempt_at": epoch_text(last_attempt),
        "last_run": last_run,
        "last_run_at": epoch_text(last_run),
        "last_status": status,
        "last_error": str(src.get("last_error") or ""),
        "last_diff": dict(last_diff) if last_diff is not None else None,
    }


def source_row(src, schedule, audit, loaded, delays_now, max_ms, disabled):
    """来源视图的一行：``file_state`` 三态 + 三个计数口径 + 进配置计数。

    键顺序照旧：来源记录自身的键 → 调度视图字段 → 文件状态与计数（接口/面板
    看到的是同一份顺序）。

    读不到 ≠ 0：文件 ``missing``/``unreadable`` 时节点数、加载数、测出数、可用数、
    进配置数全部是 None，面板显示「—」并说清是文件没了/读不懂，而不是「文件里没有节点」。
    """
    item = dict(src)
    item.update(schedule or {})
    a = audit or {}
    state = a.get("file_state") or "unreadable"
    item["file_state"] = state
    item["file_error"] = a.get("file_error") or ""
    if state != "ok":
        for key in ("node_count", "loaded_count", "measured_count", "alive_count",
                    "usable_count", "tested", "merged_count", "skipped_count",
                    "duplicate_count", "other_source_duplicate_count",
                    "name_conflict_count", "invalid_count"):
            item[key] = None
        item["skip_reason"] = item["file_error"]
        return item
    names = a.get("names") or []
    item["node_count"] = len(names)
    item["loaded_count"] = len([n for n in names if n in loaded])
    # last_delays 的约定：整数=测通延迟，'x'=测过但超时。
    # 只有整数才算「有测速结果」，否则超时节点也会被算进这个数。
    delays = {}
    for n in names:
        val = delays_now.get(n)
        if isinstance(val, int):
            delays[n] = val
    item["measured_count"] = len(delays)
    item["alive_count"] = len(delays)  # 老字段名，语义同上，不当可用读
    item["usable_count"] = sum(
        1 for n, val in delays.items() if n not in disabled and val <= max_ms)
    item["tested"] = any(n in delays_now for n in names)
    item["merged_count"] = int(a.get("merged_count") or 0)
    item["skipped_count"] = int(a.get("skipped_count") or 0)
    item["duplicate_count"] = int(a.get("duplicate_count") or 0)
    item["other_source_duplicate_count"] = int(a.get("other_source_duplicate_count") or 0)
    item["name_conflict_count"] = int(a.get("name_conflict_count") or 0)
    item["invalid_count"] = int(a.get("invalid_count") or 0)
    item["skip_reason"] = a.get("skip_reason") or ""
    return item


def sources_totals(rows, runtime_node_count):
    """来源页合计：启用且可读来源的「进配置」合计与它跟运行时节点数的差。

    两者正常应一致；不一致（例如合并结果没能生效）必须能被接口直接看出来，
    而不是拿来源合计冒充运行时节点数。缺字段/读不到时不编 0。
    """
    merged_total = 0
    merged_known = True
    active = 0
    for item in rows:
        if item.get("enabled") is False:
            continue
        active += 1
        if item.get("file_state") != "ok" or not isinstance(item.get("merged_count"), int):
            merged_known = False
        else:
            merged_total += item["merged_count"]
    if active == 0:
        merged_total = 0
    elif not merged_known:
        merged_total = None
    count_diff = None
    if runtime_node_count is not None and merged_total is not None:
        count_diff = runtime_node_count - merged_total
    return merged_total, count_diff
