"""因果 / 概率分析适配层统一异常。"""
from __future__ import annotations


class CausalAnalysisError(RuntimeError):
    """后端库未安装、DAG 非法、识别失败或后端计算异常时抛出。

    适配层不得吞掉该异常后伪造 ``real_call`` / 成功读数；调用方应把异常原样记录。
    """
