"""G5 来源与追踪的隔离适配（标准库实现可离线运行）。

- PROV-JSON：主体/问题/预注册/切点/运行/复现包之间的 used/wasGeneratedBy/wasAttributedTo。
- RO-Crate 1.1：ro-crate-metadata.json + 实际文件清单（zip 由复现包服务写入对象存储）。
- OpenLineage：标准 RunEvent 结构的文件传输适配（每行一个事件）。
- MLflow：真实 Tracking REST API 客户端（配置 MLFLOW_TRACKING_URI 时调用，未配置时明确 skipped）。
- DVC：写入 dvc.yaml 阶段与 .dvc 数据指针（不调用未安装的 DVC 可执行文件，不冒称 DVC 已运行）。
"""
from __future__ import annotations

import json
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

PRODUCER = "https://huiji.local/g5"
FILES_NAMESPACE = "huiji_g5_files"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def prov_document(manifest: Mapping[str, Any], *, agent: str = "self:huiji") -> dict[str, Any]:
    """Return a PROV-JSON document for one reproduction pack."""
    pack_id = str(manifest["pack_id"])
    ns = {"huiji": "https://huiji.local/g5/", "prov": "http://www.w3.org/ns/prov#"}
    entities: dict[str, dict[str, Any]] = {
        "huiji:pack_" + pack_id: {"prov:type": "huiji:ReproductionPack", "huiji:manifest_sha256": manifest.get("manifest_sha256", "")},
    }
    activities: dict[str, dict[str, Any]] = {}
    agents: dict[str, dict[str, Any]] = {
        "huiji:agent_" + agent.replace(":", "_"): {"prov:type": "prov:SoftwareAgent", "huiji:subject_id": agent}
    }
    used: dict[str, dict[str, Any]] = {}
    generated: dict[str, dict[str, Any]] = {}
    attributed: dict[str, dict[str, Any]] = {}

    def add_entity(key: str, value: Mapping[str, Any]) -> None:
        entities["huiji:" + key] = dict(value)

    for name in ("question", "preregistrations", "deviations", "counterexamples", "cutpoint", "run", "finding"):
        value = manifest.get(name)
        if value is None:
            continue
        if isinstance(value, list):
            for idx, item in enumerate(value):
                key = f"{name}_{idx}"
                digest = item.get("content_sha256") or item.get("digest") or item.get("output_digest") or ""
                add_entity(key, {"prov:type": f"huiji:{name}", "huiji:digest": str(digest)})
                if name == "preregistrations":
                    acts = "huiji:activity_freeze_" + str(item.get("preregistration_id", idx))
                    activities[acts] = {
                        "prov:startTime": item.get("recorded_at"), "prov:endTime": item.get("frozen_at"),
                        "huiji:preregistration_version": item.get("version"),
                    }
                    generated[acts] = {"prov:entity": "huiji:" + key, "prov:time": item.get("frozen_at") or item.get("recorded_at")}
                    used.setdefault(acts, []).append({"prov:entity": "huiji:question"})
        else:
            key = name
            digest = value.get("content_sha256") or value.get("digest") or value.get("output_digest") or value.get("inputs_digest") or ""
            add_entity(key, {"prov:type": f"huiji:{name}", "huiji:digest": str(digest)})
    run = manifest.get("run") or {}
    run_act = "huiji:activity_run_" + str(run.get("run_id", "unknown"))
    activities[run_act] = {
        "prov:startTime": run.get("started_at"), "prov:endTime": run.get("finished_at"),
        "huiji:mode": run.get("mode"), "huiji:workflow_id": run.get("workflow_id"),
    }
    generated[run_act] = {"prov:entity": "huiji:run", "prov:time": run.get("finished_at") or run.get("started_at")}
    used.setdefault(run_act, []).extend(
        {"prov:entity": e, "prov:role": role}
        for e, role in (("huiji:cutpoint", "inputs"), ("huiji:preregistrations_0", "plan"), ("huiji:question", "question"))
        if e in entities
    )
    attributed[run_act] = {"prov:agent": "huiji:agent_" + agent.replace(":", "_")}
    pack_act = "huiji:activity_pack_" + pack_id
    activities[pack_act] = {"prov:startTime": manifest.get("created_at"), "prov:endTime": manifest.get("created_at")}
    generated[pack_act] = {"prov:entity": "huiji:pack_" + pack_id, "prov:time": manifest.get("created_at")}
    for e in ("huiji:question", "huiji:preregistrations_0", "huiji:cutpoint", "huiji:run", "huiji:finding"):
        if e in entities:
            used.setdefault(pack_act, []).append({"prov:entity": e, "prov:role": "included_in_pack"})
    attributed[pack_act] = {"prov:agent": "huiji:agent_" + agent.replace(":", "_")}
    return {
        "prefix": ns,
        "entity": entities,
        "activity": activities,
        "agent": agents,
        "used": used,
        "wasGeneratedBy": generated,
        "wasAttributedTo": attributed,
    }


