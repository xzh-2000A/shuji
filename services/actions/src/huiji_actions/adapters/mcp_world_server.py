"""MCP world server executed INSIDE the AppContainer by the sandbox python.

Run as: python.exe -I mcp_world_server.py <world_root>
It exposes world artifact tools over the real MCP stdio protocol.
"""
import json
import pathlib
import sys

from mcp.server.mcpserver import MCPServer

root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
server = MCPServer(
    name="huiji-g3-world",
    instructions="World artifact tools bound to the sandboxed world root.",
)


def _safe(rel: str):
    p = pathlib.Path(rel)
    if p.is_absolute() or p.drive or ".." in p.parts or not rel.strip():
        raise ValueError("path_rejected_outside_world")
    return root / p


@server.tool(name="write_artifact", description="Write a UTF-8 text artifact inside the sandboxed world root.")
def write_artifact(name: str, content: str) -> str:
    target = _safe(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
    return json.dumps({"ok": True, "path": name, "bytes": len(content.encode("utf-8"))}, ensure_ascii=True)


@server.tool(name="read_artifact", description="Read a UTF-8 text artifact inside the sandboxed world root.")
def read_artifact(name: str) -> str:
    target = _safe(name)
    content = target.read_text(encoding="utf-8")
    return json.dumps({"ok": True, "path": name, "content": content}, ensure_ascii=True)


if __name__ == "__main__":
    server.run(transport="stdio")
