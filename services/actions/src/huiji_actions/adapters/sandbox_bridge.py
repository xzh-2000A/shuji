"""Host-side stdio bridge: normal stdio <-> AppContainer+Job sandboxed MCP server.

The MCP SDK client spawns this bridge as a normal host process; the bridge
starts the sandboxed python MCP server and forwards bytes without interpreting
the MCP protocol.
"""
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
ACTIONS_SRC = str(ROOT / "services" / "actions" / "src")
if ACTIONS_SRC not in sys.path:
    sys.path.insert(0, ACTIONS_SRC)

from huiji_actions.executor import SandboxExecutor  # noqa: E402


def _pump_stdin(proc) -> None:
    import os
    try:
        while True:
            # os.read returns as soon as bytes are available; buffered .read(n) on
            # a pipe would wait for n bytes and deadlock small JSON-RPC messages.
            chunk = os.read(sys.stdin.fileno(), 65536)
            if not chunk:
                break
            proc.stdin.write(chunk)
        try:
            proc.stdin.close()
        except Exception:
            pass
    except Exception:
        pass


def _pump_out(stream_in, stream_out) -> None:
    try:
        while True:
            chunk = stream_in.read(65536)
            if not chunk:
                break
            stream_out.write(chunk)
            stream_out.flush()
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--world", required=True)
    parser.add_argument("--server-script", required=True)
    args = parser.parse_args()
    executor = SandboxExecutor(runtime_dir=args.runtime)
    executor.ensure_runtime_acl()
    world = executor.grant_world(args.world)
    proc = executor.spawn([str(executor.python_exe), "-I", args.server_script, world], cwd=world)
    t_in = threading.Thread(target=_pump_stdin, args=(proc,), daemon=True)
    t_out = threading.Thread(target=_pump_out, args=(proc.stdout, sys.stdout.buffer), daemon=True)
    t_err = threading.Thread(target=_pump_out, args=(proc.stderr, sys.stderr.buffer), daemon=True)
    t_in.start()
    t_out.start()
    t_err.start()
    try:
        code = proc.wait_raw()
    except Exception:
        proc.kill()
        try:
            code = proc.wait_raw(5)
        except Exception:
            code = 1
    finally:
        t_out.join(2)
        t_err.join(2)
        proc.close()
    return int(code or 0)


if __name__ == "__main__":
    sys.exit(main())
