"""审计与辅助 repository：events/decisions/export_state/probe_samples。"""
import json

from .redact import redact_payload, redact_text, redact_url_token
from .repos_state import _ts

EVENTS_MAX_AGE_S = 14 * 86400
EVENTS_MAX_ROWS = 10000
DECISIONS_MAX_AGE_S = 30 * 86400
DECISIONS_MAX_ROWS = 5000
PROBE_MAX_AGE_S = 7 * 86400
PROBE_KEEP_PER_NODE = 200
PROBE_MAX_TOTAL = 500000


def _sensitive_values(store):
    """当前库里的敏感值（secret/ipq key/cf_base/订阅 URL token）。

    审计表只能落脱敏结果；调用方可能把错误文本/URL 塞进 reason/actor，因此除按键名
    脱敏外还要按「已知敏感值」按值抹掉，避免 M2-2+ 的自由文本漏出去。
    """
    values = []
    try:
        row = store.query_one("SELECT value FROM secrets WHERE name='secret'")
        if row is not None:
            values.append(row["value"])
        row = store.query_one(
            "SELECT value_json FROM settings WHERE key='ipq_ipapi_key'")
        if row is not None:
            value = json.loads(row["value_json"])
            if isinstance(value, str):
                values.append(value)
        values.append(store.get_meta("cf_base"))
        for row in store.query("SELECT url FROM sources WHERE url IS NOT NULL"):
            values.append(row["url"])
            values.append(redact_url_token(row["url"]))
    except Exception:  # noqa: BLE001 - 脱敏辅助读不到就只做键名/形态脱敏
        pass
    return [value for value in values if value]


