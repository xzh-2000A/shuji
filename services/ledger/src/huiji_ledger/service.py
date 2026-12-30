"""S1 领域账本服务：SQLAlchemy + psycopg + 只追加关系记录。

范围说明：这些 API 是写入/读取契约，不是完整认知、实验或工坊实现。
数据库拒绝 UPDATE/DELETE/TRUNCATE；状态由不可变记录序列表达。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Sequence

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError

from .contracts import ClaimKind, Disposition, EventKind, OutcomeKind, SubjectKind


class LedgerError(Exception):
    """账本领域错误基类。"""


class DomainError(LedgerError):
    """输入或领域不变量不满足。"""


class ConflictError(LedgerError):
    """幂等键冲突、唯一关系冲突或重复撤回。"""


class NotFoundError(LedgerError):
    """引用的领域对象不存在。"""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _text(value: Any, name: str, *, max_length: int = 20000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DomainError(f"{name} must be a non-empty string")
    if len(value) > max_length:
        raise DomainError(f"{name} exceeds {max_length} characters")
    return value


def _enum(value: Any, cls: type[Enum], name: str) -> str:
    try:
        return cls(value).value
    except (ValueError, TypeError) as exc:
        raise DomainError(f"invalid {name}") from exc


def _uuid(value: Any, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise DomainError(f"{name} must be a UUID") from exc


def _purpose(value: Any) -> str:
    return _text(value, "purpose", max_length=256)


def _iso(value: datetime | None) -> datetime | None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise DomainError("timestamps must include a timezone offset")
    return value


class Ledger:
    """一个 PostgreSQL 账本入口。生命周期由调用方管理。"""

    def __init__(self, url: str):
        if not url or "psycopg" not in url and "postgresql" not in url:
            raise DomainError("Ledger requires a PostgreSQL URL")
        self.engine: Engine = create_engine(url, pool_pre_ping=True)

    def close(self) -> None:
        self.engine.dispose()

    # ---------- 主体 ----------
    def register_subject(
        self,
        subject_id: str,
        display_name: str,
        granted_by: str,
        *,
        kind: str = SubjectKind.RESIDENT.value,
    ) -> dict[str, Any]:
        subject_id = _text(subject_id, "subject_id", max_length=256)
        display_name = _text(display_name, "display_name", max_length=256)
        granted_by = _text(granted_by, "granted_by", max_length=256)
        kind = _enum(kind, SubjectKind, "kind")
        try:
            with self.engine.begin() as conn:
                existing = conn.execute(
                    text("SELECT * FROM subjects WHERE subject_id=:s"), {"s": subject_id}
                ).mappings().first()
                if existing is not None:
                    if existing["display_name"] != display_name or existing["granted_by"] != granted_by or existing["kind"] != kind:
                        raise ConflictError("subject already registered with different attributes")
                    return dict(existing)
                row = conn.execute(
                    text(
                        "INSERT INTO subjects (id,subject_id,display_name,granted_by,kind) "
                        "VALUES (:id,:s,:name,:by,:kind) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "s": subject_id, "name": display_name, "by": granted_by, "kind": kind},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("subject registration conflicted") from exc

    # ---------- 观察：原件保存，未经核实 ----------
    def record_observation(
        self,
        subject_id: str,
        source: str,
        content: str,
        *,
        category: str | None = None,
        observed_at: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        subject_id = _text(subject_id, "subject_id", max_length=256)
        source = _text(source, "source", max_length=2000)
        content = _text(content, "content", max_length=20000)
        if category is not None:
            category = _text(category, "category", max_length=256)
        observed_at = _iso(observed_at)
        key = idempotency_key or f"observation:{uuid.uuid4()}"
        key = _text(key, "idempotency_key", max_length=256)
        digest = _digest(
            {
                "subject_id": subject_id,
                "source": source,
                "category": category,
                "content": content,
                "observed_at": observed_at.isoformat() if observed_at else None,
            }
        )
        try:
            with self.engine.begin() as conn:
                existing = conn.execute(
                    text("SELECT * FROM observations WHERE idempotency_key=:k"), {"k": key}
                ).mappings().first()
                if existing is not None:
                    if existing["payload_sha256"] != digest:
                        raise ConflictError("idempotency_key reused with different observation")
                    return dict(existing) | {"replayed": True}
                subject = conn.execute(
                    text("SELECT subject_id FROM subjects WHERE subject_id=:s"), {"s": subject_id}
                ).first()
                if subject is None:
                    raise DomainError("subject_not_registered")
                row = conn.execute(
                    text(
                        "INSERT INTO observations (id,subject_id,source,category,content,observed_at,idempotency_key,payload_sha256) "
                        "VALUES (:id,:s,:source,:category,:content,:at,:key,:digest) RETURNING *"
                    ),
                    {
                        "id": uuid.uuid4(), "s": subject_id, "source": source, "category": category,
                        "content": content, "at": observed_at, "key": key, "digest": digest,
                    },
                ).mappings().one()
                return dict(row) | {"replayed": False}
        except IntegrityError as exc:
            raise ConflictError("observation conflicted or subject missing") from exc

    def list_observations(self, subject_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text("SELECT * FROM observations WHERE subject_id=:s ORDER BY id"), {"s": subject_id}
            ).mappings().all()
        return [dict(r) for r in rows]

    # ---------- 解释候选：修订追加，不改旧判断 ----------
    def add_claim(
        self,
        subject_id: str,
        kind: str,
        statement: str,
        *,
        evidence_observation_ids: Sequence[str] = (),
        revision_of: str | None = None,
    ) -> dict[str, Any]:
        subject_id = _text(subject_id, "subject_id", max_length=256)
        kind = _enum(kind, ClaimKind, "kind")
        statement = _text(statement, "statement", max_length=20000)
        revision_id = _uuid(revision_of, "revision_of") if revision_of else None
        evidence_ids = list(dict.fromkeys(_uuid(x, "evidence_observation_id") for x in evidence_observation_ids))
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM subjects WHERE subject_id=:s"), {"s": subject_id}).first() is None:
                    raise DomainError("subject_not_registered")
                if revision_id is not None:
                    parent = conn.execute(text("SELECT subject_id FROM claims WHERE id=:id"), {"id": revision_id}).first()
                    if parent is None:
                        raise NotFoundError("claim_to_revise_not_found")
                    if parent.subject_id != subject_id:
                        raise DomainError("cannot_revise_other_subject_claim")
                    if conn.execute(text("SELECT 1 FROM claims WHERE revision_of=:id"), {"id": revision_id}).first() is not None:
                        raise ConflictError("claim_revision_branch_already_exists")
                for obs_id in evidence_ids:
                    obs = conn.execute(text("SELECT subject_id FROM observations WHERE id=:id"), {"id": obs_id}).first()
                    if obs is None:
                        raise NotFoundError("evidence_observation_not_found")
                    if obs.subject_id != subject_id:
                        raise DomainError("evidence_belongs_to_other_subject")
                claim_id = uuid.uuid4()
                row = conn.execute(
                    text(
                        "INSERT INTO claims (id,subject_id,kind,statement,revision_of) "
                        "VALUES (:id,:s,:kind,:stmt,:rev) RETURNING *"
                    ),
                    {"id": claim_id, "s": subject_id, "kind": kind, "stmt": statement, "rev": revision_id},
                ).mappings().one()
                for obs_id in evidence_ids:
                    conn.execute(
                        text("INSERT INTO claim_evidence (claim_id,observation_id,role) VALUES (:c,:o,'cited')"),
                        {"c": claim_id, "o": obs_id},
                    )
                return dict(row) | {"evidence_observation_ids": [str(x) for x in evidence_ids]}
        except IntegrityError as exc:
            raise ConflictError("claim conflicted") from exc

    def get_claim_chain(self, claim_id: str) -> list[dict[str, Any]]:
        cid = _uuid(claim_id, "claim_id")
        with self.engine.connect() as conn:
            first = conn.execute(text("SELECT * FROM claims WHERE id=:id"), {"id": cid}).mappings().first()
            if first is None:
                raise NotFoundError("claim_not_found")
            root = first
            while root["revision_of"] is not None:
                root = conn.execute(text("SELECT * FROM claims WHERE id=:id"), {"id": root["revision_of"]}).mappings().one()
            chain = [dict(root)]
            while True:
                nxt = conn.execute(text("SELECT * FROM claims WHERE revision_of=:id"), {"id": chain[-1]["id"]}).mappings().first()
                if nxt is None:
                    return chain
                chain.append(dict(nxt))

    # ---------- 授权：限时/用途/撤回 ----------
    def grant_permission(
        self,
        subject_id: str,
        granted_by: str,
        grantee: str,
        resource_type: str,
        resource_id: str,
        purpose: str,
        actions: Sequence[str],
        *,
        expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        subject_id = _text(subject_id, "subject_id", max_length=256)
        granted_by = _text(granted_by, "granted_by", max_length=256)
        grantee = _text(grantee, "grantee", max_length=256)
        resource_type = _text(resource_type, "resource_type", max_length=128)
        resource_id = _text(resource_id, "resource_id", max_length=512)
        purpose = _purpose(purpose)
        expires_at = _iso(expires_at)
        clean_actions = sorted(set(_text(a, "action", max_length=128) for a in actions))
        if not clean_actions:
            raise DomainError("at least one action is required")
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM subjects WHERE subject_id=:s"), {"s": subject_id}).first() is None:
                    raise DomainError("subject_not_registered")
                row = conn.execute(
                    text(
                        "INSERT INTO grants (id,subject_id,granted_by,grantee,resource_type,resource_id,purpose,actions,expires_at) "
                        "VALUES (:id,:s,:by,:grantee,:rt,:rid,:purpose,CAST(:actions AS jsonb),:exp) RETURNING *"
                    ),
                    {
                        "id": uuid.uuid4(), "s": subject_id, "by": granted_by, "grantee": grantee,
                        "rt": resource_type, "rid": resource_id, "purpose": purpose,
                        "actions": _canonical(clean_actions), "exp": expires_at,
                    },
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("grant conflicted") from exc

    def revoke_grant(self, grant_id: str, revoked_by: str, reason: str) -> dict[str, Any]:
        gid = _uuid(grant_id, "grant_id")
        revoked_by = _text(revoked_by, "revoked_by", max_length=256)
        reason = _text(reason, "reason", max_length=2000)
        try:
            with self.engine.begin() as conn:
                grant = conn.execute(text("SELECT subject_id FROM grants WHERE id=:id"), {"id": gid}).first()
                if grant is None:
                    raise NotFoundError("grant_not_found")
                row = conn.execute(
                    text(
                        "INSERT INTO grant_revocations (id,grant_id,revoked_by,reason) VALUES (:id,:g,:by,:r) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "g": gid, "by": revoked_by, "r": reason},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("grant already revoked") from exc

    def permission_state(
        self, grant_id: str, *, action: str, purpose: str, at: datetime | None = None
    ) -> dict[str, Any]:
        gid = _uuid(grant_id, "grant_id")
        at = _iso(at or datetime.now(timezone.utc))
        with self.engine.connect() as conn:
            grant = conn.execute(text("SELECT * FROM grants WHERE id=:id"), {"id": gid}).mappings().first()
            if grant is None:
                return {"allowed": False, "reason": "not_found"}
            revocation = conn.execute(
                text("SELECT id FROM grant_revocations WHERE grant_id=:g"), {"g": gid}
            ).first()
        if revocation is not None:
            return {"allowed": False, "reason": "revoked"}
        if grant["purpose"] != purpose:
            return {"allowed": False, "reason": "purpose_mismatch"}
        if action not in grant["actions"]:
            return {"allowed": False, "reason": "action_not_granted"}
        if grant["expires_at"] is not None and at >= grant["expires_at"]:
            return {"allowed": False, "reason": "expired"}
        return {"allowed": True, "reason": "active"}

    # ---------- 行动：意图/尝试/结果三本账；未知不自动变成功 ----------
    def propose_action(
        self,
        subject_id: str,
        goal: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        subject_id = _text(subject_id, "subject_id", max_length=256)
        goal = _text(goal, "goal", max_length=20000)
        tool_name = _text(tool_name, "tool_name", max_length=256)
        key = _text(idempotency_key, "idempotency_key", max_length=256)
        if not isinstance(arguments, Mapping):
            raise DomainError("arguments must be an object")
        try:
            args_json = _canonical(dict(arguments))
        except (TypeError, ValueError) as exc:
            raise DomainError("arguments must be JSON serializable") from exc
        digest = _digest({"subject_id": subject_id, "goal": goal, "tool_name": tool_name, "arguments": dict(arguments)})
        try:
            with self.engine.begin() as conn:
                existing = conn.execute(
                    text("SELECT * FROM action_intents WHERE idempotency_key=:k"), {"k": key}
                ).mappings().first()
                if existing is not None:
                    if existing["request_sha256"] != digest:
                        raise ConflictError("idempotency_key reused with different action intent")
                    return dict(existing) | {"replayed": True}
                if conn.execute(text("SELECT 1 FROM subjects WHERE subject_id=:s"), {"s": subject_id}).first() is None:
                    raise DomainError("subject_not_registered")
                row = conn.execute(
                    text(
                        "INSERT INTO action_intents (id,subject_id,goal,tool_name,arguments,idempotency_key,request_sha256) "
                        "VALUES (:id,:s,:goal,:tool,CAST(:args AS jsonb),:key,:digest) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "s": subject_id, "goal": goal, "tool": tool_name, "args": args_json, "key": key, "digest": digest},
                ).mappings().one()
                return dict(row) | {"replayed": False}
        except IntegrityError as exc:
            raise ConflictError("action intent conflicted") from exc

    def record_attempt(self, intent_id: str, attempt_no: int, adapter: str, external_ref: str | None = None) -> dict[str, Any]:
        iid = _uuid(intent_id, "intent_id")
        if not isinstance(attempt_no, int) or isinstance(attempt_no, bool) or attempt_no < 1:
            raise DomainError("attempt_no must be a positive integer")
        adapter = _text(adapter, "adapter", max_length=256)
        if external_ref is not None:
            external_ref = _text(external_ref, "external_ref", max_length=2000)
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM action_intents WHERE id=:id"), {"id": iid}).first() is None:
                    raise NotFoundError("action_intent_not_found")
                row = conn.execute(
                    text(
                        "INSERT INTO action_attempts (id,intent_id,attempt_no,adapter,external_ref) "
                        "VALUES (:id,:i,:no,:adapter,:ref) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "i": iid, "no": attempt_no, "adapter": adapter, "ref": external_ref},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("attempt already exists or intent missing") from exc

    def record_outcome(
        self,
        attempt_id: str,
        outcome_kind: str,
        evidence_source: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        aid = _uuid(attempt_id, "attempt_id")
        kind = _enum(outcome_kind, OutcomeKind, "outcome_kind")
        evidence_source = _text(evidence_source, "evidence_source", max_length=2000)
        details = {} if details is None else dict(details)
        try:
            details_json = _canonical(details)
        except (TypeError, ValueError) as exc:
            raise DomainError("details must be JSON serializable") from exc
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM action_attempts WHERE id=:id FOR UPDATE"), {"id": aid}).first() is None:
                    raise NotFoundError("action_attempt_not_found")
                seq = conn.execute(
                    text("SELECT COALESCE(MAX(seq),0)+1 FROM action_outcomes WHERE attempt_id=:id"), {"id": aid}
                ).scalar_one()
                row = conn.execute(
                    text(
                        "INSERT INTO action_outcomes (id,attempt_id,seq,outcome_kind,evidence_source,details) "
                        "VALUES (:id,:a,:seq,:kind,:src,CAST(:details AS jsonb)) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "a": aid, "seq": seq, "kind": kind, "src": evidence_source, "details": details_json},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("outcome conflicted or attempt missing") from exc

    def action_history(self, intent_id: str) -> dict[str, Any]:
        iid = _uuid(intent_id, "intent_id")
        with self.engine.connect() as conn:
            intent = conn.execute(text("SELECT * FROM action_intents WHERE id=:id"), {"id": iid}).mappings().first()
            if intent is None:
                raise NotFoundError("action_intent_not_found")
            attempts = [dict(r) for r in conn.execute(text("SELECT * FROM action_attempts WHERE intent_id=:id ORDER BY attempt_no"), {"id": iid}).mappings().all()]
            outcomes = []
            for attempt in attempts:
                outcomes.append({str(attempt["id"]): [dict(r) for r in conn.execute(text("SELECT * FROM action_outcomes WHERE attempt_id=:id ORDER BY seq"), {"id": attempt["id"]}).mappings().all()]})
            return {"intent": dict(intent), "attempts": attempts, "outcomes_by_attempt": outcomes}

    # ---------- 预注册与运行：冻结后不改；失败运行也保留 ----------
    def freeze_study(self, subject_id: str, question: str, preregistration: Mapping[str, Any]) -> dict[str, Any]:
        subject_id = _text(subject_id, "subject_id", max_length=256)
        question = _text(question, "question", max_length=20000)
        if not isinstance(preregistration, Mapping):
            raise DomainError("preregistration must be an object")
        reg = dict(preregistration)
        digest = _digest({"subject_id": subject_id, "question": question, "preregistration": reg})
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM subjects WHERE subject_id=:s"), {"s": subject_id}).first() is None:
                    raise DomainError("subject_not_registered")
                row = conn.execute(
                    text(
                        "INSERT INTO studies (id,subject_id,question,preregistration,preregistration_sha256,frozen_at) "
                        "VALUES (:id,:s,:q,CAST(:reg AS jsonb),:digest,now()) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "s": subject_id, "q": question, "reg": _canonical(reg), "digest": digest},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("study conflicted") from exc

    def record_run(
        self,
        study_id: str,
        run_no: int,
        procedure_version: str,
        inputs: Mapping[str, Any],
        *,
        disposition: str = Disposition.COMPLETED.value,
        condition_label: str = "baseline",
        missing: Sequence[str] = (),
    ) -> dict[str, Any]:
        sid = _uuid(study_id, "study_id")
        if not isinstance(run_no, int) or isinstance(run_no, bool) or run_no < 1:
            raise DomainError("run_no must be a positive integer")
        procedure_version = _text(procedure_version, "procedure_version", max_length=256)
        condition_label = _text(condition_label, "condition_label", max_length=256)
        disposition = _enum(disposition, Disposition, "disposition")
        if not isinstance(inputs, Mapping):
            raise DomainError("inputs must be an object")
        missing_list = [_text(x, "missing", max_length=256) for x in missing]
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM studies WHERE id=:id"), {"id": sid}).first() is None:
                    raise NotFoundError("study_not_found")
                row = conn.execute(
                    text(
                        "INSERT INTO experiment_runs (id,study_id,run_no,procedure_version,condition_label,inputs,disposition,missing,completed_at) "
                        "VALUES (:id,:s,:no,:v,:cond,CAST(:inputs AS jsonb),:disp,CAST(:missing AS jsonb),CASE WHEN :disp='completed' THEN now() ELSE NULL END) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "s": sid, "no": run_no, "v": procedure_version, "cond": condition_label, "inputs": _canonical(dict(inputs)), "disp": disposition, "missing": _canonical(missing_list)},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("run already exists or study missing") from exc

    # ---------- 工坊：不覆盖旧版，发布/撤回均为追加事件 ----------
    def create_lineage(self, subject_id: str, kind: str, title: str) -> dict[str, Any]:
        subject_id = _text(subject_id, "subject_id", max_length=256)
        kind = _text(kind, "kind", max_length=128)
        title = _text(title, "title", max_length=512)
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM subjects WHERE subject_id=:s"), {"s": subject_id}).first() is None:
                    raise DomainError("subject_not_registered")
                row = conn.execute(
                    text("INSERT INTO workshop_lineages (id,subject_id,kind,title) VALUES (:id,:s,:kind,:title) RETURNING *"),
                    {"id": uuid.uuid4(), "s": subject_id, "kind": kind, "title": title},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("lineage conflicted") from exc

    def save_revision(
        self, lineage_id: str, content: Mapping[str, Any], author_subject_id: str, *, parent_revision_id: str | None = None
    ) -> dict[str, Any]:
        lid = _uuid(lineage_id, "lineage_id")
        author_subject_id = _text(author_subject_id, "author_subject_id", max_length=256)
        parent_id = _uuid(parent_revision_id, "parent_revision_id") if parent_revision_id else None
        if not isinstance(content, Mapping):
            raise DomainError("content must be an object")
        try:
            content_json = _canonical(dict(content))
        except (TypeError, ValueError) as exc:
            raise DomainError("content must be JSON serializable") from exc
        digest = hashlib.sha256(content_json.encode("utf-8")).hexdigest()
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM workshop_lineages WHERE id=:id"), {"id": lid}).first() is None:
                    raise NotFoundError("workshop_lineage_not_found")
                if conn.execute(text("SELECT 1 FROM subjects WHERE subject_id=:s"), {"s": author_subject_id}).first() is None:
                    raise DomainError("author_subject_not_registered")
                if parent_id is not None:
                    parent = conn.execute(text("SELECT lineage_id FROM workshop_revisions WHERE id=:id"), {"id": parent_id}).first()
                    if parent is None:
                        raise NotFoundError("parent_revision_not_found")
                    if parent.lineage_id != lid:
                        raise DomainError("parent_revision_from_other_lineage")
                row = conn.execute(
                    text(
                        "INSERT INTO workshop_revisions (id,lineage_id,parent_revision_id,author_subject_id,content,content_sha256) "
                        "VALUES (:id,:lid,:parent,:author,CAST(:content AS jsonb),:digest) RETURNING *"
                    ),
                    {"id": uuid.uuid4(), "lid": lid, "parent": parent_id, "author": author_subject_id, "content": content_json, "digest": digest},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("workshop revision conflicted") from exc

    def record_workshop_event(self, revision_id: str, event_kind: str, note: str) -> dict[str, Any]:
        rid = _uuid(revision_id, "revision_id")
        event_kind = _enum(event_kind, EventKind, "event_kind")
        note = _text(note, "note", max_length=4000)
        try:
            with self.engine.begin() as conn:
                if conn.execute(text("SELECT 1 FROM workshop_revisions WHERE id=:id"), {"id": rid}).first() is None:
                    raise NotFoundError("workshop_revision_not_found")
                row = conn.execute(
                    text("INSERT INTO workshop_events (id,revision_id,event_kind,note) VALUES (:id,:r,:kind,:note) RETURNING *"),
                    {"id": uuid.uuid4(), "r": rid, "kind": event_kind, "note": note},
                ).mappings().one()
                return dict(row)
        except IntegrityError as exc:
            raise ConflictError("workshop event conflicted") from exc

    def lineage_revisions(self, lineage_id: str) -> list[dict[str, Any]]:
        lid = _uuid(lineage_id, "lineage_id")
        with self.engine.connect() as conn:
            if conn.execute(text("SELECT 1 FROM workshop_lineages WHERE id=:id"), {"id": lid}).first() is None:
                raise NotFoundError("workshop_lineage_not_found")
            return [dict(r) for r in conn.execute(text("SELECT * FROM workshop_revisions WHERE lineage_id=:id ORDER BY created_at,id"), {"id": lid}).mappings().all()]
