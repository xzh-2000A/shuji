"""PyMC 两组合意概率建模适配：后验差异与不确定性刻画（非因果识别）。

本路径只对两组数值做正态-正态贝叶斯建模，输出后验均值、标准差与 95% 区间；
它不承担因果识别，不输出因果结论。未安装 pymc 后端时显式抛
:class:`CausalAnalysisError`，不伪造后验读数。
"""
from __future__ import annotations

from typing import Any, Sequence

from .errors import CausalAnalysisError

BACKEND = "pymc.bayesian_two_group.v1"

LIMITATIONS = (
    "本模型是两组数值的正态-正态概率建模，刻画组间差异的后验不确定性，"
    "不构成因果识别：未控制混杂、未给定因果 DAG、不回答‘处理导致结果’。"
    "先验选择与抽样收敛性影响区间宽度；样本量小或分布偏离正态时结论需谨慎。"
    "结果为本地隔离科研环境演示，非独立第三方复现。"
)


def _finite(values: Sequence[float]) -> list[float]:
    out: list[float] = []
    for v in values:
        try:
            x = float(v)
        except (TypeError, ValueError) as exc:
            raise CausalAnalysisError(f"非数值观测：{v!r}") from exc
        if x != x or x in (float("inf"), float("-inf")):
            raise CausalAnalysisError(f"观测非有限值：{v!r}")
        out.append(x)
    return out


def bayesian_two_group(
    group_a: Sequence[float],
    group_b: Sequence[float],
    *,
    seed: int = 20261223,
    draws: int = 200,
    tune: int = 200,
    chains: int = 2,
) -> dict[str, Any]:
    """两组合意正态模型，返回后验摘要与差异区间。

    ``group_a`` / ``group_b`` 为两组数值序列；每组至少 2 个有限观测。
    """
    a = _finite(group_a)
    b = _finite(group_b)
    if len(a) < 2 or len(b) < 2:
        raise CausalAnalysisError("两组各至少需要 2 个有限观测。")

    try:
        import pymc as pm  # type: ignore
        import numpy as np  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise CausalAnalysisError(
            f"pymc 后端未安装（{exc.__class__.__name__}: {exc}）；隔离科研环境外不运行概率建模。"
        ) from exc

    a_arr = np.asarray(a, dtype=float)
    b_arr = np.asarray(b, dtype=float)

    try:
        with pm.Model():
            mu_a = pm.Normal("mu_a", mu=0.0, sigma=10.0)
            mu_b = pm.Normal("mu_b", mu=0.0, sigma=10.0)
            sd_a = pm.HalfNormal("sd_a", sigma=1.0)
            sd_b = pm.HalfNormal("sd_b", sigma=1.0)
            pm.Normal("y_a", mu=mu_a, sigma=sd_a, observed=a_arr)
            pm.Normal("y_b", mu=mu_b, sigma=sd_b, observed=b_arr)
            trace = pm.sample(
                draws=draws,
                tune=tune,
                chains=chains,
                random_seed=int(seed),
                cores=1,
                compute_convergence_checks=False,
                progressbar=False,
            )
    except CausalAnalysisError:
        raise
    except Exception as exc:
        raise CausalAnalysisError(f"PyMC 抽样失败：{exc.__class__.__name__}: {exc}") from exc

    post = trace.posterior

    def _series(name: str) -> Any:
        return np.asarray(post[name].values, dtype=float)

    mu_a, mu_b = _series("mu_a"), _series("mu_b")
    diff = mu_b - mu_a

    def _summary(arr: Any) -> dict[str, Any]:
        flat = arr.reshape(-1)
        q025, q975 = np.quantile(flat, [0.025, 0.975])
        return {
            "mean": round(float(flat.mean()), 6),
            "sd": round(float(flat.std(ddof=1)), 6),
            "interval_95": [round(float(q025), 6), round(float(q975), 6)],
        }

    # 收敛指标（可选）：arviz 不可得时置 null，不声称已收敛。
    rhat_max = ess_min = None
    try:
        import arviz as az  # type: ignore

        summary = az.summary(trace, var_names=["mu_a", "mu_b", "sd_a", "sd_b"])
        rhat_max = float(summary["r_hat"].max())
        ess_min = float(summary["ess_bulk"].min())
    except Exception:
        rhat_max = ess_min = None

    all_finite = bool(np.isfinite(mu_a).all() and np.isfinite(mu_b).all() and np.isfinite(diff).all())

    return {
        "backend": BACKEND,
        "scope": "two_group_bayesian_normal_model_uncertainty_only",
        "real_backend": True,
        "seed": seed,
        "groups": {"a": {"n": len(a)}, "b": {"n": len(b)}},
        "posterior": {
            "mu_a": _summary(mu_a),
            "mu_b": _summary(mu_b),
            "diff_b_minus_a": _summary(diff),
        },
        "convergence": {"rhat_max": rhat_max, "ess_min": ess_min, "all_finite": all_finite},
        "causal_design": "none_probabilistic_modeling_only",
        "limitations": LIMITATIONS,
    }
