"""G2 反思：追加预期—实际差异和候选修订，不改写原决定或原件。"""
from __future__ import annotations

from datetime import datetime

from ..models import iso, uid


def reflect(decision: dict, new_observation: dict, now: datetime | None = None, *, expected_signal: str | None = None) -> dict:
    """Record an expectation/observation comparison without rewriting either original record.

    The default expectation preserves the original G2 heuristic.  Callers that know the
    causal expectation of a concrete selected-goal action (for example live runtime
    probes) can pass ``expected_signal`` explicitly; a successful action then does not
    become a discrepancy merely because its option was ``continue_selected_goal``.
    """
    if decision.get("action") == "attend_selected_goal":
        predicted = "attend_selected_goal"
        default_expected = "progress"
    elif decision.get("action") == "idle":
        predicted = "idle"
        default_expected = "neutral"
    else:
        predicted = "continue_selected_goal"
        default_expected = "neutral"
    if expected_signal is None:
        expected_signal = default_expected
    elif expected_signal not in {"progress", "threat", "neutral"}:
        raise ValueError("expected_signal must be progress, threat or neutral")
    signal = new_observation.get("signal", "neutral")
    discrepancy = signal != expected_signal
    return {
        "reflection_id": uid("reflection"),
        "subject_id": "self:huiji",
        "layer": "candidate",
        "decision_id": decision.get("decision_id"),
        "decision_goal_id": decision.get("goal_id"),
        "decision_action": decision.get("action"),
        "observation_id": new_observation.get("record_id"),
        "expected_action": predicted,
        "expected": expected_signal,
        "observed": signal,
        "discrepancy": discrepancy,
        "revision_candidate": "revise_focus" if discrepancy else "keep_focus",
        "created_at": iso(now),
    }
