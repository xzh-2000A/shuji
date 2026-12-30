"""本地运行观测：只记耗时、事件、模型/工具名与异常类型，不记消息正文、工具参数或密钥。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from typing import Any
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class RunCollector(BaseCallbackHandler):
    events: list[dict[str, Any]] = field(default_factory=list)
    _starts: dict[str, tuple[float, str]] = field(default_factory=dict)

    def _start(self, run_id: Any, event: str, name: str) -> None:
        self._starts[str(run_id)] = (time.perf_counter(), event)
        self.events.append({"event": event + "_start", "name": name, "at": _utc_now()})

    def _end(self, run_id: Any, event: str, status: str = "ok", detail: str | None = None) -> None:
        started = self._starts.pop(str(run_id), None)
        record: dict[str, Any] = {"event": event + "_end", "status": status, "at": _utc_now()}
        if started is not None:
            record["duration_ms"] = round((time.perf_counter() - started[0]) * 1000, 2)
        if detail:
            record["detail"] = detail
        self.events.append(record)

    @staticmethod
    def _name(serialized: Any, kwargs: dict[str, Any]) -> str:
        if isinstance(serialized, dict):
            return str(serialized.get("name") or serialized.get("id") or "unnamed")[-120:]
        return str(kwargs.get("name") or "unnamed")[-120:]

    def on_tool_start(self, serialized: Any, input_str: str, *, run_id: Any, **kwargs: Any) -> None:
        # 故意丢弃 input_str：参数可能含用户原文或隐私。
        self._start(run_id, "tool", self._name(serialized, kwargs))

    def on_tool_end(self, output: Any, *, run_id: Any, **kwargs: Any) -> None:
        self._end(run_id, "tool")

    def on_tool_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self._end(run_id, "tool", "error", type(error).__name__)

    def on_llm_start(self, serialized: Any, prompts: list[str], *, run_id: Any, **kwargs: Any) -> None:
        self._start(run_id, "model", self._name(serialized, kwargs))

    def on_chat_model_start(self, serialized: Any, messages: Any, *, run_id: Any, **kwargs: Any) -> None:
        self._start(run_id, "model", self._name(serialized, kwargs))

    def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        self._end(run_id, "model")

    def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self._end(run_id, "model", "error", type(error).__name__)

    def tool_names(self) -> list[str]:
        return [e["name"] for e in self.events if e["event"] == "tool_start" and e.get("name")]

    def model_calls(self) -> int:
        return sum(1 for e in self.events if e["event"] == "model_start")

    def tool_calls(self) -> int:
        return sum(1 for e in self.events if e["event"] == "tool_start")

    def errors(self) -> int:
        return sum(1 for e in self.events if e.get("status") == "error")


def append_run(
    path: str | Path,
    *,
    thread_id: str,
    duration_ms: float,
    outcome: str,
    events: list[dict[str, Any]],
    model: str | None = None,
    recovery: dict[str, Any] | None = None,
) -> dict[str, Any]:
    record = {
        "run_id": "run-" + uuid4().hex[:12],
        "at": _utc_now(),
        "thread_id": thread_id,
        "model": model or None,
        "outcome": outcome,
        "duration_ms": round(duration_ms, 2),
        "tool_calls": sum(1 for e in events if e.get("event") == "tool_start"),
        "model_calls": sum(1 for e in events if e.get("event") == "model_start"),
        "errors": sum(1 for e in events if e.get("status") == "error"),
        "events": events,
    }
    if recovery:
        # 只记恢复方式、同模型/无工具与主输出缺陷类别等结构化说明，不记消息正文。
        record["recovery"] = recovery
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def read_runs(path: str | Path, limit: int = 10) -> list[dict[str, Any]]:
    path = Path(path)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                # 不删除损坏记录，也不把它当正常运行；保留原文件供人检查。
                continue
    return rows[-limit:]


def monitor_summary(path: str | Path) -> dict[str, Any]:
    rows = read_runs(path, limit=1_000_000)
    durations = [float(r.get("duration_ms", 0)) for r in rows]
    return {
        "runs_recorded": len(rows),
        # 主图失败但同模型纯文本续聊已给出有效答复的轮次单列，不伪装成一次顺利的 ok，也不混入未恢复失败。
        "failed_runs": sum(1 for r in rows if r.get("outcome") not in {"ok", "recovered_plain_chat"}),
        "recovered_plain_chat_runs": sum(1 for r in rows if r.get("outcome") == "recovered_plain_chat"),
        "tool_calls": sum(int(r.get("tool_calls", 0)) for r in rows),
        "model_calls": sum(int(r.get("model_calls", 0)) for r in rows),
        "average_duration_ms": round(sum(durations) / len(durations), 2) if durations else None,
        "last_run_at": rows[-1].get("at") if rows else None,
        "privacy": "仅耗时、事件名、模型/工具名、异常类型；不含消息正文、工具参数或密钥。",
    }
