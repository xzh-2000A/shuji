"""G2 LangGraph 审议层：显式状态图，由 services/kernel 注入的审议调用方完成选择。

节点：prepare_options（列出注意状态对应的行动）→ deliberate（调用注入的 deliberator 并校验）→
candidate_commit（提交候选项，不写决定）。模型的输出是唯一候选来源；非法输出直接失败，
不回退为规则、不伪造模型结果。

真实模型证据由调用方如实声明：真实模型路径为 ModelDeliberator（real_call=True）；
单元测试注入 ScriptedDeliberator 时其模型元数据 real_call=False，本图原样传递，
决定层据此记 selected_by=scripted_test_double。测试替身不冒充真实模型证据。

subject_memory 是内核从枢机（self:huiji）真实登记材料只读检索出的当轮背景上下文，
原样随 state 传给审议调用方；持久化时的脱敏（去摘录）由 runtime 负责。
"""
from __future__ import annotations

from collections.abc import Callable

from langgraph.graph import END, START, StateGraph


def _options_for(attention: dict, observation: dict) -> list[dict]:
    selected = attention.get("selected")
    options: list[dict] = []
    if selected is not None:
        action = "attend_selected_goal" if observation.get("goal_id") == selected else "continue_selected_goal"
        title = next((c.get("title") for c in attention.get("candidates", []) if c.get("goal_id") == selected), "")
        options.append(
            {
                "option_id": "pursue_selected",
                "action": action,
                "goal_id": selected,
                "title": title,
                "label": f"推进注意选中的目标 {selected}「{title}」",
            }
        )
    options.append({"option_id": "idle", "action": "idle", "goal_id": None, "title": None, "label": "本轮不行动"})
    return options


def build_cognitive_graph(deliberator: Callable[[dict], dict] | None = None):
    """Build the LangGraph state machine around one real model deliberator callable."""
    if deliberator is None:
        raise ValueError("build_cognitive_graph requires a real model deliberator")

    def prepare_options(state: dict) -> dict:
        return {
            "observation": state["observation"],
            "appraisal": state["appraisal"],
            "attention": state["attention"],
            "reflection_revisions": state.get("reflection_revisions", []),
            "options": _options_for(state["attention"], state["observation"]),
            "subject_memory": state.get("subject_memory"),
        }

    def deliberate(state: dict) -> dict:
        context = {
            "observation": state["observation"],
            "appraisal": state["appraisal"],
            "attention": state["attention"],
            "reflection_revisions": state.get("reflection_revisions", []),
            "options": state["options"],
            "subject_memory": state.get("subject_memory"),
        }
        result = deliberator(context)
        choice = result.get("choice")
        candidate = next((o for o in state["options"] if o.get("option_id") == choice), None)
        if candidate is None:
            raise ValueError(f"model choice {choice!r} is not one of the prepared options")
        rationale = result.get("rationale")
        confidence = result.get("confidence")
        if not isinstance(rationale, str) or not rationale.strip():
            raise ValueError("model deliberation returned no rationale")
        if not isinstance(confidence, (int, float)):
            raise ValueError("model deliberation returned no numeric confidence")
        model_meta = result.get("model")
        if not isinstance(model_meta, dict) or not model_meta.get("name") or not model_meta.get("provider"):
            raise ValueError("model deliberation result is missing model metadata")
        return {
            "observation": state["observation"],
            "appraisal": state["appraisal"],
            "attention": state["attention"],
            "reflection_revisions": state.get("reflection_revisions", []),
            "options": state["options"],
            "subject_memory": state.get("subject_memory"),
            "candidate": candidate,
            "model_choice": choice,
            "model_rationale": rationale.strip(),
            "model_confidence": float(confidence),
            "model": result["model"],
        }

    def candidate_commit(state: dict) -> dict:
        return {
            "observation": state.get("observation"),
            "deliberation": {
                "engine": "langgraph",
                "graph": "cognitive_cycle",
                "real_model_call": bool(state["model"].get("real_call")),
                "options": state["options"],
                "candidate": state["candidate"],
                "model_choice": state["model_choice"],
                "rationale": state["model_rationale"],
                "confidence": state["model_confidence"],
                "model": state["model"],
                "reflection_revisions": state.get("reflection_revisions", []),
                "subject_memory": state.get("subject_memory"),
            }
        }

    graph = StateGraph(dict)
    graph.add_node("prepare_options", prepare_options)
    graph.add_node("deliberate", deliberate)
    graph.add_node("candidate_commit", candidate_commit)
    graph.add_edge(START, "prepare_options")
    graph.add_edge("prepare_options", "deliberate")
    graph.add_edge("deliberate", "candidate_commit")
    graph.add_edge("candidate_commit", END)
    return graph.compile()
