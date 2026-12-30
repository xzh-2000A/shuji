"""G2 审议封装与真实模型客户端。"""
from __future__ import annotations

from .model import (
    LiteLLMDeliberator,
    ModelDeliberationError,
    ModelDeliberator,
    parse_model_decision,
    PROMPT_VERSION,
)


def run_cognitive_graph(observation: dict, appraisal: dict, attention: dict, *, deliberator, reflection_revisions: list[dict] | None = None) -> dict:
    from graph.langgraph.cognitive_cycle import build_cognitive_graph

    return build_cognitive_graph(deliberator).invoke({"observation": observation, "appraisal": appraisal, "attention": attention, "reflection_revisions": reflection_revisions or []})


__all__ = ["LiteLLMDeliberator", "ModelDeliberationError", "ModelDeliberator", "PROMPT_VERSION", "parse_model_decision", "run_cognitive_graph"]
