"""legacy export manifest 读写、校验与回滚检测（ADR 0003/0004）。"""
import json
import math
import os
import time

from . import atomic
from .errors import StoreError
from .paths import LEGACY_STATE_RELATIVE_PATHS
from .schema import SCHEMA_VERSION

MANIFEST_VERSION = 1
MANIFEST_REL = "runtime/legacy-export-manifest.json"


def build_manifest(generation, files, exported_at):
    return {
        "manifest_version": MANIFEST_VERSION,
        "schema_version": SCHEMA_VERSION,
        "export_generation": int(generation),
        "exported_at": float(exported_at),
        "files": files,
    }


def write_manifest(path, manifest):
    """manifest 必须最后原子写（0600），且不把自己列进 files。"""
    atomic.atomic_write_json(path, manifest, ensure_ascii=False, indent=2,
                             mode=0o600)


def _valid_rel(rel):
    if not isinstance(rel, str) or not rel:
        return False
    if rel.startswith("/") or "\\" in rel:
        return False
    parts = rel.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def _valid_entry(entry):
    digest = entry.get("sha256") if isinstance(entry, dict) else None
    exported_at = entry.get("exported_at") if isinstance(entry, dict) else None
    return (
        isinstance(entry, dict)
        and isinstance(digest, str)
        and len(digest) == 64
        and all(ch in "0123456789abcdef" for ch in digest.lower())
        and isinstance(entry.get("size"), int)
        and not isinstance(entry.get("size"), bool)
        and entry["size"] >= 0
        and isinstance(exported_at, (int, float))
        and not isinstance(exported_at, bool)
        and math.isfinite(float(exported_at))
    )


def read_manifest(path):
    """返回 (manifest, error_action)；损坏/降级均不抛、由调用方 fail-closed。"""
    if not os.path.isfile(path):
        return None, "manifest_missing"
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None, "manifest_invalid"
    if not isinstance(data, dict):
        return None, "manifest_invalid"
    mver = data.get("manifest_version")
    sver = data.get("schema_version")
    if isinstance(mver, bool) or not isinstance(mver, int):
        return None, "manifest_invalid"
    if isinstance(sver, bool) or not isinstance(sver, int):
        return None, "manifest_invalid"
    if mver > MANIFEST_VERSION or sver > SCHEMA_VERSION:
        return None, "manifest_downgrade"
    if mver < 1 or sver < 1:
        return None, "manifest_invalid"
    gen = data.get("export_generation")
    if isinstance(gen, bool) or not isinstance(gen, int) or gen < 0:
        return None, "manifest_invalid"
    if isinstance(data.get("exported_at"), bool) or not isinstance(
            data.get("exported_at"), (int, float)):
        return None, "manifest_invalid"
    if not math.isfinite(float(data["exported_at"])):
        return None, "manifest_invalid"
    files = data.get("files")
    if not isinstance(files, dict):
        return None, "manifest_invalid"
    for rel, entry in files.items():
        if (not _valid_rel(rel) or rel == MANIFEST_REL
                or rel not in LEGACY_STATE_RELATIVE_PATHS):
            return None, "manifest_invalid"
        if not _valid_entry(entry):
            return None, "manifest_invalid"
    return data, None


def _compare_files(paths, manifest):
    missing = []
    modified = []
    for rel, entry in manifest["files"].items():
        full = paths.relative(rel)
        if os.path.islink(full):
            modified.append(rel)
            continue
        if not os.path.isfile(full):
            missing.append(rel)
            continue
        try:
            size = os.path.getsize(full)
            digest = atomic.sha256_file(full)
        except OSError:
            missing.append(rel)
            continue
        if size != entry["size"] or digest != entry["sha256"]:
            modified.append(rel)
    extra = []
    manifest_files = manifest["files"]
    for rel in LEGACY_STATE_RELATIVE_PATHS:
        if rel == MANIFEST_REL or rel in manifest_files:
            continue
        if os.path.isfile(paths.relative(rel)):
            extra.append(rel)
    return sorted(missing), sorted(modified), sorted(extra)


def detect_rollback(paths, store, now=None):
    """按 ADR 0004 §1.6 顺序：pending 优先 -> manifest 校验 -> 文件比对。"""
    checked_at = time.time() if now is None else float(now)
    row = store.query_one(
        "SELECT generation, pending_generation, pending_since "
        "FROM export_state WHERE id=1")
    if row is not None and row["pending_generation"] is not None:
        return {
            "action": "retry_export",
            "pending_generation": int(row["pending_generation"]),
            "pending_since": row["pending_since"],
            "checked_at": checked_at,
        }
    db_generation = int(row["generation"]) if row is not None else 0
    outbox_row = store.query_one(
        "SELECT MAX(generation) AS max_gen FROM export_outbox")
    outbox_max = int(outbox_row["max_gen"]) if (
        outbox_row is not None and outbox_row["max_gen"] is not None) else 0
    manifest, err = read_manifest(paths.manifest_path)
    if err:
        return {"action": err, "checked_at": checked_at}
    manifest_generation = int(manifest["export_generation"])
    if db_generation != manifest_generation or outbox_max > db_generation:
        return {
            "action": "generation_mismatch",
            "db_generation": db_generation,
            "manifest_generation": manifest_generation,
            "outbox_generation": outbox_max,
            "requires_recovery": True,
            "checked_at": checked_at,
            "diagnostic": "DB export_state 与 manifest/outbox generation 不一致："
                          "fail-closed，需显式重导或恢复",
        }
    missing, modified, extra = _compare_files(paths, manifest)
    base = {
        "generation": manifest_generation,
        "db_generation": db_generation,
        "missing": missing,
        "modified": modified,
        "extra": extra,
        "checked_at": checked_at,
    }
    if modified:
        base.update({
            "action": "rollback_detected",
            "recommendation": "reimport_from_legacy",
            "requires_backup": True,
            "reason": "manifest 完整且无 pending，但旧文件 hash/size 不一致",
        })
        return base
    if missing:
        base["action"] = "report_missing"
        base["diagnostic"] = "旧文件缺失：保留 DB 状态并上报，不自动清行"
        return base
    if extra:
        base["action"] = "report_extra"
        base["diagnostic"] = "多出旧文件：仅诊断，不自动删除"
        return base
    base["action"] = "normal"
    return base
