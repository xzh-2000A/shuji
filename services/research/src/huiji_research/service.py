"""G5 research ledger service: questions, preregistration versions, deviations, counterexamples, cut points, runs, findings and reproduction packs."""
from __future__ import annotations

import hashlib
import io
import json
import os
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from sqlalchemy import text

from huiji_ledger.g1 import G1Store

from .object_store import ObjectStoreError, S3ObjectStore, canonical_json


class ResearchError(Exception):
    pass


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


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


def _new(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def _clean_row(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return _iso(dict(row)) if row is not None else None


def _digest(value: Any) -> str:
    return sha256_text(canonical_json(value))


class ResearchService:
    def __init__(
        self,
        db_url: str,
        *,
        subject_id: str = "self:huiji",
        object_store: S3ObjectStore | None = None,
        mlflow_uri: str | None = None,
    ) -> None:
        if subject_id != "self:huiji":
            raise ResearchError("G5 research records are attributed to self:huiji")
        self.db_url = db_url
        self.subject_id = subject_id
        self.store = G1Store(db_url)
        self.store.bootstrap_huiji()
        self.objects = object_store
        # MLflow 仅为派生实验追踪；未显式传参时回退环境变量 MLFLOW_TRACKING_URI，
        # 留空则 ScienceTracker 明确 skipped，不冒充已上报。
        self.mlflow_uri = (mlflow_uri if mlflow_uri is not None else os.environ.get("MLFLOW_TRACKING_URI", "")).rstrip("/")

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------ helpers
    def _get(self, table: str, key: str, value: str, *, not_found: str = "record_not_found") -> dict[str, Any]:
        with self.store.engine.connect() as conn:
            row = conn.execute(text(f"SELECT * FROM {table} WHERE {key} = :v"), {"v": value}).mappings().first()
        if row is None:
            raise ResearchError(not_found)
        return _clean_row(row)  # type: ignore[return-value]

    def _emit(self, conn: Any, event_type: str, payload: dict[str, Any], *, aggregate_type: str, aggregate_id: str, idempotency_key: str | None = None) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        body = {"subject_id": self.subject_id, "recorded_at": now, **payload}
        event = self.store._write_event_tx(
            conn, event_type=event_type, payload=body, subject_id=self.subject_id,
            aggregate_type=aggregate_type, aggregate_id=aggregate_id,
            idempotency_key=idempotency_key or f"g5:{event_type}:{uuid.uuid4()}",
        )
        return {"event_type": event_type, "event_id": str(event["id"]), "seq": event["seq"]}

    @staticmethod
    def _jsonb(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)

    # ---------------------------------------------------------------- questions
    def create_question(self, title: str, question: str, *, question_id: str | None = None) -> dict[str, Any]:
        qid = question_id or _new("q")
        now = datetime.now(timezone.utc)
        payload = {"question_id": qid, "subject_id": self.subject_id, "title": title, "question": question, "status": "open", "provenance_ref": "native:materials.json#0"}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.question.created", payload, aggregate_type="question", aggregate_id=qid)
            conn.execute(text("""INSERT INTO g5_questions (question_id, subject_id, title, question, status, created_at, payload)
                VALUES (:id,:s,:t,:q,'open',:now,CAST(:p AS jsonb))"""), {"id": qid, "s": self.subject_id, "t": title, "q": question, "now": now, "p": self._jsonb(payload)})
        return {**payload, "created_at": now.isoformat(), "event": event}

    def add_hypothesis(self, question_id: str, statement: str, prediction: str = "", competes_with: Sequence[str] = (), *, hypothesis_id: str | None = None) -> dict[str, Any]:
        self._get("g5_questions", "question_id", question_id)
        hid = hypothesis_id or _new("hyp")
        now = datetime.now(timezone.utc)
        payload = {"hypothesis_id": hid, "question_id": question_id, "subject_id": self.subject_id, "statement": statement, "prediction": prediction, "competes_with": list(competes_with), "status": "proposed"}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.hypothesis.added", payload, aggregate_type="question", aggregate_id=question_id)
            conn.execute(text("""INSERT INTO g5_hypotheses (hypothesis_id, question_id, subject_id, statement, prediction, competes_with, status, created_at, payload)
                VALUES (:id,:q,:s,:st,:pr,CAST(:cw AS jsonb),'proposed',:now,CAST(:p AS jsonb))"""), {"id": hid, "q": question_id, "s": self.subject_id, "st": statement, "pr": prediction, "cw": self._jsonb(list(competes_with)), "now": now, "p": self._jsonb(payload)})
        return {**payload, "created_at": now.isoformat(), "event": event}

    def _next_prereg_version(self, question_id: str) -> int:
        with self.store.engine.connect() as conn:
            n = conn.execute(text("SELECT COALESCE(MAX(version),0) FROM g5_preregistrations WHERE question_id=:q"), {"q": question_id}).scalar_one()
        return int(n) + 1

    def freeze_preregistration(
        self, question_id: str, hypothesis_ids: Sequence[str], planned_analyses: Sequence[str] | Sequence[Mapping[str, Any]],
        stopping_rule: str, *, deviation_of: str | None = None, reason_for_change: str = "",
        deviation_description: str | None = None, deviation_reason: str | None = None, deviation_impact: str = "",
        preregistration_id: str | None = None,
    ) -> dict[str, Any]:
        self._get("g5_questions", "question_id", question_id)
        if not hypothesis_ids:
            raise ResearchError("preregistration_requires_hypotheses")
        for hid in hypothesis_ids:
            h = self._get("g5_hypotheses", "hypothesis_id", hid)
            if h["question_id"] != question_id:
                raise ResearchError("hypothesis_question_mismatch")
        prior = self.list_preregistrations(question_id)
        if prior and not deviation_of:
            raise ResearchError("question_already_has_frozen_preregistration_use_amendment")
        if deviation_of:
            original = self._get("g5_preregistrations", "preregistration_id", deviation_of)
            if original["question_id"] != question_id:
                raise ResearchError("deviation_original_question_mismatch")
            if str(original["status"]) not in ("frozen", "amended_after_start"):
                raise ResearchError("deviation_requires_frozen_original")
        version = self._next_prereg_version(question_id)
        pid = preregistration_id or _new("pre")
        now = datetime.now(timezone.utc)
        status = "amended_after_start" if deviation_of else "frozen"
        content = {"question_id": question_id, "version": version, "status": status, "hypothesis_ids": list(hypothesis_ids), "planned_analyses": list(planned_analyses), "stopping_rule": stopping_rule, "deviation_of": deviation_of, "reason_for_change": reason_for_change}
        content_sha = _digest(content)
        payload = {"preregistration_id": pid, **content, "subject_id": self.subject_id, "content_sha256": content_sha, "recorded_at": now.isoformat(), "frozen_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.preregistration.frozen", payload, aggregate_type="question", aggregate_id=question_id)
            conn.execute(text("""INSERT INTO g5_preregistrations (preregistration_id, question_id, subject_id, version, status, hypothesis_ids, planned_analyses, stopping_rule, deviation_of, reason_for_change, content_sha256, recorded_at, frozen_at, payload)
                VALUES (:id,:q,:s,:v,:st,CAST(:h AS jsonb),CAST(:pa AS jsonb),:sr,:dev,:rc,:sha,:now,:now,CAST(:p AS jsonb))"""), {"id": pid, "q": question_id, "s": self.subject_id, "v": version, "st": status, "h": self._jsonb(list(hypothesis_ids)), "pa": self._jsonb(list(planned_analyses)), "sr": stopping_rule, "dev": deviation_of, "rc": reason_for_change, "sha": content_sha, "now": now, "p": self._jsonb(payload)})
            deviation = None
            if deviation_of:
                deviation = self._record_deviation_tx(conn, question_id, deviation_of, pid, deviation_description or f"预注册冻结后修订为版本 {version}", deviation_reason or reason_for_change or "修订预注册", deviation_impact)
        return {**payload, "event": event, "deviation": deviation}

    def _record_deviation_tx(self, conn: Any, question_id: str, original_preregistration_id: str, amended_preregistration_id: str | None, description: str, reason: str, impact: str) -> dict[str, Any]:
        did = _new("dev")
        now = datetime.now(timezone.utc)
        payload = {"deviation_id": did, "question_id": question_id, "subject_id": self.subject_id, "original_preregistration_id": original_preregistration_id, "amended_preregistration_id": amended_preregistration_id, "description": description, "reason": reason, "impact": impact, "created_at": now.isoformat()}
        event = self._emit(conn, "g5.deviation.recorded", payload, aggregate_type="question", aggregate_id=question_id)
        conn.execute(text("""INSERT INTO g5_deviations (deviation_id, question_id, subject_id, original_preregistration_id, amended_preregistration_id, description, reason, impact, created_at, payload)
            VALUES (:id,:q,:s,:orig,:amend,:d,:r,:i,:now,CAST(:p AS jsonb))"""), {"id": did, "q": question_id, "s": self.subject_id, "orig": original_preregistration_id, "amend": amended_preregistration_id, "d": description, "r": reason, "i": impact, "now": now, "p": self._jsonb(payload)})
        return {**payload, "event": event}

    def record_deviation(self, question_id: str, original_preregistration_id: str, description: str, reason: str, impact: str = "", *, amended_preregistration_id: str | None = None) -> dict[str, Any]:
        self._get("g5_preregistrations", "preregistration_id", original_preregistration_id)
        with self.store.engine.begin() as conn:
            return self._record_deviation_tx(conn, question_id, original_preregistration_id, amended_preregistration_id, description, reason, impact)

    def record_counterexample(self, question_id: str, statement: str, source_ref: str = "") -> dict[str, Any]:
        self._get("g5_questions", "question_id", question_id)
        cid = _new("cx")
        now = datetime.now(timezone.utc)
        payload = {"counterexample_id": cid, "question_id": question_id, "subject_id": self.subject_id, "statement": statement, "source_ref": source_ref, "created_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.counterexample.recorded", payload, aggregate_type="question", aggregate_id=question_id)
            conn.execute(text("""INSERT INTO g5_counterexamples (counterexample_id, question_id, subject_id, statement, source_ref, created_at, payload)
                VALUES (:id,:q,:s,:st,:sr,:now,CAST(:p AS jsonb))"""), {"id": cid, "q": question_id, "s": self.subject_id, "st": statement, "sr": source_ref, "now": now, "p": self._jsonb(payload)})
        return {**payload, "event": event}

    # -------------------------------------------------------------- experiments
    def create_experiment(self, question_id: str, preregistration_id: str, title: str, *, experiment_id: str | None = None) -> dict[str, Any]:
        self._get("g5_questions", "question_id", question_id)
        pre = self._get("g5_preregistrations", "preregistration_id", preregistration_id)
        if pre["question_id"] != question_id:
            raise ResearchError("experiment_question_mismatch")
        eid = experiment_id or _new("exp")
        now = datetime.now(timezone.utc)
        payload = {"experiment_id": eid, "question_id": question_id, "preregistration_id": preregistration_id, "subject_id": self.subject_id, "title": title, "status": "created", "created_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.experiment.created", payload, aggregate_type="experiment", aggregate_id=eid)
            conn.execute(text("""INSERT INTO g5_experiments (experiment_id, question_id, preregistration_id, subject_id, title, status, created_at, updated_at, payload)
                VALUES (:id,:q,:p,:s,:t,'created',:now,:now,CAST(:j AS jsonb))"""), {"id": eid, "q": question_id, "p": preregistration_id, "s": self.subject_id, "t": title, "now": now, "j": self._jsonb(payload)})
        return {**payload, "event": event}

    def register_cutpoint(self, experiment_id: str, dataset_ref: str, records: Sequence[Mapping[str, Any]], *, summary: Mapping[str, Any], exclusions: Sequence[Mapping[str, Any]] = (), captured_from: str | None = None, captured_to: str | None = None) -> dict[str, Any]:
        exp = self._get("g5_experiments", "experiment_id", experiment_id)
        if not records:
            raise ResearchError("cutpoint_requires_records")
        normalized = [dict(r) for r in records]
        digest = _digest(normalized)
        cid = _new("cp")
        now = datetime.now(timezone.utc)
        payload = {"cutpoint_id": cid, "experiment_id": experiment_id, "subject_id": self.subject_id, "dataset_ref": dataset_ref, "total_records": len(normalized), "digest": digest, "summary": dict(summary), "exclusions": [dict(e) for e in exclusions], "captured_from": captured_from, "captured_to": captured_to, "created_at": now.isoformat(), "records": normalized}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.cutpoint.registered", payload, aggregate_type="experiment", aggregate_id=experiment_id)
            conn.execute(text("""INSERT INTO g5_cutpoints (cutpoint_id, experiment_id, subject_id, dataset_ref, total_records, digest, summary, exclusions, captured_from, captured_to, created_at, payload)
                VALUES (:id,:e,:s,:ref,:n,:d,CAST(:sum AS jsonb),CAST(:ex AS jsonb),:cf,:ct,:now,CAST(:p AS jsonb))"""), {"id": cid, "e": experiment_id, "s": self.subject_id, "ref": dataset_ref, "n": len(normalized), "d": digest, "sum": self._jsonb(dict(summary)), "ex": self._jsonb([dict(e) for e in exclusions]), "cf": captured_from, "ct": captured_to, "now": now, "p": self._jsonb(payload)})
        return {**payload, "event": event}

    def record_run(
        self, experiment_id: str, *, mode: str, code_version: str, environment_ref: str, inputs_digest: str,
        parameters: Mapping[str, Any], random_seed: int | None, outcome: str, result: Mapping[str, Any],
        started_at: str, finished_at: str, replay_of: str | None = None, workflow_id: str | None = None,
        trace_ref: str | None = None, run_id: str | None = None, stack_trace: str | None = None,
    ) -> dict[str, Any]:
        if mode not in ("record_replay", "recompute", "new_run"):
            raise ResearchError("invalid_run_mode")
        self._get("g5_experiments", "experiment_id", experiment_id)
        rid = run_id or _new("run")
        output_digest = _digest(result)
        now = datetime.now(timezone.utc)
        payload = {"run_id": rid, "experiment_id": experiment_id, "subject_id": self.subject_id, "mode": mode, "code_version": code_version, "environment_ref": environment_ref, "inputs_digest": inputs_digest, "parameters": dict(parameters), "random_seed": random_seed, "outcome": outcome, "result": dict(result), "output_digest": output_digest, "replay_of": replay_of, "workflow_id": workflow_id, "trace_ref": trace_ref, "started_at": started_at, "finished_at": finished_at, "created_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.run.recorded", payload, aggregate_type="experiment", aggregate_id=experiment_id)
            conn.execute(text("""INSERT INTO g5_runs (run_id, experiment_id, subject_id, mode, code_version, environment_ref, inputs_digest, parameters, random_seed, outcome, result, output_digest, stack_trace, started_at, finished_at, replay_of, workflow_id, trace_ref, created_at, payload)
                VALUES (:id,:e,:s,:m,:cv,:ev,:inp,CAST(:par AS jsonb),:seed,:out,CAST(:res AS jsonb),:od,:st,:sa,:fa,:rp,:wf,:tr,:now,CAST(:p AS jsonb))"""), {"id": rid, "e": experiment_id, "s": self.subject_id, "m": mode, "cv": code_version, "ev": environment_ref, "inp": inputs_digest, "par": self._jsonb(dict(parameters)), "seed": random_seed, "out": outcome, "res": self._jsonb(dict(result)), "od": output_digest, "st": stack_trace, "sa": started_at, "fa": finished_at, "rp": replay_of, "wf": workflow_id, "tr": trace_ref, "now": now, "p": self._jsonb(payload)})
            conn.execute(text("UPDATE g5_experiments SET status=:st, updated_at=:now, payload=jsonb_set(payload, '{status}', to_jsonb(CAST(:st AS text))) WHERE experiment_id=:e"), {"st": "completed" if outcome == "succeeded" else "failed", "now": now, "e": experiment_id})
        return {**payload, "event": event}

    # ----------------------------------------------------------------- findings
    def record_finding(self, question_id: str, run_ids: Sequence[str], statement: str, *, status: str = "hypothesis", provenance_ref: str = "") -> dict[str, Any]:
        self._get("g5_questions", "question_id", question_id)
        for rid in run_ids:
            self._get("g5_runs", "run_id", rid)
        fid = _new("find")
        now = datetime.now(timezone.utc)
        payload = {"finding_id": fid, "subject_id": self.subject_id, "question_id": question_id, "run_ids": list(run_ids), "statement": statement, "status": status, "provenance_ref": provenance_ref, "created_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.finding.recorded", payload, aggregate_type="finding", aggregate_id=fid)
            conn.execute(text("""INSERT INTO g5_findings (finding_id, subject_id, question_id, run_ids, statement, status, provenance_ref, created_at, payload)
                VALUES (:id,:s,:q,CAST(:runs AS jsonb),:st,:status,:prov,:now,CAST(:p AS jsonb))"""), {"id": fid, "s": self.subject_id, "q": question_id, "runs": self._jsonb(list(run_ids)), "st": statement, "status": status, "prov": provenance_ref, "now": now, "p": self._jsonb(payload)})
        return {**payload, "event": event}

    def record_contribution(self, contributor_id: str, target_type: str, target_ref: str, role: str, detail: str = "", *, attribution_status: str = "recorded") -> dict[str, Any]:
        cid = _new("contrib")
        now = datetime.now(timezone.utc)
        payload = {"contribution_id": cid, "subject_id": self.subject_id, "contributor_id": contributor_id, "target_type": target_type, "target_ref": target_ref, "role": role, "detail": detail, "attribution_status": attribution_status, "created_at": now.isoformat()}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.contribution.recorded", payload, aggregate_type=target_type, aggregate_id=target_ref)
            conn.execute(text("""INSERT INTO g5_contributions (contribution_id, subject_id, contributor_id, target_type, target_ref, role, detail, attribution_status, created_at, payload)
                VALUES (:id,:s,:c,:tt,:tr,:role,:d,:asv,:now,CAST(:p AS jsonb))"""), {"id": cid, "s": self.subject_id, "c": contributor_id, "tt": target_type, "tr": target_ref, "role": role, "d": detail, "asv": attribution_status, "now": now, "p": self._jsonb(payload)})
        return {**payload, "event": event}

    # -------------------------------------------------------------- pack builder
    def build_reproduction_pack(self, finding_id: str, run_id: str, *, pack_id: str | None = None, provenance_mode: str = "recompute") -> dict[str, Any]:
        if self.objects is None:
            raise ResearchError("object_store_not_configured")
        finding = self._get("g5_findings", "finding_id", finding_id)
        run = self._get("g5_runs", "run_id", run_id)
        experiment = self._get("g5_experiments", "experiment_id", run["experiment_id"])
        if finding["question_id"] != experiment["question_id"]:
            raise ResearchError("finding_run_question_mismatch")
        question = self._get("g5_questions", "question_id", experiment["question_id"])
        preregs = self.list_preregistrations(question["question_id"])
        deviations = self.list_deviations(question["question_id"])
        counterexamples = self.list_counterexamples(question["question_id"])
        cutpoints = self.list_cutpoints(experiment["experiment_id"])
        if not cutpoints:
            raise ResearchError("run_requires_cutpoint")
        cut = cutpoints[-1]
        cut_payload = cut.get("payload") or {}
        contributions = self.list_contributions(question_id=question["question_id"], run_id=run_id, finding_id=finding_id)
        pid = pack_id or _new("pack")
        now = datetime.now(timezone.utc).isoformat()
        contribution_ids = [c["contribution_id"] for c in contributions]
        manifest: dict[str, Any] = {
            "pack_id": pid, "subject_id": self.subject_id, "format": "huiji-g5-reproduction-pack-v1", "created_at": now,
            "question": question, "hypotheses": self.list_hypotheses(question["question_id"]), "preregistrations": preregs,
            "active_preregistration": preregs[-1], "deviations": deviations, "counterexamples": counterexamples,
            "cutpoint": {"cutpoint_id": cut["cutpoint_id"], "experiment_id": cut["experiment_id"], "dataset_ref": cut["dataset_ref"], "digest": cut["digest"], "summary": cut["summary"], "exclusions": cut["exclusions"], "captured_from": cut["captured_from"], "captured_to": cut["captured_to"], "records": cut_payload.get("records", [])},
            "run": run, "finding": finding, "contributions": contributions, "contribution_ids": contribution_ids,
            "environment": {"ref": run["environment_ref"], "code_version": run["code_version"], "python": "project .venv", "backend": "integrations/science_pymc/analysis.py", "model_used": "none for the recorded runtime; the recorded analysis is a stdlib deterministic one-sided permutation test and is model-independent"},
        }
        manifest["manifest_sha256"] = _digest(manifest)
        tracker = ScienceTracker(mlflow_uri=self.mlflow_uri)
        tracking_files: dict[str, bytes] = {}
        tracking = tracker.emit(manifest)
        prov_doc = tracking["prov"]
        tracking_files["prov.json"] = json.dumps(prov_doc, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        tracking_files["ro-crate-metadata.json"] = json.dumps(tracking["ro_crate"], ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        tracking_files["openlineage.jsonl"] = (json.dumps(tracking["openlineage"], ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        for name, content in tracker.dvc_stage(manifest).items():
            tracking_files[name] = content.encode("utf-8")
        # Files in the bundle other than tracking metadata.
        science_source = Path(__file__).resolve().parents[4] / "integrations" / "science_pymc"
        analysis_source = science_source / "analysis.py"
        runner_source = science_source / "reproduction_runner.py"
        files: dict[str, bytes] = {
            "data/cutpoint.json": canonical_json({"cutpoint_id": cut["cutpoint_id"], "dataset_ref": cut["dataset_ref"], "digest": cut["digest"], "records": cut_payload.get("records", []), "summary": cut["summary"], "exclusions": cut["exclusions"]}).encode("utf-8"),
            "code/analysis.py": analysis_source.read_bytes(),
            "reproduction_runner.py": runner_source.read_bytes(),
            "parameters.json": canonical_json({"parameters": run["parameters"], "random_seed": run["random_seed"]}).encode("utf-8"),
            "metrics.json": canonical_json({"output_digest": run["output_digest"], "outcome": run["outcome"], "mode": run["mode"]}).encode("utf-8"),
            "result.json": canonical_json(run["result"]).encode("utf-8"),
            "run-record.json": canonical_json(run).encode("utf-8"),
            "environment.json": canonical_json(manifest["environment"]).encode("utf-8"),
        }
        files.update(tracking_files)
        artifact_digests = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        manifest["pack_files"] = sorted(["manifest.json", *files.keys()])
        manifest["artifact_digests"] = artifact_digests
        manifest["tracking_backends"] = tracking["backends"]
        manifest["reproduction"] = {"mode": provenance_mode, "backend": "integrations/science_pymc/analysis.py:analyze_materials", "cutpoint_digest": cut["digest"], "parameters": run["parameters"], "seed": run["random_seed"], "command": "python -m reproduction_runner verify --pack manifest.json"}
        final_manifest_bytes = canonical_json(manifest).encode("utf-8")
        files["manifest.json"] = final_manifest_bytes
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in sorted(files):
                info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                zf.writestr(info, files[name])
        bundle = buf.getvalue()
        bundle_sha = hashlib.sha256(bundle).hexdigest()
        base_key = f"research/packs/{pid}"
        artifacts = []
        for name in sorted(files):
            key = f"{base_key}/{name}"
            stored = self.objects.put_bytes(key, files[name], content_type="application/json" if name.endswith((".json", ".jsonl")) else "application/octet-stream")
            artifacts.append({"name": name, "key": key, "sha256": stored["sha256"], "bytes": stored["bytes"], "version_id": stored["version_id"]})
        manifest_key = f"{base_key}/manifest.json"
        bundle_key = f"{base_key}/bundle.zip"
        self.objects.put_bytes(bundle_key, bundle, content_type="application/zip")
        finding_sha = _digest(finding.get("payload") or finding)
        payload = {"pack_id": pid, "finding_id": finding_id, "subject_id": self.subject_id, "run_id": run_id, "manifest_key": manifest_key, "manifest_sha256": hashlib.sha256(final_manifest_bytes).hexdigest(), "bundle_key": bundle_key, "bundle_sha256": bundle_sha, "finding_sha256": finding_sha, "artifact_digests": artifact_digests, "artifact_keys": artifacts, "dataset_digests": [{"cutpoint_id": cut["cutpoint_id"], "digest": cut["digest"], "dataset_ref": cut["dataset_ref"]}], "contribution_ids": contribution_ids, "tracking_backends": tracking["backends"], "created_at": now}
        stored_bundle = self.objects.put_bytes(bundle_key, bundle, content_type="application/zip")
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.reproduction_pack.created", payload, aggregate_type="pack", aggregate_id=pid)
            conn.execute(text("""INSERT INTO g5_reproduction_packs (pack_id, finding_id, subject_id, manifest_key, manifest_sha256, bundle_key, bundle_sha256, finding_sha256, bundle_etag, bundle_version_id, dataset_digests, contribution_ids, created_at, payload)
                VALUES (:id,:f,:s,:mk,:mh,:bk,:bh,:fh,:et,:ver,CAST(:dd AS jsonb),CAST(:ci AS jsonb),:now,CAST(:p AS jsonb))"""), {"id": pid, "f": finding_id, "s": self.subject_id, "mk": manifest_key, "mh": payload["manifest_sha256"], "bk": bundle_key, "bh": bundle_sha, "fh": finding_sha, "et": stored_bundle.get("etag"), "ver": stored_bundle.get("version_id"), "dd": self._jsonb(payload["dataset_digests"]), "ci": self._jsonb(contribution_ids), "now": now, "p": self._jsonb(payload)})
        return {**payload, "event": event, "bundle_bytes": len(bundle), "versioning_enabled": self.objects.versioning_enabled, "pack_files": sorted(files)}

    def verify_reproduction(self, pack_id: str, mode: str = "recompute", *, code_version_override: str | None = None) -> dict[str, Any]:
        if self.objects is None:
            raise ResearchError("object_store_not_configured")
        if mode not in ("record_replay", "recompute", "new_run"):
            raise ResearchError("invalid_reproduction_mode")
        pack = self._get("g5_reproduction_packs", "pack_id", pack_id)
        started = datetime.now(timezone.utc).isoformat()
        bundle = self.objects.get_bytes(pack["bundle_key"])
        bundle_ok = hashlib.sha256(bundle).hexdigest() == pack["bundle_sha256"]
        zf = zipfile.ZipFile(io.BytesIO(bundle))
        manifest_bytes = zf.read("manifest.json")
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        manifest_ok = hashlib.sha256(manifest_bytes).hexdigest() == pack["manifest_sha256"]
        artifact_ok = True
        for name, digest in (manifest.get("artifact_digests") or {}).items():
            if name in zf.namelist() and hashlib.sha256(zf.read(name)).hexdigest() != digest:
                artifact_ok = False
        cut = json.loads(zf.read("data/cutpoint.json").decode("utf-8"))
        cutpoint_ok = _digest(cut["records"]) == cut["digest"] == ((manifest.get("cutpoint") or {}).get("digest"))
        run = manifest["run"]
        params = dict(run["parameters"])
        original_digest = run["output_digest"]
        original_result = run["result"]
        difference: dict[str, Any] = {}
        if mode == "record_replay":
            result = original_result
            result_digest = original_digest
            matches = bool(bundle_ok and manifest_ok and artifact_ok and cutpoint_ok)
            difference = {"replayed_from_artifact": True, "result_artifact_sha256": manifest["artifact_digests"].get("result.json")}
        else:
            from science_pymc.analysis import analyze_materials
            run_params = dict(params)
            if mode == "new_run":
                run_params["seed"] = int(run_params.get("seed", 0)) + 1
            result = analyze_materials(cut["records"], permutations=int(run_params.get("permutations", 2000)), seed=int(run_params.get("seed", 20261226)), alpha=float(run_params.get("alpha", 0.05)), condition=str(run_params.get("condition", "mean_length")))
            result_digest = _digest(result)
            changed = sorted(k for k in sorted(set(result) | set(original_result)) if result.get(k) != original_result.get(k))
            matches = result_digest == original_digest
            difference = {"original_output_digest": original_digest, "new_output_digest": result_digest, "changed_fields": changed, "parameters": run_params, "mode": mode}
            if mode == "new_run":
                matches = matches  # may be false; a new run is a distinct run and differences are kept, not treated as replay success
        finished = datetime.now(timezone.utc).isoformat()
        if mode == "new_run":
            # 新条件新运行：不是回读旧产物，也不是声称得到相同结果；在实验账本留下独立 run 记录。
            new_run = self.record_run(
                run["experiment_id"], mode="new_run", code_version=code_version_override or run["code_version"],
                environment_ref=run["environment_ref"], inputs_digest=run["inputs_digest"], parameters=run_params,
                random_seed=int(run_params.get("seed", 0)), outcome="succeeded", result=result,
                started_at=started, finished_at=finished, replay_of=run["run_id"], trace_ref=f"pack:{pack_id}",
            )
            difference.update({"original_run_id": run["run_id"], "new_run_id": new_run["run_id"], "seed_changed_by": 1, "recorded_as_new_run": True})
        vid = _new("ver")
        payload = {"verification_id": vid, "pack_id": pack_id, "subject_id": self.subject_id, "mode": mode, "matches": matches, "difference": difference, "output_digest": result_digest, "started_at": started, "finished_at": finished, "created_at": finished, "bundle_ok": bundle_ok, "manifest_ok": manifest_ok, "artifact_ok": artifact_ok, "cutpoint_ok": cutpoint_ok, "result": result}
        with self.store.engine.begin() as conn:
            event = self._emit(conn, "g5.reproduction_verified", payload, aggregate_type="pack", aggregate_id=pack_id)
            conn.execute(text("""INSERT INTO g5_reproduction_verifications (verification_id, pack_id, subject_id, mode, matches, difference, output_digest, started_at, finished_at, created_at, payload)
                VALUES (:id,:p,:s,:m,:match,CAST(:diff AS jsonb),:od,:sa,:fa,:fa,CAST(:j AS jsonb))"""), {"id": vid, "p": pack_id, "s": self.subject_id, "m": mode, "match": matches, "diff": self._jsonb(difference), "od": result_digest, "sa": started, "fa": finished, "j": self._jsonb(payload)})
        return {**payload, "event": event}

    # ---------------------------------------------------------------- queries
    def _list(self, table: str, key: str, value: Any, order: str) -> list[dict[str, Any]]:
        with self.store.engine.connect() as conn:
            rows = conn.execute(text(f"SELECT * FROM {table} WHERE {key}=:v ORDER BY {order}"), {"v": value}).mappings().all()
        return [dict(r) for r in (_clean_row(row) for row in rows)]

    def list_questions(self) -> list[dict[str, Any]]:
        with self.store.engine.connect() as conn:
            return [dict(r) for r in (_clean_row(row) for row in conn.execute(text("SELECT * FROM g5_questions ORDER BY created_at, question_id")).mappings().all())]

    def list_hypotheses(self, question_id: str) -> list[dict[str, Any]]:
        return self._list("g5_hypotheses", "question_id", question_id, "created_at, hypothesis_id")

    def list_preregistrations(self, question_id: str) -> list[dict[str, Any]]:
        return self._list("g5_preregistrations", "question_id", question_id, "version, preregistration_id")

    def list_deviations(self, question_id: str) -> list[dict[str, Any]]:
        return self._list("g5_deviations", "question_id", question_id, "created_at, deviation_id")

    def list_counterexamples(self, question_id: str) -> list[dict[str, Any]]:
        return self._list("g5_counterexamples", "question_id", question_id, "created_at, counterexample_id")

    def list_experiments(self, question_id: str | None = None) -> list[dict[str, Any]]:
        if question_id is None:
            with self.store.engine.connect() as conn:
                return [dict(r) for r in (_clean_row(row) for row in conn.execute(text("SELECT * FROM g5_experiments ORDER BY created_at, experiment_id")).mappings().all())]
        return self._list("g5_experiments", "question_id", question_id, "created_at, experiment_id")

    def list_cutpoints(self, experiment_id: str) -> list[dict[str, Any]]:
        return self._list("g5_cutpoints", "experiment_id", experiment_id, "created_at, cutpoint_id")

    def list_runs(self, experiment_id: str | None = None) -> list[dict[str, Any]]:
        if experiment_id is None:
            with self.store.engine.connect() as conn:
                return [dict(r) for r in (_clean_row(row) for row in conn.execute(text("SELECT * FROM g5_runs ORDER BY created_at, run_id")).mappings().all())]
        return self._list("g5_runs", "experiment_id", experiment_id, "created_at, run_id")

    def list_findings(self, question_id: str | None = None) -> list[dict[str, Any]]:
        if question_id is None:
            with self.store.engine.connect() as conn:
                return [dict(r) for r in (_clean_row(row) for row in conn.execute(text("SELECT * FROM g5_findings ORDER BY created_at, finding_id")).mappings().all())]
        return self._list("g5_findings", "question_id", question_id, "created_at, finding_id")

    def list_packs(self, finding_id: str | None = None) -> list[dict[str, Any]]:
        if finding_id is None:
            with self.store.engine.connect() as conn:
                return [dict(r) for r in (_clean_row(row) for row in conn.execute(text("SELECT * FROM g5_reproduction_packs ORDER BY created_at, pack_id")).mappings().all())]
        return self._list("g5_reproduction_packs", "finding_id", finding_id, "created_at, pack_id")

    def list_verifications(self, pack_id: str | None = None) -> list[dict[str, Any]]:
        if pack_id is None:
            with self.store.engine.connect() as conn:
                return [dict(r) for r in (_clean_row(row) for row in conn.execute(text("SELECT * FROM g5_reproduction_verifications ORDER BY created_at, verification_id")).mappings().all())]
        return self._list("g5_reproduction_verifications", "pack_id", pack_id, "created_at, verification_id")

    def list_contributions(self, *, question_id: str | None = None, run_id: str | None = None, finding_id: str | None = None) -> list[dict[str, Any]]:
        with self.store.engine.connect() as conn:
            rows = [dict(r) for r in (_clean_row(row) for row in conn.execute(text("SELECT * FROM g5_contributions ORDER BY created_at, contribution_id")).mappings().all())]
        targets: set[str] = set()
        if question_id:
            targets.add(question_id)
        if run_id:
            targets.add(run_id)
        if finding_id:
            targets.add(finding_id)
        if not targets:
            return rows
        return [r for r in rows if r["target_ref"] in targets or r["target_ref"].startswith("pack:") is False and r["target_ref"] in targets]

    def get_state(self) -> dict[str, Any]:
        with self.store.engine.connect() as conn:
            def rows(table: str, order: str) -> list[dict[str, Any]]:
                return [dict(r) for r in (_clean_row(row) for row in conn.execute(text(f"SELECT * FROM {table} ORDER BY {order}")).mappings().all())]
            return {
                "subject_id": self.subject_id, "questions": rows("g5_questions", "created_at, question_id"),
                "hypotheses": rows("g5_hypotheses", "created_at, hypothesis_id"), "preregistrations": rows("g5_preregistrations", "question_id, version"),
                "deviations": rows("g5_deviations", "created_at, deviation_id"), "counterexamples": rows("g5_counterexamples", "created_at, counterexample_id"),
                "experiments": rows("g5_experiments", "created_at, experiment_id"), "cutpoints": rows("g5_cutpoints", "created_at, cutpoint_id"),
                "runs": rows("g5_runs", "created_at, run_id"), "findings": rows("g5_findings", "created_at, finding_id"),
                "packs": rows("g5_reproduction_packs", "created_at, pack_id"), "verifications": rows("g5_reproduction_verifications", "created_at, verification_id"),
                "contributions": rows("g5_contributions", "created_at, contribution_id"),
            }

    def get_cutpoint_records(self, cutpoint_id: str) -> list[dict[str, Any]]:
        row = self._get("g5_cutpoints", "cutpoint_id", cutpoint_id)
        return list((row.get("payload") or {}).get("records", []))


from science_tracking.adapter import ScienceTracker  # noqa: E402  (imported after local helpers to keep module import simple)
