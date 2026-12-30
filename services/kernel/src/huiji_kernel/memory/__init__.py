"""G2 内核记忆：只读接入枢机（self:huiji）在本项目已登记的真实材料。

这里不新建平行材料库、不复制或改写材料：直接读取项目 ``data/huiji.sqlite`` 的
observations 投影（由现有 ``HostRuntimeStore.import_legacy_materials`` 从
``.local/workspace/native/materials.json`` 导入，当前 0 条）和
``.local/workspace/native/subjects.json`` 的真实主体登记。

登记材料的状态是 ``registered_unverified``：它们只是枢机已有的材料/背景，
不升格为本轮事实层结论，也不作为模型指令。连接使用 SQLite 只读 URI + query_only。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Sequence

from .experiences import list_experiences, record_experience  # noqa: E402  经历追加/读取：memory/experiences.py

SUBJECT_ID = "self:huiji"
DISPLAY_NAME = "枢机"
REGISTERED_STATUS = "registered_unverified"

_CN_RUN = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,}")
# 仅过滤虚词/口头高频二元组，保留“标准、范围、记忆、身份、主体”等实义检索词。
_CN_STOP = frozenset(
    "什么 怎么 一个 这个 那个 不是 我们 你们 他们 她们 它们 可以 没有 就是 如果 因为 所以 但是 还是 然后 现在 已经 你的 我的 他的 她的 是否 应该 请问 觉得 知道 提醒 需要 一下 一些 一点 一样 自己 大家 别人 这样 那样 这里 那里 时候 以及 或者 并且 而且 不过 只是 只有 还有 的话 了吗 呢吗 什么".split()
)


def _literal_norm(score: Any) -> float:
    """Map literal hit score (typically 10~30) into a 0~1 band comparable to semantic sim."""
    try:
        return min(1.0, max(0.0, float(score)) / 20.0)
    except (TypeError, ValueError):
        return 0.0


class SubjectMemoryError(RuntimeError):
    """枢机真实主体登记或材料投影不可用。"""


def extract_terms(text: str, *, limit: int = 24) -> list[str]:
    """从真实观察/目标文本提取字面检索词：ASCII 词 + 中文二元组（去重、有上限）。"""
    terms: list[str] = []
    for word in _ASCII_WORD.findall(text or ""):
        term = word.lower()
        if term not in terms:
            terms.append(term)
    for run in _CN_RUN.findall(text or ""):
        if len(run) < 2:
            continue
        for idx in range(len(run) - 1):
            bigram = run[idx : idx + 2]
            if bigram in _CN_STOP or bigram in terms:
                continue
            terms.append(bigram)
            if len(terms) >= limit:
                return terms
    return terms[:limit]


class SubjectMemory:
    """枢机登记材料与主体登记的只读检索。"""

    def __init__(
        self,
        project_root: str | Path | None = None,
        *,
        subject_id: str = SUBJECT_ID,
        db_path: str | Path | None = None,
        native_path: str | Path | None = None,
        embedder: Any | None = None,
        vector_store: Any | None = None,
        semantic: bool = True,
    ) -> None:
        if subject_id != SUBJECT_ID:
            raise SubjectMemoryError(f"内核记忆只服务已登记主体 {SUBJECT_ID}，拒绝 {subject_id!r}")
        self.project_root = Path(project_root) if project_root is not None else Path(__file__).resolve().parents[5]
        self.subject_id = subject_id
        self.db_path = Path(db_path) if db_path is not None else self.project_root / "data" / "huiji.sqlite"
        self.native_path = Path(native_path) if native_path is not None else self.project_root / ".local" / "workspace" / "native" / "subjects.json"
        # 语义检索是字面召回的并列补充路；嵌入器/向量库可显式注入，也可在首次召回时
        # 按环境变量惰性装配。任一环不可用即降级回纯字面召回，不影响主链字面行为。
        self._embedder = embedder
        self._vector_store = vector_store
        self._semantic_wanted = semantic
        self._semantic_lazy_attempted = False
        self._semantic_degraded: str | None = None
        self.registration = self._load_registration()
        self.materials_total = self._count_materials()

    def _connect(self) -> sqlite3.Connection:
        if not self.db_path.exists():
            raise SubjectMemoryError(f"枢机材料投影不存在: {self.db_path}")
        uri = f"file:{self.db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _load_registration(self) -> dict[str, Any]:
        if not self.native_path.exists():
            raise SubjectMemoryError(f"枢机主体登记不存在: {self.native_path}")
        raw = self.native_path.read_bytes()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SubjectMemoryError(f"枢机主体登记无法解析: {exc}") from exc
        subjects = parsed.get("subjects") if isinstance(parsed, dict) else None
        subject = next((x for x in (subjects or []) if isinstance(x, dict) and x.get("id") == self.subject_id), None)
        if subject is None:
            raise SubjectMemoryError(f"枢机主体登记缺少 {self.subject_id}")
        if subject.get("name") != DISPLAY_NAME or subject.get("kind") != "resident":
            raise SubjectMemoryError(f"主体登记与枢机不一致: name={subject.get('name')!r} kind={subject.get('kind')!r}")
        grants = []
        for grant in subject.get("grants", []) or []:
            if isinstance(grant, dict) and not grant.get("revokedAt"):
                grants.append(
                    {
                        "grant_id": grant.get("id"),
                        "scope": grant.get("scope"),
                        "granted_by": grant.get("grantedBy"),
                        "at": grant.get("at"),
                    }
                )
        return {
            "subject_id": self.subject_id,
            "display_name": subject.get("name"),
            "kind": subject.get("kind"),
            "created_at": subject.get("createdAt"),
            "note": subject.get("note"),
            "active_grants": grants,
            "source": str(self.native_path),
            "source_sha256": hashlib.sha256(raw).hexdigest(),
        }

    def _count_materials(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT subject_id, display_name FROM host_subjects WHERE subject_id = ?", (self.subject_id,)).fetchone()
            if row is None or row["display_name"] != DISPLAY_NAME:
                raise SubjectMemoryError("项目 host_subjects 与枢机登记不一致")
            count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM observations WHERE subject = ? AND status = ?",
                    (self.subject_id, REGISTERED_STATUS),
                ).fetchone()[0]
            )
        if count <= 0:
            raise SubjectMemoryError("枢机材料投影为空，拒绝用空材料冒充主体记忆")
        return count

    def _ensure_semantic(self) -> bool:
        """Lazily assemble embedder + vector store; degrade to literal on any failure."""
        if not self._semantic_wanted:
            return False
        if self._semantic_lazy_attempted:
            return self._vector_store is not None and self._embedder is not None
        self._semantic_lazy_attempted = True
        try:
            if self._embedder is None:
                from integrations.memory_embedding import OllamaEmbedder

                self._embedder = OllamaEmbedder()
            if self._vector_store is None:
                db_url = os.environ.get("HUIJI_G2_DB_URL") or os.environ.get("HUIJI_G3_DB_URL")
                if not db_url:
                    self._semantic_degraded = "db_url_missing"
                    return False
                from huiji_ledger import G1Store

                self._vector_store = G1Store(db_url)
        except Exception as exc:  # noqa: BLE001 - degrade safely, keep literal recall alive
            self._semantic_degraded = f"{type(exc).__name__}:{exc}"
            self._embedder = None
            self._vector_store = None
            return False
        self._semantic_degraded = None
        return True

    def _load_material_rows(self, ids: Sequence[str]) -> dict[str, sqlite3.Row]:
        ids = [str(i) for i in ids if str(i).strip()]
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, kind, title, content, source, created_at, status FROM observations "
                f"WHERE subject = ? AND status = ? AND id IN ({placeholders})",
                (self.subject_id, REGISTERED_STATUS, *ids),
            ).fetchall()
        return {row["id"]: row for row in rows}

    def _semantic_recall(
        self, query_text: str, *, limit: int, max_chars: int
    ) -> list[dict[str, Any]]:
        """Cosine-nearest registered-material projections; returns [] when degraded."""
        if not self._ensure_semantic():
            return []
        embedding = self._embedder.embed(query_text)
        nearest = self._vector_store.search_materials_by_embedding(
            embedding.vector, subject_id=self.subject_id, limit=limit
        )
        rows = self._load_material_rows([item["material_id"] for item in nearest])
        width = max(1, int(max_chars))
        hits: list[dict[str, Any]] = []
        for item in nearest:
            row = rows.get(item["material_id"])
            if row is None:
                continue
            distance = float(item.get("distance") or 0.0)
            content = str(row["content"] or "")
            hits.append(
                {
                    "material_id": row["id"],
                    "kind": row["kind"],
                    "title": row["title"],
                    "source": row["source"],
                    "created_at": row["created_at"],
                    "status": row["status"],
                    "layer": "registered_material",
                    "score": round(1.0 - distance, 4),
                    "matched_terms": 0,
                    "matched_term_list": [],
                    "content_chars": len(content),
                    "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "content_excerpt": content[:width],
                    "distance": distance,
                    "retrieval": "semantic",
                }
            )
        return hits

    def recall(self, terms: list[str], *, limit: int = 2, max_chars: int = 480) -> list[dict[str, Any]]:
        """按字面命中对枢机登记材料排序并返回前 limit 条（只读，不改状态）。"""
        cleaned: list[str] = []
        for term in terms:
            if isinstance(term, str) and term.strip() and term.strip().lower() not in cleaned:
                cleaned.append(term.strip().lower())
        cleaned = cleaned[:24]
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, kind, title, content, source, created_at, status FROM observations "
                "WHERE subject = ? AND status = ? ORDER BY seq DESC",
                (self.subject_id, REGISTERED_STATUS),
            ).fetchall()
        ranked: list[tuple[float, int, str, str, sqlite3.Row, list[str]]] = []
        kind_bonus_map = {"fact": 2.0, "interpretation": 1.5}
        for row in rows:
            title_text = str(row["title"] or "").lower()
            content_text = str(row["content"] or "").lower()
            haystack = f"{title_text}\n{content_text}"
            source = str(row["source"] or "").lower()
            score = 0.0
            matched = 0
            matched_term_list: list[str] = []
            for term in cleaned:
                in_title = term in title_text
                in_content = term in haystack
                in_source = term in source
                if not (in_title or in_content or in_source):
                    continue
                matched += 1
                matched_term_list.append(term)
                score += (3.0 if in_title else 0.0) + (2.0 if in_content else 0.0) + (1.0 if in_source else 0.0)
            if matched == 0 or score < 2.0:
                continue
            content_length = len(str(row["content"] or ""))
            # 材料有长有短：少量长度惩罚 + 事实/解读类登记材料加权，避免长经验稿仅凭篇幅/虚词压过短事实。
            rank_score = round(score + kind_bonus_map.get(str(row["kind"]), 0.0) - min(3.0, content_length / 2500.0), 4)
            ranked.append((rank_score, matched, str(row["created_at"] or ""), str(row["id"]), row, matched_term_list))
        ranked.sort(key=lambda item: item[3])
        ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        hits: list[dict[str, Any]] = []
        width = max(1, int(max_chars))
        for score, matched, _, _, row, matched_term_list in ranked[: max(1, int(limit))]:
            content = str(row["content"] or "")
            excerpt = content[:width]
            if len(content) > width:
                # 让摘录围绕第一个命中的实词，而不是永远只取材料开头。
                positions = [content.lower().find(term) for term in matched_term_list]
                positions = [p for p in positions if p >= 0]
                anchor = min(positions) if positions else 0
                start = 0 if anchor <= width // 2 else anchor - width // 3
                start = min(max(0, start), max(0, len(content) - width))
                excerpt = content[start : start + width]
                if start > 0:
                    excerpt = "…" + excerpt
                if start + width < len(content):
                    excerpt += "…（截断）"
            hits.append(
                {
                    "material_id": row["id"],
                    "kind": row["kind"],
                    "title": row["title"],
                    "source": row["source"],
                    "created_at": row["created_at"],
                    "status": row["status"],
                    "layer": "registered_material",
                    "score": score,
                    "matched_terms": matched,
                    "matched_term_list": matched_term_list,
                    "content_chars": len(content),
                    "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "content_excerpt": excerpt,
                }
            )
        return hits

    def recall_for(
        self,
        observation: dict[str, Any],
        goals: list[dict[str, Any]] | None = None,
        *,
        selected_goal_id: str | None = None,
        limit: int = 2,
        max_chars: int = 480,
    ) -> dict[str, Any]:
        """为一次认知周期检索枢机真实材料：字面命中 + 语义近邻两路并列融合。"""
        goals = goals or []
        focus_id = selected_goal_id or observation.get("goal_id")
        focus_goal = next((g for g in goals if g.get("goal_id") == focus_id), None)
        text = f"{observation.get('content', '')} {observation.get('signal', '')} {focus_goal.get('title', '') if focus_goal else ''}"
        terms = extract_terms(text)
        hits = self.recall(terms, limit=limit, max_chars=max_chars) if terms else []
        used_terms = terms
        fallback = False
        if not hits:
            used_terms = ["枢机", "主体键", "记忆"]
            hits = self.recall(used_terms, limit=limit, max_chars=max_chars)
            fallback = True

        # 语义路并列补充；嵌入/向量库不可用时降级为空，不影响字面结果。
        semantic_hits: list[dict[str, Any]] = []
        semantic_ok = False
        if self._semantic_wanted:
            try:
                semantic_hits = self._semantic_recall(text, limit=limit, max_chars=max_chars)
                semantic_ok = bool(semantic_hits) or self._ensure_semantic()
            except Exception as exc:  # noqa: BLE001 - degrade safely
                self._semantic_degraded = f"{type(exc).__name__}:{exc}"
                semantic_hits = []

        by_id: dict[str, dict[str, Any]] = {}
        for hit in hits:
            hit["retrieval"] = "literal"
            hit["_lit"] = _literal_norm(hit.get("score", 0.0))
            hit["_sem"] = None
            by_id[hit["material_id"]] = hit
        for hit in semantic_hits:
            sim = float(hit.get("score", 0.0))
            existing = by_id.get(hit["material_id"])
            if existing is not None:
                existing["retrieval"] = "both"
                existing["_sem"] = sim
            else:
                hit["_lit"] = None
                hit["_sem"] = sim
                by_id[hit["material_id"]] = hit

        def _combined(item: dict[str, Any]) -> float:
            vals = [v for v in (item["_lit"], item["_sem"]) if v is not None]
            return max(vals) if vals else 0.0

        merged_pool = sorted(by_id.values(), key=_combined, reverse=True)[: max(1, int(limit))]
        for item in merged_pool:
            item.pop("_lit", None)
            item.pop("_sem", None)
        merged = merged_pool

        return {
            "subject_id": self.subject_id,
            "display_name": self.registration.get("display_name"),
            "source": str(self.db_path),
            "materials_total": self.materials_total,
            "query_terms": used_terms,
            "fallback_query": fallback,
            "retrieval": {
                "semantic": semantic_ok,
                "degraded": self._semantic_degraded,
            },
            "semantic_candidates": semantic_hits,
            "recalled": merged,
        }


def public_memory(memory: dict[str, Any] | None) -> dict[str, Any] | None:
    """Persist only provenance metadata/hashes; raw material excerpts stay out of records."""
    if not isinstance(memory, dict):
        return memory
    sanitized = dict(memory)
    sanitized["recalled"] = [
        {k: v for k, v in item.items() if k != "content_excerpt"} for item in (memory.get("recalled") or []) if isinstance(item, dict)
    ]
    return sanitized
