"""猜测与反例：可错预测（g2.guess）与否定某条预测的证据（g2.counterexample）。

落点依据 docs/09 §7（services/kernel/src/huiji_kernel/deliberation）与 §6（Hypothesis/Counterexample 属于思考决定）、
docs/08 §5（推理不直接写权威事实；猜测、观察、推断不能混）。两条事件都经 KernelEventStore 追加到同一 G1 账本
（aggregate_type=kernel，带 outbox），不另造表或聚合类型；猜测 epistemic_status=guessed 不是事实；
反例只否定对应猜测在 evidence_refs 所指情形下的预测，原猜测保留、不改写、不删除。
"""
from __future__ import annotations

import hashlib
from typing import Any, Callable

from ..models import SUBJECT_ID, uid

EXPECTED_SIGNALS = frozenset({"progress", "threat", "neutral"})


class EpistemicError(RuntimeError):
    """猜测/反例记录违反前置条件（例如被否定的猜测不存在）。"""


def _stamp(now_fn: Callable[[], str] | None) -> str:
    if now_fn is not None:
        return str(now_fn())
    from ..clock import utc_now
    from ..models import iso

    return iso(utc_now())


def record_guess(
    store,
    *,
    content: str,
    expected_signal: str | None = None,
    about: str | None = None,
    goal_id: str | None = None,
    observation_id: str | None = None,
    source_decision_id: str | None = None,
    basis_refs: list[str] | None = None,
    idempotency_key: str | None = None,
    now_fn: Callable[[], str] | None = None,
    subject_id: str = SUBJECT_ID,
) -> dict[str, Any]:
    """猜测：可错的预测或解释，layer=guess、epistemic_status=guessed，不是事实。"""
    text = str(content or "").strip()
    if not text:
        raise ValueError("guess requires content")
    if expected_signal is not None and expected_signal not in EXPECTED_SIGNALS:
        raise ValueError("expected_signal must be progress, threat, neutral or None")
    if idempotency_key:
        for existing in store.events("g2.guess"):
            if str(existing.get("idempotency_key") or "") == str(idempotency_key):
                replayed = dict(existing.get("payload") or {})
                replayed["event_id"] = str(existing.get("id", ""))
                replayed["replayed"] = True
                return replayed
    # 带幂等键时 guess_id 由键确定，重放返回同一记录，不产生新 id。
    gid = f"guess-{hashlib.sha256(str(idempotency_key).encode('utf-8')).hexdigest()[:32]}" if idempotency_key else uid("guess")
    record = {
        "record_id": gid,
        "guess_id": gid,
        "content": text,
        "about": about,
        "expected_signal": expected_signal,
        "goal_id": goal_id,
        "observation_id": observation_id,
        "source_decision_id": source_decision_id,
        "basis_refs": [str(r) for r in (basis_refs or [])],
        "status": "open",
        "layer": "guess",
        "epistemic_status": "guessed",
        "subject_id": subject_id,
        "recorded_at": _stamp(now_fn),
        "event_id": "",
    }
    ev = store.append("g2.guess", record, idempotency_key=idempotency_key)
    record["event_id"] = str(ev.get("id", ""))
    return record


def record_counterexample(
    store,
    *,
    guess_id: str,
    description: str,
    evidence_refs: list[str],
    idempotency_key: str | None = None,
    now_fn: Callable[[], str] | None = None,
    subject_id: str = SUBJECT_ID,
) -> dict[str, Any]:
    """反例：某条猜测被证据否定，追加记录；原猜测保留可查，不被删除或改写。"""
    refs = [str(r) for r in (evidence_refs or [])]
    if not str(description or "").strip() or not refs:
        raise ValueError("counterexample requires description and evidence_refs")
    if not any(e.get("payload", {}).get("guess_id") == guess_id for e in store.events("g2.guess")):
        raise EpistemicError(f"guess not found: {guess_id}")
    if idempotency_key:
        for existing in store.events("g2.counterexample"):
            if str(existing.get("idempotency_key") or "") == str(idempotency_key):
                replayed = dict(existing.get("payload") or {})
                replayed["event_id"] = str(existing.get("id", ""))
                replayed["replayed"] = True
                return replayed
    cid = f"counterexample-{hashlib.sha256(str(idempotency_key).encode('utf-8')).hexdigest()[:32]}" if idempotency_key else uid("counterexample")
    record = {
        "record_id": cid,
        "counterexample_id": cid,
        "hypothesis_ref": guess_id,
        "description": str(description).strip(),
        "evidence_refs": refs,
        "layer": "counterexample",
        "subject_id": subject_id,
        "recorded_at": _stamp(now_fn),
        "event_id": "",
        "boundary": "反例只否定该猜测在 evidence_refs 所指情形下的预测；原猜测保留，不据此删除记忆或改写过去。",
    }
    ev = store.append("g2.counterexample", record, idempotency_key=idempotency_key)
    record["event_id"] = str(ev.get("id", ""))
    return record


def list_counterexamples(store) -> list[dict[str, Any]]:
    return [dict(e.get("payload", {})) for e in store.events("g2.counterexample")]


def list_guesses(store) -> list[dict[str, Any]]:
    """列出全部猜测，并按其被反例否定的记录派生 challenged_by / status（派生视图，不改写原事件）。"""
    refuted: dict[str, list[str]] = {}
    for c in list_counterexamples(store):
        refuted.setdefault(str(c.get("hypothesis_ref") or ""), []).append(str(c.get("counterexample_id") or ""))
    out: list[dict[str, Any]] = []
    for e in store.events("g2.guess"):
        p = dict(e.get("payload", {}))
        p["challenged_by"] = refuted.get(str(p.get("guess_id")), [])
        if p["challenged_by"]:
            p["status"] = "challenged"
        out.append(p)
    return out