def ro_crate_metadata(manifest: Mapping[str, Any], *, files: Sequence[str]) -> dict[str, Any]:
    """Return RO-Crate 1.1 JSON-LD metadata for files actually included in the pack."""
    pack_id = str(manifest["pack_id"])
    root_id = "./"
    graph: list[dict[str, Any]] = [
        {
            "@id": root_id,
            "@type": "Dataset",
            "name": "Huiji G5 reproduction pack " + pack_id,
            "description": "Reproduction pack for finding " + str((manifest.get("finding") or {}).get("finding_id", "")),
            "identifier": pack_id,
            "datePublished": manifest.get("created_at"),
            "license": str((manifest.get("run") or {}).get("data_license", "private_subject_materials_not_redistributed")),
            "hasPart": [{"@id": f} for f in files],
        },
        {"@id": "ro-crate-metadata.json", "@type": "CreativeWork", "about": {"@id": root_id}, "conformsTo": {"@id": "https://w3id.org/ro/crate/1.1"}},
        {"@id": "#author", "@type": "Agent", "name": "枢机 self:huiji", "identifier": "self:huiji"},
        {"@id": "#analysis", "@type": "SoftwareApplication", "name": "huiji g5 permutation analysis", "version": "g5.v1", "programmingLanguage": "Python 3.12"},
    ]
    for f in files:
        entry: dict[str, Any] = {"@id": f, "@type": "File", "name": f.rsplit("/", 1)[-1]}
        if f in (manifest.get("artifact_digests") or {}):
            entry["sha256"] = manifest["artifact_digests"][f]
        graph.append(entry)
    return {"@context": "https://w3id.org/ro/crate/1.1/context", "@graph": graph}


def openlineage_event(manifest: Mapping[str, Any], *, event_type: str = "COMPLETE") -> dict[str, Any]:
    run = manifest.get("run") or {}
    run_id = str(run.get("run_id") or uuid.uuid4())
    return {
        "eventTime": run.get("finished_at") or _now(),
        "eventType": event_type,
        "producer": PRODUCER,
        "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json",
        "run": {"runId": run_id, "facets": {"huiji_mode": {"_producer": PRODUCER, "_schemaURL": PRODUCER + "/mode/1", "mode": run.get("mode")}, "processing_engine": {"_producer": PRODUCER, "_schemaURL": "https://openlineage.io/spec/facets/1-0-1/ProcessingEngineRunFacet.json", "version": "g5.v1", "name": "huiji"}}},
        "job": {"namespace": "huiji.g5", "name": "experiment_pipeline", "facets": {"documentation": {"_producer": PRODUCER, "_schemaURL": "https://openlineage.io/spec/facets/1-0-1/DocumentationJobFacet.json", "description": "G5 research experiment run"}}},
        "inputs": [{"namespace": "huiji.g5", "name": (manifest.get("cutpoint") or {}).get("dataset_ref", "unknown-dataset"), "facets": {"schema": {"_producer": PRODUCER, "_schemaURL": "https://openlineage.io/spec/facets/1-0-1/SchemaDatasetFacet.json", "fields": []}, "dataQualityMetrics": {"_producer": PRODUCER, "_schemaURL": "https://openlineage.io/spec/facets/1-0-1/DatasetMetricsFacet.json", "rowCount": int((manifest.get("cutpoint") or {}).get("summary", {}).get("total", 0))}}}],
        "outputs": [{"namespace": "huiji.g5", "name": "s3://" + str(manifest.get("pack_id", run_id)) + "/manifest.json", "facets": {"columnLineage": {"_producer": PRODUCER, "_schemaURL": "https://openlineage.io/spec/facets/1-0-1/ColumnLineageDatasetFacet.json", "fields": {}}}}],
    }


