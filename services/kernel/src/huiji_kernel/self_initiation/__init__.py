"""自主与好奇：枢机无外部指令时的自我发起（docs/09 §4「自主与好奇」）。

每次自我发起都能追到目标（related_goal_id）、经历/依据（basis_refs）、规则（rule_ref）与版本（version），
并明确 origin=self_initiated、external_instruction=False，不把「没有被提示」写成「没有主动性」，
也不把记录或提案冒充成意识、真好奇或自由意志，更不绕过 G3 授权产生真实副作用。

落位沿用现行运行时栈（docs/09 §7 kernel 的 self_initiation/ 模块）：写入与其他 g2.* 记录相同的
KernelEventStore → G1 domain_events / outbox（aggregate_type="kernel"，event_type="g2.self_initiated"），
不另设聚合类型、不另造表。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AwareDatetime

from huiji_contracts.common import ContractModel
from huiji_contracts.ids import Identifier, NonEmptyText, ShortText, SubjectId
from huiji_ledger import G1Store, HUIJI_ID

from ..models import SUBJECT_ID, iso, uid
from ..store import KernelEventStore

INITIATIVE_RULE_REF = "docs/09 §4 自主与好奇 / docs/08 §5 ACD 语义"
EVENT_TYPE = "g2.self_initiated"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SelfInitiative(ContractModel):
    initiative_id: Identifier
    subject_id: SubjectId = HUIJI_ID
    kind: Literal["question", "goal_candidate", "retrieval", "self_observation", "wait", "rest", "refuse", "record_unresolved"]
    detail: NonEmptyText
    reason: NonEmptyText
    related_goal_id: Identifier | None = None
    basis_refs: tuple[Identifier, ...] = ()
    origin: Literal["self_initiated"] = "self_initiated"
    external_instruction: Literal[False] = False
    rule_ref: ShortText = INITIATIVE_RULE_REF
    version: ShortText = "r1"
    recorded_at: AwareDatetime


class SelfInitiation:
    """自我发起的受控记录入口；只追加 g2.self_initiated 记录，不直接执行任何外部动作。"""

    def __init__(
        self,
        ledger: G1Store,
        subject_id: str = HUIJI_ID,
        *,
        now_fn: Any = _utc_now,
    ) -> None:
        if subject_id != SUBJECT_ID:
            raise ValueError("自我发起只归属主体 self:huiji")
        self.ledger = ledger
        self.store = KernelEventStore(ledger)
        self.subject_id = subject_id
        self.now_fn = now_fn

    def _now_iso(self) -> str:
        value = self.now_fn()
        if value.tzinfo is None:
            raise ValueError("now_fn 必须返回带时区的时间")
        return iso(value)

    def record(
        self,
        kind: str,
        detail: str,
        *,
        reason: str,
        related_goal_id: str | None = None,
        basis_refs: tuple[str, ...] | list[str] = (),
        initiative_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if idempotency_key:
            for existing in self.store.events(EVENT_TYPE):
                if str(existing.get("idempotency_key") or "") == str(idempotency_key):
                    replayed = dict(existing.get("payload") or {})
                    replayed["event_id"] = str(existing.get("id", ""))
                    replayed["event_type"] = EVENT_TYPE
                    replayed["replayed"] = True
                    return replayed
        data = {
            "initiative_id": initiative_id or uid("self_initiated"),
            "subject_id": self.subject_id,
            "kind": kind,
            "detail": detail,
            "reason": reason,
            "related_goal_id": related_goal_id,
            "basis_refs": tuple(basis_refs),
            "recorded_at": self._now_iso(),
        }
        model = SelfInitiative.model_validate(data)
        body = model.model_dump(mode="json")
        body["layer"] = "self_initiation"
        body["record_id"] = body["initiative_id"]
        event = self.store.append(
            EVENT_TYPE,
            body,
            idempotency_key=idempotency_key or f"g2:self_initiated:{body['initiative_id']}",
        )
        return {
            **body,
            "event_id": str(event.get("id", "")),
            "event_type": EVENT_TYPE,
            "replayed": bool(event.get("replayed", False)),
        }

    def form_question(
        self,
        question: str,
        *,
        reason: str,
        related_goal_id: str | None = None,
        basis_refs: tuple[str, ...] | list[str] = (),
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """无外部指令时自己形成的问题；不是用户本轮指定，也不是直接行动。"""
        return self.record(
            "question",
            question,
            reason=reason,
            related_goal_id=related_goal_id,
            basis_refs=basis_refs,
            idempotency_key=idempotency_key,
        )

    def propose_goal(
        self,
        title: str,
        *,
        reason: str,
        basis_refs: tuple[str, ...] | list[str] = (),
        related_goal_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """自身目标候选（候选不是权威目标本身，采纳仍走 goals 对象的一等记录）。"""
        return self.record(
            "goal_candidate",
            title,
            reason=reason,
            related_goal_id=related_goal_id,
            basis_refs=basis_refs,
            idempotency_key=idempotency_key,
        )

    def choose(
        self,
        kind: Literal["retrieval", "self_observation", "wait", "rest", "refuse", "record_unresolved"],
        *,
        detail: str,
        reason: str,
        related_goal_id: str | None = None,
        basis_refs: tuple[str, ...] | list[str] = (),
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """选择不行动/等待/休息/拒绝/主动取回/自我观察/记录未决——都是自主的一部分。"""
        return self.record(
            kind,
            detail,
            reason=reason,
            related_goal_id=related_goal_id,
            basis_refs=basis_refs,
            idempotency_key=idempotency_key,
        )

    def list(self, kind: str | None = None) -> list[dict[str, Any]]:
        rows = self.store.events(EVENT_TYPE)
        out: list[dict[str, Any]] = []
        for row in rows:
            payload = dict(row.get("payload") or {})
            if kind is None or payload.get("kind") == kind:
                out.append(payload)
        return out
