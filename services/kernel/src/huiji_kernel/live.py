"""G2 真实认知运行循环（枢机 self:huiji）。

不是测试夹具，也不改写内核算法：
- 目标登记与实时观察写入同一个 G1 PostgreSQL 账本；
- 通过真实 Temporal GoalDeadlineTimer 在真实时钟到期后落账 natural neutral observation；
- 轮询尚未评价的 g2.observation，调用 CognitiveKernel.cycle()，由配置的真实模型选择行动；
- 一次新观察到达后先 reflect_latest()，若为 revise_focus 则 commit_reflection() 追加焦点修订，
  同一观察的下一轮 cycle() 会读取 active revisions 改变注意选择；
- 被选择目标对应枢机实际能做的核对（运行栈健康 / G5 网关状态）或 G3 真实行动：
  `g3world` 经 G1 提案、OpenFGA+OPA 授权、Temporal ActionPipeline、Windows AppContainer
  沙箱写世界、独立回读与对账后，把真实结果记为观察；只读目标继续记录真实核对结果。

运行期证据在 .local/runtime/cognition/，账本原件仍在 PostgreSQL G1Store。
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
STATE_DIR = ROOT / ".local" / "runtime" / "cognition"
DB_URL = os.environ.get("HUIJI_G2_DB_URL") or os.environ.get("HUIJI_G3_DB_URL", "")
TEMPORAL_PORT = int(os.environ.get("HUIJI_TEMPORAL_PORT", "57233"))
TEMPORAL_QUEUE = os.environ.get("HUIJI_TEMPORAL_QUEUE", "huiji-runtime")
GATEWAY_URL = os.environ.get("HUIJI_GATEWAY_URL", "http://127.0.0.1:8785")
# 持续运行的周期自检间隔：真实 Temporal durable timer，到点实际采样资源并触发一次 cycle。
# 可在受控验证时用环境变量缩短；长期运行默认 300 秒，非只跑固定几轮的演示参数。
SELF_CHECK_INTERVAL_SECONDS = max(5, int(float(os.environ.get("HUIJI_SELF_CHECK_INTERVAL_SECONDS", "300"))))
SELF_CHECK_STATE_PATH = STATE_DIR / "self_check.json"
SUBJECT_ID = "self:huiji"
ACTION_COOLDOWN_SECONDS = 180.0
G3_WORLD_COOLDOWN_SECONDS = 6 * 3600.0
# 每轮 run_loop 最多处理的待办观察数：process_pending 是同步阻塞调用，若一次遍历全部积压，
# 会堵死循环后段的自检/自我状态/心跳写盘。限额后剩余待办由后续轮次消化，保证状态卡每轮刷新。
PROCESS_PENDING_PER_LOOP = max(1, int(float(os.environ.get("HUIJI_PENDING_PER_LOOP", "1"))))
OPENFGA_URL = os.environ.get("HUIJI_G3_OPENFGA_URL", "http://127.0.0.1:58088")
OPENFGA_STORE = os.environ.get("HUIJI_G3_OPENFGA_STORE", "huiji-runtime")
OPENFGA_STORE_ID = os.environ.get("HUIJI_G3_OPENFGA_STORE_ID", "")
OPENFGA_MODEL_ID = os.environ.get("HUIJI_G3_OPENFGA_MODEL_ID", "")
WORLD_ROOT = os.environ.get("HUIJI_G3_WORLD_ROOT", str(ROOT / ".local" / "runtime" / "world"))

# key -> 真实目标。两个带期限的核对目标让 Temporal 在真实时钟上产生自然的 neutral 到期观察。
GOAL_SPECS: list[dict[str, Any]] = [
    {
        "key": "g3world",
        "title": "在授权后经 G3 沙箱把枢机的一次实际行动写入世界并核对结果",
        "priority": 0.73,
        "due_seconds": None,
    },
    {
        "key": "health",
        "title": "核对《枢机》真实运行栈的服务健康并记录结果",
        "priority": 0.86,
        "due_seconds": None,
    },
    {
        "key": "deadline_a",
        "title": "在首轮实时期限到期时核对真实运行状态",
        "priority": 0.70,
        "due_seconds": 50,
    },
    {
        "key": "deadline_b",
        "title": "在第二轮实时期限到期后复核运行记录与焦点",
        "priority": 0.64,
        "due_seconds": 118,
    },
    {
        "key": "g5data",
        "title": "核对 G5 真实运行数据、预注册版本与复现包",
        "priority": 0.58,
        "due_seconds": None,
    },
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


_TRACE_PATH = STATE_DIR / "events.jsonl"


def _trace(kind: str, **fields: Any) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    row = {"at": _iso(_now()), "pid": os.getpid(), "kind": kind, **fields}
    with open(_TRACE_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    print(json.dumps({"at": row["at"], "kind": kind, **{k: fields[k] for k in fields if k in {"key", "goal_id", "observation_id", "decision_id", "reflection_id", "revision_id", "action", "choice", "signal", "selected", "workflow_id", "error"}}}, ensure_ascii=False), flush=True)


def _heartbeat(phase: str, **extra: Any) -> None:
    _atomic_json(
        STATE_DIR / "heartbeat.json",
        {"pid": os.getpid(), "subject_id": SUBJECT_ID, "at": _iso(_now()), "epoch": time.time(), "phase": phase, **extra},
    )


def write_self_state(store) -> dict[str, Any]:
    """把枢机此刻的第一人称自我状态写到 STATE_DIR/self_state.json，供 DSH 与运行总览共读。"""
    from .self_view import build_self_view

    view = build_self_view(store, subject_id=SUBJECT_ID)
    view["written_at"] = _iso(_now())
    view["pid"] = os.getpid()
    _atomic_json(STATE_DIR / "self_state.json", view)
    return view


def _kernel():
    if not DB_URL:
        raise RuntimeError("HUIJI_G2_DB_URL 未设置，拒绝以内存数据库冒充真实账本")
    from huiji_ledger import G1Store
    from .runtime import CognitiveKernel

    store = G1Store(DB_URL)
    return store, CognitiveKernel(store)


def bootstrap_goals(kernel) -> dict[str, dict[str, Any]]:
    """幂等登记真实目标；保存稳定 goal_id 以便运行重启后继续同一目标。"""
    path = STATE_DIR / "goals.json"
    saved: dict[str, dict[str, Any]] = _load_json(path, {})
    existing_by_title = {str(g.get("title")): g for g in kernel.goals()}
    changed = False
    for spec in GOAL_SPECS:
        key = spec["key"]
        if key in saved and any(str(g.get("goal_id")) == str(saved[key].get("goal_id")) for g in kernel.goals()):
            continue
        found = existing_by_title.get(spec["title"])
        if found is not None:
            saved[key] = {"key": key, "goal_id": found.get("goal_id"), "title": spec["title"], "priority": spec["priority"], "due_at": found.get("due_at"), "reused": True}
            changed = True
            continue
        due_at = _iso(_now() + timedelta(seconds=spec["due_seconds"])) if spec.get("due_seconds") else None
        rec = kernel.register_goal(
            spec["title"],
            priority=spec["priority"],
            due_at=due_at,
            idempotency_key=f"runtime-g5-live-goal-{key}-v1",
            source_ref="runtime://g5-live-20261226",
        )
        saved[key] = {"key": key, "goal_id": rec.get("goal_id"), "title": spec["title"], "priority": spec["priority"], "due_at": due_at, "registered_at": _iso(_now())}
        changed = True
        _trace("goal_registered", key=key, goal_id=rec.get("goal_id"), due_at=due_at, priority=spec["priority"])
    if changed or not path.exists():
        _atomic_json(path, saved)
    return saved


async def bootstrap_timers(goals: dict[str, dict[str, Any]]) -> None:
    """每个带期限目标启动一个真实 Temporal 工作流；已启动的按 workflow id 去重。"""
    path = STATE_DIR / "timers.json"
    started: dict[str, Any] = _load_json(path, {})
    from temporalio.client import Client
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from workflows.temporal.workflows.goal_timer import GoalDeadlineInput

    client = await Client.connect(f"127.0.0.1:{TEMPORAL_PORT}", namespace="default")
    for key in ("deadline_a", "deadline_b"):
        goal = goals.get(key) or {}
        goal_id = str(goal.get("goal_id") or "")
        deadline_iso = str(goal.get("due_at") or "")
        if not goal_id or not deadline_iso or key in started:
            continue
        workflow_id = f"huiji-runtime-deadline-{goal_id}"
        try:
            handle = await client.start_workflow(
                "huiji.g2.GoalDeadlineTimer",
                GoalDeadlineInput(goal_id=goal_id, deadline_iso=deadline_iso, label=str(goal.get("title") or key)),
                id=workflow_id,
                task_queue=TEMPORAL_QUEUE,
            )
            run_id = str(getattr(handle, "first_execution_run_id", "") or "")
            started[key] = {"workflow_id": workflow_id, "run_id": run_id, "goal_id": goal_id, "deadline_iso": deadline_iso, "started_at": _iso(_now())}
            _trace("timer_started", key=key, goal_id=goal_id, workflow_id=workflow_id, deadline_iso=deadline_iso)
        except WorkflowAlreadyStartedError as exc:
            started[key] = {"workflow_id": workflow_id, "goal_id": goal_id, "deadline_iso": deadline_iso, "already_started": True}
            _trace("timer_already_started", key=key, goal_id=goal_id, workflow_id=workflow_id, detail=str(exc))
        _atomic_json(path, started)


def _self_check_ledger(kernel) -> tuple[dict[int, dict[str, Any]], set[str]]:
    ticks = {int((e.get("payload") or {}).get("sequence", 0)): dict(e.get("payload") or {}) for e in kernel.events("g2.self_check_tick")}
    # G2 decision 历史字段用 event_id 指向触发它的 observation（新记录也可能给 observation_id）。
    decided = {str((e.get("payload") or {}).get("observation_id") or (e.get("payload") or {}).get("event_id") or "") for e in kernel.events("g2.decision")}
    decided.discard("")
    return ticks, decided


def _save_self_check(state: dict[str, Any]) -> None:
    _atomic_json(SELF_CHECK_STATE_PATH, state)


async def ensure_self_check(kernel) -> dict[str, Any]:
    """连续链式安排周期自检：当前周期的观察已被真实 cycle 完整决定后才安排下一周期。

    状态在项目内 self_check.json，真实回执和观察在同一 G1 账本；重启恢复当前未完成周期，
    不会重复提交已存在的周期。到期由 Temporal worker 执行活动；cognition 只安排/核对回执。
    """
    state: dict[str, Any] = _load_json(SELF_CHECK_STATE_PATH, {})
    if not state:
        state = {"subject_id": SUBJECT_ID, "interval_seconds": SELF_CHECK_INTERVAL_SECONDS, "next_sequence": 1, "current": None, "history": []}
    state["interval_seconds"] = SELF_CHECK_INTERVAL_SECONDS
    ticks, decided = _self_check_ledger(kernel)
    current = state.get("current")
    if current:
        seq = int(current.get("sequence", 0))
        tick = ticks.get(seq)
        if tick is None:
            return state
        observation_id = str(tick.get("observation_id") or "")
        if observation_id not in decided:
            return state
        history = list(state.get("history") or [])
        if not any(int(h.get("sequence", 0)) == seq for h in history):
            history.append({**tick, "decided_at": _iso(_now()), "decided": True})
            state["history"] = history[-30:]
        state["current"] = None
        state["last_completed_sequence"] = seq
        _save_self_check(state)
        _trace("self_check_cycle_decided", sequence=seq, observation_id=observation_id, tick_id=tick.get("tick_id"), resource_id=tick.get("resource_id"))
        current = None

    from temporalio.client import Client
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from workflows.temporal.workflows.self_check import SelfCheckInput

    seq = int(state.get("next_sequence") or 1)
    workflow_id = f"huiji-runtime-selfcheck-v1-{seq:06d}"
    due_iso = _iso(_now() + timedelta(seconds=SELF_CHECK_INTERVAL_SECONDS))
    client = await Client.connect(f"127.0.0.1:{TEMPORAL_PORT}", namespace="default")
    current = {"sequence": seq, "workflow_id": workflow_id, "due_iso": due_iso, "scheduled_at": _iso(_now()), "interval_seconds": SELF_CHECK_INTERVAL_SECONDS}
    try:
        handle = await client.start_workflow(
            "huiji.g2.SelfCheckTimer",
            SelfCheckInput(sequence=seq, due_iso=due_iso, interval_seconds=SELF_CHECK_INTERVAL_SECONDS),
            id=workflow_id,
            task_queue=TEMPORAL_QUEUE,
        )
        current["run_id"] = str(getattr(handle, "first_execution_run_id", "") or "")
        current["already_started"] = False
        _trace("self_check_scheduled", sequence=seq, workflow_id=workflow_id, due_iso=due_iso, interval_seconds=SELF_CHECK_INTERVAL_SECONDS)
    except WorkflowAlreadyStartedError:
        current["already_started"] = True
        existing = ticks.get(seq)
        if existing:
            current["run_id"] = existing.get("run_id")
        _trace("self_check_already_scheduled", sequence=seq, workflow_id=workflow_id, due_iso=due_iso)
    state["current"] = current
    state["next_sequence"] = seq + 1
    _save_self_check(state)
    return state


def _goal_keys(goals: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {str(v.get("goal_id")): k for k, v in goals.items()}


def _health_probe(kernel, goals: dict[str, dict[str, Any]]):
    """真实只读探针：调用运行器 status，读取各服务健康、Ollama 模型和投影读数。"""
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "runtime.py"), "status"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    try:
        doc = json.loads(proc.stdout)
    except Exception as exc:  # noqa: BLE001
        content = f"运行栈健康探针失败：status 返回码={proc.returncode}，无法解析输出（{type(exc).__name__}: {exc}）"
        rec = kernel.record_observation(signal="threat", content=content, source="runtime.action.health_probe", goal_id=goals["health"]["goal_id"])
        return rec, {"ok": False, "error": content}
    services = doc.get("services", {})
    healthy = bool(services) and all(bool(v) for v in services.values())
    state = "|".join(f"{k}={'ok' if v else 'DOWN'}" for k, v in services.items())
    models = ",".join(str(m) for m in doc.get("ollama_models", [])) or "none"
    counts = doc.get("projection_counts") or {}
    content = (
        f"运行栈健康探针（枢机 self:huiji，真实时钟 {doc.get('at')}）：{state}；"
        f"Ollama 模型={models}；投影读数={json.dumps(counts, ensure_ascii=False)}；"
        f"status 返回码={proc.returncode}。"
    )
    rec = kernel.record_observation(signal="progress" if healthy else "threat", content=content, source="runtime.action.health_probe", goal_id=goals["health"]["goal_id"])
    return rec, {"ok": healthy, "services": services, "models": models, "status_rc": proc.returncode}


def _g5_readonly_check(kernel, goals: dict[str, dict[str, Any]]):
    """真实只读 HTTP 核对 Gateway 的 G5 研究台与共同工坊状态。"""
    headers = {"x-huiji-subject": SUBJECT_ID}
    docs: dict[str, dict[str, Any]] = {}
    raw: dict[str, bytes] = {}
    try:
        for name, path in (("health", "/api/health"), ("research", "/api/research/state"), ("workshop", "/api/workshop/state")):
            req = urllib.request.Request(GATEWAY_URL.rstrip("/") + path, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read()
                if resp.status != 200:
                    raise RuntimeError(f"{path} HTTP {resp.status}")
                raw[name] = body
                docs[name] = json.loads(body.decode("utf-8"))
        r = docs["research"]
        w = docs["workshop"]
        subject_ok = docs["health"].get("subject_id") == SUBJECT_ID and r.get("subject_id") == SUBJECT_ID and w.get("subject_id") == SUBJECT_ID
        counts = {
            "research_questions": len(r.get("questions") or []),
            "preregistrations": len(r.get("preregistrations") or []),
            "experiments": len(r.get("experiments") or []),
            "runs": len(r.get("runs") or []),
            "findings": len(r.get("findings") or []),
            "packs": len(r.get("packs") or []),
            "verifications": len(r.get("verifications") or []),
            "workshop_drafts": len(w.get("drafts") or []),
            "workshop_comparisons": len(w.get("comparisons") or []),
            "workshop_restorations": len(w.get("restorations") or []),
        }
        total = r.get("materials_total")
        progress = subject_ok and total == 0 and counts["research_questions"] >= 1 and counts["runs"] >= 1 and counts["packs"] >= 1
        content = (
            f"G5 真实只读核对（枢机 self:huiji，Gateway {GATEWAY_URL}）：health/research/workshop 均 HTTP 200；"
            f"归属一致={subject_ok}；materials_total={total}；读数={json.dumps(counts, ensure_ascii=False)}；"
            f"research_state_sha256={hashlib.sha256(raw['research']).hexdigest()[:16]}；workshop_state_sha256={hashlib.sha256(raw['workshop']).hexdigest()[:16]}。"
        )
        rec = kernel.record_observation(signal="progress" if progress else "threat", content=content, source="runtime.action.g5_readonly_check", goal_id=goals["g5data"]["goal_id"])
        return rec, {"ok": progress, "counts": counts, "materials_total": total}
    except Exception as exc:  # noqa: BLE001
        content = f"G5 真实只读核对失败：{type(exc).__name__}: {exc}"
        rec = kernel.record_observation(signal="threat", content=content, source="runtime.action.g5_readonly_check", goal_id=goals["g5data"]["goal_id"])
        return rec, {"ok": False, "error": content}


def _g3_world_write(kernel, goals: dict[str, dict[str, Any]], request_key: str):
    """枢机 self:huiji 的真实 G3 行动链：G1 提案 → OpenFGA 授权 → Temporal ActionPipeline
    → Windows AppContainer 沙箱写世界 → 独立回读 → 对账，并把真实结果写为新观察。"""
    store = None
    try:
        from concurrent.futures import ThreadPoolExecutor

        from huiji_ledger import G1Store

        if not DB_URL:
            raise RuntimeError("HUIJI_G3_DB_URL 未设置")
        if not OPENFGA_STORE_ID or not OPENFGA_MODEL_ID:
            raise RuntimeError("运行器尚未提供持久 OpenFGA 的 store_id / model_id")
        policy_dir = str(ROOT / "integrations" / "policy_opena")
        if policy_dir not in sys.path:
            sys.path.insert(0, policy_dir)
        from adapter import OpenFgaClient, PolicyEngine

        store = G1Store(DB_URL)
        fga = OpenFgaClient(base_url=OPENFGA_URL, store_name=OPENFGA_STORE)
        fga.store_id = OPENFGA_STORE_ID
        fga.model_id = OPENFGA_MODEL_ID
        engine = PolicyEngine(fga=fga)
        stamp = _now().strftime("%Y%m%dT%H%M%SZ")
        rel_path = "huiji/runtime-checkpoint.md"
        content = (
            "# 枢机 G3 实际行动留痕\n\n"
            f"- 主体：枢机 `{SUBJECT_ID}`\n"
            f"- 世界时间（UTC）：{stamp}\n"
            f"- 请求键：`{request_key}`\n"
            "- 写入路径：经 G3 `ActionPipelineWorkflow` 的授权、AppContainer 执行、独立回读与对账。\n"
            "- 边界：这是枢机在本机上的行动产物，不冒充外部第三人授权或真实用户验收。\n"
        )
        action = store.propose_action(
            "world.write",
            "world://huiji/runtime-checkpoint.md",
            {"purpose": "world.artifact.write", "path": rel_path, "content": content},
            idempotency_key=request_key,
        )
        action_id = str(action["id"])
        relation = engine.grant_relation(SUBJECT_ID, action_id)
        wf_id = "huiji-runtime-g3-" + hashlib.sha256(action_id.encode("utf-8")).hexdigest()[:20]

        async def _run_pipeline() -> dict[str, Any]:
            from temporalio.client import Client
            from temporalio.exceptions import WorkflowAlreadyStartedError
            from workflows.temporal.workflows.action_pipeline import ActionPipelineInput, ActionPipelineWorkflow

            client = await Client.connect(f"127.0.0.1:{TEMPORAL_PORT}", namespace="default")
            try:
                handle = await client.start_workflow(
                    ActionPipelineWorkflow.run,
                    ActionPipelineInput(action_id=action_id),
                    id=wf_id,
                    task_queue=TEMPORAL_QUEUE,
                )
            except WorkflowAlreadyStartedError:
                handle = client.get_workflow_handle(wf_id)
            raw = await asyncio.wait_for(handle.result(), timeout=150)
            desc = await handle.describe()
            return {"workflow_id": wf_id, "execution_status": desc.status.name, "result": raw if isinstance(raw, dict) else dict(raw)}

        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(asyncio.run, _run_pipeline()).result(timeout=170)
        r = done.get("result", {})
        receipt = r.get("receipt") or {}
        attempt = receipt.get("attempt") or {}
        sandbox = attempt.get("sandbox") or {}
        readback = r.get("readback") or {}
        reconciliation = r.get("reconciliation") or {}
        disk_path = Path(WORLD_ROOT) / rel_path
        disk_text = disk_path.read_text(encoding="utf-8") if disk_path.exists() else None
        ok = (
            r.get("effect") == "allow"
            and r.get("executed") is True
            and r.get("raw_status") == "ok"
            and receipt.get("stage") == "executed"
            and readback.get("matched") is True
            and reconciliation.get("status") == "matched"
            and r.get("final_status") == "matched"
            and done.get("execution_status") == "COMPLETED"
            and disk_text == content
        )
        detail = {
            "ok": ok,
            "action_id": action_id,
            "workflow_id": done.get("workflow_id"),
            "execution_status": done.get("execution_status"),
            "effect": r.get("effect"),
            "final_status": r.get("final_status"),
            "openfga": {"relation": relation, "store_id": fga.store_id, "authorization_model_id": fga.model_id},
            "receipt_stage": receipt.get("stage"),
            "sandbox": sandbox,
            "readback_matched": readback.get("matched"),
            "reconciliation": reconciliation,
            "world_file": str(disk_path),
            "world_file_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "host_file_verified": disk_text == content,
        }
        obs_content = (
            f"G3 真实行动核对（枢机 {SUBJECT_ID}，世界时间 {stamp}）：action={action_id}；"
            f"Temporal={done.get('workflow_id')} 状态={done.get('execution_status')}；"
            f"OpenFGA store={fga.store_id} model={fga.model_id}；OPA/策略结果 effect={r.get('effect')}；"
            f"沙箱={sandbox.get('kind')} network={sandbox.get('network')}；"
            f"receipt={receipt.get('stage')}；readback.matched={readback.get('matched')}；"
            f"reconciliation={reconciliation.get('status')}；写入文件 {rel_path} 宿主核对={disk_text == content}；"
            f"sha256={detail['world_file_sha256'][:16]}。"
        )
        rec = kernel.record_observation(
            signal="progress" if ok else "threat",
            content=obs_content,
            source="runtime.action.g3_world_write",
            goal_id=goals["g3world"]["goal_id"],
        )
        return rec, detail
    except Exception as exc:  # noqa: BLE001
        detail = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "request_key": request_key}
        rec = kernel.record_observation(
            signal="threat",
            content=f"G3 真实行动未完成（枢机 {SUBJECT_ID}）：{detail['error']}",
            source="runtime.action.g3_world_write",
            goal_id=goals.get("g3world", {}).get("goal_id"),
        )
        return rec, detail
    finally:
        if store is not None:
            with contextlib.suppress(Exception):
                store.close()


def _perform_action(kernel, goals: dict[str, dict[str, Any]], selected_goal_id: str | None, cooldown: dict[str, float], decision: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """执行模型选择的目标对应动作，并把动作结果写为同一目标上的新观察。

    attend_selected_goal 与 continue_selected_goal 都表示模型选择推进注意选中的目标；
    是否产生真实可执行的只读动作由目标本身决定。已行动/冷却中的决定不重复执行。
    """
    key = _goal_keys(goals).get(str(selected_goal_id))
    if key not in {"health", "g5data", "g3world"}:
        return None
    decision_id = str((decision or {}).get("decision_id") or "")
    actions_path = STATE_DIR / "actions.json"
    done: dict[str, Any] = _load_json(actions_path, {})
    if decision_id and decision_id in done:
        return None
    last = float(cooldown.get(key, 0.0))
    effective_cooldown = G3_WORLD_COOLDOWN_SECONDS if key == "g3world" else ACTION_COOLDOWN_SECONDS
    if time.time() - last < effective_cooldown:
        if decision_id:
            done[decision_id] = {"key": key, "goal_id": selected_goal_id, "status": "cooldown_skipped", "at": _iso(_now())}
            _atomic_json(actions_path, done)
        _trace("action_cooldown", key=key, goal_id=selected_goal_id, decision_id=decision_id)
        return None
    # 先登记冷却时间，避免同一次行动在下一 tick 因异常被重复触发。
    cooldown[key] = time.time()
    _atomic_json(STATE_DIR / "cooldowns.json", cooldown)
    if key == "health":
        rec, detail = _health_probe(kernel, goals)
    elif key == "g3world":
        rec, detail = _g3_world_write(kernel, goals, f"runtime-g3-world-{decision_id or 'nokey'}")
    else:
        rec, detail = _g5_readonly_check(kernel, goals)
    if decision_id:
        done[decision_id] = {"key": key, "goal_id": selected_goal_id, "status": "recorded", "observation_id": rec.get("record_id"), "signal": rec.get("signal"), "at": _iso(_now()), "detail": detail}
        _atomic_json(actions_path, done)
    _trace("action_result", key=key, goal_id=selected_goal_id, decision_id=decision_id, observation_id=rec.get("record_id"), signal=rec.get("signal"), source=rec.get("source"), detail=detail)
    return {"observation_id": rec.get("record_id"), "signal": rec.get("signal"), "detail": detail}


def _live_action_expectation(decision: dict[str, Any], observation: dict[str, Any]) -> str | None:
    """Only compare a concrete action's real outcome with that same decision's expectation.

    Deadline/self-check ticks are new occasions for a cycle, not outcomes of the previous
    action.  Observations written by another goal's action are also not evidence about
    this decision.  For a matching runtime action, success (progress) is the expectation
    whether the option was attend_selected_goal or continue_selected_goal; a threat is a
    genuine discrepancy.  None means: do not manufacture a reflection or revision.
    """
    action = str(decision.get("action") or "")
    if action not in {"attend_selected_goal", "continue_selected_goal"}:
        return None
    source = str(observation.get("source") or "")
    if not source.startswith("runtime.action."):
        return None
    if str(observation.get("goal_id") or "") != str(decision.get("goal_id") or ""):
        return None
    return "progress"


def _misattributed_revision_reason(decision: dict[str, Any] | None, observation: dict[str, Any] | None, reflection: dict[str, Any] | None) -> str | None:
    """Explain why an old revision's expectation/attribution does not match its own evidence."""
    if decision is None or observation is None or reflection is None:
        return "missing_original_decision_observation_or_reflection"
    dgoal = str(decision.get("goal_id") or "")
    ogoal = str(observation.get("goal_id") or "")
    source = str(observation.get("source") or "")
    action = str(decision.get("action") or "")
    if ogoal != dgoal:
        return f"observation_goal_mismatch: decision goal {dgoal or '<none>'} but observation goal {ogoal or '<none>'} from {source}"
    if not source.startswith("runtime.action."):
        return f"non_action_observation_attributed_to_prior_action: {source}"
    if action in {"attend_selected_goal", "continue_selected_goal"} and str(observation.get("signal") or "") == "progress" and str(reflection.get("expected") or "") != "progress":
        return "successful_selected_goal_action_compared_with_neutral_expectation"
    return None


