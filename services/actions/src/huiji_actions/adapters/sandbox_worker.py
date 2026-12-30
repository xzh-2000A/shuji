"""World-mutation worker executed INSIDE the AppContainer by the sandbox python.

Receives one base64url-encoded JSON request as argv[1] and prints one JSON line.
World root is the process cwd (granted F to the AppContainer SID by the host).
"""
import base64
import json
import pathlib
import sys
import time

root = pathlib.Path.cwd()
req = json.loads(base64.urlsafe_b64decode(sys.argv[1]).decode("utf-8"))


def _safe_rel(rel):
    p = pathlib.Path(rel)
    if p.is_absolute() or p.drive or ".." in p.parts or not str(rel).strip():
        return None
    return p


def _write_one(rel, content):
    p = _safe_rel(rel)
    if p is None:
        return {"path": rel, "ok": False, "error": "path_rejected_outside_world"}
    try:
        target = root / p
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
        return {"path": str(p).replace("\\", "/"), "ok": True, "bytes": len(content.encode("utf-8"))}
    except OSError as exc:
        return {"path": rel, "ok": False, "error": type(exc).__name__ + ": " + str(exc)}


op = req.get("op")
if op == "write":
    item = _write_one(req["path"], req["content"])
    result = {"ok": item["ok"], "partial": False, "items": [item]}
elif op == "batch":
    items = [_write_one(it["path"], it["content"]) for it in req["items"]]
    ok_count = sum(1 for it in items if it["ok"])
    result = {"ok": ok_count == len(items), "partial": 0 < ok_count < len(items), "items": items}
elif op == "slow_write":
    time.sleep(float(req.get("delay_seconds", 1.5)))
    item = _write_one(req["path"], req["content"])
    result = {"ok": item["ok"], "partial": False, "items": [item]}
elif op == "write_then_slow":
    item = _write_one(req["path"], req["content"])
    time.sleep(float(req.get("delay_seconds", 1.5)))
    result = {"ok": item["ok"], "partial": False, "items": [item]}
else:
    result = {"ok": False, "partial": False, "error": "unsupported_op:" + str(op)}
print(json.dumps(result, ensure_ascii=True))
