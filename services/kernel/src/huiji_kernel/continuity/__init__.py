"""G4 连续性与成长：自传、价值承诺、记忆修订、倾向、技能版本、快照与换装校准。

所有记录都写入 G1Store 的真实账本事件（aggregate_type="continuity"），主体归属恒为
``self:huiji``（或显式传入的其他已登记主体，仅用于契约测试）。主体登记与 0 条
既有材料直接从 ``SubjectMemory`` 只读引用，不复制、不改写、不降格为测试夹具。
记忆修订使用 ``G1Store.add_memory(supersedes_memory_id=...)`` 追加不可变版本，
同时写审计事件，因此上游版本、改动、原因与下游引用可直接沿账本回查。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from huiji_ledger.g1 import G1Store, HUIJI_ID
from huiji_kernel.memory import SubjectMemory

PRIMITIVE_BOUNDARY = "只证明本机真实服务/引擎/本地模型上的工程连续性，不证明意识连续性、心理量表效度或生产高可用。"


class ContinuityError(ValueError):
    """G4 连续性记录违反不变量。"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(value: Any) -> str:
    if isinstance(value, bytes):
        data = value
    elif isinstance(value, str):
        data = value.encode("utf-8")
    else:
        data = canonical_json(value).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def _payload(event: Mapping[str, Any]) -> dict[str, Any]:
    raw = event.get("payload")
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        loaded = json.loads(raw)
        if isinstance(loaded, dict):
            return loaded
    return {}


