"""SQLite 侧车（``-wal``/``-shm``）一致性预检：只读，且不修改任何状态文件。

为什么要自己看：SQLite 打开库时对无法解析的 WAL 走「崩溃恢复」语义——直接忽略整份
WAL，于是**已提交但未 checkpoint 的行会被静默丢掉**，也不报错。M2-1 的验收要求是
「损坏的库（含侧车）必须 fail-closed、证据保留」，所以打开前先按 WAL 文件格式做结构
与校验和检查，区分「合法未 checkpoint 的 WAL」与「被改写/截断/不属于本库的侧车」。

依据 <https://www.sqlite.org/fileformat2.html#walformat>：
WAL 头 32 字节（magic/版本/页大小/checkpoint 序号/两个 salt/头校验和），每帧 24 字节
帧头 + 页数据，帧头 salt 必须与 WAL 头一致，校验和是跨帧累加的滚动值。
WAL 索引（``-shm``）的头两份（偏移 0/48）各自带 iVersion/页大小/校验和。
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


def _report(status, detail="", frames=0, committed=0):
    return {"status": status, "detail": detail,
            "frames": frames, "committed": committed}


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
    salt = (_u32(data, 16, False), _u32(data, 20, False))
    frame_size = WAL_FRAME_HEADER_SIZE + page_size
    body = len(data) - WAL_HEADER_SIZE
    if body % frame_size:
        return _report("corrupt", "WAL 被截断：帧区 %d 字节不是 %d 的整数倍"
                       % (body, frame_size))
    frames = body // frame_size
    running = header_cksum
    committed = 0
    for index in range(frames):
        start = WAL_HEADER_SIZE + index * frame_size
        page_no = _u32(data, start, False)
        db_size = _u32(data, start + 4, False)
        frame_salt = (_u32(data, start + 8, False),
                      _u32(data, start + 12, False))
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
    return _report("valid", "", frames=frames, committed=committed)


def inspect_wal(path):
    """只读检查 WAL；status ∈ absent/empty/valid/corrupt。"""
    if os.path.islink(path):
        return _report("corrupt", "WAL 是符号链接（拒绝跟随）")
    if not os.path.exists(path):
        return _report("absent")
    try:
        size = os.path.getsize(path)
        if size == 0:
            return _report("empty")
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
        if _shm_copy_ok(data[offset:offset + WALINDEX_HEADER_SIZE]):
            return _report("valid")
    return _report("corrupt", "WAL 索引头 iVersion/页大小/校验和不符")


def sidecar_report(db_path):
    """汇总侧车状态与问题清单（不修改文件）。"""
    wal = inspect_wal(db_path + WAL_SIDECAR)
    shm = inspect_shm(db_path + SHM_SIDECAR)
    db_exists = os.path.exists(db_path)
    problems = []
    if wal["status"] == "corrupt":
        problems.append("WAL 侧车损坏：%s" % wal["detail"])
    if shm["status"] == "corrupt":
        problems.append("WAL 索引侧车损坏：%s" % shm["detail"])
    if not db_exists and (wal["status"] == "valid" or shm["status"] == "valid"):
        problems.append(
            "主库不存在但残留非空 WAL 侧车（WAL %d 帧 / 索引 %s）："
            "里面是已提交数据，不能当作空库初始化"
            % (wal["frames"], shm["status"]))
    return {"db_exists": db_exists, "wal": wal, "shm": shm,
            "problems": problems}


def assert_sidecars_healthy(db_path):
    """侧车异常即抛 ``StoreCorruptionError``；返回报告供调用方留存。"""
    report = sidecar_report(db_path)
    if report["problems"]:
        raise StoreCorruptionError(
            "state.sqlite3 侧车不一致（fail-closed）：%s"
            % "；".join(report["problems"]))
    return report


def quarantine_sidecars(db_path, ts):
    """把 ``-wal``/``-shm`` 逐份移成 ``.broken-<ts>`` 证据（保留原字节）。"""
    moved = []
    for suffix in (WAL_SIDECAR, SHM_SIDECAR):
        name = atomic.quarantine_file(db_path + suffix, ts)
        if name:
            moved.append(name)
    return moved
