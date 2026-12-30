"""projects/huiji 的 DSH 宿主运行桥（标准库 SQLite，单次 JSON RPC）。

DSH 负责宿主事件；本模块是 projects/huiji 拥有的运行状态入口：
- 只接受本项目声明的枢机主体 self:huiji；
- 会话步进写入本项目的 data/huiji.sqlite（与 HuijiRuntime 同一运行数据目录/库文件）；
- 自动取回只读本项目 observations 表里登记给该主体的记录；
- 每次 RPC 都重新校验项目运行硬契约，缺失/缩窄/身份被改写就拒绝。

本模块不调用模型、不代替模型发言、不把步进或取回冒称意识、情绪、记忆已学会或科学证据。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

from .foundation import RuntimeConstraintError, load_runtime_contract
from .observations import KINDS, ObservationStore

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = PROJECT_ROOT / "data" / "huiji.sqlite"
DEFAULT_LEGACY = PROJECT_ROOT / ".local" / "workspace" / "native" / "materials.json"
RUNTIME_SUBJECT = "self:huiji"
MAX_TEXT = 12000


class HostBridgeError(ValueError):
    """宿主桥输入或协议不符合契约。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value: Any, name: str, *, required: bool = True, max_length: int = 300) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise HostBridgeError(f"{name} 必须是文本")
    cleaned = value.strip()
    if required and not cleaned:
        raise HostBridgeError(f"{name} 不能为空")
    if len(cleaned) > max_length:
        raise HostBridgeError(f"{name} 超过 {max_length} 字符上限")
    return cleaned


