"""SQLite 侧车（``-wal``/``-shm``）与主库文件头的一致性预检。

只读：不打开 SQLite、不修改任何状态文件，而且**在任何 SQLite 连接之前**跑完，这样失败
归档拿到的一定是原始字节（SQLite 打开库时会改写 ``-shm`` 头、并按崩溃恢复语义重放 WAL）。

严格口径（复检 W1/W2 定稿）
--------------------------
M2-1 选择「宁可要求人工确认，也不静默丢已提交数据」，因此：

* **存在 ``-wal`` 就必须结构完整**：大小正好 ``32 + N*(24+page_size)``、``N >= 1``、
  每帧页号非 0、帧 salt 与 WAL 头一致、跨帧累加校验和与帧头记录值相等；
  **至少要有一个已提交帧（``db_size > 0``）**，且**最后一帧必须是提交帧**。
  仅 32 字节的头、0 字节文件、被截掉末尾提交帧的 WAL 都判损坏。
* **``-shm`` 与 WAL 交叉校验**：有可用索引头时，页大小、salt、``mxFrame``（= 帧数）、
  ``nPage``、``aFrameCksum`` 必须与 WAL 实际内容一致；不一致即判损坏。全零/未初始化的
  索引允许（SQLite 会重建），但 WAL 本身仍须通过上面的严格校验。
* **有可用索引头却找不到 WAL**（缺失/0 字节/只有头）判损坏：索引声称有内容而 WAL 没了，
  是最典型的「已提交数据被删掉」。
* **主库缺失但残留非空侧车**判损坏，不当空库初始化。
* **主库文件头**（``SQLite format 3\\0``、页大小 2 的幂、大小是页大小整数倍）在连接数据库
  之前校验，明显垃圾/半写/0 字节的主库直接判损坏，不交给 SQLite。

已知局限（W3，必须明确，不能宣称已防）
------------------------------------
WAL/SHM 格式里**没有数据库身份**字段。本模块只能证明「这份 WAL/SHM 自身结构与内容自洽、
且与主库的页大小/索引头一致」，**无法识别「从另一个同 schema 的库复制过来的合法
WAL/SHM」**——那种文件所有内部校验都会通过，SQLite 会把它当成自己的日志重放，从而覆盖
目标库内容。真正的归属校验需要库级 identity（例如在 DB 里存 UUID 并与外部凭据比对），
属于后续 RFC 范围；当前实现**不做也不会声称做**这件事。

为什么这么严：SQLite 打开库时对解析不了的 WAL 走「崩溃恢复」——直接忽略整份 WAL，
于是已提交但未 checkpoint 的行会**静默消失且不报错**。严格 fail-closed 的代价是
「崩溃时恰好写到一半的 WAL 也要人工确认」，操作路径是 ``restore_database``（有备份时）
或显式 ``allow_broken_evidence=True``（证据归档后重建）；正常关闭时 SQLite 会 checkpoint
并删除侧车，所以日常路径不受影响。M2-6 的 SQLite/WAL 生产预检（镜像、NAS bind mount）
是另一层，不替代这里的 fail-closed。
"""
import os

from . import atomic
from .errors import StoreCorruptionError

WAL_MAGIC = (0x377F0682, 0x377F0683)
WAL_FORMAT_VERSION = 3007000
WAL_HEADER_SIZE = 32
WAL_FRAME_HEADER_SIZE = 24
WAL_PAGE_MIN = 512
WAL_PAGE_MAX = 65536
WALINDEX_VERSION = 3007000
WALINDEX_HEADER_SIZE = 48
WALINDEX_HDR_OFFSETS = (0, 48)
WALINDEX_MIN_SIZE = 136
WAL_SIDECAR = "-wal"
SHM_SIDECAR = "-shm"
SIDECAR_SUFFIXES = (WAL_SIDECAR, SHM_SIDECAR)
SQLITE_DB_MAGIC = b"SQLite format 3\x00"
SQLITE_MIN_DB_SIZE = 512


