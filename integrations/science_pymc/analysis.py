"""G5 科学分析适配：确定性置换检验，仅依赖标准库，可被复现包原样重跑。

概率建模库（PyMC 等）是 G0 候选；本轮 G5 验收的分析方法为显式置换检验，
不把未安装/未运行的库冒称为已用。适配器输出只表示统计计算结果，不替代
枢机的经验、来源核实或科学结论。
"""
from __future__ import annotations

import hashlib
import json
import random
from typing import Any, Mapping, Sequence

BACKEND = "stdlib.permutation_test.g5.v1"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def analyze_materials(
    records: Sequence[Mapping[str, Any]],
    *,
    permutations: int = 2000,
    seed: int = 20261226,
    alpha: float = 0.05,
    condition: str = "mean_length",
) -> dict[str, Any]:
    """Compare experience vs fact content lengths using a deterministic one-sided permutation test.

    ``records`` are cut-point rows with ``kind`` and ``content_length``. Only
    experience/fact rows enter this planned test; interpretation rows stay in
    the cut point and are listed as excluded from this comparison in the output.
    """
    if not isinstance(permutations, int) or permutations < 1 or permutations > 100000:
        raise ValueError("permutations must be an integer in [1,100000]")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("seed must be an integer")
    if not (0.0 < float(alpha) <= 1.0):
        raise ValueError("alpha must be in (0,1]")
    if condition not in ("mean_length", "trimmed_mean_length"):
        raise ValueError(f"unsupported condition: {condition!r}")
    exp: list[int] = []
    fact: list[int] = []
    interpretations = 0
    for rec in records:
        kind = rec.get("kind")
        length = rec.get("content_length")
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise ValueError(f"invalid content_length in record: {rec.get('id')!r}")
        if kind == "experience":
            exp.append(length)
        elif kind == "fact":
            fact.append(length)
        elif kind == "interpretation":
            interpretations += 1
        else:
            raise ValueError(f"unexpected material kind: {kind!r}")
    if len(exp) < 2 or len(fact) < 2:
        raise ValueError("experience and fact groups each require at least 2 records")
    trimmed_exp = trimmed_fact = 0
    if condition == "trimmed_mean_length":
        import math
        exp_sorted, fact_sorted = sorted(exp), sorted(fact)
        trimmed_exp = max(1, math.ceil(len(exp_sorted) * 0.01))
        trimmed_fact = max(1, math.ceil(len(fact_sorted) * 0.01))
        exp = exp_sorted[:-trimmed_exp] if len(exp_sorted) - trimmed_exp >= 2 else exp_sorted
        fact = fact_sorted[:-trimmed_fact] if len(fact_sorted) - trimmed_fact >= 2 else fact_sorted
    n_exp = len(exp)
    n_fact = len(fact)
    pooled = exp + fact
    total = len(pooled)
    total_sum = sum(pooled)
    observed = _mean(exp) - _mean(fact)
    rng = random.Random(seed)
    extreme = 0
    permuted_sum = 0.0
    labels = [1] * n_exp + [0] * n_fact
    for _ in range(permutations):
        rng.shuffle(labels)
        # Fast exact mean difference via sum of simulated experience group.
        s = 0
        for value, flag in zip(pooled, labels):
            if flag:
                s += value
        diff = s / n_exp - (total_sum - s) / n_fact
        permuted_sum += diff
        if diff >= observed - 1e-12:
            extreme += 1
    p_value = (extreme + 1) / (permutations + 1)
    exp_mean = _mean(exp)
    fact_mean = _mean(fact)
    exp_median = _median(exp)
    fact_median = _median(fact)
    result: dict[str, Any] = {
        "backend": BACKEND,
        "metric": "mean_content_length_experience_minus_fact_content_length",
        "test": "one_sided_permutation_experience_greater_than_fact",
        "condition": condition,
        "trim_top_each_group": {"experience": trimmed_exp, "fact": trimmed_fact},
        "alpha": alpha,
        "parameters": {"permutations": permutations, "seed": seed, "alpha": alpha, "condition": condition},
        "groups": {
            "experience": {"n": n_exp, "mean": round(exp_mean, 6), "median": round(exp_median, 6)},
            "fact": {"n": n_fact, "mean": round(fact_mean, 6), "median": round(fact_median, 6)},
        },
        "cutpoint_counts": {
            "total": total + interpretations,
            "experience": n_exp,
            "fact": n_fact,
            "interpretation_excluded_from_two_group_test": interpretations,
        },
        "observed_diff_mean": round(observed, 6),
        "median_diff_experience_minus_fact": round(exp_median - fact_median, 6),
        "permutation_mean_diff": round(permuted_sum / permutations, 6),
        "extreme_count": extreme,
        "p_value_one_sided": round(p_value, 6),
        "mean_result": "supported" if p_value <= alpha else "not_supported",
        "counterexample_observation": (
            "组内中位数方向与均值方向"
            + ("相反：均值差为 %+.3f，而中位数差为 %+.3f。" % (observed, exp_median - fact_median)
               if (observed > 0) != (exp_median - fact_median > 0) else "一致。")
        ),
        "limitations": "仅检验既有材料的正文长度均值差；不证明长度、材料类型或来源之间的因果关系，不检验内容质量。",
    }
    result["output_digest"] = sha256_text(canonical_json({k: v for k, v in result.items() if k not in {"output_digest", "limitations", "counterexample_observation", "mean_result"}}))
    return result