def _optional_int(value: Any, name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise HostBridgeError(f"{name} 必须是整数或空")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    raise HostBridgeError(f"{name} 必须是整数或空")


def _subject(value: Any) -> str:
    subject = _text(value, "subjectId", max_length=80)
    if subject != RUNTIME_SUBJECT:
        raise HostBridgeError(
            f"本运行基础只登记了 declared subject {RUNTIME_SUBJECT}，拒绝把其他主体自动并入枢机"
        )
    return subject


class HostRuntimeStore:
    """项目运行数据的宿主投影；与通用观察账本共用同一 SQLite 数据库。"""

    def __init__(self, db_path: str | Path | None = None, *, project_root: Path = PROJECT_ROOT):
        self.project_root = Path(project_root)
        # 先过硬契约，再创建任何目录/表：被窄化或身份改写的项目不能借宿主桥继续运行。
        contract = load_runtime_contract(self.project_root)
        if contract["foundation"].get("identity", {}).get("subject_key") != RUNTIME_SUBJECT:
            raise RuntimeConstraintError("foundation 主体键不是 self:huiji，宿主桥拒绝启动")
        self.db_path = Path(db_path) if db_path else self.project_root / "data" / "huiji.sqlite"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.observations = ObservationStore(self.db_path)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _initialize(self) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS host_subjects (
                        subject_id TEXT PRIMARY KEY,
                        display_name TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS host_sessions (
                        session_id TEXT PRIMARY KEY,
                        subject_id TEXT NOT NULL,
                        model TEXT,
                        provider TEXT,
                        host TEXT NOT NULL,
                        pid INTEGER,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        step_count INTEGER NOT NULL DEFAULT 0,
                        last_turn INTEGER,
                        last_step INTEGER
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS host_steps (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        subject_id TEXT NOT NULL,
                        model TEXT,
                        provider TEXT,
                        host TEXT NOT NULL,
                        pid INTEGER,
                        turn INTEGER,
                        step INTEGER,
                        observed_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_host_steps_session ON host_steps(session_id, seq)"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO host_subjects(subject_id, display_name, created_at) VALUES(?,?,?)",
                    (RUNTIME_SUBJECT, "枢机", now),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def has_session(self, subject_id: str, session_id: str) -> bool:
        subject = _subject(subject_id)
        session = _text(session_id, "sessionId", max_length=300)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM host_sessions WHERE session_id = ? AND subject_id = ?",
                (session, subject),
            ).fetchone()
        return row is not None

    def bind_session(
        self,
        subject_id: str,
        session_id: str,
        *,
        model: str | None = None,
        provider: str | None = None,
        host: str = "dsh",
        pid: int | None = None,
    ) -> dict[str, Any]:
        subject = _subject(subject_id)
        session = _text(session_id, "sessionId", max_length=300)
        model_text = _text(model, "model", required=False, max_length=300) or None
        provider_text = _text(provider, "provider", required=False, max_length=300) or None
        host_text = _text(host, "host", required=False, max_length=80) or "dsh"
        pid_value = _optional_int(pid, "pid")
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM host_sessions WHERE session_id = ?", (session,)
                ).fetchone()
                if existing is not None and existing["subject_id"] != subject:
                    raise HostBridgeError("session 已登记给其他主体，拒绝自动改归属")
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO host_sessions(session_id, subject_id, model, provider, host, pid, created_at, updated_at)
                        VALUES(?,?,?,?,?,?,?,?)
                        """,
                        (session, subject, model_text, provider_text, host_text, pid_value, now, now),
                    )
                    created = True
                else:
                    conn.execute(
                        """
                        UPDATE host_sessions SET
                            model = COALESCE(?, model),
                            provider = COALESCE(?, provider),
                            host = ?, pid = ?, updated_at = ?
                        WHERE session_id = ? AND subject_id = ?
                        """,
                        (model_text, provider_text, host_text, pid_value, now, session, subject),
                    )
                    created = False
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            row = conn.execute("SELECT * FROM host_sessions WHERE session_id = ?", (session,)).fetchone()
        return {
            "bound": True,
            "created": created,
            "subjectId": subject,
            "sessionId": session,
            "model": row["model"],
            "provider": row["provider"],
            "stepCount": int(row["step_count"]),
            "at": now,
        }

    def record_session_step(self, **payload: Any) -> dict[str, Any]:
        subject = _subject(payload.get("subjectId"))
        session = _text(payload.get("sessionId"), "sessionId", max_length=300)
        model_text = _text(payload.get("model"), "model", required=False, max_length=300) or None
        provider_text = _text(payload.get("provider"), "provider", required=False, max_length=300) or None
        host_text = _text(payload.get("host"), "host", required=False, max_length=80) or "dsh"
        pid_value = _optional_int(payload.get("pid"), "pid")
        turn = _optional_int(payload.get("turn"), "turn")
        step = _optional_int(payload.get("step"), "step")
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT * FROM host_sessions WHERE session_id = ? AND subject_id = ?",
                    (session, subject),
                ).fetchone()
                if existing is None:
                    conn.execute("ROLLBACK")
                    return {
                        "bound": False,
                        "reason": "session-not-registered",
                        "sessionId": session,
                        "step": None,
                        "model": None,
                        "at": now,
                    }
                previous = int(existing["step_count"])
                cur = conn.execute(
                    """
                    INSERT INTO host_steps(session_id, subject_id, model, provider, host, pid, turn, step, observed_at)
                    VALUES(?,?,?,?,?,?,?,?,?)
                    """,
                    (session, subject, model_text or existing["model"], provider_text or existing["provider"], host_text, pid_value, turn, step, now),
                )
                conn.execute(
                    """
                    UPDATE host_sessions SET
                        model = COALESCE(?, model), provider = COALESCE(?, provider),
                        host = ?, pid = ?, updated_at = ?, step_count = step_count + 1,
                        last_turn = ?, last_step = ?
                    WHERE session_id = ? AND subject_id = ?
                    """,
                    (model_text, provider_text, host_text, pid_value, now, turn, step, session, subject),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return {
            "bound": True,
            "seq": int(cur.lastrowid),
            "sessionId": session,
            "subjectId": subject,
            "model": model_text or existing["model"],
            "provider": provider_text or existing["provider"],
            "previousStepCount": previous,
            "stepCount": previous + 1,
            "at": now,
        }

    def search_materials(self, subject_id: str, terms: list[dict[str, Any]], *, limit: int = 3, min_score: int = 2) -> list[dict[str, Any]]:
        """按 DSH 提取的检索词对项目 observations 做确定性字面排序；不调用模型。"""
        subject = _subject(subject_id)
        if not isinstance(terms, list) or not terms:
            return []
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise HostBridgeError("limit 必须是 1 到 20 的整数")
        cleaned_terms: list[tuple[str, float]] = []
        for item in terms[:80]:
            if not isinstance(item, dict):
                raise HostBridgeError("terms 的每项必须是对象")
            term = _text(item.get("term"), "term", max_length=100).lower()
            weight = item.get("weight")
            if isinstance(weight, bool) or not isinstance(weight, (int, float)):
                raise HostBridgeError("term.weight 必须是数字")
            cleaned_terms.append((term, float(weight)))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, subject, kind, title, content, source, created_at, status FROM observations WHERE subject = ? AND status = ? ORDER BY seq DESC",
                (subject, "registered_unverified"),
            ).fetchall()
        ranked: list[tuple[float, int, str, sqlite3.Row]] = []
        for row in rows:
            content = f"{row['title']}\n{row['content']}".lower()
            source = str(row["source"] or "").lower()
            score = 0.0
            matched = 0
            for term, weight in cleaned_terms:
                in_content = term in content
                in_source = term in source
                if not in_content and not in_source:
                    continue
                matched += 1
                score += weight * (2 if in_content else 1)
            if matched > 0 and score >= min_score:
                ranked.append((score, matched, str(row["created_at"] or ""), row))
        # 与旧 DSH 桥排序语义一致：分数高、命中多、createdAt 新在前；同分按 id 升序（稳定排序）。
        ranked.sort(key=lambda item: str(item[3]["id"]))
        ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        hits: list[dict[str, Any]] = []
        for score, matched, _, row in ranked[:limit]:
            hits.append(
                {
                    "score": score,
                    "matched": matched,
                    "material": {
                        "id": row["id"],
                        "kind": row["kind"],
                        "title": row["title"],
                        "content": row["content"],
                        "source": row["source"],
                        "createdAt": row["created_at"],
                        "status": "active",
                    },
                }
            )
        return hits

    def overview(self) -> dict[str, Any]:
        with self._connect() as conn:
            sessions = int(conn.execute("SELECT COUNT(*) FROM host_sessions WHERE subject_id = ?", (RUNTIME_SUBJECT,)).fetchone()[0])
            steps = int(conn.execute("SELECT COUNT(*) FROM host_steps WHERE subject_id = ?", (RUNTIME_SUBJECT,)).fetchone()[0])
            observations = int(conn.execute("SELECT COUNT(*) FROM observations WHERE subject = ?", (RUNTIME_SUBJECT,)).fetchone()[0])
            last_session = conn.execute(
                "SELECT * FROM host_sessions WHERE subject_id = ? ORDER BY updated_at DESC, session_id DESC LIMIT 1",
                (RUNTIME_SUBJECT,),
            ).fetchone()
            last_step = conn.execute(
                "SELECT * FROM host_steps WHERE subject_id = ? ORDER BY seq DESC LIMIT 1", (RUNTIME_SUBJECT,)
            ).fetchone()
        return {
            "backend": "projects.huiji",
            "subjectId": RUNTIME_SUBJECT,
            "database": str(self.db_path),
            "sessions": sessions,
            "recordedSteps": steps,
            "observations": observations,
            "lastSession": dict(last_session) if last_session else None,
            "lastStep": dict(last_step) if last_step else None,
            "countedAt": _now(),
        }

    def import_legacy_materials(self, source_path: str | Path) -> dict[str, Any]:
        """把旧 DSH 原生材料只读导入本项目的 observations；保留原 id/内容/来源/时间，幂等可重跑。

        这是显式的一次性数据接入命令，不在每个宿主 RPC 中自动发生；原文件绝不改写。
        """
        path = Path(source_path)
        raw_bytes = path.read_bytes()
        parsed = json.loads(raw_bytes.decode("utf-8"))
        rows = parsed.get("materials") if isinstance(parsed, dict) else None
        if not isinstance(rows, list):
            raise HostBridgeError("旧原生材料格式不含 materials 列表")
        inserted = existing = skipped = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for item in rows:
                    if not isinstance(item, dict):
                        skipped += 1
                        continue
                    if item.get("subjectId") != RUNTIME_SUBJECT or item.get("status") != "active":
                        skipped += 1
                        continue
                    kind = item.get("kind")
                    material_id = str(item.get("id") or "").strip()
                    content = str(item.get("content") or "").strip()
                    if kind not in KINDS or not material_id or not content or len(content) > MAX_TEXT:
                        skipped += 1
                        continue
                    title = " ".join(content.split())[:100] or "旧版原生材料"
                    source = str(item.get("source") or "legacy-dsh-native").strip()[:2000] or "legacy-dsh-native"
                    created_at = str(item.get("createdAt") or _now()).strip()
                    if conn.execute("SELECT 1 FROM observations WHERE id = ?", (material_id,)).fetchone():
                        existing += 1
                        continue
                    conn.execute(
                        "INSERT INTO observations(id, subject, kind, title, content, source, created_at, status) VALUES(?,?,?,?,?,?,?,?)",
                        (material_id, RUNTIME_SUBJECT, kind, title, content, source, created_at, "registered_unverified"),
                    )
                    inserted += 1
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return {
            "ok": True,
            "source": str(path),
            "sourceSha256": hashlib.sha256(raw_bytes).hexdigest(),
            "sourceRows": len(rows),
            "inserted": inserted,
            "alreadyPresent": existing,
            "skipped": skipped,
            "projectObservations": self.observations.count(RUNTIME_SUBJECT),
            "note": "复制的是旧主体的已有记录；状态统一 registered_unverified，不升格事实或知识；旧原生文件未修改。",
        }


def dispatch(store: HostRuntimeStore, method: str, args: dict[str, Any]) -> Any:
    if not isinstance(args, dict):
        raise HostBridgeError("args 必须是对象")
    if method == "ping":
        return {"ok": True, "backend": "projects.huiji", "subjectId": RUNTIME_SUBJECT, "contractChecked": True, "database": str(store.db_path)}
    if method == "overview":
        return store.overview()
    if method == "has_session":
        return {"bound": store.has_session(args.get("subjectId"), args.get("sessionId"))}
    if method == "bind_session":
        return store.bind_session(
            args.get("subjectId"), args.get("sessionId"),
            model=args.get("model"), provider=args.get("provider"),
            host=args.get("host", "dsh"), pid=args.get("pid"),
        )
    if method == "record_session_step":
        return store.record_session_step(**args)
    if method == "search_materials":
        return store.search_materials(
            args.get("subjectId"), args.get("terms"),
            limit=args.get("limit", 3), min_score=args.get("minScore", 2),
        )
    raise HostBridgeError(f"未知方法：{method}")


def _rpc_response(store: HostRuntimeStore, request: Any) -> dict[str, Any]:
    identifier = request.get("id") if isinstance(request, dict) else None
    try:
        if not isinstance(request, dict):
            raise HostBridgeError("请求必须是 JSON 对象")
        method = _text(request.get("method"), "method", max_length=80)
        result = dispatch(store, method, request.get("args") or {})
        return {"id": identifier, "ok": True, "result": result}
    except Exception as exc:  # noqa: BLE001 - 协议边界返回错误类型与消息，由宿主桥记录，不抛栈泄密。
        return {"id": identifier, "ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m huiji.host_bridge", description="projects/huiji DSH 宿主运行桥（只写项目 data；不调用模型）")
    sub = parser.add_subparsers(dest="command", required=True)
    rpc = sub.add_parser("rpc", help="从 stdin 读一条 JSON-RPC 请求并向 stdout 写一条响应")
    rpc.add_argument("--db", default="", help="覆盖 SQLite 文件（仅供隔离测试）")
    overview = sub.add_parser("overview", help="只读宿主桥账本计数；首次打开会建表")
    overview.add_argument("--db", default="")
    imp = sub.add_parser("import-legacy", help="显式只读导入旧 DSH 原生 materials.json 到项目 observations（幂等）")
    imp.add_argument("--file", default=str(DEFAULT_LEGACY))
    imp.add_argument("--db", default="")
    args = parser.parse_args(argv)
    try:
        store = HostRuntimeStore(args.db or None)
    except (RuntimeConstraintError, OSError, ValueError) as exc:
        payload = {"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    if args.command == "overview":
        print(json.dumps(store.overview(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "import-legacy":
        try:
            print(json.dumps(store.import_legacy_materials(args.file), ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError, HostBridgeError, sqlite3.Error) as exc:
            print(json.dumps({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}}, ensure_ascii=False))
            return 1
    raw = sys.stdin.read()
    try:
        request = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(json.dumps({"id": None, "ok": False, "error": {"type": "JSONDecodeError", "message": str(exc)}}, ensure_ascii=False))
        return 1
    response = _rpc_response(store, request)
    print(json.dumps(response, ensure_ascii=False, separators=(",", ":")))
    return 0 if response.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