def _u32(data, offset, little):
    return int.from_bytes(data[offset:offset + 4],
                          "little" if little else "big")


def _checksum(data, little, seed=(0, 0)):
    """SQLite ``walChecksumBytes``：按 8 字节一轮滚动的两个累加器。"""
    s0, s1 = seed
    words = len(data) // 4
    for i in range(0, words - 1, 2):
        s0 = (s0 + _u32(data, i * 4, little) + s1) & 0xFFFFFFFF
        s1 = (s1 + _u32(data, (i + 1) * 4, little) + s0) & 0xFFFFFFFF
    return s0, s1


def _is_page_size(value):
    return (WAL_PAGE_MIN <= value <= WAL_PAGE_MAX
            and not value & (value - 1))


def _report(status, detail="", **extra):
    out = {"status": status, "detail": detail}
    out.update(extra)
    return out


def inspect_database_header(path):
    """只读主库文件头（不打开 SQLite）：status ∈ absent/valid/corrupt。"""
    if os.path.islink(path):
        return _report("corrupt", "主库是符号链接（拒绝跟随）")
    if not os.path.exists(path):
        return _report("absent")
    try:
        size = os.path.getsize(path)
        if size < SQLITE_MIN_DB_SIZE:
            return _report("corrupt", "主库只有 %d 字节（< %d）"
                           % (size, SQLITE_MIN_DB_SIZE))
        with open(path, "rb") as fh:
            head = fh.read(100)
    except OSError as exc:
        return _report("corrupt", "主库读不出来：%s" % exc)
    if head[:16] != SQLITE_DB_MAGIC:
        return _report("corrupt", "主库文件头不是 SQLite（不是库文件或已被改写）")
    page_size = int.from_bytes(head[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if not _is_page_size(page_size):
        return _report("corrupt", "主库页大小非法（%d）" % page_size)
    if size % page_size:
        return _report("corrupt",
                       "主库大小 %d 不是页大小 %d 的整数倍（截断/半写）"
                       % (size, page_size))
    return _report("valid", "", page_size=page_size, size=size)


def _analyze_wal(data):
    if len(data) < WAL_HEADER_SIZE:
        return _report("corrupt", "WAL 头被截断（%d 字节 < %d）"
                       % (len(data), WAL_HEADER_SIZE))
    magic = _u32(data, 0, False)
    if magic not in WAL_MAGIC:
        return _report("corrupt", "WAL 头 magic 不对（0x%08X）" % magic)
    little = (magic & 1) == 0
    version = _u32(data, 4, False)
    if version != WAL_FORMAT_VERSION:
        return _report("corrupt", "WAL 格式版本 %d 不是 %d"
                       % (version, WAL_FORMAT_VERSION))
    page_size = _u32(data, 8, False)
    if not _is_page_size(page_size):
        return _report("corrupt", "WAL 页大小非法（%d）" % page_size)
    header_cksum = (_u32(data, 24, False), _u32(data, 28, False))
    if _checksum(data[:24], little) != header_cksum:
        return _report("corrupt", "WAL 头校验和不符（头被改写）")
    salt = data[16:24]
    frame_size = WAL_FRAME_HEADER_SIZE + page_size
    body = len(data) - WAL_HEADER_SIZE
    if body % frame_size:
        return _report("corrupt", "WAL 被截断：帧区 %d 字节不是 %d 的整数倍"
                       % (body, frame_size))
    frames = body // frame_size
    if frames < 1:
        return _report("corrupt", "WAL 只有 32 字节头、没有任何帧（被截断）")
    running = header_cksum
    committed = 0
    last_commit = None
    for index in range(frames):
        start = WAL_HEADER_SIZE + index * frame_size
        page_no = _u32(data, start, False)
        db_size = _u32(data, start + 4, False)
        frame_salt = data[start + 8:start + 16]
        stored = (_u32(data, start + 16, False),
                  _u32(data, start + 20, False))
        if page_no == 0:
            return _report("corrupt", "WAL 帧 %d 页号为 0" % index)
        if frame_salt != salt:
            return _report("corrupt",
                           "WAL 帧 %d salt 与 WAL 头不一致（无法安全恢复）" % index)
        running = _checksum(data[start:start + 8], little, running)
        running = _checksum(
            data[start + WAL_FRAME_HEADER_SIZE:
                 start + WAL_FRAME_HEADER_SIZE + page_size], little, running)
        if running != stored:
            return _report("corrupt",
                           "WAL 帧 %d 校验和不符（已提交数据不可安全恢复）" % index)
        if db_size:
            committed += 1
            last_commit = {"index": index + 1, "checksum": running,
                           "pages": db_size}
    if committed < 1:
        return _report("corrupt", "WAL 没有任何已提交帧（db_size 全为 0）")
    if last_commit["index"] != frames:
        return _report("corrupt",
                       "WAL 尾随未提交帧（最后一帧 db_size=0，共 %d 帧、最后提交在第 %d 帧）"
                       % (frames, last_commit["index"]))
    return _report("valid", "", frames=frames, committed=committed,
                   page_size=page_size, salt=salt,
                   last_checksum=last_commit["checksum"],
                   pages=last_commit["pages"])


def inspect_wal(path):
    """只读检查 WAL；status ∈ absent/empty/valid/corrupt。"""
    if os.path.islink(path):
        return _report("corrupt", "WAL 是符号链接（拒绝跟随）")
    if not os.path.exists(path):
        return _report("absent")
    try:
        size = os.path.getsize(path)
        if size == 0:
            return _report("corrupt", "WAL 是 0 字节（内容被删了）")
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return _report("corrupt", "WAL 读不出来：%s" % exc)
    return _analyze_wal(data)


def _shm_copy_ok(block):
    if len(block) < WALINDEX_HEADER_SIZE:
        return False
    if _u32(block, 0, True) != WALINDEX_VERSION:
        return False
    page_size = int.from_bytes(block[14:16], "little")
    if page_size != 1 and not _is_page_size(page_size):
        return False
    stored = (_u32(block, 40, True), _u32(block, 44, True))
    return _checksum(block[:40], True) == stored


def _shm_fields(block):
    """索引头里与 WAL 交叉校验的字段（两种字节序都给出，兼容大小端主机）。"""
    return {
        "mx_frames": {_u32(block, 16, True), _u32(block, 16, False)},
        "pages": {_u32(block, 20, True), _u32(block, 20, False)},
        "page_sizes": {int.from_bytes(block[14:16], "little"),
                       int.from_bytes(block[14:16], "big")},
        "salts": (block[32:40], block[32:40][::-1]),
        "frame_cksums": {
            (_u32(block, 24, True), _u32(block, 28, True)),
            (_u32(block, 24, False), _u32(block, 28, False)),
        },
    }


def inspect_shm(path):
    """只读检查 WAL 索引；全零/未初始化视为空（SQLite 会重建）。"""
    if os.path.islink(path):
        return _report("corrupt", "WAL 索引是符号链接（拒绝跟随）")
    if not os.path.exists(path):
        return _report("absent")
    try:
        size = os.path.getsize(path)
        if size == 0:
            return _report("empty")
        if size < WALINDEX_MIN_SIZE:
            return _report("corrupt", "WAL 索引被截断（%d 字节 < %d）"
                           % (size, WALINDEX_MIN_SIZE))
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return _report("corrupt", "WAL 索引读不出来：%s" % exc)
    if not data.strip(b"\x00"):
        return _report("empty", "WAL 索引全零（未初始化）")
    for offset in WALINDEX_HDR_OFFSETS:
        block = data[offset:offset + WALINDEX_HEADER_SIZE]
        if _shm_copy_ok(block):
            return _report("valid", "", **_shm_fields(block))
    return _report("corrupt", "WAL 索引头 iVersion/页大小/校验和不符")


def _wal_shm_problems(wal, shm):
    if shm["status"] != "valid":
        return []
    if wal["status"] != "valid":
        return ["WAL 索引声称有内容（mxFrame=%d）但 WAL %s：已提交数据被删掉"
                % (min(shm["mx_frames"]),
                   "缺失" if wal["status"] == "absent" else "不可用")]
    problems = []
    if wal["frames"] not in shm["mx_frames"]:
        problems.append("WAL 索引 mxFrame=%d 与 WAL 帧数 %d 不一致"
                        % (min(shm["mx_frames"]), wal["frames"]))
    if wal["pages"] not in shm["pages"]:
        problems.append("WAL 索引 nPage=%d 与 WAL 提交页数 %d 不一致"
                        % (min(shm["pages"]), wal["pages"]))
    if not ({wal["page_size"], 1} & shm["page_sizes"]):
        problems.append("WAL 索引页大小 %d 与 WAL 页大小 %d 不一致"
                        % (min(shm["page_sizes"]), wal["page_size"]))
    if wal["salt"] not in shm["salts"]:
        problems.append("WAL 索引 salt 与 WAL 头 salt 不一致")
    if wal["last_checksum"] not in shm["frame_cksums"]:
        problems.append("WAL 索引 aFrameCksum 与 WAL 末帧校验和不一致")
    return problems


def sidecar_report(db_path):
    """汇总主库文件头 + 侧车状态与问题清单（只读，不打开 SQLite）。"""
    db = inspect_database_header(db_path)
    wal = inspect_wal(db_path + WAL_SIDECAR)
    shm = inspect_shm(db_path + SHM_SIDECAR)
    problems = []
    if db["status"] == "corrupt":
        problems.append("主库损坏：%s" % db["detail"])
    if wal["status"] == "corrupt":
        problems.append("WAL 侧车损坏：%s" % wal["detail"])
    if shm["status"] == "corrupt":
        problems.append("WAL 索引侧车损坏：%s" % shm["detail"])
    problems.extend(_wal_shm_problems(wal, shm))
    if db["status"] == "valid" and wal["status"] == "valid" \
            and wal["page_size"] != db["page_size"]:
        problems.append("WAL 页大小 %d 与主库页大小 %d 不一致"
                        % (wal["page_size"], db["page_size"]))
    if db["status"] != "valid" and db["status"] != "corrupt" and (
            wal["status"] == "valid" or shm["status"] == "valid"):
        problems.append(
            "主库不存在但残留非空 WAL 侧车（WAL %s / 索引 %s）："
            "里面可能是已提交数据，不能当作空库初始化"
            % (wal["status"], shm["status"]))
    return {"db": db, "wal": wal, "shm": shm,
            "db_exists": os.path.exists(db_path), "problems": problems}


def assert_sidecars_healthy(db_path):
    """侧车/主库文件头异常即抛 ``StoreCorruptionError``；返回报告。"""
    report = sidecar_report(db_path)
    if report["problems"]:
        raise StoreCorruptionError(
            "state.sqlite3 侧车不一致（fail-closed）：%s"
            % "；".join(report["problems"]))
    return report


def snapshot_sidecars(db_path):
    """打开 SQLite 前把侧车原字节读进内存（失败归档时用快照，保留原样）。"""
    out = {}
    for suffix in SIDECAR_SUFFIXES:
        path = db_path + suffix
        try:
            if os.path.isfile(path) and not os.path.islink(path):
                with open(path, "rb") as fh:
                    out[suffix] = fh.read()
        except OSError:
            out.pop(suffix, None)
    return out


def quarantine_sidecars(db_path, ts):
    """把 ``-wal``/``-shm`` 逐份移成 ``.broken-<ts>`` 证据（保留原字节）。"""
    moved = []
    for suffix in SIDECAR_SUFFIXES:
        name = atomic.quarantine_file(db_path + suffix, ts)
        if name:
            moved.append(name)
    return moved
