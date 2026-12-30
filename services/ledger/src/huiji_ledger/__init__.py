"""枢机共同实验领域基础：真实 PostgreSQL 追加式账本。

本包只实现有限领域契约（观察、未核实解释、许可、行动尝试/结果、预注册、实验运行、工坊修订）。
它不是完整认知架构，也不代表任何真实模型或用户验收。
"""
from .contracts import ClaimKind, Disposition, EventKind, OutcomeKind, SubjectKind
from .g1 import G1Store, HUIJI_ID
from .service import (
    ConflictError,
    DomainError,
    Ledger,
    LedgerError,
    NotFoundError,
)

# 注意：wal_g 含本地可执行文件路径解析，仅被备份演练/CLI 调用，不在此 eager 导出；
# 否则 Temporal workflow sandbox 导入本包时会连带加载并触发受限的 Path.resolve()。
# 需要时从子模块导入：from huiji_ledger.wal_g import WalGClient, WalGError

__all__ = [
    "ClaimKind",
    "ConflictError",
    "Disposition",
    "DomainError",
    "EventKind",
    "G1Store",
    "Ledger",
    "LedgerError",
    "NotFoundError",
    "OutcomeKind",
    "SubjectKind",
    "HUIJI_ID",
]
