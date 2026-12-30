"""World artifact adapter: executes mutations through the sandboxed worker and
provides expected-state declarations; independent readback is in readback.py."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from huiji_actions.executor import SandboxExecutor

ADAPTER_VERSION = "huiji.world.sandbox.v1"
SANDBOX_WORKER_SOURCE = Path(__file__).with_name("sandbox_worker.py").read_text(encoding="utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def expected_world_state(action: Mapping[str, Any]) -> dict[str, Any]:
    """Declarative expectation derived from the intent payload (never from the receipt)."""
    kind = action.get("kind") or action.get("action_type") or ""
    payload = dict(action.get("payload") or action.get("parameters") or {})
    expected: dict[str, Any] = {}
    if kind == "world.write":
        expected[str(payload["path"]).replace("\\", "/")] = {"content": payload["content"], "present": True}
    elif kind == "mcp.write_artifact":
        expected[str(payload["name"]).replace("\\", "/")] = {"content": payload["content"], "present": True}
    elif kind == "world.batch":
        for item in payload.get("items", []):
            rel = str(item["path"]).replace("\\", "/")
            if ".." in Path(rel).parts or Path(rel).is_absolute():
                expected[rel] = {"present": False, "reason": "rejected_path"}
            elif item.get("expect_failure"):
                expected[rel] = {
                    "present": bool(item.get("initially_present", True)),
                    "content": item.get("initially_content", ""),
                    "reason": "write_expected_to_fail",
                }
            else:
                expected[rel] = {"content": item["content"], "present": True}
    elif kind in ("world.slow_write", "world.write_then_slow"):
        expected[str(payload["path"]).replace("\\", "/")] = {"content": payload["content"], "present": True}
    return {"files": expected}


class WorldAdapter:
    """Sandboxed world artifact mutations."""

    name = "sandbox.world"
    version = ADAPTER_VERSION

    def __init__(self, executor: SandboxExecutor, world_root: str | Path):
        self.executor = executor
        self.root = executor.grant_world(world_root)

    def _request(self, action: Mapping[str, Any]) -> tuple[str, float | None]:
        kind = action.get("kind") or action.get("action_type") or ""
        payload = dict(action.get("payload") or action.get("parameters") or {})
        if kind == "world.write":
            return json.dumps({"op": "write", "path": payload["path"], "content": payload["content"]}), None
        if kind == "world.batch":
            return json.dumps({"op": "batch", "items": payload["items"]}), None
        if kind == "world.slow_write":
            return json.dumps({"op": "slow_write", "path": payload["path"], "content": payload["content"], "delay_seconds": float(payload.get("delay_seconds", 1.5))}), None
        if kind == "world.write_then_slow":
            return json.dumps({"op": "write_then_slow", "path": payload["path"], "content": payload["content"], "delay_seconds": float(payload.get("delay_seconds", 1.5))}), None
        return json.dumps({"op": "unsupported", "kind": kind}), None

    def execute(self, action: Mapping[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        """Run the world mutation inside the sandbox; return raw execution facts.

        The caller persists these facts as a receipt; a receipt is not world truth.
        """
        payload = dict(action.get("payload") or action.get("parameters") or {})
        request_json, override_timeout = self._request(action)
        effective_timeout = float(payload.get("timeout_seconds") or override_timeout or timeout)
        b64 = base64.urlsafe_b64encode(request_json.encode("utf-8")).decode("ascii")
        raw = self.executor.run_python(SANDBOX_WORKER_SOURCE, [b64], cwd=self.root, timeout=effective_timeout)
        worker_result = None
        for line in reversed(raw.get("stdout", "").splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    worker_result = json.loads(line)
                    break
                except Exception:
                    continue
        if raw.get("timed_out"):
            stage = "unknown"
            detail = f"timeout after {effective_timeout}s; job terminated; outcome unknown"
            raw_status = "timeout"
        elif worker_result is None:
            stage = "failed"
            detail = f"worker produced no result; exit_code={raw.get('exit_code')}"
            raw_status = "worker_error"
        elif worker_result.get("ok"):
            stage = "executed"
            detail = "worker reported success"
            raw_status = "ok"
        elif worker_result.get("partial"):
            stage = "partial_success"
            detail = "worker reported partial success"
            raw_status = "partial"
        else:
            stage = "failed"
            detail = "worker reported failure: " + json.dumps(worker_result.get("items", worker_result.get("error")), ensure_ascii=True)[:1500]
            raw_status = "error"
        payload_digest = _sha256(raw.get("stdout", "").encode("utf-8", errors="replace"))
        return {
            "source": self.name,
            "adapter": self.name,
            "adapter_version": self.version,
            "stage": stage,
            "raw_status": raw_status,
            "detail": detail,
            "raw_payload_digest": payload_digest,
            "attempt": {
                "exit_code": raw.get("exit_code"),
                "timed_out": raw.get("timed_out"),
                "duration_ms": raw.get("duration_ms"),
                "pid": raw.get("pid"),
                "sandbox": raw.get("sandbox"),
                "worker_result": worker_result,
                "stdout_excerpt": raw.get("stdout", "")[:2000],
                "stderr_excerpt": raw.get("stderr", "")[:2000],
                "timeout_seconds": effective_timeout,
            },
            "worker_result": worker_result,
        }


__all__ = ["ADAPTER_VERSION", "WorldAdapter", "expected_world_state"]