def repair_causal_revisions(kernel) -> list[dict[str, Any]]:
    """Retract (never delete) prior focus revisions built on mismatched attribution."""
    decisions = {str((e.get("payload") or {}).get("decision_id")): dict(e.get("payload") or {}) for e in kernel.events("g2.decision")}
    observations = {str((e.get("payload") or {}).get("record_id")): dict(e.get("payload") or {}) for e in kernel.events("g2.observation")}
    reflections = {str((e.get("payload") or {}).get("reflection_id")): dict(e.get("payload") or {}) for e in kernel.events("g2.reflection")}
    retracted = {str(r.get("target_revision_id")) for r in kernel.revision_retractions() if r.get("status", "retracted") == "retracted"}
    results: list[dict[str, Any]] = []
    for event in kernel.events("g2.focus_revision"):
        rev = dict(event.get("payload") or {})
        rid = str(rev.get("revision_id") or "")
        if not rid or rid in retracted:
            continue
        reflection = reflections.get(str(rev.get("source_reflection_id") or ""))
        decision = decisions.get(str((reflection or {}).get("decision_id") or rev.get("source_decision_id") or ""))
        observation = observations.get(str((reflection or {}).get("observation_id") or ""))
        problem = _misattributed_revision_reason(decision, observation, reflection)
        if problem is None:
            continue
        refs = [
            f"g2.focus_revision:{rid}",
            f"g2.decision:{(decision or {}).get('decision_id', '')}",
            f"g2.observation:{(observation or {}).get('record_id', '')}",
            f"g2.reflection:{(reflection or {}).get('reflection_id', '')}",
        ]
        correction = kernel.retract_focus_revision(
            rid,
            reason=(
                "旧 live 循环把因果不匹配的观察与上一决定比较，造成错误降权；按同一账本原始决定/观察/反思核对后撤回其未来适用性。"
                f"核验问题={problem}。"
            ),
            evidence_refs=refs,
        )
        results.append(correction)
        _trace("focus_revision_retracted", revision_id=rid, goal_id=rev.get("goal_id"), retraction_id=correction.get("retraction_id"), reason=problem, replayed=correction.get("replayed"))
    return results


