"""带来源的观察登记：只追加的本地 SQLite 存储。

保存的是用户陈述或明确输入，不是独立核实、科学证据或居民自述。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Literal
from uuid import uuid4

ObservationKind = Literal["fact", "experience", "interpretation", "skill"]
KINDS: tuple[str, ...] = ("fact", "experience", "interpretation", "skill")


class ObservationError(ValueError):
    """输入不符合登记契约。"""


def _required_text(value: str, name: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise ObservationError(f"{name} 必须是文本")
    cleaned = value.strip()
    if not cleaned:
        raise ObservationError(f"{name} 不能为空")
    if len(cleaned) > max_length:
        raise ObservationError(f"{name} 超过 {max_length} 字符上限")
    return cleaned


class ObservationStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            # AUTOINCREMENT 保证同一毫秒也不会复用编号；不带更新/删除 API。
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS observations (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    subject TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('fact','experience','interpretation','skill')),
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'registered_unverified'
                )
                """
            )

    def register_observation(
        self,
        subject: str,
        kind: ObservationKind,
        title: str,
        content: str,
        source: str,
    ) -> dict[str, object]:
        subject = _required_text(subject, "subject", 160)
        if kind not in KINDS:
            raise ObservationError("kind 只能是 fact、experience、interpretation 或 skill")
        title = _required_text(title, "title", 240)
        content = _required_text(content, "content", 12000)
        source = _required_text(source, "source", 2000)
        obs_id = "obs-" + uuid4().hex[:16]
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO observations(id,subject,kind,title,content,source,created_at) VALUES(?,?,?,?,?,?,?)",
                (obs_id, subject, kind, title, content, source, created_at),
            )
        return {
            "id": obs_id,
            "subject": subject,
            "kind": kind,
            "title": title,
            "content": content,
            "source": source,
            "created_at": created_at,
            "status": "registered_unverified",
            "note": "已登记用户提供的陈述与来源；不代表已独立核实。",
        }

    def recall_observations(
        self,
        subject: str | None = None,
        keyword: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, object]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ObservationError("limit 必须是 1 到 100 的整数")
        clauses: list[str] = []
        params: list[object] = []
        if subject is not None and subject.strip():
            clauses.append("subject = ?")
            params.append(subject.strip())
        if keyword is not None and keyword.strip():
            # instr 按字面匹配，不把用户输入解释成 SQL 通配符。
            clauses.append("(instr(lower(title), lower(?)) > 0 OR instr(lower(content), lower(?)) > 0 OR instr(lower(source), lower(?)) > 0)")
            word = keyword.strip()
            params.extend([word, word, word])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT id,subject,kind,title,content,source,created_at,status FROM observations{where} ORDER BY seq DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def count(self, subject: str | None = None) -> int:
        with self._connect() as conn:
            if subject:
                return int(conn.execute("SELECT COUNT(*) FROM observations WHERE subject = ?", (subject,)).fetchone()[0])
            return int(conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0])