class ScienceTracker:
    """Small synchronous tracking facade. No fake success when a backend is not configured."""

    def __init__(self, *, mlflow_uri: str = "", openlineage_file: Any = None) -> None:
        self.mlflow_uri = mlflow_uri.rstrip("/")
        self.openlineage_file = openlineage_file

    def emit(self, manifest: Mapping[str, Any]) -> dict[str, Any]:
        prov = prov_document(manifest)
        files = manifest.get("pack_files") or ["manifest.json"]
        crate = ro_crate_metadata(manifest, files=files)
        ol = openlineage_event(manifest)
        result: dict[str, Any] = {"prov": prov, "ro_crate": crate, "openlineage": ol, "backends": {}}
        if self.openlineage_file is not None:
            line = json.dumps(ol, ensure_ascii=False, sort_keys=True) + "\n"
            self.openlineage_file.write_text((self.openlineage_file.read_text(encoding="utf-8") if self.openlineage_file.exists() else "") + line, encoding="utf-8")
            result["backends"]["openlineage"] = {"transport": "file", "path": str(self.openlineage_file), "emitted": True}
        else:
            result["backends"]["openlineage"] = {"transport": "artifact_only", "emitted": False}
        result["backends"]["prov"] = {"format": "PROV-JSON", "generated": True}
        result["backends"]["ro_crate"] = {"format": "RO-Crate 1.1", "generated": True}
        if self.mlflow_uri:
            result["backends"]["mlflow"] = self._mlflow_log(manifest)
        else:
            result["backends"]["mlflow"] = {"configured": False, "skipped": True, "reason": "MLFLOW_TRACKING_URI not configured"}
        return result

    def dvc_stage(self, manifest: Mapping[str, Any]) -> dict[str, str]:
        """Write DVC-stage YAML and a .dvc pointer for the cut-point artifact."""
        run = manifest.get("run") or {}
        cut = manifest.get("cutpoint") or {}
        stage = (
            "stages:\n  g5_experiment:\n    cmd: python -m science_pymc.analysis --manifest manifest.json\n"
            "    deps:\n      - data/cutpoint.json\n      - code/analysis.py\n      - manifest.json\n"
            "    params:\n      - parameters.json\n      - metrics.json\n"
            "    outs:\n      - result.json\n"
            "    meta:\n      run_id: %s\n      mode: %s\n" % (run.get("run_id", ""), run.get("mode", ""))
        )
        pointer = (
            "outs:\n  - md5: %s\n    size: %d\n    hash: md5\n    path: data/cutpoint.json\n"
            % (__import__("hashlib").md5(json.dumps(cut.get("records", []), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest(), len(json.dumps(cut.get("records", []), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")))
        )
        return {"dvc.yaml": stage, "data/cutpoint.json.dvc": pointer}

    def _mlflow_log(self, manifest: Mapping[str, Any]) -> dict[str, Any]:
        """Best-effort real MLflow REST tracking call; network errors are reported, never hidden."""
        run = manifest.get("run") or {}
        exp_name = "huiji-g5-research"
        base = self.mlflow_uri

        def call(path: str, payload: dict[str, Any]) -> dict[str, Any]:
            req = urllib.request.Request(base + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=6) as resp:
                return json.loads(resp.read().decode("utf-8"))

        try:
            search = call("/api/2.0/mlflow/experiments/search", {"max_results": 10, "filter": f"name='{exp_name}'"})
            exps = search.get("experiments") or []
            exp_id = str(exps[0]["experiment_id"]) if exps else str(call("/api/2.0/mlflow/experiments/create", {"name": exp_name})["experiment_id"])
            created = call("/api/2.0/mlflow/runs/create", {"experiment_id": exp_id, "start_time": int(__import__("time").time() * 1000), "tags": [{"key": "huiji.run_id", "value": str(run.get("run_id", ""))}, {"key": "huiji.mode", "value": str(run.get("mode", ""))}]})
            mlflow_run_id = created["run"]["info"]["run_id"]
            call("/api/2.0/mlflow/runs/log-metric", {"run_id": mlflow_run_id, "key": "observed_diff_mean", "value": float((run.get("result") or {}).get("observed_diff_mean", 0.0)), "timestamp": int(__import__("time").time() * 1000), "step": 0})
            return {"configured": True, "logged": True, "experiment_id": exp_id, "run_id": mlflow_run_id}
        except Exception as exc:
            return {"configured": True, "logged": False, "error": repr(exc)}