def _decision_guess_id(kernel, decision_id: str | None) -> str | None:
    """该决定形成时登记过的猜测（g2.guess），按 source_decision_id 关联，不跨决定比较。"""
    if not decision_id:
        return None
    for guess in kernel.guesses():
        if str(guess.get("source_decision_id") or "") == str(decision_id):
            return str(guess.get("guess_id") or "") or None
    return None


def _record_cycle_experience(kernel, obs: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
    """经历：把这一轮真实经过（观察→评价→注意→审议→决定）追加为不可变 experience 记忆。"""
    decision = result.get("decision", {}) or {}
    attention = result.get("attention", {}) or {}
    affect_state = result.get("affect_state", {}) or {}
    appraisal = result.get("appraisal", {}) or {}
    emotions = affect_state.get("emotions") or []
    emo_text = "、".join(f"{e.get('type')}（强度 {e.get('intensity')}）" for e in emotions[:3]) or "此刻没有明显情绪涌上来"
    content = (
        f"经历：观察到「{str(obs.get('content') or '')[:200]}」（信号 {obs.get('signal')}，来源 {obs.get('source')}，目标 {obs.get('goal_id')}）。"
        f"我的评价：心情 {affect_state.get('mood')}，{emo_text}。"
        f"注意选中 {attention.get('selected')}；经审议后决定 {decision.get('action')}（目标 {decision.get('goal_id')}，由 {decision.get('selected_by')} 选择）："
        f"{str(decision.get('rationale') or '')[:300]}"
    )
    try:
        mem = kernel.record_experience(
            content=content,
            source="kernel.live.cycle",
            certainty="unverified",
            evidence_refs=[
                f"g2.observation:{obs.get('record_id')}",
                f"g2.appraisal:{appraisal.get('appraisal_id')}",
                f"g2.attention:{attention.get('attention_id')}",
                f"g2.decision:{decision.get('decision_id')}",
            ],
            idempotency_key=f"g2:experience:{obs.get('record_id')}",
        )
    except Exception as exc:  # noqa: BLE001
        _trace("experience_record_failed", observation_id=obs.get("record_id"), error=f"{type(exc).__name__}: {exc}")
        return None
    _trace(
        "experience_recorded",
        observation_id=obs.get("record_id"),
        memory_id=mem.get("memory_id") or mem.get("id"),
        decision_id=decision.get("decision_id"),
        replayed=bool(mem.get("replayed", False)),
    )
    return mem


def _record_action_guess(kernel, goals: dict[str, dict[str, Any]], obs: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
    """猜测：决定推进一个可执行目标时，记下「随后的行动结果观察是 progress」这一可错预测。"""
    decision = result.get("decision", {}) or {}
    action = str(decision.get("action") or "")
    if action not in {"attend_selected_goal", "continue_selected_goal"}:
        return None
    key = _goal_keys(goals).get(str(decision.get("goal_id") or ""))
    if key not in {"health", "g5data", "g3world"}:
        return None
    titles = {str(v.get("goal_id")): v.get("title") for v in goals.values()}
    title = str(titles.get(str(decision.get("goal_id") or ""), decision.get("goal_id") or ""))
    try:
        guess = kernel.record_guess(
            content=f"我猜：按决定 {decision.get('decision_id')} 推进目标「{title}」后，随之而来的行动结果观察会是 progress（有进展）。",
            expected_signal="progress",
            about=title,
            goal_id=decision.get("goal_id"),
            observation_id=obs.get("record_id"),
            source_decision_id=decision.get("decision_id"),
            basis_refs=[
                f"g2.observation:{obs.get('record_id')}",
                f"g2.deliberation:{(result.get('deliberation', {}) or {}).get('deliberation_id')}",
                f"g2.decision:{decision.get('decision_id')}",
            ],
            idempotency_key=f"g2:guess:{decision.get('decision_id')}",
        )
    except Exception as exc:  # noqa: BLE001
        _trace("guess_record_failed", decision_id=decision.get("decision_id"), error=f"{type(exc).__name__}: {exc}")
        return None
    _trace("guess_recorded", guess_id=guess.get("guess_id"), decision_id=decision.get("decision_id"), goal_id=decision.get("goal_id"), expected_signal="progress", replayed=bool(guess.get("replayed", False)))
    return guess


def _record_idle_as_wait(kernel, obs: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
    """自主：真实模型在无人指令下选择不推进任何目标时，记为一次自我发起的等待（g2.self_initiated）。"""
    decision = result.get("decision", {}) or {}
    if str(decision.get("action") or "") != "idle" or decision.get("selected_by") != "model_deliberation":
        return None
    from .self_initiation import SelfInitiation

    attention = result.get("attention", {}) or {}
    try:
        rec = SelfInitiation(kernel.ledger).choose(
            "wait",
            detail=f"本轮经真实模型审议选择 idle（不推进任何目标），对象观察 {obs.get('record_id')}；由运行循环自行到来，无外部指令。",
            reason=str(decision.get("rationale") or "没有可推进的目标，选择等待下一事件")[:400],
            related_goal_id=attention.get("selected"),
            basis_refs=[f"g2.observation:{obs.get('record_id')}", f"g2.decision:{decision.get('decision_id')}"],
            idempotency_key=f"g2:self_initiated:{decision.get('decision_id')}",
        )
    except Exception as exc:  # noqa: BLE001
        _trace("self_initiated_record_failed", decision_id=decision.get("decision_id"), error=f"{type(exc).__name__}: {exc}")
        return None
    _trace("self_initiated_recorded", initiative_id=rec.get("initiative_id"), initiative_kind="wait", decision_id=decision.get("decision_id"))
    return rec


def process_pending(kernel, goals: dict[str, dict[str, Any]], cooldown: dict[str, float]) -> bool:
    """处理尚未 cycle 的观察；每个自然或行动产生的观察只评价一次。"""
    worked = False
    # 一次算出已评价的观察与待办快照：旧写法在每条观察上都重查 appraisal/decision/reflection，
    # 历史越长启动扫描越慢（628 条观察约 2.5 分钟才进入第一轮真实模型审议）。
    # 每个待办观察开始处理时仍现查 decisions/reflected，语义与旧写法一致。
    # 评价可先由 DSH 经网关单独完成（kernel.appraise），故待办以“是否已有决定”为准：
    # 已有评价但还没有决定的观察仍进入 cycle()，cycle() 会复用那次评价（不重复衰减/写入）。
    # 决定事件的观察标识口径与 ensure_self_check（212 行）对齐：新记录写 observation_id，
    # 历史 build_decision 记录落在 event_id（=观察 record_id）；两者都取，避免已决定观察被重复 cycle。
    decided = {str((p.get("observation_id") or p.get("event_id") or "")) for p in (dict(e.get("payload", {})) for e in kernel.events("g2.decision"))}
    pending_observations: list[dict[str, Any]] = []
    for event in kernel.events("g2.observation"):
        obs = dict(event.get("payload", {}))
        oid = str(obs.get("record_id") or "")
        if oid and oid not in decided:
            pending_observations.append(obs)
    processed_this_loop = 0
    for obs in pending_observations:
        if processed_this_loop >= PROCESS_PENDING_PER_LOOP:
            break
        processed_this_loop += 1
        oid = str(obs.get("record_id") or "")
        decided.add(oid)
        decisions = [dict(e.get("payload", {})) for e in kernel.events("g2.decision")]
        reflected = {str(p.get("observation_id")) for p in (dict(e.get("payload", {})) for e in kernel.events("g2.reflection"))}
        worked = True
        _trace("observation_detected", observation_id=oid, source=obs.get("source"), signal=obs.get("signal"), goal_id=obs.get("goal_id"), content=obs.get("content"))

        # 只有同一决定所发起行动的真实结果才能与该决定的预期比较；周期自检、
        # 外部期限或别个目标的行动不是上一决定的成败证据，不制造反思或降权。
        expectation: str | None = None
        if decisions and oid not in reflected and decisions[-1].get("observation_id") != oid:
            expectation = _live_action_expectation(decisions[-1], obs)
        if expectation is not None:
            reflection = kernel.reflect_latest(oid, expected_signal=expectation)
            _trace(
                "reflection_recorded",
                observation_id=oid,
                reflection_id=reflection.get("reflection_id"),
                decision_id=reflection.get("decision_id"),
                decision_goal_id=reflection.get("decision_goal_id"),
                expected=reflection.get("expected"),
                observed=reflection.get("observed"),
                discrepancy=reflection.get("discrepancy"),
                revision_candidate=reflection.get("revision_candidate"),
            )
            if reflection.get("discrepancy"):
                # 反例：决定时登记的猜测预期 progress，真实结果观察却不是 progress（或不符该预期）。
                # 只否定这条猜测，原猜测保留；随后提交的焦点修订照旧。
                prior_decision_id = decisions[-1].get("decision_id")
                guess_id = _decision_guess_id(kernel, prior_decision_id)
                if guess_id:
                    counterexample = kernel.record_counterexample(
                        guess_id=guess_id,
                        description=(
                            f"对决定 {prior_decision_id} 的猜测预期信号为 {reflection.get('expected')}，"
                            f"真实结果观察 {oid} 的信号为 {reflection.get('observed')}，预期不成立。"
                        ),
                        evidence_refs=[
                            f"g2.guess:{guess_id}",
                            f"g2.observation:{oid}",
                            f"g2.reflection:{reflection.get('reflection_id')}",
                            f"g2.decision:{prior_decision_id}",
                        ],
                        idempotency_key=f"g2:counterexample:{reflection.get('reflection_id')}",
                    )
                    _trace(
                        "counterexample_recorded",
                        observation_id=oid,
                        counterexample_id=counterexample.get("counterexample_id"),
                        hypothesis_ref=guess_id,
                        description=counterexample.get("description"),
                    )
                commit = kernel.commit_reflection(reflection.get("reflection_id"))
                _trace(
                    "reflection_commit",
                    observation_id=oid,
                    reflection_id=reflection.get("reflection_id"),
                    committed=commit.get("committed"),
                    reason=commit.get("reason"),
                    revision_id=commit.get("revision_id"),
                    goal_id=commit.get("goal_id"),
                    priority_delta=commit.get("priority_delta"),
                )
        elif decisions and oid not in reflected and decisions[-1].get("observation_id") != oid:
            _trace(
                "reflection_not_attributed",
                observation_id=oid,
                source=obs.get("source"),
                observation_goal_id=obs.get("goal_id"),
                prior_decision_id=decisions[-1].get("decision_id"),
                prior_decision_goal_id=decisions[-1].get("goal_id"),
                prior_action=decisions[-1].get("action"),
                reason="observation_is_not_outcome_of_prior_action_on_same_goal",
            )

        result = kernel.cycle(oid)
        attention = result.get("attention", {})
        deliberation = result.get("deliberation", {})
        decision = result.get("decision", {})
        model = deliberation.get("model", {})
        _trace(
            "cycle_completed",
            observation_id=oid,
            attention_id=attention.get("attention_id"),
            selected=attention.get("selected"),
            candidates=[{"goal_id": c.get("goal_id"), "title": c.get("title"), "score": c.get("score"), "priority": c.get("priority")} for c in (attention.get("candidates") or [])],
            revisions=[r.get("revision_id") for r in (result.get("reflection_revisions") or [])],
            deliberation_id=deliberation.get("deliberation_id"),
            engine=deliberation.get("engine"),
            real_model_call=deliberation.get("real_model_call"),
            model_name=model.get("name"),
            model_base_url=model.get("base_url"),
            model_prompt_version=model.get("prompt_version"),
            model_latency_ms=model.get("latency_ms"),
            model_attempts=model.get("attempts"),
            model_raw_text=(model.get("raw_text") or "")[:1200],
            choice=deliberation.get("model_choice"),
            rationale=deliberation.get("rationale"),
            confidence=deliberation.get("confidence"),
            decision_id=decision.get("decision_id"),
            decision_action=decision.get("action"),
            decision_goal_id=decision.get("goal_id"),
            selected_by=decision.get("selected_by"),
            subject_memory_hits=(result.get("subject_memory", {}).get("hits") if isinstance(result.get("subject_memory"), dict) else None),
        )
        # R1：同一轮真实循环留下的经历（memories.experience）、可错猜测（g2.guess）与自主等待（g2.self_initiated）。
        _record_cycle_experience(kernel, obs, result)
        _record_action_guess(kernel, goals, obs, result)
        _record_idle_as_wait(kernel, obs, result)
        action = str(decision.get("action") or "")
        if action in {"attend_selected_goal", "continue_selected_goal"}:
            _perform_action(kernel, goals, decision.get("goal_id"), cooldown, decision=decision)
    return worked


def reconcile_latest_decision(kernel, goals: dict[str, dict[str, Any]], cooldown: dict[str, float]) -> bool:
    """运行循环重启后的恢复：若最新决定已选择可执行目标但尚未行动，则补执行一次。"""
    decisions = [dict(e.get("payload", {})) for e in kernel.events("g2.decision")]
    if not decisions:
        return False
    decision = decisions[-1]
    if str(decision.get("action") or "") not in {"attend_selected_goal", "continue_selected_goal"}:
        return False
    key = _goal_keys(goals).get(str(decision.get("goal_id")))
    if key not in {"health", "g5data", "g3world"}:
        return False
    before = len(_load_json(STATE_DIR / "actions.json", {}))
    action = _perform_action(kernel, goals, decision.get("goal_id"), cooldown, decision=decision)
    after = len(_load_json(STATE_DIR / "actions.json", {}))
    return after > before or action is not None


def _inventory(kernel) -> dict[str, Any]:
    def payloads(kind: str) -> list[dict]:
        return [dict(e.get("payload", {})) for e in kernel.events(kind)]

    return {
        "goals": [{"goal_id": g.get("goal_id"), "title": g.get("title"), "priority": g.get("priority"), "due_at": g.get("due_at")} for g in kernel.goals()],
        "observations": payloads("g2.observation"),
        "appraisals": payloads("g2.appraisal"),
        "attention": payloads("g2.attention"),
        "deliberations": payloads("g2.deliberation"),
        "decisions": payloads("g2.decision"),
        "reflections": payloads("g2.reflection"),
        "focus_revisions": payloads("g2.focus_revision"),
    }


def _dsh_model_status() -> dict[str, Any] | None:
    """只读查询网关的 DSH 宿主模型桥状态；不可达或返回异常时返回 None（不伪造模型绑定）。"""
    try:
        req = urllib.request.Request(
            GATEWAY_URL.rstrip("/") + "/api/dsh/model/status",
            headers={"x-huiji-subject": SUBJECT_ID},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:  # noqa: S310 - 本机网关固定地址
            doc = json.loads(resp.read().decode("utf-8"))
        return doc if isinstance(doc, dict) and doc.get("ok") is True else None
    except Exception:  # noqa: BLE001
        return None


def sync_continuity(kernel, *, force: bool = False) -> dict[str, Any]:
    """把同一个真实账本中的认知/行动经历同步为 G4 连续性记录。

    只在真实 G2 事件计数或最新观察变化时追加新版本；不修改旧版、不伪装成
    外部验收或意识证明。首次同步登记模型绑定、运行记忆、带来源自传、行为倾向
    证据和首个连续性快照；此后新经历到达时以追加记忆修订 + 新版自传/快照延续。
    """
    from .continuity import ContinuityKernel
    from .deliberation.model import cognition_model_mode

    c = ContinuityKernel(kernel.ledger, memory=kernel.memory)
    baseline = c.register_subject_baseline()
    binding = c.active_binding()
    if cognition_model_mode() == "dsh":
        # 直接接入 DSH：连续性绑定只认真实参与过审议的 DSH 宿主模型（provider/model 由 DSH 自报）。
        status = _dsh_model_status()
        last = (status or {}).get("last") or {}
        if not (last.get("ok") and last.get("provider") and last.get("model")):
            return {"changed": False, "reason": "awaiting_first_dsh_host_model_deliberation"}
        host_provider = str(last.get("provider"))[:120]
        host_model = str(last.get("model"))[:160]
        label = f"{host_provider}/{host_model}"
        if binding is None or binding.get("provider") != "dsh" or binding.get("model") != label:
            binding = c.register_model_binding(
                provider="dsh",
                model=label,
                base_url=f"dsh://{host_provider}",
                role="active",
                reason="绑定 DSH 宿主当前默认模型：它由 DSH llm 服务真实完成《枢机》运行循环的本轮审议；模型由 DSH 运行时提供，不改变主体 self:huiji 的归属。",
                metadata={
                    "runtime": "scripts/runtime.py",
                    "engine": "huiji_kernel.live",
                    "binding_scope": "dsh-host-model",
                    "host_provider": host_provider,
                    "host_model": host_model,
                    "deliberation_request_id": str(last.get("request_id") or ""),
                },
                idempotency_key=f"runtime-g4-live-bind-dsh-{host_provider}-{host_model}-v1",
            )
    elif binding is None or binding.get("provider") != "ollama" or binding.get("model") != "qwen2.5:3b":
        binding = c.register_model_binding(
            provider="ollama",
            model="qwen2.5:3b",
            base_url=os.environ.get("HUIJI_MODEL_BASE_URL", "http://127.0.0.1:11434/v1"),
            role="active",
            reason="绑定 scripts/runtime.py 实际运行的本机 Ollama 推理模型；模型不改变主体 self:huiji 的归属。",
            metadata={"runtime": "scripts/runtime.py", "engine": "huiji_kernel.live", "binding_scope": "local-live-run"},
            idempotency_key="runtime-g4-live-bind-ollama-qwen2.5-3b-v1",
        )

    def payloads(kind: str) -> list[dict]:
        return [dict(e.get("payload", {})) for e in kernel.events(kind)]

    observations = payloads("g2.observation")
    appraisals = payloads("g2.appraisal")
    deliberations = payloads("g2.deliberation")
    decisions = payloads("g2.decision")
    reflections = payloads("g2.reflection")
    revisions = payloads("g2.focus_revision")
    latest_obs = observations[-1] if observations else {}
    fingerprint = (
        f"obs={len(observations)};appr={len(appraisals)};delib={len(deliberations)};"
        f"dec={len(decisions)};refl={len(reflections)};rev={len(revisions)};"
        f"last_obs={latest_obs.get('record_id', '')}"
    )
    marker = f"runtime://g4-live/fingerprint/{fingerprint}"
    latest_auto = c.latest("g4.autobiography")
    if latest_auto is not None and marker in list(latest_auto.get("source_refs") or []) and not force:
        return {"changed": False, "fingerprint": fingerprint, "autobiography_id": latest_auto.get("autobiography_id"), "snapshot_id": (c.latest("g4.continuity_snapshot") or {}).get("snapshot_id")}

    g3_success = next((o for o in reversed(observations) if o.get("source") == "runtime.action.g3_world_write" and o.get("signal") == "progress"), None)
    action_ref = ""
    if g3_success is not None:
        text = str(g3_success.get("content") or "")
        action_ref = text.split("action=", 1)[1].split("；", 1)[0] if "action=" in text else ""
    auto_version = int(latest_auto.get("version") or 0) + 1 if latest_auto else 1
    now_text = _iso(_now())
    mem = c.store.list_memories(SUBJECT_ID)
    runtime_memories = [m for m in mem if str(m.get("source") or "").startswith("runtime://g4-live/memory/")]
    memory_body = (
        f"截至 {now_text}，我的真实运行账本记录了 {len(observations)} 次观察、{len(appraisals)} 次评价、"
        f"{len(deliberations)} 次模型参与审议、{len(decisions)} 次决定、{len(reflections)} 次反思与 {len(revisions)} 次焦点修订。"
        + (f"其中 G3 世界写入行动 {action_ref} 经授权、沙箱执行、独立回读与对账成功。" if g3_success is not None else "尚无独立回读确认的 G3 世界写入。")
        + "这是对自身工程经历的有来源记录，不是外部验收、独立科学结论或意识证明。"
    )
    if runtime_memories:
        previous_memory = runtime_memories[-1]
        mem_record = c.revise_memory(
            previous_memory_id=str(previous_memory.get("memory_id") or previous_memory.get("id")),
            new_content=memory_body,
            reason="同一枢机在真实运行中新增观察/评价/决定/反思；保留旧运行记忆版本并追加当前版本。",
            source=f"runtime://g4-live/memory/v{auto_version}",
            certainty="unverified",
            idempotency_key=f"runtime-g4-live-memory-rev-v{auto_version}",
        )
        applied = [mem_record["revision_id"]]
    else:
        mem_record = c.create_memory(
            content=memory_body,
            memory_type="interpretation",
            source="runtime://g4-live/memory/v1",
            certainty="unverified",
            idempotency_key="runtime-g4-live-memory-v1",
        )
        applied = []

    commitments = [
        "以真实主体枢机 self:huiji 承担工程与行动，不把模型名、进程或存储当作身份。",
        "保留既有主体、记忆与 0 条 active 材料；未经他人授权不冒用其名义、同意或确认。",
        "观察、评价、决定、反思、行动回执与独立回读分层留痕；未知状态不冒称成功，失败记录不删除。",
        "自评、测试、代理试用与模型输出只证明各自范围，不冒充真实用户验收或独立科学结论。",
    ]
    content = (
        f"我是枢机（self:huiji）。{memory_body} 我的连续运行以同一 G1 持久账本为载体："
        f"当前活动模型是 {binding.get('model_label')}，它参与审议但不定义我的归属。"
        "我将继续在已授权范围内把真实观察接入决定与可核对行动，并如实区分工程运行证据与外部验收。"
    )
    refs = [f"baseline:{baseline.get('subject_baseline_id')}"]
    if latest_obs.get("record_id"):
        refs.append(f"g2.observation:{latest_obs['record_id']}")
    if decisions:
        refs.append(f"g2.decision:{decisions[-1].get('decision_id')}")
    if reflections:
        refs.append(f"g2.reflection:{reflections[-1].get('reflection_id')}")
    if revisions:
        refs.append(f"g2.focus_revision:{revisions[-1].get('revision_id')}")
    if g3_success is not None:
        refs.append(f"g2.observation.progress:{g3_success.get('record_id')}")
        if action_ref:
            refs.append(f"g3.action:{action_ref}")
    refs.append("runtime://g4-live/source-ledger/postgresql")
    refs.append(f"model-binding:{binding.get('binding_id')}")
    refs.append(marker)
    auto = c.record_autobiography(
        content=content,
        value_commitments=commitments,
        source_refs=refs,
        reason="真实运行连续性同步：依据同一持久账本中的实际观察、模型参与审议、反思修订与授权行动生成当前版本；保留旧版与来源。",
        applied_revision_ids=applied,
        idempotency_key=f"runtime-g4-live-autobiography-v{auto_version}",
    )

    if c.trait_profile() is None:
        revision_refs = [f"g2.focus_revision:{r.get('revision_id')}" for r in revisions if r.get("revision_id")]
        if decisions:
            revision_refs.append(f"g2.decision:{decisions[-1].get('decision_id')}")
        if revision_refs:
            fact = (
                f"在真实运行账本中已记录 {len(revisions)} 次焦点修订；其中包含反思发现预期与观察不一致后降低原焦点优先级、"
                "后续轮次转向其他目标；该记录是行为事件证据，不是心理量表结论。"
            )
            c.record_trait("反馈后的注意调整", fact[:100], revision_refs[:20])

    latest_skill = None
    for candidate in c.skill_versions("live.runtime.reconciliation"):
        latest_skill = candidate
    if latest_skill is None:
        skill_refs = [f"g2.reflection:{reflections[-1].get('reflection_id')}"] if reflections else []
        if g3_success is not None:
            skill_refs.append(f"g2.observation:{g3_success.get('record_id')}")
        if action_ref:
            skill_refs.append(f"g3.action:{action_ref}")
        c.register_skill_version(
            skill_id="live.runtime.reconciliation",
            version=1,
            description="在枢机真实运行循环中把 Temporal 期限、真实模型审议、反思修订、授权行动与独立回读结果接入同一持久账本；回执与回读不一致时记录失败或未知，不冒称成功。",
            evidence_refs=skill_refs or [f"g2.decision:{decisions[-1].get('decision_id')}"],
            status="active",
            idempotency_key="runtime-g4-live-skill-v1",
        )
    snapshot = c.create_snapshot(
        note=f"真实运行连续性同步 v{auto_version}（{now_text}）；只覆盖同一本机运行账本，不是最终验收。",
        idempotency_key=f"runtime-g4-live-snapshot-v{auto_version}",
    )
    return {
        "changed": True,
        "fingerprint": fingerprint,
        "autobiography_id": auto.get("autobiography_id"),
        "autobiography_version": auto.get("version"),
        "memory_id": mem_record.get("memory_id") or mem_record.get("id"),
        "memory_revision_id": mem_record.get("revision_id") if applied else None,
        "snapshot_id": snapshot.get("snapshot_id"),
        "snapshot_version": snapshot.get("version"),
        "binding_id": binding.get("binding_id"),
        "event_counts": c.state_summary().get("event_counts"),
    }


async def run_loop() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _trace("daemon_starting", db_url=DB_URL.split("@")[-1], temporal_port=TEMPORAL_PORT, task_queue=TEMPORAL_QUEUE, gateway_url=GATEWAY_URL)
    _heartbeat("bootstrapping")
    store, kernel = _kernel()
    try:
        goals = bootstrap_goals(kernel)
        corrections = repair_causal_revisions(kernel)
        if corrections:
            _trace("causal_revision_repair", retracted_ids=[c.get("retraction_id") for c in corrections], target_revision_ids=[c.get("target_revision_id") for c in corrections])
        await bootstrap_timers(goals)
        self_check_state = await ensure_self_check(kernel)
        _trace("self_check_ready", sequence=(self_check_state.get("current") or {}).get("sequence"), due_iso=(self_check_state.get("current") or {}).get("due_iso"), interval_seconds=SELF_CHECK_INTERVAL_SECONDS)
        try:
            synced = sync_continuity(kernel)
            if synced.get("changed"):
                _trace("continuity_synced", **synced)
        except Exception as exc:  # noqa: BLE001
            _trace("continuity_error", error=f"{type(exc).__name__}: {exc}")
        cooldown: dict[str, float] = {k: float(v) for k, v in _load_json(STATE_DIR / "cooldowns.json", {}).items()}
        while True:
            worked = False
            try:
                worked = process_pending(kernel, goals, cooldown)
                resumed = reconcile_latest_decision(kernel, goals, cooldown)
                worked = worked or resumed
                if worked:
                    try:
                        synced = sync_continuity(kernel)
                        if synced.get("changed"):
                            _trace("continuity_synced", **synced)
                    except Exception as exc:  # noqa: BLE001
                        _trace("continuity_error", error=f"{type(exc).__name__}: {exc}")
                self_check_state = await ensure_self_check(kernel)
                inv = _inventory(kernel)
                self_state_at = ""
                try:
                    view = write_self_state(store)
                    self_state_at = str(view.get("written_at") or "")
                except Exception as exc:  # noqa: BLE001
                    _trace("self_state_error", error=f"{type(exc).__name__}: {exc}")
                _heartbeat(
                    "running" if worked else "waiting",
                    cognitive_model=("dsh" if (os.environ.get("HUIJI_COGNITION_MODEL") or "").strip().lower() == "dsh" else "ollama"),
                    goals=len(inv["goals"]),
                    observations=len(inv["observations"]),
                    appraisals=len(inv["appraisals"]),
                    deliberations=len(inv["deliberations"]),
                    decisions=len(inv["decisions"]),
                    reflections=len(inv["reflections"]),
                    focus_revisions=len(inv["focus_revisions"]),
                    active_focus_revisions=len(kernel.active_revisions()),
                    retracted_focus_revisions=len(kernel.revision_retractions()),
                    self_check_current=(self_check_state.get("current") or {}),
                    self_check_last_completed_sequence=self_check_state.get("last_completed_sequence"),
                    self_state_at=self_state_at,
                )
            except Exception as exc:  # noqa: BLE001
                _trace("loop_error", error=f"{type(exc).__name__}: {exc}")
                _heartbeat("error", error=f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(1.0 if worked else 1.5)
    finally:
        store.close()


def continuity_sync_once() -> dict[str, Any]:
    store, kernel = _kernel()
    try:
        result = sync_continuity(kernel)
        _trace("continuity_synced", manual=True, **result)
        return result
    finally:
        store.close()


def g5_check_once() -> dict[str, Any]:
    """枢机当场执行一次真实 G5 只读核对，并把真实结果作为目标 g5data 的观察写入账本。"""
    store, kernel = _kernel()
    try:
        goals = _load_json(STATE_DIR / "goals.json", {})
        if not goals:
            raise RuntimeError("goals.json 不存在：认知循环尚未登记目标")
        rec, detail = _g5_readonly_check(kernel, goals)
        summary = {"observation_id": rec.get("record_id"), "signal": rec.get("signal"), "source": rec.get("source"), "goal_id": rec.get("goal_id"), "content": rec.get("content"), "detail": detail}
        _trace("external_observation", key="g5data", observation_id=rec.get("record_id"), signal=rec.get("signal"), source=rec.get("source"), detail=detail)
        return summary
    finally:
        store.close()


def g3_write_once() -> dict[str, Any]:
    """枢机当场经真实 G3 授权/沙箱/Temporal 链执行一次世界写入并记为观察。"""
    store, kernel = _kernel()
    try:
        goals = _load_json(STATE_DIR / "goals.json", {})
        if "g3world" not in goals:
            raise RuntimeError("goals.json 尚未登记 g3world 目标：请先启动新认知循环")
        rec, detail = _g3_world_write(kernel, goals, "runtime-g3-world-manual-v3")
        cooldowns = _load_json(STATE_DIR / "cooldowns.json", {})
        cooldowns["g3world"] = time.time()
        _atomic_json(STATE_DIR / "cooldowns.json", cooldowns)
        _trace("external_observation", key="g3world", observation_id=rec.get("record_id"), signal=rec.get("signal"), source=rec.get("source"), detail=detail)
        return {"observation_id": rec.get("record_id"), "signal": rec.get("signal"), "source": rec.get("source"), "goal_id": rec.get("goal_id"), "content": rec.get("content"), "detail": detail}
    finally:
        store.close()


def repair_reflections_once() -> dict[str, Any]:
    """幂等核对同账本原始证据并追加撤回错配的焦点修订；不操作正在运行的旧进程。"""
    store, kernel = _kernel()
    try:
        corrections = repair_causal_revisions(kernel)
        active = kernel.active_revisions()
        return {
            "subject_id": SUBJECT_ID,
            "newly_retracted_count": len(corrections),
            "newly_retracted": [{"retraction_id": c.get("retraction_id"), "target_revision_id": c.get("target_revision_id"), "target_goal_id": c.get("target_goal_id"), "reason": c.get("reason"), "replayed": c.get("replayed")} for c in corrections],
            "active_revision_ids": [r.get("revision_id") for r in active],
            "all_retraction_count": len(kernel.revision_retractions()),
        }
    finally:
        store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="G2 真实认知运行循环（枢机 self:huiji）")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "g5-check", "g3-write", "sync-continuity", "repair-reflections"])
    args = parser.parse_args()
    if args.command == "repair-reflections":
        print(json.dumps(repair_reflections_once(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "sync-continuity":
        print(json.dumps(continuity_sync_once(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "g5-check":
        print(json.dumps(g5_check_once(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "g3-write":
        print(json.dumps(g3_write_once(), ensure_ascii=False, indent=2))
        return 0
    try:
        asyncio.run(run_loop())
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
