"""Store 适配器错误类型（fail-closed 语义显式区分）。"""


class StoreError(Exception):
    """Store/迁移/导出基础错误。"""


class StoreCorruptionError(StoreError):
    """DB 损坏/0 字节/半写：已留 .broken 证据并拒绝启动。"""


class UnknownSchemaError(StoreError):
    """未知/更新 schema 版本或非本库结构：拒绝启动、不覆盖。"""


class SchemaChecksumError(StoreError):
    """已应用 migration 的校验和与当前代码不一致：拒绝启动。"""


class MigrationVerificationError(StoreError):
    """迁移后计数/关键字段/时间戳校验失败：回滚且 fail-closed。"""


class LegacyImportError(StoreError):
    """旧状态迁移失败。"""


class StrictImportError(LegacyImportError):
    """回滚恢复的严格导入遇到解码/校验失败：fail-closed。"""


class ExportError(StoreError):
    """旧格式导出失败（pending/outbox 保留，可重试）。"""


class RollbackRecoveryError(StoreError):
    """回滚后再升级的恢复失败（fail-closed）。"""
