"""G5 共同工坊与科研 API 网关。

本地隔离运行，所有写操作经 ResearchService/WorkshopService 落到 PostgreSQL 账本；
浏览器必须带 X-Huiji-Subject: self:huiji，服务端固定以 self:huiji 归属，不信任客户端传入贡献者。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

ROOT = Path(__file__).resolve().parents[4]
for part in (
    ROOT / "services" / "ledger" / "src",
    ROOT / "services" / "kernel" / "src",
    ROOT / "services" / "research" / "src",
    ROOT / "services" / "workshop" / "src",
    ROOT / "integrations",
):
    if str(part) not in sys.path:
        sys.path.insert(0, str(part))

from huiji_gateway.observability import GatewayObservability  # noqa: E402
from huiji_gateway.cognition_api import build_cognition_routes  # noqa: E402
from huiji_research import S3ObjectStore  # noqa: E402
from huiji_research.service import ResearchError  # noqa: E402
from huiji_workshop import WorkshopError, WorkshopService  # noqa: E402

SUBJECT_ID = "self:huiji"
DRAFT_FIELDS = {"title", "condition", "comparison_group", "permutations", "seed", "alpha", "notes"}


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status)


def create_app(
    *,
    db_url: str,
    materials_path: str | os.PathLike[str],
    object_store: S3ObjectStore | None = None,
    web_origin: str = "*",
    observability: GatewayObservability | None = None,
) -> FastAPI:
    state: dict[str, Any] = {}

    def get_service() -> WorkshopService:
        if "service" not in state:
            state["service"] = WorkshopService(
                db_url=db_url,
                subject_id=SUBJECT_ID,
                materials_path=materials_path,
                object_store=object_store,
            )
        return state["service"]

    async def _authorize(request: Request) -> None:
        if request.headers.get("x-huiji-subject") != SUBJECT_ID:
            raise PermissionError("只接受已登记的枢机主体 self:huiji 的本地授权请求")

    async def _json(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise ValueError("请求体必须是 JSON") from exc
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return body

    async def dispatch(request: Request, fn):
        try:
            await _authorize(request)
            return await fn(request)
        except PermissionError as exc:
            return _error(str(exc), 403)
        except (ValueError, TypeError) as exc:
            return _error(str(exc), 400)
        except KeyError as exc:
            return _error(f"missing: {exc}", 404)
        except (RuntimeError, ResearchError, WorkshopError) as exc:
            return _error(str(exc), 409)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "service": "huiji-g5", "subject_id": SUBJECT_ID})

    async def runtime_state(request: Request) -> JSONResponse:
        async def run(_req: Request) -> JSONResponse:
            from huiji_kernel.runtime_view import build_runtime_view
            from huiji_ledger.g1 import G1Store

            if "runtime_store" not in state:
                state["runtime_store"] = G1Store(db_url)
            view = build_runtime_view(state["runtime_store"], subject_id=SUBJECT_ID)
            return JSONResponse({"ok": True, **view})

        return await dispatch(request, run)

    async def self_state(request: Request) -> JSONResponse:
        async def run(_req: Request) -> JSONResponse:
            from huiji_kernel.self_view import build_self_view

            if "runtime_store" not in state:
                from huiji_ledger.g1 import G1Store

                state["runtime_store"] = G1Store(db_url)
            view = build_self_view(state["runtime_store"], subject_id=SUBJECT_ID)
            return JSONResponse(view)

        return await dispatch(request, run)

    async def workshop_state(request: Request) -> JSONResponse:
        async def run(_req: Request) -> JSONResponse:
            svc = get_service()
            out = svc.get_state()
            research = svc.research.get_state()
            out["materials_total"] = svc.materials_total()
            out["subject_id"] = svc.subject_id
            out["question"] = research["questions"][0] if research["questions"] else None
            out["hypotheses"] = research["hypotheses"]
            out["preregistrations"] = research["preregistrations"]
            out["findings"] = research["findings"][-12:]
            return JSONResponse({"ok": True, **out})

        return await dispatch(request, run)

    async def research_state(request: Request) -> JSONResponse:
        async def run(_req: Request) -> JSONResponse:
            svc = get_service()
            out = svc.research.get_state()
            out["materials_total"] = svc.materials_total()
            for cut in out.get("cutpoints", []):
                payload = cut.get("payload")
                if isinstance(payload, dict):
                    payload.pop("records", None)
            return JSONResponse({"ok": True, **out})

        return await dispatch(request, run)

    async def create_draft(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await _json(req)
            svc = get_service()
            question_id = str(body.get("question_id") or "").strip()
            if not question_id:
                raise ValueError("question_id 必填")
            raw_body = body.get("body") or {}
            if not isinstance(raw_body, dict):
                raise ValueError("body 必须是对象")
            body_in = {k: raw_body[k] for k in DRAFT_FIELDS if k in raw_body}
            draft = svc.create_draft(
                question_id=question_id,
                body=body_in,
                reason=str(body.get("reason") or "共同工坊创建草稿"),
                contributor_id=SUBJECT_ID,
            )
            return JSONResponse({"ok": True, "draft": draft})

        return await dispatch(request, run)

    async def edit_draft(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await _json(req)
            changes = body.get("changes") or {}
            if not isinstance(changes, dict):
                raise ValueError("changes 必须是对象")
            extra = set(changes) - DRAFT_FIELDS
            if extra:
                raise ValueError(f"不允许修改字段：{sorted(extra)}")
            svc = get_service()
            draft = svc.edit_draft(
                req.path_params["draft_id"],
                changes,
                reason=str(body.get("reason") or "共同工坊修改一处条件"),
                contributor_id=SUBJECT_ID,
            )
            return JSONResponse({"ok": True, "draft": draft})

        return await dispatch(request, run)

    async def compare(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await _json(req)
            svc = get_service()
            comp = svc.compare_drafts(
                str(body.get("base_draft_id") or ""),
                str(body.get("target_draft_id") or ""),
                contributor_id=SUBJECT_ID,
                reason=str(body.get("reason") or "共同工坊比较两版条件"),
            )
            return JSONResponse({"ok": True, "comparison": comp})

        return await dispatch(request, run)

    async def restore(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            body = await _json(req)
            svc = get_service()
            draft = svc.restore_draft(
                req.path_params["draft_id"],
                int(body.get("to_version", 0)),
                reason=str(body.get("reason") or "恢复旧版本"),
                contributor_id=SUBJECT_ID,
            )
            return JSONResponse({"ok": True, "draft": draft["draft"], "restoration": draft})

        return await dispatch(request, run)

    async def draft_detail(request: Request) -> JSONResponse:
        async def run(req: Request) -> JSONResponse:
            svc = get_service()
            draft_id = req.path_params["draft_id"]
            versions = [d for d in svc.get_state()["drafts"] if d.get("root_draft_id") == draft_id or d["draft_id"] == draft_id]
            if not versions:
                raise KeyError(draft_id)
            versions.sort(key=lambda d: d["version"])
            return JSONResponse({"ok": True, "versions": versions})

        return await dispatch(request, run)

    routes = [
        Route("/api/health", health, methods=["GET"]),
        Route("/api/runtime/state", runtime_state, methods=["GET"]),
        Route("/api/runtime/self", self_state, methods=["GET"]),
        *build_cognition_routes(state=state, db_url=db_url, dispatch=dispatch, read_json=_json, subject_id=SUBJECT_ID),
        Route("/api/research/state", research_state, methods=["GET"]),
        Route("/api/workshop/state", workshop_state, methods=["GET"]),
        Route("/api/workshop/drafts", create_draft, methods=["POST"]),
        Route("/api/workshop/drafts/{draft_id}", draft_detail, methods=["GET"]),
        Route("/api/workshop/drafts/{draft_id}", edit_draft, methods=["PATCH"]),
        Route("/api/workshop/compare", compare, methods=["POST"]),
        Route("/api/workshop/drafts/{draft_id}/restore", restore, methods=["POST"]),
    ]
    app = FastAPI(routes=routes, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[web_origin] if web_origin != "*" else ["*"],
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["content-type", "x-huiji-subject", "x-huiji-trial-session"],
    )
    if observability is not None:
        # L6 观测（docs/08 §L6）：真实 /metrics 与 OTLP 追踪；/metrics 本身不追踪，
        # 指标与 span 属性都按白名单脱敏（见 huiji_gateway.observability）。
        app.router.routes.append(observability.route())
        observability.instrument(app)
    return app


def create_app_from_env() -> FastAPI:
    db_url = os.environ.get("HUIJI_G5_DB_URL") or os.environ.get("HUIJI_G2_DB_URL") or ""
    if not db_url:
        raise RuntimeError("HUIJI_G5_DB_URL 未设置")
    materials = os.environ.get("HUIJI_G5_MATERIALS") or str(ROOT / ".local" / "workspace" / "native" / "materials.json")
    store = None
    if os.environ.get("HUIJI_G5_S3_ENDPOINT"):
        store = S3ObjectStore(
            endpoint_url=os.environ["HUIJI_G5_S3_ENDPOINT"],
            bucket=os.environ.get("HUIJI_G5_S3_BUCKET", "huiji-g5-workshop"),
            access_key=os.environ.get("HUIJI_G5_S3_ACCESS_KEY", "huiji"),
            secret_key=os.environ.get("HUIJI_G5_S3_SECRET_KEY", "huiji-local-dev"),
        )
    return create_app(
        db_url=db_url,
        materials_path=materials,
        object_store=store,
        web_origin=os.environ.get("HUIJI_G5_WEB_ORIGIN", "*"),
        observability=GatewayObservability.from_env(),
    )


def main() -> None:
    import uvicorn

    port = int(os.environ.get("HUIJI_G5_GATEWAY_PORT", "8785"))
    uvicorn.run(create_app_from_env(), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
