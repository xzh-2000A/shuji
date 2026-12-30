"""枢机内核对外 API 包（docs/09 §7：services/kernel/src/huiji_kernel/api）。

当前对外暴露 R1 认知构造十二类对象只读视图；写入仍走各领域模块（memory / deliberation / self_initiation 等）。
"""
from .cognition import KIND_LABELS, KIND_SOURCES, TWELVE_KINDS, build_cognition_objects

__all__ = ["KIND_LABELS", "KIND_SOURCES", "TWELVE_KINDS", "build_cognition_objects"]
