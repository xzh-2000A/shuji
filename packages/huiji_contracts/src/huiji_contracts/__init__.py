"""完整《枢机》跨域数据契约（仅值对象与校验，不含存储或服务实现）。

版本 0.1.0：覆盖总体方案第六节全部领域；状态枚举把事实、认知状态、记忆状态、
回执阶段、执行状态、行动对账分开。任何模块不得拿本包导入成功冒充业务闭环。
"""
from .common import PACKAGE_VERSION as __version__, SCHEMA_VERSION, ContractModel
from . import action, affect, clock, cognition, continuity, events, goals, ids, interoception, memory, research, schema_export, workshop, world

__all__ = [
    "SCHEMA_VERSION", "ContractModel", "ids", "clock", "events", "goals", "memory",
    "interoception", "affect", "cognition", "action", "world", "research", "workshop", "continuity", "schema_export",
]
