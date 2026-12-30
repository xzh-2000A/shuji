"""G5 Temporal activity: execute and record a real research experiment run in PostgreSQL."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from temporalio import activity


@activity.defn(name="huiji.g5.RunExperiment")
def run_experiment_activity(payload: dict) -> dict:
    db_url = os.environ.get("HUIJI_G5_DB_URL") or os.environ.get("HUIJI_G2_DB_URL") or ""
    if not db_url:
        raise RuntimeError("HUIJI_G5_DB_URL is required for G5 experiment activity")
    if payload.get("subject_id") != "self:huiji":
        raise RuntimeError("G5 experiment activity only accepts subject self:huiji")
    from science_pymc.analysis import analyze_materials
    from huiji_research.service import ResearchService

    experiment_id = str(payload["experiment_id"])
    prereg = payload.get("preregistration_id")
    cut_records = payload.get("records") or []
    parameters = payload.get("parameters") or {}
    mode = str(payload.get("mode") or "recompute")
    started = datetime.now(timezone.utc).isoformat()
    service = ResearchService(db_url)
    try:
        existing = service.list_cutpoints(experiment_id)
        if not existing:
            raise RuntimeError("G5 activity requires a registered cutpoint before run")
        cut = existing[-1]
        try:
            result = analyze_materials(cut_records, permutations=int(parameters.get("permutations", 2000)), seed=int(parameters.get("seed", 20261226)), alpha=float(parameters.get("alpha", 0.05)), condition=str(parameters.get("condition", "mean_length")))
            finished = datetime.now(timezone.utc).isoformat()
            run = service.record_run(experiment_id, mode=mode, code_version=str(payload.get("code_version") or "g5-temporal-v1"), environment_ref=str(payload.get("environment_ref") or "Temporal worker + PostgreSQL G1/G5 ledger + .local/workspace/native/materials.json"), inputs_digest=cut["digest"], parameters=parameters, random_seed=parameters.get("seed"), outcome="succeeded", result=result, started_at=started, finished_at=finished, replay_of=payload.get("replay_of"), workflow_id=payload.get("workflow_id"), trace_ref=payload.get("trace_ref"))
        except Exception as exc:  # record failed run, then surface failure to Temporal
            finished = datetime.now(timezone.utc).isoformat()
            service.record_run(experiment_id, mode=mode, code_version=str(payload.get("code_version") or "g5-temporal-v1"), environment_ref=str(payload.get("environment_ref") or "Temporal worker + PostgreSQL"), inputs_digest=cut["digest"], parameters=parameters, random_seed=parameters.get("seed"), outcome="failed", result={"error": repr(exc)}, started_at=started, finished_at=finished, workflow_id=payload.get("workflow_id"), stack_trace=repr(exc))
            raise
    finally:
        service.close()
    return {"run_id": run["run_id"], "experiment_id": experiment_id, "output_digest": run["output_digest"], "outcome": run["outcome"], "mode": run["mode"], "result": result, "preregistration_id": prereg, "started_at": started, "finished_at": finished}
