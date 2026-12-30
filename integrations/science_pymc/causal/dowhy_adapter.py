"""DoWhy 因果识别适配：显式 DAG → 后门识别 → 估计 → 反驳。

本封装是隔离科研适配层；真实后端由隔离科研环境提供（主运行链默认未安装 dowhy）。
未安装后端库、DAG 缺失或识别不到可识别估计量时，显式抛 :class:`CausalAnalysisError`，
不伪造 ATE 或反驳读数。输出自带边界标注：观察性数据、给定 DAG、无未观测混杂假设依赖。
"""
from __future__ import annotations

import warnings
from typing import Any, Mapping, Sequence

from .errors import CausalAnalysisError

BACKEND = "dowhy.backdoor.causal.v1"

# 支持的反驳器：输出标签 -> (dowhy method_name, 关键字参数)。均为 G0 探针已跑通的三类。
_REFUTERS: dict[str, tuple[str, dict[str, Any]]] = {
    "placebo": ("placebo_treatment_refuter", {"placebo_type": "permute"}),
    "random_common_cause": ("random_common_cause", {}),
    "data_subset_80pct": ("data_subset_refuter", {"subset_fraction": 0.8}),
}

LIMITATIONS = (
    "因果估计依赖分析者显式给定的 DAG 与无未观测混杂（unconfoundedness）假设；"
    "观察性数据不能排除遗漏变量、选择偏差或测量误差。反驳（placebo/随机共因/子集）"
    "通过只能降低被反驳的风险，不消除因果识别风险。本结果为本地隔离科研环境下的"
    "设计演示，不是独立第三方复现，也不构成对外的科学因果发现。"
)


def _load_backend() -> tuple[Any, Any, Any]:
    """惰性导入 dowhy 后端；缺失时归一为 CausalAnalysisError。"""
    try:
        import dowhy  # type: ignore
        import pandas as pd  # type: ignore
        import numpy as np  # type: ignore
    except ImportError as exc:  # pragma: no cover - 取决于隔离环境是否装库
        raise CausalAnalysisError(
            f"dowhy 后端未安装（{exc.__class__.__name__}: {exc}）；隔离科研环境外不调用因果识别。"
        ) from exc
    return dowhy, pd, np


def analyze_causal(
    rows: Sequence[Mapping[str, Any]],
    *,
    treatment: str,
    outcome: str,
    graph: str,
    confounders: Sequence[str] = (),
    seed: int = 20261223,
) -> dict[str, Any]:
    """在显式 DAG 上做后门因果识别、线性回归估计与三类反驳。

    ``rows`` 为记录列表（每条是键值映射）；``treatment`` / ``outcome`` 必须是列名；
    ``graph`` 为 DoWhy GML 图字符串，必填——无显式 DAG 时不做因果识别。

    返回结构化结果；``causal_design`` 标明设计依据，``limitations`` 为固定边界文本。
    """
    if not graph or not isinstance(graph, str):
        raise CausalAnalysisError("graph（显式 DAG, GML）必填；无图不做因果识别。")
    if not rows:
        raise CausalAnalysisError("rows 为空，无法构造因果数据集。")
    columns = set(rows[0].keys())
    for col in (treatment, outcome, *confounders):
        if col not in columns:
            raise CausalAnalysisError(f"列不存在：{col!r}（可用列：{sorted(columns)}）")

    dowhy, pd, np_ = _load_backend()
    warnings.filterwarnings("ignore")

    df = pd.DataFrame(list(rows))
    try:
        model = dowhy.CausalModel(data=df, treatment=treatment, outcome=outcome, graph=graph)
        identified = model.identify_effect(proceed_when_unidentifiable=False)
    except CausalAnalysisError:
        raise
    except Exception as exc:  # DAG 非法 / 不可识别等
        raise CausalAnalysisError(f"因果识别失败：{exc.__class__.__name__}: {exc}") from exc

    backdoor = None
    try:
        backdoor = identified.estimands.get("backdoor")
    except AttributeError:
        backdoor = None
    if backdoor is None:
        raise CausalAnalysisError("未识别到后门估计量；该 DAG 下不可做后门因果估计。")

    try:
        estimate = model.estimate_effect(
            identified, method_name="backdoor.linear_regression", target_units="ate"
        )
        ate = float(estimate.value)
        intercept = getattr(estimate, "intercept", None)
        intercept = float(intercept) if intercept is not None else None
    except Exception as exc:
        raise CausalAnalysisError(f"因果估计失败：{exc.__class__.__name__}: {exc}") from exc

    refuters: dict[str, Any] = {}
    for label, (method_name, kwargs) in _REFUTERS.items():
        try:
            random_seed = int(seed)
            np_.random.seed(random_seed)
            ref = model.refute_estimate(identified, estimate, method_name=method_name, **kwargs)
            refuters[label] = {
                "type": ref.refutation_type,
                "new_effect": float(ref.new_effect),
                "p_value": float(ref.refutation_result["p_value"]),
                "statistically_significant": bool(ref.refutation_result["is_statistically_significant"]),
            }
        except Exception as exc:
            refuters[label] = {"error": f"{exc.__class__.__name__}: {exc}"}

    return {
        "backend": BACKEND,
        "scope": "explicit_dag_backdoor_identification_estimation_refutation",
        "real_backend": True,
        "seed": seed,
        "n": int(len(df)),
        "treatment": treatment,
        "outcome": outcome,
        "confounders": list(confounders),
        "graph": graph,
        "identified": {
            "estimand_name": "backdoor",
            "estimand_text": str(identified),
            "assumption": "Unconfoundedness: 给定混杂后无未观测共同原因。",
        },
        "estimate": {"ate": round(ate, 6), "intercept": intercept},
        "refuters": refuters,
        "causal_design": "explicit_dag_backdoor",
        "limitations": LIMITATIONS,
    }