class EventsRepository:
    def __init__(self, store):
        self.store = store

    def append(self, kind, payload=None, *, severity="info", actor="",
               ts=None):
        ts = _ts(self.store, ts)
        values = _sensitive_values(self.store)
        safe = redact_payload({} if payload is None else payload, values)
        text = json.dumps(safe, ensure_ascii=False)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO events(ts, kind, severity, actor, payload_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (ts, str(kind), str(severity or "info"),
                 redact_text(str(actor or ""), values), text))
            return cur.lastrowid

    def list_recent(self, limit=100):
        rows = self.store.query(
            "SELECT id, ts, kind, severity, actor, payload_json FROM events "
            "ORDER BY ts DESC, id DESC LIMIT ?", (max(0, int(limit)),))
        return [{
            "id": row["id"],
            "ts": row["ts"],
            "kind": row["kind"],
            "severity": row["severity"],
            "actor": row["actor"],
            "payload": json.loads(row["payload_json"]),
        } for row in rows]

    def prune(self, now=None, max_age_s=EVENTS_MAX_AGE_S,
              max_rows=EVENTS_MAX_ROWS):
        now = self.store.now() if now is None else float(now)
        cutoff = now - float(max_age_s)
        with self.store.transaction() as conn:
            age_deleted = conn.execute(
                "DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount
            cap_deleted = 0
            if max_rows is not None and int(max_rows) >= 0:
                cur = conn.execute(
                    "DELETE FROM events WHERE id NOT IN ("
                    "SELECT id FROM events ORDER BY ts DESC, id DESC LIMIT ?)",
                    (int(max_rows),))
                cap_deleted = cur.rowcount
        return {
            "age_deleted": int(age_deleted),
            "cap_deleted": int(cap_deleted),
            "deleted": int(age_deleted) + int(cap_deleted),
        }

    def count(self):
        return int(self.store.query_one(
            "SELECT COUNT(*) AS n FROM events")["n"])


class DecisionsRepository:
    def __init__(self, store):
        self.store = store

    def append(self, kind, subject="", payload=None, reason="", ts=None):
        ts = _ts(self.store, ts)
        values = _sensitive_values(self.store)
        safe = redact_payload({} if payload is None else payload, values)
        text = json.dumps(safe, ensure_ascii=False)
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO decisions(ts, kind, subject, reason, "
                "payload_json) VALUES (?, ?, ?, ?, ?)",
                (ts, str(kind), redact_text(str(subject or ""), values),
                 redact_text(str(reason or ""), values), text))
            return cur.lastrowid

    def list_recent(self, limit=100):
        rows = self.store.query(
            "SELECT id, ts, kind, subject, reason, payload_json "
            "FROM decisions ORDER BY ts DESC, id DESC LIMIT ?",
            (max(0, int(limit)),))
        return [{
            "id": row["id"],
            "ts": row["ts"],
            "kind": row["kind"],
            "subject": row["subject"],
            "reason": row["reason"],
            "payload": json.loads(row["payload_json"]),
        } for row in rows]

    def prune(self, now=None, max_age_s=DECISIONS_MAX_AGE_S,
              max_rows=DECISIONS_MAX_ROWS):
        now = self.store.now() if now is None else float(now)
        cutoff = now - float(max_age_s)
        with self.store.transaction() as conn:
            age_deleted = conn.execute(
                "DELETE FROM decisions WHERE ts < ?", (cutoff,)).rowcount
            cap_deleted = 0
            if max_rows is not None and int(max_rows) >= 0:
                cur = conn.execute(
                    "DELETE FROM decisions WHERE id NOT IN ("
                    "SELECT id FROM decisions ORDER BY ts DESC, id DESC "
                    "LIMIT ?)", (int(max_rows),))
                cap_deleted = cur.rowcount
        return {
            "age_deleted": int(age_deleted),
            "cap_deleted": int(cap_deleted),
            "deleted": int(age_deleted) + int(cap_deleted),
        }

    def count(self):
        return int(self.store.query_one(
            "SELECT COUNT(*) AS n FROM decisions")["n"])


class ExportStateRepository:
    def __init__(self, store):
        self.store = store

    def get_state(self):
        row = self.store.query_one(
            "SELECT generation, pending_generation, pending_since, "
            "last_export_at, last_error FROM export_state WHERE id=1")
        if row is None:
            return {
                "generation": 0, "pending_generation": None,
                "pending_since": None, "last_export_at": None,
                "last_error": "", "pending": False,
            }
        return {
            "generation": int(row["generation"]),
            "pending_generation": row["pending_generation"],
            "pending_since": row["pending_since"],
            "last_export_at": row["last_export_at"],
            "last_error": row["last_error"],
            "pending": row["pending_generation"] is not None,
        }

    def outbox(self):
        rows = self.store.query(
            "SELECT id, generation, created_at, reason, attempts, last_error "
            "FROM export_outbox ORDER BY id")
        return [dict(row) for row in rows]

    def mark_dirty(self, reason="", ts=None):
        return self.store.mark_export_dirty(reason, ts=ts)

    def confirm(self, generation, ts=None):
        return self.store.confirm_export(generation, ts=ts)

    def record_failure(self, generation, error, ts=None):
        return self.store.record_export_failure(generation, error, ts=ts)


class ProbeSamplesRepository:
    def __init__(self, store):
        self.store = store

    def append(self, node_name, ts, delay_ms=None, status="ok"):
        with self.store.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO probe_samples(node_name, ts, delay_ms, status) "
                "VALUES (?, ?, ?, ?)",
                (str(node_name), float(ts), delay_ms, str(status or "ok")))
            return cur.lastrowid

    def samples(self, node_name, limit=PROBE_KEEP_PER_NODE):
        rows = self.store.query(
            "SELECT id, node_name, ts, delay_ms, status FROM probe_samples "
            "WHERE node_name=? ORDER BY ts DESC, id DESC LIMIT ?",
            (str(node_name), max(0, int(limit))))
        return [dict(row) for row in rows]

    def prune(self, now=None, keep_per_node=PROBE_KEEP_PER_NODE,
              max_age_s=PROBE_MAX_AGE_S, max_total=PROBE_MAX_TOTAL):
        now = self.store.now() if now is None else float(now)
        cutoff = now - float(max_age_s)
        with self.store.transaction() as conn:
            age_deleted = conn.execute(
                "DELETE FROM probe_samples WHERE ts < ?",
                (cutoff,)).rowcount
            per_node_deleted = conn.execute(
                "DELETE FROM probe_samples WHERE id IN ("
                "SELECT id FROM (SELECT id, ROW_NUMBER() OVER ("
                "PARTITION BY node_name ORDER BY ts DESC, id DESC) AS rn "
                "FROM probe_samples) WHERE rn > ?)",
                (max(0, int(keep_per_node)),)).rowcount
            total_deleted = 0
            if max_total is not None:
                total_deleted = conn.execute(
                    "DELETE FROM probe_samples WHERE id IN ("
                    "SELECT id FROM probe_samples ORDER BY ts DESC, id DESC "
                    "LIMIT -1 OFFSET ?)", (max(0, int(max_total)),)).rowcount
        return {
            "age_deleted": int(age_deleted),
            "per_node_deleted": int(per_node_deleted),
            "total_deleted": int(total_deleted),
            "deleted": (int(age_deleted) + int(per_node_deleted)
                        + int(total_deleted)),
        }
