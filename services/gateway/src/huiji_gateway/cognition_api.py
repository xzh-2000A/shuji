"""R1 认知构造对象的网关路由（docs/09 §7：services/gateway 负责外部 API 与校验）。

本模块只把既有处理函数从 g5_api.py 拆到网关自己的模块；路由路径、鉴权口径（X-Huiji-Subject: self:huiji）、
写入落点（CognitiveKernel → G1 账本）与返回结构不变，不新增外部入口。当前路由：
- GET  /api/self/observe|experience|guess|counterexample|initiate → 见 routes()
- GET  /api/cognition/objects、/api/cognition/objects/{kind} → 只读十二类对象（内核 api.cognition）
- POST /api/self/observe、/experience、/guess、/counterexample、/initiate → 枢机自己的认知记录
- POST /api/self/goal → CognitiveKernel.register_goal（g2.goal_registered，DSH 自主提出的目标）
- POST /api/self/memory → huiji_kernel.memory.records.record_memory（G1 memories，knowledge / interpretation）
- POST /api/self/reflect → CognitiveKernel.reflect_latest + commit_reflection（g2.reflection；若反思候选为
  revise_focus 则经内核规则提交 g2.focus_revision，再由 DSH 决定是否 commit）

网关只做校验与转发：观察/经历/目标/记忆/猜测/反例/自主发起/反思修订都落到既有权威账本与内核规则；
情感评价、决定、行动与结果、技能版本、连续性快照仍由《枢机》运行循环、评价引擎、G3/G4 产生，网关不伪造。
"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

SUBJECT_ID = "self:huiji"

# ---- DSH 宿主模型桥（进程内，不建表、不落新文件） -------------------------------------
# 枢机认知循环的“真实模型审议”直接由 DSH 宿主当前默认模型完成：
#   内核 DshBridgeDeliberator → POST /api/dsh/model/request（提交审议提示）
#   → DSH 宿主插件 apps/dsh/huiji-cognition 轮询 GET /api/dsh/model/pending 认领
#   → 插件调用 DSH llm 服务（ctx.llm.stream，provider/model 取自 ctx.agentDefaultModel.currentSelection()）
#   → POST /api/dsh/model/result 回传原文/用量/延迟/真实 provider 与 model
#   → 内核轮询 GET /api/dsh/model/request/{id} 取结果并做结构校验。
# 桥只搬运模型原始输出；决定、评价、反思、修订、行动与账本写入仍由内核与运行循环产生。
BRIDGE_MAX_ENTRIES = 400
BRIDGE_RECLAIM_SECONDS = 30.0


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bridge(state: dict[str, Any]) -> dict[str, Any]:
    bridge = state.get("dsh_model_bridge")
    if bridge is None:
        bridge = {"entries": {}, "order": [], "last": None, "counts": {"fulfilled": 0, "failed": 0}}
        state["dsh_model_bridge"] = bridge
    return bridge


def _bridge_evict(bridge: dict[str, Any]) -> None:
    order = bridge["order"]
    while len(order) > BRIDGE_MAX_ENTRIES:
        oldest = order.pop(0)
        bridge["entries"].pop(oldest, None)


def _optional_key(body: dict[str, Any]) -> str | None:
    raw = str(body.get("idempotency_key") or "").strip()
    return raw[:200] or None


def _string_list(body: dict[str, Any], field: str) -> list[str]:
    value = body.get(field) or []
    if not isinstance(value, list):
        raise ValueError(f"{field} 必须是字符串列表")
    return [str(r)[:200] for r in value][:20]


def build_cognition_routes(
    *,
    state: dict[str, Any],
    db_url: str,
    dispatch: Callable[[Request, Callable[[Request], Awaitable[JSONResponse]]], Awaitable[JSONResponse]],
    read_json: Callable[[Request], Awaitable[dict[str, Any]]],
    subject_id: str = SUBJECT_ID,
) -> list[Route]:
    """构造并返回 R1 路由；state 与 g5_api 共享同一份缓存（runtime_store / runtime_kernel）。"""

    def runtime_store():
        if "runtime_store" not in state:
            from huiji_ledger.g1 import G1Store

            state["runtime_store"] = G1Store(db_url)
        return state["runtime_store"]

    def runtime_kernel():
        if "runtime_kernel" not in state:
            from huiji_kernel.runtime import CognitiveKernel

            # 网关与运行时共用同一 FAtiMA 评价适配器和 g2.affect_state 衰减规则；
            # 不注入自定义 appraiser，否则会写出 engine=custom-appraiser 的退化评价。
            state["runtime_kernel"] = CognitiveKernel(runtime_store())
        return state["runtime_kernel"]

    async def self_observe(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            signal = str(body.get("signal") or "neutral")
            content = str(body.get("content") or "").strip()
            source = str(body.get("source") or "dsh.runtime.observation").strip()
            goal_id = body.get("goal_id")
            occurred_at = body.get("occurred_at")
            if signal not in {"progress", "threat", "neutral"}:
                raise ValueError("signal 只能是 progress / threat / neutral")
            if not content:
                raise ValueError("content 必填")
            if not source.startswith("dsh.runtime."):
                raise ValueError("source 必须是 dsh.runtime.* 来源")
            kwargs = {"occurred_at": str(occurred_at)[:40]} if occurred_at else {}
            rec = runtime_kernel().record_observation(
                signal=signal,
                content=content[:4000],
                source=source,
                goal_id=str(goal_id) if goal_id else None,
                **kwargs,
            )
            return JSONResponse({"ok": True, "observation": rec})

        return await dispatch(request, run)

    async def cognition_objects(request: Request) -> JSONResponse:
        async def run(_req: Request) -> JSONResponse:
            from huiji_kernel.api.cognition import build_cognition_objects

            view = build_cognition_objects(runtime_store(), subject_id=subject_id)
            return JSONResponse(view)

        return await dispatch(request, run)

    async def cognition_object_kind(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            from huiji_kernel.api.cognition import KIND_LABELS, KIND_SOURCES, TWELVE_KINDS, build_cognition_objects

            kind = str(req.path_params["kind"])
            if kind not in TWELVE_KINDS:
                raise KeyError(kind)
            view = build_cognition_objects(runtime_store(), subject_id=subject_id)
            return JSONResponse(
                {
                    "ok": True,
                    "kind": kind,
                    "label": KIND_LABELS[kind],
                    "source": KIND_SOURCES[kind],
                    "count": view["counts"][kind],
                    "counts": view["counts"],
                    "items": view["objects"][kind],
                    "generated_at": view["generated_at"],
                    "boundary": view["boundary"],
                }
            )

        return await dispatch(request, run)

    async def self_experience(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            rec = runtime_kernel().record_experience(
                content=str(body.get("content") or "").strip()[:4000],
                source=str(body.get("source") or "dsh.runtime.experience").strip()[:200],
                certainty=str(body.get("certainty") or "unverified"),
                evidence_refs=_string_list(body, "evidence_refs"),
                idempotency_key=_optional_key(body),
            )
            return JSONResponse({"ok": True, "experience": rec})

        return await dispatch(request, run)

    async def self_guess(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            expected_signal = body.get("expected_signal")
            if expected_signal is not None and str(expected_signal) not in {"progress", "threat", "neutral"}:
                raise ValueError("expected_signal 只能是 progress / threat / neutral 或省略")
            rec = runtime_kernel().record_guess(
                content=str(body.get("content") or "").strip()[:2000],
                expected_signal=str(expected_signal) if expected_signal else None,
                about=str(body.get("about"))[:300] if body.get("about") else None,
                goal_id=str(body.get("goal_id")) if body.get("goal_id") else None,
                observation_id=str(body.get("observation_id")) if body.get("observation_id") else None,
                source_decision_id=str(body.get("source_decision_id")) if body.get("source_decision_id") else None,
                basis_refs=_string_list(body, "basis_refs"),
                idempotency_key=_optional_key(body),
            )
            return JSONResponse({"ok": True, "guess": rec})

        return await dispatch(request, run)

    async def self_counterexample(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            rec = runtime_kernel().record_counterexample(
                guess_id=str(body.get("guess_id") or "").strip(),
                description=str(body.get("description") or "").strip()[:2000],
                evidence_refs=_string_list(body, "evidence_refs"),
                idempotency_key=_optional_key(body),
            )
            return JSONResponse({"ok": True, "counterexample": rec})

        return await dispatch(request, run)

    async def self_initiate(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            from huiji_kernel.self_initiation import SelfInitiation

            rec = SelfInitiation(runtime_kernel().ledger).record(
                str(body.get("kind") or "question"),
                str(body.get("detail") or "").strip()[:2000],
                reason=str(body.get("reason") or "").strip()[:1000],
                related_goal_id=str(body.get("related_goal_id")) if body.get("related_goal_id") else None,
                basis_refs=_string_list(body, "basis_refs"),
                idempotency_key=_optional_key(body),
            )
            return JSONResponse({"ok": True, "initiative": rec})

        return await dispatch(request, run)

    async def self_goal(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            title = str(body.get("title") or "").strip()[:300]
            if not title:
                raise ValueError("title 必填")
            try:
                priority = float(body.get("priority", 0.5))
                required_memory_mb = float(body.get("required_memory_mb") or 0.0)
            except (TypeError, ValueError):
                raise ValueError("priority / required_memory_mb 必须是数字")
            if not 0.0 <= priority <= 1.0:
                raise ValueError("priority 必须在 0 到 1 之间")
            if required_memory_mb < 0:
                raise ValueError("required_memory_mb 不能为负")
            due_at = body.get("due_at")
            rec = runtime_kernel().register_goal(
                title,
                priority=priority,
                due_at=str(due_at)[:40] if due_at else None,
                required_memory_mb=required_memory_mb,
                idempotency_key=_optional_key(body),
                source_ref="dsh.runtime.goal",
            )
            return JSONResponse({"ok": True, "goal": rec})

        return await dispatch(request, run)

    async def self_memory(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            from huiji_kernel.memory.records import record_memory

            rec = record_memory(
                runtime_kernel().ledger,
                memory_type=str(body.get("memory_type") or "knowledge").strip(),
                content=str(body.get("content") or "").strip()[:4000],
                source=str(body.get("source") or "dsh.runtime.memory").strip()[:200],
                certainty=str(body.get("certainty") or "unverified").strip(),
                evidence_refs=_string_list(body, "evidence_refs"),
                idempotency_key=_optional_key(body),
            )
            return JSONResponse({"ok": True, "memory": rec})

        return await dispatch(request, run)

    async def self_appraise(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            observation_id = body.get("observation_id")
            rec = runtime_kernel().appraise(str(observation_id) if observation_id else None)
            return JSONResponse({"ok": True, **rec})

        return await dispatch(request, run)

    async def self_reflect(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            expected_signal = body.get("expected_signal")
            if expected_signal is not None and str(expected_signal) not in {"progress", "threat", "neutral"}:
                raise ValueError("expected_signal 只能是 progress / threat / neutral 或省略")
            observation_id = body.get("observation_id")
            kernel = runtime_kernel()
            rec = kernel.reflect_latest(
                str(observation_id) if observation_id else None,
                expected_signal=str(expected_signal) if expected_signal else None,
            )
            out: dict[str, Any] = {"ok": True, "reflection": rec, "committed": False}
            if body.get("commit", True) is not False:
                commit = kernel.commit_reflection(rec.get("reflection_id"))
                out["commit"] = commit
                out["committed"] = bool(commit.get("committed"))
            return JSONResponse(out)

        return await dispatch(request, run)

    # ---- DSH 宿主模型桥路由 --------------------------------------------------------------

    async def dsh_model_request(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            prompt = str(body.get("prompt") or "")
            if not prompt.strip():
                raise ValueError("prompt 必填")
            if len(prompt) > 200_000:
                raise ValueError("prompt 过长（>200000 字符）")
            system = str(body.get("system") or "")[:4000]
            kind = str(body.get("kind") or "deliberation")[:40]
            timeout_seconds = body.get("timeout_seconds")
            try:
                timeout_value = float(timeout_seconds) if timeout_seconds is not None else 300.0
            except (TypeError, ValueError):
                raise ValueError("timeout_seconds 必须是数字")
            timeout_value = min(max(timeout_value, 5.0), 600.0)
            bridge = _bridge(state)
            request_id = str(body.get("request_id") or "").strip()[:80]
            if not request_id:
                digest = hashlib.sha256(f"{kind}\n{system}\n{prompt}".encode("utf-8")).hexdigest()[:32]
                request_id = f"dsh-model-{digest}"
            existing = bridge["entries"].get(request_id)
            if existing is not None:
                # 同 id 只允许同载荷幂等重放；载荷不同说明调用方复用了 id，必须拒绝而不是悄悄返回旧请求。
                if existing["prompt"] != prompt or existing["system"] != system or existing["kind"] != kind:
                    raise ValueError("request_id 已存在但审议载荷不同；每次真实审议必须使用新的 request_id")
                status = existing["status"]
                return JSONResponse({"ok": True, "request_id": request_id, "status": "pending" if status == "claimed" else status, "replayed": True})
            entry = {
                "request_id": request_id,
                "kind": kind,
                "system": system,
                "prompt": prompt,
                "timeout_seconds": timeout_value,
                "created_at": _utc_now_text(),
                "status": "pending",
                "claimed_at": None,
            }
            bridge["entries"][request_id] = entry
            bridge["order"].append(request_id)
            _bridge_evict(bridge)
            return JSONResponse({"ok": True, "request_id": request_id, "status": "pending", "replayed": False})

        return await dispatch(request, run)

    async def dsh_model_pending(request: Request) -> JSONResponse:
        async def run(_req: Request) -> JSONResponse:
            bridge = _bridge(state)
            now = time.monotonic()
            requests: list[dict[str, Any]] = []
            for request_id in bridge["order"]:
                entry = bridge["entries"].get(request_id)
                if entry is None:
                    continue
                if entry["status"] == "claimed":
                    claimed_at = float(entry.get("claimed_monotonic") or 0.0)
                    if now - claimed_at <= BRIDGE_RECLAIM_SECONDS:
                        # 已被某次轮询认领且还在处理窗口内：不再发给第二个轮询，等回执或超时回收。
                        continue
                elif entry["status"] != "pending":
                    # fulfilled / failed：已结束
                    continue
                # pending，或认领后超过回收窗口未回执：这次由本轮询认领
                entry["status"] = "claimed"
                entry["claimed_at"] = _utc_now_text()
                entry["claimed_monotonic"] = now
                requests.append(
                    {
                        "request_id": entry["request_id"],
                        "kind": entry["kind"],
                        "system": entry["system"],
                        "prompt": entry["prompt"],
                        "timeout_seconds": entry["timeout_seconds"],
                        "created_at": entry["created_at"],
                    }
                )
            pending_count = sum(1 for e in bridge["entries"].values() if e.get("status") == "pending")
            claimed_count = sum(1 for e in bridge["entries"].values() if e.get("status") == "claimed")
            return JSONResponse({"ok": True, "requests": requests, "pending": pending_count, "claimed": claimed_count})

        return await dispatch(request, run)

    async def dsh_model_result(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await read_json(req)
            request_id = str(body.get("request_id") or "").strip()
            if not request_id:
                raise ValueError("request_id 必填")
            bridge = _bridge(state)
            entry = bridge["entries"].get(request_id)
            if entry is None:
                raise KeyError(request_id)
            ok = body.get("ok") is True
            result: dict[str, Any] = {
                "ok": ok,
                "raw_text": str(body.get("raw_text") or "")[:200_000],
                "error": str(body.get("error") or "")[:2000],
                "provider": str(body.get("provider") or "")[:120],
                "model": str(body.get("model") or "")[:160],
                "latency_ms": int(body.get("latency_ms") or 0),
                "received_at": _utc_now_text(),
            }
            usage = body.get("usage")
            if isinstance(usage, dict):
                result["usage"] = {str(k)[:40]: v for k, v in list(usage.items())[:20] if isinstance(v, (int, float, str, bool)) or v is None}
            finish_reason = body.get("finish_reason")
            if finish_reason is not None:
                result["finish_reason"] = str(finish_reason)[:40]
            entry["status"] = "fulfilled" if ok else "failed"
            entry["result"] = result
            entry["completed_monotonic"] = time.monotonic()
            counts = bridge["counts"]
            counts["fulfilled" if ok else "failed"] = int(counts.get("fulfilled" if ok else "failed") or 0) + 1
            bridge["last"] = {
                "request_id": request_id,
                "kind": entry["kind"],
                "ok": ok,
                "provider": result["provider"],
                "model": result["model"],
                "latency_ms": result["latency_ms"],
                "at": result["received_at"],
                "error": result["error"][:300] if not ok else "",
            }
            return JSONResponse({"ok": True, "request_id": request_id, "status": entry["status"]})

        return await dispatch(request, run)

    async def dsh_model_request_status(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            request_id = str(req.path_params["request_id"])
            bridge = _bridge(state)
            entry = bridge["entries"].get(request_id)
            if entry is None:
                return JSONResponse({"ok": True, "request_id": request_id, "status": "unknown"})
            status = entry["status"]
            payload: dict[str, Any] = {
                "ok": True,
                "request_id": request_id,
                "status": "pending" if status in {"pending", "claimed"} else status,
                "created_at": entry["created_at"],
            }
            if "result" in entry:
                payload["result"] = entry["result"]
            return JSONResponse(payload)

        return await dispatch(request, run)

    async def dsh_model_status(request: Request) -> JSONResponse:
        async def run(_req: Request) -> JSONResponse:
            bridge = _bridge(state)
            pending = 0
            claimed = 0
            for entry in bridge["entries"].values():
                if entry["status"] == "pending":
                    pending += 1
                elif entry["status"] == "claimed":
                    claimed += 1
            return JSONResponse(
                {
                    "ok": True,
                    "mode": "dsh-host-model",
                    "pending": pending,
                    "claimed": claimed,
                    "counts": bridge["counts"],
                    "last": bridge["last"],
                    "generated_at": _utc_now_text(),
                }
            )

        return await dispatch(request, run)

    async def self_act(request: Request) -> JSONResponse:
        """DSH 请求《枢机》按真实运行循环执行一次行动：同一 `_perform_action` 路径写观察、G3 行动/结果与回读。

        只接受内核已登记目标；行动是否真的可执行、是否在冷却中由 live 的同一规则判定，不跳过授权链。
        """

        async def run(req: Request) -> JSONResponse:
            import asyncio
            import uuid

            body = await read_json(req)
            goal_id = str(body.get("goal_id") or "").strip()
            if not goal_id:
                raise ValueError("goal_id 必填")
            from huiji_kernel import live

            kernel = runtime_kernel()
            goals = live.bootstrap_goals(kernel)
            keys = live._goal_keys(goals)
            if goal_id not in keys:
                raise ValueError("未知目标 id；只能对内核已登记目标请求行动")
            decision_id = str(body.get("decision_id") or ("dsh-act-" + uuid.uuid4().hex))
            decision = {"decision_id": decision_id, "goal_id": goal_id, "choice": "continue_selected_goal", "source": "dsh.runtime.action_request"}
            cooldown = live._load_json(live.STATE_DIR / "cooldowns.json", {})
            out = await asyncio.to_thread(live._perform_action, kernel, goals, goal_id, cooldown, decision)
            if out is None:
                return JSONResponse({"ok": False, "reason": "cooldown_or_no_real_action", "goal_id": goal_id, "action_key": keys.get(goal_id), "decision_id": decision_id})
            return JSONResponse({"ok": True, "goal_id": goal_id, "action_key": keys.get(goal_id), "decision_id": decision_id, **out})

        return await dispatch(request, run)

    async def self_continuity(request: Request) -> JSONResponse:
        """DSH 请求《枢机》按 G4 规则同步连续性与技能版本（同一 `live.sync_continuity` 路径）。"""

        async def run(req: Request) -> JSONResponse:
            import asyncio

            body = await read_json(req)
            from huiji_kernel import live

            kernel = runtime_kernel()
            res = await asyncio.to_thread(live.sync_continuity, kernel, force=bool(body.get("force", True)))
            return JSONResponse({"ok": True, **(res if isinstance(res, dict) else {"result": res})})

        return await dispatch(request, run)

    return [
        Route("/api/self/observe", self_observe, methods=["POST"]),
        Route("/api/cognition/objects", cognition_objects, methods=["GET"]),
        Route("/api/cognition/objects/{kind}", cognition_object_kind, methods=["GET"]),
        Route("/api/self/experience", self_experience, methods=["POST"]),
        Route("/api/self/guess", self_guess, methods=["POST"]),
        Route("/api/self/counterexample", self_counterexample, methods=["POST"]),
        Route("/api/self/initiate", self_initiate, methods=["POST"]),
        Route("/api/self/goal", self_goal, methods=["POST"]),
        Route("/api/self/memory", self_memory, methods=["POST"]),
        Route("/api/self/appraise", self_appraise, methods=["POST"]),
        Route("/api/self/reflect", self_reflect, methods=["POST"]),
        Route("/api/self/act", self_act, methods=["POST"]),
        Route("/api/self/continuity", self_continuity, methods=["POST"]),
        Route("/api/dsh/model/request", dsh_model_request, methods=["POST"]),
        Route("/api/dsh/model/pending", dsh_model_pending, methods=["GET"]),
        Route("/api/dsh/model/result", dsh_model_result, methods=["POST"]),
        Route("/api/dsh/model/request/{request_id}", dsh_model_request_status, methods=["GET"]),
        Route("/api/dsh/model/status", dsh_model_status, methods=["GET"]),
    ]
