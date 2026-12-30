"""G5 community workshop: real shared objects, editable condition drafts, comparisons, restoration and contribution attribution."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from sqlalchemy import text

from huiji_research.object_store import S3ObjectStore, canonical_json
from huiji_research.service import ResearchError, ResearchService

from science_pymc.analysis import analyze_materials


class WorkshopError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _iso(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_iso(v) for v in value]
    return value


def _clean(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return _iso(dict(row)) if row is not None else None


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def normalize_body(body: Mapping[str, Any], *, base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        raise WorkshopError("draft_body_must_be_object")
    merged: dict[str, Any] = dict(base or {})
    merged.update({str(k): copy.deepcopy(v) for k, v in body.items()})
    condition = str(merged.get("condition") or "mean_length").strip()
    if condition not in ("mean_length", "trimmed_mean_length"):
        raise WorkshopError("unsupported_draft_condition")
    merged["condition"] = condition
    merged["comparison_group"] = str(merged.get("comparison_group") or "fact")
    if merged["comparison_group"] not in ("fact",):
        raise WorkshopError("unsupported_comparison_group")
    try:
        permutations = int(merged.get("permutations", 2000))
        seed = int(merged.get("seed", 20261226))
        alpha = float(merged.get("alpha", 0.05))
    except Exception as exc:  # noqa: BLE001
        raise WorkshopError("invalid_numeric_condition") from exc
    if not (1 <= permutations <= 20000):
        raise WorkshopError("permutations_out_of_range")
    if not (0.0 < alpha <= 1.0):
        raise WorkshopError("alpha_out_of_range")
    merged["permutations"] = permutations
    merged["seed"] = seed
    merged["alpha"] = alpha
    merged["notes"] = str(merged.get("notes") or "")
    merged["condition_label"] = "均值差置换检验" if condition == "mean_length" else "去除各组最高 1% 后的均值差置换检验"
    return merged


class WorkshopService:
    def __init__(self, db_url: str, *, subject_id: str = "self:huiji", materials_path: str | Path, object_store: S3ObjectStore | None = None) -> None:
        if subject_id != "self:huiji":
            raise WorkshopError("workshop_actor_must_be_self:huiji")
        self.db_url = db_url
        self.subject_id = subject_id
        self.materials_path = Path(materials_path)
        self.research = ResearchService(db_url, subject_id=subject_id, object_store=object_store)
        self.store = self.research.store
        self.objects = object_store

    def close(self) -> None:
        self.research.close()

    @staticmethod
    def _jsonb(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def _emit(self, conn: Any, event_type: str, payload: dict[str, Any], aggregate_type: str, aggregate_id: str) -> dict[str, Any]:
        now = _now().isoformat()
        event = self.store._write_event_tx(conn, event_type=event_type, payload={"subject_id": self.subject_id, "recorded_at": now, **payload}, subject_id=self.subject_id, aggregate_type=aggregate_type, aggregate_id=aggregate_id, idempotency_key=f"g5:{event_type}:{uuid.uuid4()}")
        return {"event_type": event_type, "event_id": str(event["id"]), "seq": event["seq"]}

    def _one(self, table: str, key: str, value: str) -> dict[str, Any]:
        with self.store.engine.connect() as conn:
            row = conn.execute(text(f"SELECT * FROM {table} WHERE {key}=:v"), {"v": value}).mappings().first()
        if row is None:
            raise WorkshopError(f"not_found:{table}:{value}")
        return _clean(row)  # type: ignore[return-value]

    def materials_total(self) -> int:
        """真实 active 材料条数，供界面显示，不做任何写入。"""
        return int(self._material_records()[1]["total"])

    def _material_records(self) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        raw = self.materials_path.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
        materials = doc["materials"]
        records = [{"id": m["id"], "kind": m["kind"], "content_length": len(m["content"])} for m in materials if m.get("status") == "active" and m.get("subjectId") == self.subject_id]
        digest = _digest(records)
        summary = {"total": len(records), "experience": sum(1 for r in records if r["kind"] == "experience"), "fact": sum(1 for r in records if r["kind"] == "fact"), "interpretation": sum(1 for r in records if r["kind"] == "interpretation"), "source_sha256": hashlib.sha256(raw).hexdigest()}
        return records, summary, digest

    def create_draft(self, *, question_id: str, body: Mapping[str, Any], reason: str = "", contributor_id: str = "self:huiji", root_draft_id: str | None = None, parent_draft_id: str | None = None, branch_of: str | None = None, status: str = "draft") -> dict[str, Any]:
        if status not in ("draft", "review", "accepted", "rejected", "archived"):
            raise WorkshopError("invalid_draft_status")
        question = self.research._get("g5_questions", "question_id", question_id)
        did = "draft-" + uuid.uuid4().hex[:16]
        now = _now()
        if root_draft_id is None:
            version, root, parent, base_version = 1, did, None, 0
            normalized = normalize_body(body)
        else:
            root = root_draft_id
            if parent_draft_id:
                parent = self._one("g5_workshop_drafts", "draft_id", parent_draft_id)
                if parent["root_draft_id"] != root:
                    raise WorkshopError("parent_root_mismatch")
            else:
                parent = self._latest(root)
            if parent["research_question_id"] != question_id:
                raise WorkshopError("draft_question_mismatch")
            version, base_version = int(parent["version"]) + 1, int(parent["version"])
            normalized = normalize_body(body, base=parent["body"])
        title = str(normalized.get("title") or question["title"])
        payload = {"draft_id": did, "subject_id": self.subject_id, "research_question_id": question_id, "root_draft_id": root, "parent_draft_id": parent["draft_id"] if parent else None, "branch_of": branch_of, "base_version": base_version, "version": version, "status": status, "title": title, "description": reason, "body": normalized, "contributor_id": contributor_id, "created_at": now.isoformat(), "updated_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.workshop.draft.created", payload, "draft", did)
            conn.execute(text("""INSERT INTO g5_workshop_drafts (draft_id, subject_id, research_question_id, parent_draft_id, root_draft_id, branch_of, base_version, version, status, title, description, body, created_at, updated_at, payload)
                VALUES (:id,:s,:q,:parent,:root,:br,:bv,:v,:st,:t,:d,CAST(:b AS jsonb),:now,:now,CAST(:p AS jsonb))"""), {"id": did, "s": self.subject_id, "q": question_id, "parent": parent["draft_id"] if parent else None, "root": root, "br": branch_of, "bv": base_version, "v": version, "st": status, "t": title, "d": reason, "b": self._jsonb(normalized), "now": now, "p": self._jsonb(payload)})
            contribution = self._contribution_tx(conn, contributor_id, "draft", did, "author" if version == 1 else "version_author", reason or f"创建草稿版本 {version}")
        return {**payload, "event": event, "contribution": contribution}

    def _contribution_tx(self, conn: Any, contributor_id: str, target_type: str, target_ref: str, role: str, detail: str = "") -> dict[str, Any]:
        cid = "contrib-" + uuid.uuid4().hex[:16]
        now = _now()
        payload = {"contribution_id": cid, "subject_id": self.subject_id, "contributor_id": contributor_id, "target_type": target_type, "target_ref": target_ref, "role": role, "detail": detail, "attribution_status": "recorded", "created_at": now.isoformat()}
        self._emit(conn, "g5.workshop.contribution.recorded", payload, target_type, target_ref)
        conn.execute(text("""INSERT INTO g5_contributions (contribution_id, subject_id, contributor_id, target_type, target_ref, role, detail, attribution_status, created_at, payload)
            VALUES (:id,:s,:c,:tt,:tr,:r,:d,'recorded',:now,CAST(:p AS jsonb))"""), {"id": cid, "s": self.subject_id, "c": contributor_id, "tt": target_type, "tr": target_ref, "r": role, "d": detail, "now": now, "p": self._jsonb(payload)})
        return payload

    def _latest(self, root: str) -> dict[str, Any]:
        with self.store.engine.connect() as conn:
            row = conn.execute(text("SELECT * FROM g5_workshop_drafts WHERE root_draft_id=:r ORDER BY version DESC LIMIT 1"), {"r": root}).mappings().first()
        if row is None:
            raise WorkshopError("root_draft_not_found")
        return _clean(row)  # type: ignore[return-value]

    def edit_draft(self, draft_id: str, changes: Mapping[str, Any], *, reason: str, contributor_id: str = "self:huiji") -> dict[str, Any]:
        base = self._one("g5_workshop_drafts", "draft_id", draft_id)
        return self.create_draft(question_id=base["research_question_id"], body=changes, reason=reason, contributor_id=contributor_id, root_draft_id=base["root_draft_id"], parent_draft_id=draft_id, status="draft")

    def _analysis(self, records: list[dict[str, Any]], body: Mapping[str, Any]) -> dict[str, Any]:
        return analyze_materials(records, permutations=int(body["permutations"]), seed=int(body["seed"]), alpha=float(body["alpha"]), condition=str(body.get("condition", "mean_length")))

    def compare_drafts(self, base_draft_id: str, target_draft_id: str, *, contributor_id: str = "self:huiji", reason: str = "") -> dict[str, Any]:
        base = self._one("g5_workshop_drafts", "draft_id", base_draft_id)
        target = self._one("g5_workshop_drafts", "draft_id", target_draft_id)
        if base["research_question_id"] != target["research_question_id"]:
            raise WorkshopError("compare_question_mismatch")
        if base["root_draft_id"] != target["root_draft_id"]:
            raise WorkshopError("compare_root_mismatch")
        changed = sorted(k for k in (set(base["body"]) | set(target["body"])) if base["body"].get(k) != target["body"].get(k))
        if not changed:
            raise WorkshopError("no_conditions_changed")
        question_id = target["research_question_id"]
        preregs = self.research.list_preregistrations(question_id)
        if not preregs:
            raise WorkshopError("question_has_no_preregistration")
        experiment = self.research.create_experiment(question_id, preregs[-1]["preregistration_id"], f"共同工坊条件对照：{base['draft_id']} → {target['draft_id']}")
        records, summary, digest = self._material_records()
        cut = self.research.register_cutpoint(experiment["experiment_id"], ".local/workspace/native/materials.json", records, summary=summary)
        started = _now().isoformat()
        base_result = self._analysis(records, base["body"])
        base_finished = _now().isoformat()
        base_run = self.research.record_run(experiment["experiment_id"], mode="recompute", code_version="g5-workshop-v1", environment_ref="本地真实材料 .local/workspace/native/materials.json；隔离 PG 权威账本；标准库确定性置换分析", inputs_digest=digest, parameters={k: base["body"][k] for k in ("condition", "permutations", "seed", "alpha")}, random_seed=int(base["body"]["seed"]), outcome="succeeded", result=base_result, started_at=started, finished_at=base_finished)
        target_started = _now().isoformat()
        target_result = self._analysis(records, target["body"])
        target_finished = _now().isoformat()
        target_run = self.research.record_run(experiment["experiment_id"], mode="recompute", code_version="g5-workshop-v1", environment_ref="本地真实材料 .local/workspace/native/materials.json；隔离 PG 权威账本；标准库确定性置换分析", inputs_digest=digest, parameters={k: target["body"][k] for k in ("condition", "permutations", "seed", "alpha")}, random_seed=int(target["body"]["seed"]), outcome="succeeded", result=target_result, started_at=target_started, finished_at=target_finished)
        finding = self.research.record_finding(question_id, [base_run["run_id"], target_run["run_id"]], f"共同工坊条件对照（草案版本 {base['version']} vs {target['version']}）：改动字段 {', '.join(changed)}；均值差由 {base_result.get('observed_diff_mean')} 变为 {target_result.get('observed_diff_mean')}，单侧 p 值由 {base_result.get('p_value_one_sided')} 变为 {target_result.get('p_value_one_sided')}。", status="comparison_result", provenance_ref="workshop comparison")
        cmp_id = "cmp-" + uuid.uuid4().hex[:16]
        now = _now()
        summary_text = f"修改 {', '.join(changed)}：均值差 {base_result.get('observed_diff_mean')} → {target_result.get('observed_diff_mean')}；p {base_result.get('p_value_one_sided')} → {target_result.get('p_value_one_sided')}；分析样本 n（经验/事实）{base_result.get('groups', {}).get('experience', {}).get('n')} / {base_result.get('groups', {}).get('fact', {}).get('n')} → {target_result.get('groups', {}).get('experience', {}).get('n')} / {target_result.get('groups', {}).get('fact', {}).get('n')}（同一材料切点 digest {digest[:12]}…）"
        payload = {"comparison_id": cmp_id, "subject_id": self.subject_id, "base_draft_id": base_draft_id, "base_version": base["version"], "target_draft_id": target_draft_id, "target_version": target["version"], "changed_fields": changed, "changed_values": {k: {"base": base["body"].get(k), "target": target["body"].get(k)} for k in changed}, "summary": summary_text, "experiment_id": experiment["experiment_id"], "cutpoint_id": cut["cutpoint_id"], "cutpoint_digest": digest, "base_run_id": base_run["run_id"], "target_run_id": target_run["run_id"], "base_result": base_result, "target_result": target_result, "output_delta": {"observed_diff_mean": round(float(target_result["observed_diff_mean"]) - float(base_result["observed_diff_mean"]), 6), "p_value_one_sided": round(float(target_result["p_value_one_sided"]) - float(base_result["p_value_one_sided"]), 6)}, "finding_id": finding["finding_id"], "contributor_id": contributor_id, "reason": reason, "created_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.workshop.comparison.created", payload, "comparison", cmp_id)
            conn.execute(text("""INSERT INTO g5_workshop_comparisons (comparison_id, subject_id, base_draft_id, target_draft_id, changed_fields, summary, created_at, payload)
                VALUES (:id,:s,:b,:t,CAST(:cf AS jsonb),:sm,:now,CAST(:p AS jsonb))"""), {"id": cmp_id, "s": self.subject_id, "b": base_draft_id, "t": target_draft_id, "cf": self._jsonb(changed), "sm": summary_text, "now": now, "p": self._jsonb(payload)})
            contrib = self._contribution_tx(conn, contributor_id, "comparison", cmp_id, "comparison_author", reason or f"生成版本 {base['version']} 与 {target['version']} 的真实对照")
        return {**payload, "event": event, "contribution": contrib}

    def restore_draft(self, draft_id: str, to_version: int, *, reason: str, contributor_id: str = "self:huiji") -> dict[str, Any]:
        current = self._one("g5_workshop_drafts", "draft_id", draft_id)
        root = current["root_draft_id"]
        with self.store.engine.connect() as conn:
            target = conn.execute(text("SELECT * FROM g5_workshop_drafts WHERE root_draft_id=:r AND version=:v"), {"r": root, "v": int(to_version)}).mappings().first()
        if target is None:
            raise WorkshopError("restore_version_not_found")
        target = _clean(target)  # type: ignore[assignment]
        latest = self._latest(root)
        new_draft = self.create_draft(question_id=latest["research_question_id"], body=target["body"], reason=reason or f"恢复到版本 {to_version}", contributor_id=contributor_id, root_draft_id=root, parent_draft_id=latest["draft_id"], branch_of=latest["draft_id"], status="draft")
        rid = "rest-" + uuid.uuid4().hex[:16]
        now = _now()
        payload = {"restoration_id": rid, "subject_id": self.subject_id, "draft_id": draft_id, "root_draft_id": root, "from_version": int(latest["version"]), "to_version": int(to_version), "restored_version": int(new_draft["version"]), "restored_draft_id": new_draft["draft_id"], "reason": reason, "contributor_id": contributor_id, "created_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.workshop.draft.restored", payload, "draft", new_draft["draft_id"])
            conn.execute(text("""INSERT INTO g5_workshop_restorations (restoration_id, subject_id, draft_id, from_version, restored_version, restored_draft_id, reason, created_at, payload)
                VALUES (:id,:s,:d,:fv,:rv,:rd,:r,:now,CAST(:p AS jsonb))"""), {"id": rid, "s": self.subject_id, "d": draft_id, "fv": int(latest["version"]), "rv": int(new_draft["version"]), "rd": new_draft["draft_id"], "r": reason, "now": now, "p": self._jsonb(payload)})
            contrib = self._contribution_tx(conn, contributor_id, "restoration", rid, "restore_actor", reason or f"恢复到版本 {to_version}")
        return {**payload, "event": event, "contribution": contrib, "draft": new_draft}

    def get_state(self) -> dict[str, Any]:
        with self.store.engine.connect() as conn:
            def rows(table: str, order: str) -> list[dict[str, Any]]:
                return [dict(r) for r in (_clean(row) for row in conn.execute(text(f"SELECT * FROM {table} ORDER BY {order}")).mappings().all())]
            return {"subject_id": self.subject_id, "drafts": rows("g5_workshop_drafts", "root_draft_id, version"), "comparisons": rows("g5_workshop_comparisons", "created_at, comparison_id"), "restorations": rows("g5_workshop_restorations", "created_at, restoration_id"), "contributions": rows("g5_contributions", "created_at, contribution_id")}

    def store_draft_artifact(self, draft_id: str, data: bytes, *, filename: str | None = None) -> dict[str, Any]:
        """Store an immutable draft original/export in versioned object storage and record its pointer in the draft payload."""
        if self.objects is None:
            raise WorkshopError("object_store_not_configured")
        draft = self._one("g5_workshop_drafts", "draft_id", draft_id)
        key = f"workshop/drafts/{draft_id}/original{Path(filename).suffix if filename else '.json'}"
        stored = self.objects.put_bytes(key, data, content_type="application/octet-stream")
        # Drafts are mutable; record artifact pointer through a fresh event rather than editing immutable body history.
        self.store.write_event("g5.workshop.artifact.stored", {"subject_id": self.subject_id, "draft_id": draft_id, "artifact": stored}, aggregate_type="draft", aggregate_id=draft_id)
        return stored