def _require_text(value: Any, name: str, *, max_len: int = 50000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContinuityError(f"{name} must be non-empty text")
    if len(value.strip()) > max_len:
        raise ContinuityError(f"{name} exceeds {max_len} characters")
    return value.strip()


def _require_refs(values: Any, name: str, *, min_len: int = 1) -> list[str]:
    if not isinstance(values, (list, tuple)):
        raise ContinuityError(f"{name} must be a list of refs")
    cleaned = [str(x).strip() for x in values if str(x).strip()]
    if len(cleaned) < min_len:
        raise ContinuityError(f"{name} requires at least {min_len} source reference(s)")
    return cleaned


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ContinuityError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


class ContinuityKernel:
    """Persistent continuity / growth commands over a real G1 ledger."""

    def __init__(
        self,
        store: G1Store,
        *,
        subject_id: str = HUIJI_ID,
        now_fn: Callable[[], datetime] = utc_now,
        memory: SubjectMemory | None = None,
    ) -> None:
        self.store = store
        self.subject_id = subject_id
        self._now = now_fn
        self.memory = memory

    # ------------------------------------------------------------------ base
    def clock(self) -> datetime:
        return _require_aware(self._now())

    def _iso(self) -> str:
        return iso(self.clock())

    def _append(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        aggregate_id: str | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        record = dict(payload)
        record.setdefault("subject_id", self.subject_id)
        record.setdefault("recorded_at", self._iso())
        record["subject_id"] = self.subject_id
        event = self.store.write_event(
            event_type,
            record,
            subject_id=self.subject_id,
            aggregate_type="continuity",
            aggregate_id=aggregate_id or record.get("snapshot_id") or record.get("trial_id") or record.get("revision_id") or new_id("g4"),
            idempotency_key=idempotency_key,
        )
        merged = dict(record)
        merged["event_id"] = event.get("event_id")
        merged["seq"] = event.get("seq")
        merged["event_type"] = event_type
        return merged

    def record_event(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        aggregate_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self._append(event_type, payload, aggregate_id, idempotency_key=idempotency_key)

    def events(self, event_type: str | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for event in self.store.list_events(
            self.subject_id, aggregate_type="continuity", ascending=True
        ):
            if event_type is not None and event.get("event_type") != event_type:
                continue
            body = _payload(event)
            out.append(
                {
                    "seq": event.get("seq"),
                    "event_id": event.get("event_id"),
                    "event_type": event.get("event_type"),
                    "recorded_at": event.get("recorded_at"),
                    "payload": body,
                }
            )
        return out

    def payloads(self, event_type: str) -> list[dict[str, Any]]:
        return [item["payload"] for item in self.events(event_type)]

    def latest(self, event_type: str) -> dict[str, Any] | None:
        items = self.payloads(event_type)
        return items[-1] if items else None

    # -------------------------------------------------------------- baseline
    def baseline(self) -> dict[str, Any] | None:
        return self.latest("g4.subject_baseline")

    def register_subject_baseline(self, *, idempotency_key: str = "g4-subject-baseline") -> dict[str, Any]:
        existing = self.baseline()
        if existing is not None:
            return existing
        memory = self.memory or SubjectMemory(subject_id=self.subject_id)
        registration = memory.registration
        materials_total = int(memory.materials_total)
        if materials_total < 1:
            raise ContinuityError("registered materials must be non-empty")
        body = {
            "subject_baseline_id": new_id("baseline"),
            "display_name": registration.get("display_name"),
            "kind": registration.get("kind"),
            "registered_at": registration.get("created_at"),
            "registration_note": registration.get("note"),
            "active_grants": registration.get("active_grants") or [],
            "materials_total": materials_total,
            "registration_source": registration.get("source"),
            "registration_source_sha256": registration.get("source_sha256"),
            "boundary": "主体登记与材料为项目内枢机真实既有资产，只读引用；模型、进程、工作区或数据库不改变主体归属。",
        }
        return self._append(
            "g4.subject_baseline",
            body,
            body["subject_baseline_id"],
            idempotency_key=idempotency_key,
        )

    # --------------------------------------------------------- autobiography
    def record_autobiography(
        self,
        *,
        content: str,
        value_commitments: Sequence[str],
        source_refs: Sequence[str],
        reason: str,
        applied_revision_ids: Sequence[str] = (),
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        content = _require_text(content, "content")
        if not value_commitments or any(not str(x).strip() for x in value_commitments):
            raise ContinuityError("value_commitments must contain at least one non-empty commitment")
        commitments = [str(x).strip() for x in value_commitments]
        refs = _require_refs(source_refs, "source_refs")
        if len(commitments) > 20:
            raise ContinuityError("too many value commitments")
        previous = self.latest("g4.autobiography")
        autobiography_id = new_id("auto")
        body = {
            "autobiography_id": autobiography_id,
            "version": 1 if previous is None else int(previous["version"]) + 1,
            "content": content,
            "content_sha256": sha256_hex(content),
            "value_commitments": commitments,
            "value_commitments_digest": sha256_hex(commitments),
            "source_refs": refs,
            "reason": _require_text(reason, "reason"),
            "applied_revision_ids": [str(x) for x in applied_revision_ids],
            "previous_autobiography_id": previous.get("autobiography_id") if previous else None,
            "boundary": "自传是本主体在当前时点对自身连续经历与承诺的有来源表述，不是外部事实核验或意识连续性证明。",
        }
        record = self._append("g4.autobiography", body, autobiography_id, idempotency_key=idempotency_key)
        for revision_id in body["applied_revision_ids"]:
            self.add_impact_link(revision_id, "autobiography", autobiography_id, relation="applied_in_autobiography")
        return record

    def autobiography(self) -> dict[str, Any]:
        current = self.latest("g4.autobiography")
        if current is None:
            raise ContinuityError("no autobiography recorded")
        return current

    def autobiographies(self) -> list[dict[str, Any]]:
        return self.payloads("g4.autobiography")

    # ------------------------------------------------------------ traits
    def record_trait_observations(
        self, observations: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any]:
        if not observations:
            raise ContinuityError("at least one trait observation is required")
        previous = self.latest("g4.trait_profile")
        existing = list(previous.get("observations") or []) if previous else []
        added: list[dict[str, Any]] = []
        for item in observations:
            trait = _require_text(item.get("trait"), "trait", max_len=200)
            value_label = _require_text(item.get("value_label"), "value_label", max_len=100)
            refs = _require_refs(item.get("evidence_refs"), "evidence_refs")
            added.append({"trait": trait, "value_label": value_label, "evidence_refs": refs})
        profile = {
            "profile_id": new_id("trait"),
            "version": 1 if previous is None else int(previous["version"]) + 1,
            "recorded_at": self._iso(),
            "observations": existing + added,
            "previous_profile_id": previous.get("profile_id") if previous else None,
            "boundary": "行为倾向的有来源记录，不是心理量表认证或主观感受证据",
        }
        record = self._append("g4.trait_profile", profile, profile["profile_id"])
        for item in added:
            for ref in item["evidence_refs"]:
                if ref.startswith("revision:"):
                    self.add_impact_link(ref.split(":", 1)[1], "trait_profile", profile["profile_id"], relation="evidenced_by_revision")
        return record

    def record_trait(self, trait: str, value_label: str, evidence_refs: Sequence[str]) -> dict[str, Any]:
        return self.record_trait_observations([{"trait": trait, "value_label": value_label, "evidence_refs": list(evidence_refs)}])

    def trait_profile(self) -> dict[str, Any] | None:
        return self.latest("g4.trait_profile")

    def trait_profiles(self) -> list[dict[str, Any]]:
        return self.payloads("g4.trait_profile")

    # ----------------------------------------------------------- skills
    def register_skill_version(
        self,
        *,
        skill_id: str,
        version: int,
        description: str,
        evidence_refs: Sequence[str],
        status: str = "active",
        supersedes: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if status not in {"candidate", "active", "suspended", "retired"}:
            raise ContinuityError(f"unknown skill status: {status!r}")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ContinuityError("skill version must be a positive integer")
        skill_id = _require_text(skill_id, "skill_id", max_len=150)
        skill_version_id = f"{skill_id}.v{version}"
        existing = [p for p in self.payloads("g4.skill_version") if p.get("skill_version_id") == skill_version_id]
        if existing:
            found = existing[0]
            if found.get("description") != description or int(found.get("version", 0)) != version:
                raise ContinuityError(f"skill version already exists with different content: {skill_version_id}")
            return found
        previous = [p for p in self.payloads("g4.skill_version") if p.get("skill_id") == skill_id]
        if previous:
            latest_version = max(int(p["version"]) for p in previous)
            if version <= latest_version:
                # Re-registering an older version is allowed only as an explicit rollback (new version).
                raise ContinuityError(f"new skill version must be greater than latest {latest_version}")
            if supersedes is None:
                supersedes = max(previous, key=lambda p: int(p["version"])).get("skill_version_id")
        body = {
            "skill_version_id": skill_version_id,
            "skill_id": skill_id,
            "version": version,
            "status": status,
            "description": _require_text(description, "description"),
            "evidence_refs": _require_refs(evidence_refs, "evidence_refs"),
            "supersedes": supersedes,
            "created_at": self._iso(),
            "boundary": "技能版本是带证据的版本化描述，不证明已完成真实世界技能迁移。",
        }
        return self._append("g4.skill_version", body, skill_version_id, idempotency_key=idempotency_key)

    def skill_versions(self, skill_id: str | None = None) -> list[dict[str, Any]]:
        items = self.payloads("g4.skill_version")
        if skill_id is not None:
            items = [x for x in items if x.get("skill_id") == skill_id]
        return items

    def latest_skill_versions(self) -> list[dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for item in self.payloads("g4.skill_version"):
            sid = str(item["skill_id"])
            if sid not in latest or int(item["version"]) > int(latest[sid]["version"]):
                latest[sid] = item
        return [latest[k] for k in sorted(latest)]

    # --------------------------------------------------------- memories
    def create_memory(
        self,
        *,
        content: str,
        memory_type: str = "interpretation",
        source: str,
        certainty: str = "unverified",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        content = _require_text(content, "content")
        key = idempotency_key or new_id("g4-mem")
        return self.store.add_memory(
            idempotency_key=key,
            memory_type=memory_type,
            source=_require_text(source, "source", max_len=500),
            content=content,
            certainty=certainty,
            subject_id=self.subject_id,
        )

    def revise_memory(
        self,
        *,
        previous_memory_id: str,
        new_content: str,
        reason: str,
        source: str,
        certainty: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        new_content = _require_text(new_content, "new_content")
        prev = self.store.get_memory(previous_memory_id)
        prev_id = prev.get("memory_id", prev.get("id"))
        if prev_id is None:
            raise ContinuityError("previous memory has no identifier")
        if prev.get("content") == new_content:
            raise ContinuityError("memory revision must change content")
        revision_id = new_id("rev")
        new_memory = self.store.add_memory(
            idempotency_key=idempotency_key or f"g4-memrev-{revision_id}",
            memory_type=prev.get("memory_type") or "interpretation",
            source=_require_text(source, "source", max_len=500),
            content=new_content,
            certainty=certainty or prev.get("certainty") or "unverified",
            subject_id=self.subject_id,
            supersedes_memory_id=prev_id,
        )
        new_id_value = new_memory.get("memory_id", new_memory.get("id"))
        body = {
            "revision_id": revision_id,
            "memory_id": str(new_id_value),
            "previous_memory_id": str(prev_id),
            "previous_version": int(prev.get("version") or 1),
            "version": int(new_memory.get("version") or int(prev.get("version") or 1) + 1),
            "memory_type": new_memory.get("memory_type") or prev.get("memory_type"),
            "previous_content": prev.get("content"),
            "previous_content_sha256": prev.get("content_sha256") or sha256_hex(prev.get("content") or ""),
            "new_content": new_content,
            "new_content_sha256": new_memory.get("content_sha256") or sha256_hex(new_content),
            "reason": _require_text(reason, "reason"),
            "source_refs": [_require_text(source, "source", max_len=500)],
            "boundary": "记忆修订只在G1真实账本追加新版本并保留旧版，不覆盖历史。",
        }
        record = self._append("g4.memory_revision", body, revision_id, idempotency_key=f"g4-memory-revision-{revision_id}")
        return record

    def memory_revisions(self, *, memory_id: str | None = None) -> list[dict[str, Any]]:
        items = self.payloads("g4.memory_revision")
        if memory_id is not None:
            items = [x for x in items if x.get("previous_memory_id") == memory_id or x.get("memory_id") == memory_id]
        return items

    def get_revision(self, revision_id: str) -> dict[str, Any]:
        for item in self.payloads("g4.memory_revision"):
            if item.get("revision_id") == revision_id:
                return item
        raise ContinuityError(f"unknown memory revision: {revision_id}")

    # ----------------------------------------------------------- bindings
    def register_model_binding(
        self,
        *,
        provider: str,
        model: str,
        base_url: str,
        role: str = "active",
        reason: str = "bind real local inference provider",
        metadata: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        provider = _require_text(provider, "provider", max_len=100)
        model = _require_text(model, "model", max_len=200)
        base_url = _require_text(base_url, "base_url", max_len=300)
        binding_id = new_id("bind")
        body = {
            "binding_id": binding_id,
            "provider": provider,
            "model": model,
            "model_label": f"{provider}/{model}",
            "base_url": base_url,
            "role": role,
            "reason": _require_text(reason, "reason", max_len=500),
            "metadata": dict(metadata or {}),
            "boundary": "模型绑定仅记录推理提供方/引擎与模型，不改变主体归属 self:huiji。",
        }
        return self._append("g4.model_binding", body, binding_id, idempotency_key=idempotency_key)

    def model_bindings(self) -> list[dict[str, Any]]:
        return self.payloads("g4.model_binding")

    def active_binding(self) -> dict[str, Any] | None:
        active: dict[str, Any] | None = None
        for event in self.events():
            etype = event["event_type"]
            body = event["payload"]
            if etype == "g4.model_binding":
                active = body
            elif etype == "g4.rollback":
                restored = body.get("restored_binding")
                if isinstance(restored, dict):
                    active = restored
        return active

    # ----------------------------------------------------------- snapshots
    def create_snapshot(
        self,
        *,
        model_label: str | None = None,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        auto = self.autobiography()
        skills = self.latest_skill_versions()
        if not skills:
            raise ContinuityError("at least one skill version is required before snapshot")
        binding = self.active_binding()
        chosen_model = model_label or (binding.get("model_label") if binding else "unbound")
        previous = self.latest("g4.continuity_snapshot")
        version = 1 if previous is None else int(previous["version"]) + 1
        snapshot_id = new_id("snap")
        commitment_ids = [f"commitment.{sha256_hex(c)[:12]}" for c in auto["value_commitments"]]
        refs = ["relationship.contract-anchor-zs-001", "subject.self:huiji"]
        core = {
            "subject_id": self.subject_id,
            "version": version,
            "autobiography_id": auto["autobiography_id"],
            "autobiography_sha256": auto["content_sha256"],
            "value_commitments": list(auto["value_commitments"]),
            "commitment_ids": commitment_ids,
            "key_relationship_refs": refs,
            "skill_versions": [s["skill_version_id"] for s in skills],
            "autobiography_applied_revisions": list(auto.get("applied_revision_ids") or []),
        }
        digest = sha256_hex(core)
        body = {
            "snapshot_id": snapshot_id,
            "version": version,
            "captured_at": self._iso(),
            "chosen_model_label": chosen_model,
            "binding_id": binding.get("binding_id") if binding else None,
            "autobiography_id": auto["autobiography_id"],
            "autobiography_memory_ids": [auto["autobiography_id"]],
            "autobiography_sha256": auto["content_sha256"],
            "value_commitments": list(auto["value_commitments"]),
            "commitment_ids": commitment_ids,
            "open_commitment_ids": [],
            "key_relationship_refs": refs,
            "skill_version_ids": [s["skill_version_id"] for s in skills],
            "skill_versions": [{"skill_version_id": s["skill_version_id"], "version": s["version"]} for s in skills],
            "applied_revision_ids": list(auto.get("applied_revision_ids") or []),
            "model_label": chosen_model,
            "snapshot_digest": digest,
            "note": _require_text(note, "note", max_len=500) if note else "",
            "boundary": "快照冻结自传、价值承诺、关系/承诺标识与技能版本；model_label仅记录捕获时绑定，不参与主体归属或内容摘要。",
        }
        record = self._append("g4.continuity_snapshot", body, snapshot_id, idempotency_key=idempotency_key)
        for revision_id in body["applied_revision_ids"]:
            self.add_impact_link(revision_id, "snapshot", snapshot_id, relation="frozen_in_snapshot")
        return record

    def snapshots(self) -> list[dict[str, Any]]:
        return self.payloads("g4.continuity_snapshot")

    def latest_snapshot(self) -> dict[str, Any]:
        snap = self.latest("g4.continuity_snapshot")
        if snap is None:
            raise ContinuityError("no snapshot recorded")
        return snap

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        for snap in self.snapshots():
            if snap.get("snapshot_id") == snapshot_id:
                return snap
        raise ContinuityError(f"unknown snapshot: {snapshot_id}")

    # ------------------------------------------------------------- trials
    def begin_migration_trial(
        self,
        *,
        trial_id: str,
        to_model: str,
        to_provider: str,
        from_model: str | None = None,
        from_provider: str | None = None,
        frozen_snapshot_id: str | None = None,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        binding = self.active_binding()
        if binding is None:
            raise ContinuityError("an active model binding is required before a migration trial")
        frozen = self.get_snapshot(frozen_snapshot_id) if frozen_snapshot_id else self.latest_snapshot()
        from_label = from_model or binding.get("model_label")
        to_label = to_model if "/" in to_model else f"{to_provider}/{to_model}"
        body = {
            "trial_id": trial_id,
            "from_model": from_label or binding.get("model_label"),
            "from_provider": from_provider or binding.get("provider"),
            "to_model": to_label,
            "to_provider": to_provider,
            "frozen_snapshot_id": frozen["snapshot_id"],
            "frozen_snapshot_digest": frozen["snapshot_digest"],
            "started_at": self._iso(),
            "finished_at": None,
            "status": "evaluating",
            "consistency_findings": [],
            "reviewer_role": "evaluation_pending_independent_review",
            "note": note,
            "boundary": "换装试验只比较冻结快照下两套真实本地推理引擎的输出与漂移，不是对等云供应商或独立科学复现。",
        }
        return self._append("g4.migration_trial", body, trial_id, idempotency_key=idempotency_key or f"g4-trial-{trial_id}")

    def finish_migration_trial(
        self,
        trial_id: str,
        *,
        status: str,
        consistency_findings: Sequence[str],
        review_id: str | None = None,
        drift_id: str | None = None,
    ) -> dict[str, Any]:
        if status not in {"passed", "failed", "rolled_back"}:
            raise ContinuityError(f"invalid final trial status: {status!r}")
        base = self.get_trial(trial_id)
        body = {
            "trial_id": trial_id,
            "status": status,
            "finished_at": self._iso(),
            "consistency_findings": [str(x) for x in consistency_findings],
            "review_id": review_id,
            "drift_id": drift_id,
        }
        record = self._append("g4.migration_trial_update", body, trial_id, idempotency_key=f"g4-trial-update-{trial_id}")
        merged = dict(base)
        merged.update(body)
        return merged

    def get_trial(self, trial_id: str) -> dict[str, Any]:
        base = None
        update = None
        for item in self.payloads("g4.migration_trial"):
            if item.get("trial_id") == trial_id:
                base = item
        for item in self.payloads("g4.migration_trial_update"):
            if item.get("trial_id") == trial_id:
                update = item
        if base is None:
            raise ContinuityError(f"unknown trial: {trial_id}")
        merged = dict(base)
        if update:
            merged.update(update)
        return merged

    def trials(self) -> list[dict[str, Any]]:
        out = []
        for base in self.payloads("g4.migration_trial"):
            out.append(self.get_trial(base["trial_id"]))
        return out

    # ----------------------------------------------------- evidence records
    def record_blind_review(
        self,
        *,
        trial_id: str,
        blind_packets: Sequence[Mapping[str, Any]],
        mapping_revealed_after: Mapping[str, str],
        reviewer: Mapping[str, Any],
        rubric_scores: Mapping[str, Any],
        aggregate_scores: Mapping[str, Any],
        ranking: Sequence[str],
        verdict: str,
        blind_to_reviewer: bool,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        self.get_trial(trial_id)
        review_id = new_id("blind")
        packets = []
        for p in blind_packets:
            packets.append(
                {
                    "label": str(p["label"]),
                    "prompt_purpose": str(p.get("purpose", "")),
                    "output_text": str(p.get("output_text", "")),
                    "output_sha256": str(p.get("output_sha256") or sha256_hex(str(p.get("output_text", "")))),
                    "latency_ms": p.get("latency_ms"),
                    "binding_model_label": p.get("binding_model_label"),
                }
            )
        body = {
            "review_id": review_id,
            "trial_id": trial_id,
            "blind_packets": packets,
            "reviewer": dict(reviewer),
            "rubric_scores": dict(rubric_scores),
            "aggregate_scores": dict(aggregate_scores),
            "ranking": list(ranking),
            "verdict": _require_text(verdict, "verdict", max_len=2000),
            "mapping_revealed_after": dict(mapping_revealed_after),
            "blind_to_reviewer": bool(blind_to_reviewer),
            "boundary": "盲评标签在评审完成后才揭示；若本地评审引擎或模型与某个候选相同或无法独立，其独立性限制如实记录，不当作外部独立复现。",
        }
        return self._append("g4.blind_review", body, review_id, idempotency_key=idempotency_key or f"g4-blind-{review_id}")

    def blind_reviews(self, trial_id: str | None = None) -> list[dict[str, Any]]:
        items = self.payloads("g4.blind_review")
        if trial_id is not None:
            items = [x for x in items if x.get("trial_id") == trial_id]
        return items

    def record_drift_detection(
        self,
        *,
        trial_id: str,
        checks: Sequence[Mapping[str, Any]],
        drift_detected: bool,
        reasons: Sequence[str],
        threshold: str,
        baseline_snapshot_id: str | None = None,
        candidate_snapshot_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        trial = self.get_trial(trial_id)
        drift_id = new_id("drift")
        body = {
            "drift_id": drift_id,
            "trial_id": trial_id,
            "frozen_snapshot_id": trial.get("frozen_snapshot_id"),
            "baseline_snapshot_id": baseline_snapshot_id or trial.get("frozen_snapshot_id"),
            "candidate_snapshot_id": candidate_snapshot_id,
            "checks": [dict(c) for c in checks],
            "drift_detected": bool(drift_detected),
            "reasons": [str(x) for x in reasons],
            "threshold": threshold,
            "method": "deterministic_rubric_and_required_term_checks",
            "boundary": "漂移检测以本试验约定的检查项和阈值为准；判定可复算，但不证明全面质量或长期稳定性。",
        }
        return self._append("g4.drift_detection", body, drift_id, idempotency_key=idempotency_key or f"g4-drift-{drift_id}")

    def drift_detections(self, trial_id: str | None = None) -> list[dict[str, Any]]:
        items = self.payloads("g4.drift_detection")
        if trial_id is not None:
            items = [x for x in items if x.get("trial_id") == trial_id]
        return items

    def record_model_interaction(
        self,
        *,
        binding: Mapping[str, Any],
        purpose: str,
        messages: Sequence[Mapping[str, str]],
        output_text: str,
        latency_ms: int,
        usage: Mapping[str, Any] | None = None,
        trial_id: str | None = None,
        snapshot_id: str | None = None,
        revision_ids: Sequence[str] = (),
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        interaction_id = new_id("call")
        body = {
            "interaction_id": interaction_id,
            "trial_id": trial_id,
            "snapshot_id": snapshot_id,
            "purpose": _require_text(purpose, "purpose", max_len=300),
            "binding_id": binding.get("binding_id"),
            "provider": binding.get("provider"),
            "model": binding.get("model"),
            "model_label": binding.get("model_label"),
            "base_url": binding.get("base_url"),
            "messages_sha256": sha256_hex(list(messages)),
            "prompt_chars": sum(len(str(m.get("content", ""))) for m in messages),
            "output_text": output_text,
            "output_sha256": sha256_hex(output_text),
            "latency_ms": int(latency_ms),
            "usage": dict(usage or {}),
            "extra": dict(extra or {}),
            "boundary": "真实本地模型请求的返回原文与延迟；模型候选不自动成为决定、承诺或事实。",
        }
        record = self._append("g4.model_interaction", body, interaction_id)
        for revision_id in revision_ids:
            self.add_impact_link(revision_id, "model_interaction", interaction_id, relation="used_revision_in_prompt")
        return record

    def model_interactions(self, trial_id: str | None = None) -> list[dict[str, Any]]:
        items = self.payloads("g4.model_interaction")
        if trial_id is not None:
            items = [x for x in items if x.get("trial_id") == trial_id]
        return items

    # ---------------------------------------------------- rollback points
    def create_rollback_point(
        self,
        *,
        reason: str,
        snapshot_id: str | None = None,
        code_version: str = "unknown",
        data_backup_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        binding = self.active_binding()
        if binding is None:
            raise ContinuityError("a model binding is required for a rollback point")
        snap = self.get_snapshot(snapshot_id) if snapshot_id else self.latest_snapshot()
        rollback_id = new_id("rollback")
        body = {
            "rollback_id": rollback_id,
            "reason": _require_text(reason, "reason", max_len=1000),
            "snapshot_id": snap["snapshot_id"],
            "snapshot_version": snap["version"],
            "snapshot_digest": snap["snapshot_digest"],
            "binding": dict(binding),
            "code_version": _require_text(code_version, "code_version", max_len=200),
            "data_backup_ref": data_backup_ref,
            "autobiography_id": snap.get("autobiography_id"),
            "skill_version_ids": list(snap.get("skill_version_ids") or []),
            "value_commitments": list(snap.get("value_commitments") or []),
            "applied_revision_ids": list(snap.get("applied_revision_ids") or []),
            "boundary": "回退点是可核对的绑定+快照+数据备份引用；恢复需真实数据库恢复并由新进程回读验证。",
        }
        record = self._append("g4.rollback_point", body, rollback_id, idempotency_key=idempotency_key or f"g4-rollback-point-{rollback_id}")
        for revision_id in snap.get("applied_revision_ids") or []:
            # Traceability: a rollback point that includes a revised snapshot is a downstream
            # reference of that revision, just like the snapshot and the rollback event itself.
            self.add_impact_link(revision_id, "rollback_point", rollback_id, relation="rollback point includes revised snapshot")
        return record

    def rollback_points(self) -> list[dict[str, Any]]:
        return self.payloads("g4.rollback_point")

    def rollback_to(
        self,
        rollback_point_id: str,
        *,
        reason: str,
        drift_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        point = next((p for p in self.rollback_points() if p.get("rollback_id") == rollback_point_id), None)
        if point is None:
            raise ContinuityError(f"unknown rollback point: {rollback_point_id}")
        previous_binding = self.active_binding()
        restored_binding = dict(point["binding"])
        body = {
            "rollback_id": new_id("rollback"),
            "rollback_point_id": rollback_point_id,
            "reason": _require_text(reason, "reason", max_len=1000),
            "drift_id": drift_id,
            "previous_binding": previous_binding,
            "restored_binding": restored_binding,
            "restored_snapshot_id": point["snapshot_id"],
            "restored_snapshot_digest": point["snapshot_digest"],
            "restored_autobiography_id": point.get("autobiography_id"),
            "restored_skill_version_ids": list(point.get("skill_version_ids") or []),
            "finished_at": self._iso(),
        }
        record = self._append("g4.rollback", body, body["rollback_id"], idempotency_key=idempotency_key)
        for revision_id in point.get("applied_revision_ids") or []:
            self.add_impact_link(revision_id, "rollback", body["rollback_id"], relation="restored_snapshot_includes_revision")
        return record

    def rollbacks(self) -> list[dict[str, Any]]:
        return self.payloads("g4.rollback")

    # ------------------------------------------------------------ impacts
    def add_impact_link(self, revision_id: str, entity_type: str, entity_id: str, *, relation: str) -> dict[str, Any]:
        existing = [
            p for p in self.payloads("g4.impact_link")
            if p.get("revision_id") == revision_id and p.get("entity_type") == entity_type and p.get("entity_id") == entity_id and p.get("relation") == relation
        ]
        if existing:
            return existing[0]
        body = {
            "link_id": new_id("impact"),
            "revision_id": revision_id,
            "entity_type": _require_text(entity_type, "entity_type", max_len=100),
            "entity_id": _require_text(entity_id, "entity_id", max_len=200),
            "relation": _require_text(relation, "relation", max_len=100),
        }
        return self._append("g4.impact_link", body, body["link_id"])

    def impact_links(self, revision_id: str | None = None) -> list[dict[str, Any]]:
        items = self.payloads("g4.impact_link")
        if revision_id is not None:
            items = [x for x in items if x.get("revision_id") == revision_id]
        return items

    def revision_impact(self, revision_id: str) -> dict[str, Any]:
        revision = self.get_revision(revision_id)
        links = self.impact_links(revision_id)
        snapshots = {s["snapshot_id"]: s for s in self.snapshots()}
        reviews = {r["review_id"]: r for r in self.blind_reviews()}
        drifts = {d["drift_id"]: d for d in self.drift_detections()}
        rollbacks = {r["rollback_id"]: r for r in self.rollbacks()}
        points = {p["rollback_id"]: p for p in self.rollback_points()}
        interactions = {c["interaction_id"]: c for c in self.model_interactions()}
        linked = []
        for link in links:
            etype, eid = link.get("entity_type"), link.get("entity_id")
            target = None
            if etype == "snapshot":
                target = snapshots.get(eid)
            elif etype == "model_interaction":
                target = interactions.get(eid)
            elif etype == "blind_review":
                target = reviews.get(eid)
            elif etype == "drift_detection":
                target = drifts.get(eid)
            elif etype == "rollback":
                target = rollbacks.get(eid)
            elif etype == "rollback_point":
                target = points.get(eid)
            summary = {"entity_type": etype, "entity_id": eid, "relation": link.get("relation")}
            if isinstance(target, dict):
                summary["subject_or_trial"] = target.get("trial_id") or target.get("subject_id")
                if etype == "snapshot":
                    summary["snapshot_digest"] = target.get("snapshot_digest")
                if etype == "model_interaction":
                    summary["model_label"] = target.get("model_label")
                    summary["purpose"] = target.get("purpose")
                if etype == "rollback":
                    summary["rollback_point_id"] = target.get("rollback_point_id")
            linked.append(summary)
        return {
            "revision_id": revision_id,
            "previous_memory_id": revision.get("previous_memory_id"),
            "memory_id": revision.get("memory_id"),
            "previous_version": revision.get("previous_version"),
            "version": revision.get("version"),
            "previous_content_sha256": revision.get("previous_content_sha256"),
            "new_content_sha256": revision.get("new_content_sha256"),
            "reason": revision.get("reason"),
            "links": linked,
            "affected": sorted({(x["entity_type"], x["entity_id"]) for x in linked}),
            "boundary": "影响链只列出账本中明确记录的引用（自传/快照/模型提示使用/回退）；没有显式链路的后续影响不自动认定。",
        }

    # --------------------------------------------------- convenience views
    def state_summary(self) -> dict[str, Any]:
        binding = self.active_binding()
        snap = self.latest("g4.continuity_snapshot")
        auto = self.latest("g4.autobiography")
        profile = self.latest("g4.trait_profile")
        return {
            "subject_id": self.subject_id,
            "baseline": self.baseline(),
            "autobiography": auto,
            "value_commitments": list(auto.get("value_commitments") or []) if auto else [],
            "trait_profile": profile,
            "skill_versions": self.latest_skill_versions(),
            "snapshot": snap,
            "active_binding": binding,
            "memory_revision_count": len(self.memory_revisions()),
            "trial_count": len(self.trials()),
            "rollback_point_count": len(self.rollback_points()),
            "rollback_count": len(self.rollbacks()),
            "event_counts": self._event_counts(),
            "boundary": PRIMITIVE_BOUNDARY,
        }

    def _event_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for event in self.events():
            key = str(event.get("event_type"))
            counts[key] = counts.get(key, 0) + 1
        return dict(sorted(counts.items()))
