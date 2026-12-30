"""MCP adapter: real MCP stdio client over the official SDK, with the MCP server
executing inside the AppContainer+Job sandbox via sandbox_bridge.py."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from huiji_actions.executor import PROJECT_ROOT, SandboxExecutor

ADAPTER_VERSION = "huiji.mcp.stdio.v1"
BRIDGE = Path(__file__).with_name("sandbox_bridge.py")
SERVER_SOURCE = Path(__file__).with_name("mcp_world_server.py")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class McpWorldAdapter:
    """Talks MCP protocol to the sandboxed world server through the official SDK."""

    name = "mcp.world"
    version = ADAPTER_VERSION

    def __init__(self, executor: SandboxExecutor, world_root: str | Path):
        self.executor = executor
        self.root = executor.grant_world(world_root)
        self.scripts_dir = executor.runtime_dir / "scripts"
        self.scripts_dir.mkdir(parents=True, exist_ok=True)
        self.server_script = self.scripts_dir / "mcp_world_server.py"
        shutil.copyfile(SERVER_SOURCE, self.server_script)
        executor.grant_read(self.scripts_dir)
        executor.grant_read(self.server_script)

    async def _call(self, tool: str | None, arguments: dict[str, Any], timeout: float) -> dict[str, Any]:
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        params = StdioServerParameters(
            command=sys.executable,
            args=[
                str(BRIDGE),
                "--runtime", str(self.executor.runtime_dir),
                "--world", str(self.root),
                "--server-script", str(self.server_script),
            ],
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            cwd=str(PROJECT_ROOT),
        )
        result: dict[str, Any] = {"tool": tool, "arguments": arguments}
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await asyncio.wait_for(session.initialize(), timeout=timeout)
                server_info = getattr(init, "serverInfo", None) or getattr(init, "server_info", None)
                result["initialize"] = {
                    "protocolVersion": getattr(init, "protocolVersion", None) or getattr(init, "protocol_version", None),
                    "serverInfo": {
                        "name": getattr(server_info, "name", None),
                        "version": getattr(server_info, "version", None),
                    },
                    "instructions": getattr(init, "instructions", None),
                }
                listed = await asyncio.wait_for(session.list_tools(), timeout=timeout)
                tools = getattr(listed, "tools", []) or []
                result["tools"] = [
                    {"name": getattr(t, "name", None), "description": getattr(t, "description", None)}
                    for t in tools
                ]
                if tool:
                    res = await asyncio.wait_for(session.call_tool(tool, arguments=arguments), timeout=timeout)
                    texts = []
                    for item in getattr(res, "content", []) or []:
                        text = getattr(item, "text", None)
                        if text is not None:
                            texts.append(text)
                    result["call_result"] = {
                        "isError": bool(getattr(res, "isError", False)),
                        "texts": texts,
                        "structuredContent": getattr(res, "structuredContent", None),
                    }
        return result

    def execute(self, action: Mapping[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        payload = dict(action.get("payload") or action.get("parameters") or {})
        kind = action.get("kind") or action.get("action_type") or ""
        tool = payload.get("tool")
        arguments = payload.get("arguments")
        if arguments is None:
            if kind == "mcp.write_artifact":
                arguments = {"name": payload.get("name", payload.get("path")), "content": payload.get("content")}
            elif kind == "mcp.list_tools":
                arguments = {}
            else:
                arguments = dict(payload)
        started = time.perf_counter()
        try:
            data = asyncio.run(asyncio.wait_for(self._call(tool, arguments or {}, timeout), timeout=timeout + 10))
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            call_result = data.get("call_result") or {}
            is_error = bool(call_result.get("isError")) if tool else False
            if is_error:
                stage = "failed"
                raw_status = "mcp_tool_error"
                detail = "MCP tool returned isError=true: " + " ".join(call_result.get("texts") or [])[:1500]
            else:
                stage = "executed"
                raw_status = "ok" if tool else "listed"
                detail = "real MCP stdio session completed" + ("; tool call returned" if tool else "; tools listed")
            text_blob = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
            return {
                "source": self.name,
                "adapter": self.name,
                "adapter_version": self.version,
                "stage": stage,
                "raw_status": raw_status,
                "detail": detail,
                "raw_payload_digest": _sha256(text_blob),
                "attempt": {
                    "duration_ms": elapsed_ms,
                    "transport": "stdio",
                    "bridge": str(BRIDGE),
                    "sandboxed_server": "mcp_world_server.py",
                    "mcp": data,
                    "protocol_result": call_result,
                },
                "mcp": data,
            }
        except Exception as exc:  # transport/protocol failure: outcome of any world effect is unknown
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            return {
                "source": self.name,
                "adapter": self.name,
                "adapter_version": self.version,
                "stage": "unknown",
                "raw_status": "mcp_transport_error",
                "detail": f"{type(exc).__name__}: {str(exc)[:1000]}",
                "raw_payload_digest": _sha256(str(exc).encode("utf-8")),
                "attempt": {"duration_ms": elapsed_ms, "transport": "stdio", "error": type(exc).__name__},
                "mcp": None,
            }


__all__ = ["ADAPTER_VERSION", "McpWorldAdapter"]
