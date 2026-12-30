"""科研因果 / 概率分析隔离适配层（并列于 G5 纯标准库置换检验）。

边界（与 docs/ARCHITECTURE.md 307 行候选口径一致）：
- 本层为 G0 隔离 / 受限候选的适配封装，不替换 ``science_pymc.analysis`` 的
  标准库置换检验，也不进入复现包随包离线重跑路径（``reproduction_runner`` 不引用本层）。
- 因果结论必须由显式给定的 DAG、识别（identify）、估计与反驳（refute）共同支撑；
  本层不把相关性写成因果。未安装后端库时显式抛错，不伪造成功或读数。
- PyMC 路径只做两组合意的概率建模与不确定性刻画，不承担因果识别。
"""
from __future__ import annotations

from .errors import CausalAnalysisError
from .dowhy_adapter import analyze_causal
from .pymc_adapter import bayesian_two_group

__all__ = ["CausalAnalysisError", "analyze_causal", "bayesian_two_group"]
