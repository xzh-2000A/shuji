"""G1 core persistence API on real PostgreSQL 16 + TimescaleDB + pgvector.

Design notes
------------
* ``G1Store(url)`` talks to a real PostgreSQL database migrated with Alembic
  ``0001_domain_ledger`` -> ``0002_g1_persistence``.  It never falls back to
  SQLite or in-memory state.
* The subject ``self:huiji`` (枢机, granted by 维护者, kind ``resident``) is
  persisted in the existing S1 ``subjects`` table.  ``bootstrap_huiji()`` is
  idempotent; all write methods auto-ensure that same real row inside their
  transaction, so a caller can never be rejected merely because bootstrap was
  not called first.
* Every business write inserts its domain row(s), exactly one append-only
  ``domain_events`` row and one ``outbox_events`` row in the *same* database
  transaction.  Any failure rolls all of them back together.
* Idempotency: goal/memory/action creation and explicit action results use a
  caller supplied key.  Replaying the same key with the same canonical payload
  returns the original row with ``replayed=True`` and writes nothing; replaying
  it with a different payload raises :class:`ConflictError`.
* ``domain_events`` form a per-subject SHA-256 hash chain:
  ``event_hash = sha256(prev_hash + "\\n" + subject_id + "\\n" + seq + "\\n" +
  event_type + "\\n" + aggregate_type + "\\n" + aggregate_id + "\\n" +
  payload_sha256)`` with genesis ``prev_hash = "GENESIS"`` and ``seq`` starting
  at 1.  ``verify_event_chain()`` recomputes the whole chain from the rows.
* All returned values are JSON-ready plain dicts/lists: UUIDs are strings and
  timestamps are ISO-8601 strings.  SQL exceptions other than explicitly
  handled conflicts propagate unchanged; use ``store.engine.begin()`` with the
  ``_*_tx(conn, ...)`` helpers for multi-operation units of work.
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from .service import ConflictError, DomainError, NotFoundError

HUIJI_ID = "self:huiji"
HUIJI_DISPLAY_NAME = "枢机"
HUIJI_GRANTED_BY = "维护者"
HUIJI_KIND = "resident"
GENESIS_HASH = "GENESIS"
EMBEDDING_DIM = 8
# Rebuildable semantic projection over registered materials (bge-m3 spike §5.7.9).
# Kept separate from the G1 8-dimensional fixture contract above.
MATERIAL_EMBEDDING_DIM = 1024

GOAL_STATUSES = ("active", "paused", "completed", "abandoned")
MEMORY_TYPES = ("experience", "knowledge", "interpretation")
CERTAINTIES = ("unverified", "confirmed", "disputed")
ACTION_STATUSES = (
    "proposed",
    "pending",
    "dispatched",
    "completed",
    "failed",
    "unknown",
    "cancelled",
)
ACTION_RESULT_STATUSES = (
    "pending",
    "dispatched",
    "completed",
    "failed",
    "unknown",
    "cancelled",
)
OUTBOX_STATUSES = ("pending", "claimed", "published", "failed")


# --------------------------------------------------------------------------- utils
def _sha256(text_value: str) -> str:
    import hashlib

    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise DomainError(f"invalid_json_payload:{exc}") from exc


def _digest(value: Any) -> str:
    return _sha256(_canonical_json(value))


def _plain_json(value: Any) -> Any:
    """Round-trip through JSON to obtain a plain, finite, serializable value."""
    return json.loads(_canonical_json(value))


def _json_uuid(value: Any, name: str = "id") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str) or not value.strip():
        raise DomainError(f"invalid_{name}")
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise DomainError(f"invalid_{name}:{value}") from exc


def _clean_text(value: Any, name: str, *, max_len: int = 20000, min_len: int = 1) -> str:
    if not isinstance(value, str):
        raise DomainError(f"invalid_{name}:expected_string")
    if len(value.strip()) < min_len:
        raise DomainError(f"invalid_{name}:empty")
    if len(value) > max_len:
        raise DomainError(f"invalid_{name}:too_long")
    return value


def _clean_optional_text(value: Any, name: str, *, max_len: int = 20000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise DomainError(f"invalid_{name}:expected_string")
    if len(value) > max_len:
        raise DomainError(f"invalid_{name}:too_long")
    return value


def _clean_choice(value: Any, name: str, choices: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise DomainError(f"invalid_{name}:{value!r};expected_one_of={list(choices)}")
    return value


def _convert(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _convert(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_convert(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    # Decimal (e.g. numeric aggregates) -> float
    if hasattr(value, "as_tuple") and not isinstance(value, (int, float, str)):
        try:
            return float(value)
        except Exception:  # pragma: no cover - defensive
            return str(value)
    return value


def _row(row: Any) -> dict[str, Any]:
    return _convert(dict(row._mapping))


def _embedding_vector(value: Sequence[float]) -> list[float]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise DomainError("invalid_embedding:expected_sequence")
    if len(value) != EMBEDDING_DIM:
        raise DomainError(f"invalid_embedding:expected_dimension_{EMBEDDING_DIM}")
    out: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise DomainError("invalid_embedding:non_numeric")
        f = float(item)
        if not math.isfinite(f):
            raise DomainError("invalid_embedding:non_finite")
        out.append(f)
    return out


def _material_embedding_vector(value: Sequence[float]) -> list[float]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise DomainError("invalid_embedding:expected_sequence")
    if len(value) != MATERIAL_EMBEDDING_DIM:
        raise DomainError(f"invalid_embedding:expected_dimension_{MATERIAL_EMBEDDING_DIM}")
    out: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise DomainError("invalid_embedding:non_numeric")
        f = float(item)
        if not math.isfinite(f):
            raise DomainError("invalid_embedding:non_finite")
        out.append(f)
    return out


def _vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def _memory_view(row: Any) -> dict[str, Any]:
    data = _row(row)
    embedding = data.get("embedding")
    if embedding is not None and isinstance(embedding, str):
        data["embedding"] = [float(x) for x in json.loads(embedding)]
    return data


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


# --------------------------------------------------------------------------- store
class G1Store:
    """Durable G1 object/event store backed by real PostgreSQL/Timescale/pgvector."""

    def __init__(self, url: str):
        if not isinstance(url, str) or not url.startswith("postgresql"):
            raise ValueError("G1Store requires a PostgreSQL SQLAlchemy URL (postgresql+psycopg://...)")
        self.url = url
        self.engine = create_engine(url, pool_pre_ping=True, future=True)

    # -- lifecycle
    def close(self) -> None:
        self.engine.dispose()

    def __enter__(self) -> "G1Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- low-level helpers --------------------------------------------------
    def _ensure_subject(self, conn: Connection, subject_id: str) -> None:
        if not isinstance(subject_id, str) or not subject_id.strip():
            raise DomainError("invalid_subject_id")
        if subject_id == HUIJI_ID:
            conn.execute(
                text(
                    "INSERT INTO subjects (id, subject_id, display_name, granted_by, kind) "
                    "VALUES (:id, :sid, :dn, :gb, :kind) ON CONFLICT (subject_id) DO NOTHING"
                ),
                {
                    "id": uuid.uuid4(),
                    "sid": HUIJI_ID,
                    "dn": HUIJI_DISPLAY_NAME,
                    "gb": HUIJI_GRANTED_BY,
                    "kind": HUIJI_KIND,
                },
            )
            row = conn.execute(
                text("SELECT * FROM subjects WHERE subject_id = :sid"), {"sid": HUIJI_ID}
            ).one()
            m = row._mapping
            if (
                m["display_name"] != HUIJI_DISPLAY_NAME
                or m["granted_by"] != HUIJI_GRANTED_BY
                or m["kind"] != HUIJI_KIND
            ):
                raise ConflictError(
                    "subject_conflict:self:huiji is registered with different attributes"
                )
        else:
            row = conn.execute(
                text("SELECT * FROM subjects WHERE subject_id = :sid"), {"sid": subject_id}
            ).first()
            if row is None:
                raise DomainError(f"subject_not_registered:{subject_id}")
        conn.execute(
            text(
                "INSERT INTO event_chain_heads (subject_id) VALUES (:sid) "
                "ON CONFLICT (subject_id) DO NOTHING"
            ),
            {"sid": subject_id},
        )

    def _append_event(
        self,
        conn: Connection,
        *,
        subject_id: str,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: Mapping[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        payload_obj = _plain_json(payload)
        if not isinstance(payload_obj, dict):
            raise DomainError("event_payload_not_object")
        payload_text = _canonical_json(payload_obj)
        payload_sha = _sha256(payload_text)
        # Lock the per-subject chain head: concurrent writers serialize here.
        conn.execute(
            text(
                "INSERT INTO event_chain_heads (subject_id) VALUES (:sid) "
                "ON CONFLICT (subject_id) DO NOTHING"
            ),
            {"sid": subject_id},
        )
        head = conn.execute(
            text(
                "SELECT last_seq, last_hash FROM event_chain_heads "
                "WHERE subject_id = :sid FOR UPDATE"
            ),
            {"sid": subject_id},
        ).one()._mapping
        seq = int(head["last_seq"]) + 1
        prev_hash = head["last_hash"]
        event_id = uuid.uuid4()
        event_hash = _sha256(
            f"{prev_hash}\n{subject_id}\n{seq}\n{event_type}\n"
            f"{aggregate_type}\n{aggregate_id}\n{payload_sha}"
        )
        row = conn.execute(
            text(
                "INSERT INTO domain_events "
                "(id, subject_id, seq, event_type, aggregate_type, aggregate_id, payload, "
                " payload_sha256, idempotency_key, prev_hash, event_hash) VALUES "
                "(:id, :sid, :seq, :et, :at, :aid, CAST(:payload AS jsonb), :psha, :ikey, :prev, :ehash) "
                "RETURNING *"
            ),
            {
                "id": event_id,
                "sid": subject_id,
                "seq": seq,
                "et": event_type,
                "at": aggregate_type,
                "aid": aggregate_id,
                "payload": payload_text,
                "psha": payload_sha,
                "ikey": idempotency_key,
                "prev": prev_hash,
                "ehash": event_hash,
            },
        ).one()
        conn.execute(
            text(
                "UPDATE event_chain_heads SET last_seq = :seq, last_hash = :hash, "
                "updated_at = now() WHERE subject_id = :sid"
            ),
            {"seq": seq, "hash": event_hash, "sid": subject_id},
        )
        return _row(row)

    def _insert_outbox(self, conn: Connection, event: Mapping[str, Any]) -> str:
        outbox_id = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO outbox_events "
                "(id, event_id, subject_id, event_seq, event_type, aggregate_type, "
                " aggregate_id, payload, status, attempts) VALUES "
                "(:oid, :eid, :sid, :seq, :et, :at, :aid, CAST(:payload AS jsonb), 'pending', 0)"
            ),
            {
                "oid": outbox_id,
                "eid": uuid.UUID(str(event["id"])),
                "sid": event["subject_id"],
                "seq": event["seq"],
                "et": event["event_type"],
                "at": event["aggregate_type"],
                "aid": event["aggregate_id"],
                "payload": _json_text(event["payload"]),
            },
        )
        return str(outbox_id)

    def _outbox_id(self, conn: Connection, event_id: str) -> str | None:
        oid = conn.execute(
            text("SELECT id FROM outbox_events WHERE event_id = :eid"),
            {"eid": uuid.UUID(event_id)},
        ).scalar()
        return str(oid) if oid is not None else None

    # -- bootstrap -----------------------------------------------------------
    def _bootstrap_huiji_tx(self, conn: Connection) -> dict[str, Any]:
        row = conn.execute(
            text("SELECT * FROM subjects WHERE subject_id = :sid FOR UPDATE"),
            {"sid": HUIJI_ID},
        ).first()
        created = False
        if row is None:
            conn.execute(
                text(
                    "INSERT INTO subjects (id, subject_id, display_name, granted_by, kind) "
                    "VALUES (:id, :sid, :dn, :gb, :kind) ON CONFLICT (subject_id) DO NOTHING"
                ),
                {
                    "id": uuid.uuid4(),
                    "sid": HUIJI_ID,
                    "dn": HUIJI_DISPLAY_NAME,
                    "gb": HUIJI_GRANTED_BY,
                    "kind": HUIJI_KIND,
                },
            )
            row = conn.execute(
                text("SELECT * FROM subjects WHERE subject_id = :sid"), {"sid": HUIJI_ID}
            ).one()
            created = True
        m = row._mapping
        if (
            m["display_name"] != HUIJI_DISPLAY_NAME
            or m["granted_by"] != HUIJI_GRANTED_BY
            or m["kind"] != HUIJI_KIND
        ):
            raise ConflictError(
                "subject_conflict:self:huiji is registered with different attributes"
            )
        conn.execute(
            text(
                "INSERT INTO event_chain_heads (subject_id) VALUES (:sid) "
                "ON CONFLICT (subject_id) DO NOTHING"
            ),
            {"sid": HUIJI_ID},
        )
        event_key = "subject.registered:self:huiji"
        existing = conn.execute(
            text("SELECT * FROM domain_events WHERE idempotency_key = :k"), {"k": event_key}
        ).first()
        if existing is None:
            payload = {
                "subject_id": HUIJI_ID,
                "display_name": HUIJI_DISPLAY_NAME,
                "granted_by": HUIJI_GRANTED_BY,
                "kind": HUIJI_KIND,
            }
            event = self._append_event(
                conn,
                subject_id=HUIJI_ID,
                event_type="subject.registered",
                aggregate_type="subject",
                aggregate_id=HUIJI_ID,
                payload=payload,
                idempotency_key=event_key,
            )
            outbox_id = self._insert_outbox(conn, event)
            event_replayed = False
        else:
            event = _row(existing)
            outbox_id = self._outbox_id(conn, event["id"])
            event_replayed = True
        result = _row(row)
        result["created"] = created
        result["event_replayed"] = event_replayed
        result["event_id"] = event["id"]
        result["outbox_id"] = outbox_id
        return result

    def bootstrap_huiji(self) -> dict[str, Any]:
        """Idempotently register 枢机 (``self:huiji``) in the real subjects table.

        Returns the subject row plus ``created``, ``event_replayed``,
        ``event_id`` and ``outbox_id``.  The first call writes the
        ``subject.registered`` event + outbox atomically with the subject row;
        repeated calls return the same subject and emit nothing new.
        """
        with self.engine.begin() as conn:
            return self._bootstrap_huiji_tx(conn)

    def ensure_huzhu(self) -> dict[str, Any]:
        """Alias of :meth:`bootstrap_huiji`."""
        return self.bootstrap_huiji()

    # -- generic event write -------------------------------------------------
    def _write_event_tx(
        self,
        conn: Connection,
        *,
        event_type: str,
        payload: Mapping[str, Any],
        subject_id: str = HUIJI_ID,
        aggregate_type: str = "domain",
        aggregate_id: Any = None,
        idempotency_key: str | None = None,
        outbox: bool = True,
    ) -> dict[str, Any]:
        event_type = _clean_text(event_type, "event_type", max_len=200)
        aggregate_type = _clean_text(aggregate_type, "aggregate_type", max_len=100)
        aggregate_id = str(aggregate_id) if aggregate_id is not None else subject_id
        if not aggregate_id or len(aggregate_id) > 256:
            raise DomainError("invalid_aggregate_id")
        if not isinstance(payload, Mapping):
            raise DomainError("event_payload_not_object")
        payload_obj = _plain_json(payload)
        if not isinstance(payload_obj, dict):
            raise DomainError("event_payload_not_object")
        payload_sha = _digest(payload_obj)
        if idempotency_key is None:
            key = f"event:{uuid.uuid4()}"
        else:
            key = _clean_text(idempotency_key, "idempotency_key", max_len=256)
        existing = conn.execute(
            text("SELECT * FROM domain_events WHERE idempotency_key = :k"), {"k": key}
        ).first()
        if existing is not None:
            m = existing._mapping
            if (
                m["subject_id"] != subject_id
                or m["event_type"] != event_type
                or m["aggregate_type"] != aggregate_type
                or m["aggregate_id"] != aggregate_id
                or m["payload_sha256"] != payload_sha
            ):
                raise ConflictError(f"idempotency_conflict:event:{key}")
            event = _row(existing)
            event["outbox_id"] = self._outbox_id(conn, event["id"])
            event["replayed"] = True
            return event
        self._ensure_subject(conn, subject_id)
        event = self._append_event(
            conn,
            subject_id=subject_id,
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload=payload_obj,
            idempotency_key=key,
        )
        outbox_id = self._insert_outbox(conn, event) if outbox else None
        event["outbox_id"] = outbox_id
        event["replayed"] = False
        return event

    def write_event(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        subject_id: str = HUIJI_ID,
        aggregate_type: str = "domain",
        aggregate_id: Any = None,
        idempotency_key: str | None = None,
        outbox: bool = True,
    ) -> dict[str, Any]:
        """Append a generic domain event (and by default its outbox row).

        Same ``idempotency_key`` + same event identity/payload returns the
        original event with ``replayed=True``; any difference raises
        ``ConflictError``.  Business writes always use the default
        ``outbox=True`` in the same transaction.
        """
        with self.engine.begin() as conn:
            return self._write_event_tx(
                conn,
                event_type=event_type,
                payload=payload,
                subject_id=subject_id,
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                idempotency_key=idempotency_key,
                outbox=outbox,
            )

    # -- goals ---------------------------------------------------------------
    def _get_goal_row(self, conn: Connection, goal_id: uuid.UUID) -> Any:
        row = conn.execute(text("SELECT * FROM goals WHERE id = :id"), {"id": goal_id}).first()
        if row is None:
            raise NotFoundError(f"goal_not_found:{goal_id}")
        return row

    def _create_goal_tx(
        self,
        conn: Connection,
        *,
        idempotency_key: str,
        title: str,
        subject_id: str = HUIJI_ID,
        description: str = "",
        status: str = "active",
    ) -> dict[str, Any]:
        key = _clean_text(idempotency_key, "idempotency_key", max_len=256)
        title = _clean_text(title, "title", max_len=500)
        description = _clean_optional_text(description, "description", max_len=20000)
        status = _clean_choice(status, "status", GOAL_STATUSES)
        payload_sha = _digest(
            {
                "subject_id": subject_id,
                "title": title,
                "description": description,
                "status": status,
            }
        )
        existing = conn.execute(
            text("SELECT * FROM goals WHERE idempotency_key = :k"), {"k": key}
        ).first()
        if existing is not None:
            if existing._mapping["payload_sha256"] != payload_sha:
                raise ConflictError(f"idempotency_conflict:goal:{key}")
            return {**_row(existing), "replayed": True}
        self._ensure_subject(conn, subject_id)
        goal_id = uuid.uuid4()
        row = conn.execute(
            text(
                "INSERT INTO goals (id, subject_id, title, description, status, version, "
                " idempotency_key, payload_sha256) VALUES "
                "(:id, :sid, :title, :description, :status, 1, :key, :psha) RETURNING *"
            ),
            {
                "id": goal_id,
                "sid": subject_id,
                "title": title,
                "description": description,
                "status": status,
                "key": key,
                "psha": payload_sha,
            },
        ).one()
        goal = _row(row)
        event_payload = {
            "goal_id": goal["id"],
            "subject_id": subject_id,
            "title": title,
            "description": description,
            "status": status,
            "version": 1,
        }
        event = self._append_event(
            conn,
            subject_id=subject_id,
            event_type="goal.created",
            aggregate_type="goal",
            aggregate_id=goal["id"],
            payload=event_payload,
            idempotency_key=f"goal.created:{key}",
        )
        outbox_id = self._insert_outbox(conn, event)
        goal["event_id"] = event["id"]
        goal["outbox_id"] = outbox_id
        goal["replayed"] = False
        return goal

    def create_goal(
        self,
        idempotency_key: str,
        title: str,
        *,
        subject_id: str = HUIJI_ID,
        description: str = "",
        status: str = "active",
    ) -> dict[str, Any]:
        """Create a goal for a subject with idempotency-key replay protection."""
        with self.engine.begin() as conn:
            return self._create_goal_tx(
                conn,
                idempotency_key=idempotency_key,
                title=title,
                subject_id=subject_id,
                description=description,
                status=status,
            )

    def update_goal(
        self,
        goal_id: Any,
        *,
        idempotency_key: str,
        status: str | None = None,
        title: str | None = None,
        description: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Update a goal's mutable fields, increment ``version`` and record an event."""
        key = _clean_text(idempotency_key, "idempotency_key", max_len=256)
        gid = _json_uuid(goal_id, "goal_id")
        if status is None and title is None and description is None:
            raise DomainError("no_goal_changes")
        if status is not None:
            status = _clean_choice(status, "status", GOAL_STATUSES)
        if title is not None:
            title = _clean_text(title, "title", max_len=500)
        if description is not None:
            description = _clean_optional_text(description, "description", max_len=20000)
        request = {
            "goal_id": str(gid),
            "status": status,
            "title": title,
            "description": description,
            "expected_version": expected_version,
        }
        request_sha = _digest(request)
        event_key = f"goal.updated:{key}"
        with self.engine.begin() as conn:
            existing_event = conn.execute(
                text("SELECT * FROM domain_events WHERE idempotency_key = :k"), {"k": event_key}
            ).first()
            if existing_event is not None:
                m = existing_event._mapping
                if (
                    m["aggregate_id"] != str(gid)
                    or m["payload"].get("request_sha256") != request_sha
                ):
                    raise ConflictError(f"idempotency_conflict:goal_update:{key}")
                goal = _row(self._get_goal_row(conn, gid))
                goal["event_id"] = str(m["id"])
                goal["outbox_id"] = self._outbox_id(conn, str(m["id"]))
                goal["replayed"] = True
                return goal
            row = conn.execute(
                text("SELECT * FROM goals WHERE id = :id FOR UPDATE"), {"id": gid}
            ).first()
            if row is None:
                raise NotFoundError(f"goal_not_found:{gid}")
            m = row._mapping
            if expected_version is not None and int(m["version"]) != int(expected_version):
                raise ConflictError(
                    f"goal_version_conflict:expected={expected_version}:actual={m['version']}"
                )
            new_status = m["status"] if status is None else status
            new_title = m["title"] if title is None else title
            new_desc = m["description"] if description is None else description
            updated = conn.execute(
                text(
                    "UPDATE goals SET status = :st, title = :t, description = :d, "
                    "version = version + 1, updated_at = now() WHERE id = :id RETURNING *"
                ),
                {"st": new_status, "t": new_title, "d": new_desc, "id": gid},
            ).one()
            goal = _row(updated)
            event_payload = {
                "goal_id": goal["id"],
                "subject_id": goal["subject_id"],
                "title": goal["title"],
                "description": goal["description"],
                "status": goal["status"],
                "version": goal["version"],
                "request_sha256": request_sha,
            }
            event = self._append_event(
                conn,
                subject_id=goal["subject_id"],
                event_type="goal.updated",
                aggregate_type="goal",
                aggregate_id=goal["id"],
                payload=event_payload,
                idempotency_key=event_key,
            )
            outbox_id = self._insert_outbox(conn, event)
            goal["event_id"] = event["id"]
            goal["outbox_id"] = outbox_id
            goal["replayed"] = False
            return goal

    # -- memories ------------------------------------------------------------
    _MEMORY_SELECT = (
        "SELECT m.*, e.embedding::text AS embedding, e.model AS embedding_model "
        "FROM memories m LEFT JOIN memory_embeddings e ON e.memory_id = m.id"
    )

    def _get_memory_row(self, conn: Connection, memory_id: uuid.UUID) -> Any:
        row = conn.execute(
            text(self._MEMORY_SELECT + " WHERE m.id = :id"), {"id": memory_id}
        ).first()
        if row is None:
            raise NotFoundError(f"memory_not_found:{memory_id}")
        return row

    def _add_memory_tx(
        self,
        conn: Connection,
        *,
        idempotency_key: str,
        memory_type: str,
        source: str,
        content: str,
        certainty: str = "unverified",
        subject_id: str = HUIJI_ID,
        supersedes_memory_id: Any = None,
        embedding: Sequence[float] | None = None,
    ) -> dict[str, Any]:
        key = _clean_text(idempotency_key, "idempotency_key", max_len=256)
        memory_type = _clean_choice(memory_type, "memory_type", MEMORY_TYPES)
        source = _clean_text(source, "source", max_len=2000)
        content = _clean_text(content, "content", max_len=200000)
        certainty = _clean_choice(certainty, "certainty", CERTAINTIES)
        emb = _embedding_vector(embedding) if embedding is not None else None
        content_sha = _sha256(content)
        request = {
            "subject_id": subject_id,
            "memory_type": memory_type,
            "source": source,
            "content": content,
            "certainty": certainty,
            "supersedes_memory_id": str(supersedes_memory_id)
            if supersedes_memory_id is not None
            else None,
            "embedding": emb,
        }
        payload_sha = _digest(request)
        existing = conn.execute(
            text("SELECT * FROM memories WHERE idempotency_key = :k"), {"k": key}
        ).first()
        if existing is not None:
            if existing._mapping["payload_sha256"] != payload_sha:
                raise ConflictError(f"idempotency_conflict:memory:{key}")
            mem = _memory_view(self._get_memory_row(conn, existing._mapping["id"]))
            mem["replayed"] = True
            return mem
        self._ensure_subject(conn, subject_id)
        parent_id: uuid.UUID | None = None
        version = 1
        if supersedes_memory_id is not None:
            parent_id = _json_uuid(supersedes_memory_id, "supersedes_memory_id")
            parent = conn.execute(
                text("SELECT * FROM memories WHERE id = :id"), {"id": parent_id}
            ).first()
            if parent is None:
                raise NotFoundError(f"supersedes_memory_not_found:{parent_id}")
            if parent._mapping["subject_id"] != subject_id:
                raise DomainError("supersedes_memory_subject_mismatch")
            version = int(parent._mapping["version"]) + 1
        memory_id = uuid.uuid4()
        conn.execute(
            text(
                "INSERT INTO memories (id, subject_id, memory_type, source, content, "
                " content_sha256, certainty, version, supersedes_memory_id, "
                " idempotency_key, payload_sha256) VALUES "
                "(:id, :sid, :mt, :src, :content, :csha, :cert, :ver, :sup, :key, :psha)"
            ),
            {
                "id": memory_id,
                "sid": subject_id,
                "mt": memory_type,
                "src": source,
                "content": content,
                "csha": content_sha,
                "cert": certainty,
                "ver": version,
                "sup": parent_id,
                "key": key,
                "psha": payload_sha,
            },
        )
        if emb is not None:
            conn.execute(
                text(
                    "INSERT INTO memory_embeddings (memory_id, embedding, model) "
                    "VALUES (:mid, CAST(:emb AS vector), 'caller_supplied')"
                ),
                {"mid": memory_id, "emb": _vector_literal(emb)},
            )
        event_payload = {
            "memory_id": str(memory_id),
            "subject_id": subject_id,
            "memory_type": memory_type,
            "source": source,
            "content_sha256": content_sha,
            "certainty": certainty,
            "version": version,
            "supersedes_memory_id": str(parent_id) if parent_id is not None else None,
        }
        event = self._append_event(
            conn,
            subject_id=subject_id,
            event_type="memory.added",
            aggregate_type="memory",
            aggregate_id=str(memory_id),
            payload=event_payload,
            idempotency_key=f"memory.added:{key}",
        )
        outbox_id = self._insert_outbox(conn, event)
        mem = _memory_view(self._get_memory_row(conn, memory_id))
        mem["event_id"] = event["id"]
        mem["outbox_id"] = outbox_id
        mem["replayed"] = False
        return mem

    def add_memory(
        self,
        *,
        idempotency_key: str,
        memory_type: str,
        source: str,
        content: str,
        certainty: str = "unverified",
        subject_id: str = HUIJI_ID,
        supersedes_memory_id: Any = None,
        embedding: Sequence[float] | None = None,
    ) -> dict[str, Any]:
        """Append an immutable memory (experience/knowledge/interpretation).

        ``content_sha256`` is stored.  ``certainty`` is unverified/confirmed/
        disputed.  Supplying ``supersedes_memory_id`` appends a new version.
        An optional 8-dimensional ``embedding`` is stored in pgvector.
        """
        with self.engine.begin() as conn:
            return self._add_memory_tx(
                conn,
                idempotency_key=idempotency_key,
                memory_type=memory_type,
                source=source,
                content=content,
                certainty=certainty,
                subject_id=subject_id,
                supersedes_memory_id=supersedes_memory_id,
                embedding=embedding,
            )

    # -- actions -------------------------------------------------------------
    _ACTION_SELECT = "SELECT * FROM actions"

    def _get_action_row(self, conn: Connection, action_id: uuid.UUID) -> Any:
        row = conn.execute(
            text("SELECT * FROM actions WHERE id = :id"), {"id": action_id}
        ).first()
        if row is None:
            raise NotFoundError(f"action_not_found:{action_id}")
        return row

    def _propose_action_tx(
        self,
        conn: Connection,
        *,
        kind: str,
        target: str,
        payload: Mapping[str, Any],
        idempotency_key: str,
        subject_id: str = HUIJI_ID,
        goal_id: Any = None,
    ) -> dict[str, Any]:
        key = _clean_text(idempotency_key, "idempotency_key", max_len=256)
        kind = _clean_text(kind, "kind", max_len=200)
        target = _clean_text(target, "target", max_len=2000)
        if not isinstance(payload, Mapping):
            raise DomainError("action_payload_not_object")
        payload_obj = _plain_json(payload)
        if not isinstance(payload_obj, dict):
            raise DomainError("action_payload_not_object")
        gid: uuid.UUID | None = None
        if goal_id is not None:
            gid = _json_uuid(goal_id, "goal_id")
        request = {
            "subject_id": subject_id,
            "goal_id": str(gid) if gid is not None else None,
            "kind": kind,
            "target": target,
            "payload": payload_obj,
        }
        payload_sha = _digest(request)
        existing = conn.execute(
            text("SELECT * FROM actions WHERE idempotency_key = :k"), {"k": key}
        ).first()
        if existing is not None:
            if existing._mapping["payload_sha256"] != payload_sha:
                raise ConflictError(f"idempotency_conflict:action:{key}")
            return {**_row(existing), "replayed": True}
        self._ensure_subject(conn, subject_id)
        if gid is not None:
            goal = conn.execute(
                text("SELECT subject_id FROM goals WHERE id = :id"), {"id": gid}
            ).first()
            if goal is None:
                raise NotFoundError(f"goal_not_found:{gid}")
            if goal._mapping["subject_id"] != subject_id:
                raise DomainError("action_goal_subject_mismatch")
        action_id = uuid.uuid4()
        row = conn.execute(
            text(
                "INSERT INTO actions (id, subject_id, goal_id, kind, target, payload, "
                " idempotency_key, payload_sha256, status, version) VALUES "
                "(:id, :sid, :gid, :kind, :target, CAST(:payload AS jsonb), :key, :psha, "
                " 'proposed', 1) RETURNING *"
            ),
            {
                "id": action_id,
                "sid": subject_id,
                "gid": gid,
                "kind": kind,
                "target": target,
                "payload": _json_text(payload_obj),
                "key": key,
                "psha": payload_sha,
            },
        ).one()
        action = _row(row)
        event_payload = {
            "action_id": action["id"],
            "subject_id": subject_id,
            "goal_id": action["goal_id"],
            "kind": kind,
            "target": target,
            "payload": payload_obj,
            "status": "proposed",
            "version": 1,
        }
        event = self._append_event(
            conn,
            subject_id=subject_id,
            event_type="action.proposed",
            aggregate_type="action",
            aggregate_id=action["id"],
            payload=event_payload,
            idempotency_key=f"action.proposed:{key}",
        )
        outbox_id = self._insert_outbox(conn, event)
        action["event_id"] = event["id"]
        action["outbox_id"] = outbox_id
        action["replayed"] = False
        return action

    def propose_action(
        self,
        kind: str,
        target: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str,
        subject_id: str = HUIJI_ID,
        goal_id: Any = None,
    ) -> dict[str, Any]:
        """Register an action intent (status ``proposed``) idempotently."""
        with self.engine.begin() as conn:
            return self._propose_action_tx(
                conn,
                kind=kind,
                target=target,
                payload=payload,
                idempotency_key=idempotency_key,
                subject_id=subject_id,
                goal_id=goal_id,
            )

    def _record_action_result_tx(
        self,
        conn: Connection,
        *,
        action_id: Any,
        status: str,
        result: Any = None,
        idempotency_key: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        aid = _json_uuid(action_id, "action_id")
        status = _clean_choice(status, "status", ACTION_RESULT_STATUSES)
        result_obj = _plain_json(result) if result is not None else None
        if error is not None:
            if not isinstance(error, str):
                raise DomainError("invalid_error:expected_string")
            if len(error) > 8000:
                raise DomainError("invalid_error:too_long")
        if idempotency_key is None:
            key = f"auto:{uuid.uuid4()}"
        else:
            key = _clean_text(idempotency_key, "idempotency_key", max_len=256)
        request = {
            "action_id": str(aid),
            "status": status,
            "result": result_obj,
            "error": error,
        }
        request_sha = _digest(request)
        row = conn.execute(
            text("SELECT * FROM actions WHERE id = :id FOR UPDATE"), {"id": aid}
        ).first()
        if row is None:
            raise NotFoundError(f"action_not_found:{aid}")
        m = row._mapping
        if m["result_idempotency_key"] == key:
            if m["result_sha256"] != request_sha:
                raise ConflictError(f"idempotency_conflict:action_result:{key}")
            return {**_row(row), "replayed": True}
        # A key already used by a different action is a conflict, even if the
        # target action has not seen it yet.
        clash = conn.execute(
            text(
                "SELECT id FROM actions WHERE result_idempotency_key = :k AND id <> :aid"
            ),
            {"k": key, "aid": aid},
        ).first()
        if clash is not None:
            raise ConflictError(f"idempotency_conflict:action_result_key_reused:{key}")
        result_text = _json_text(result_obj) if result_obj is not None else None
        updated = conn.execute(
            text(
                "UPDATE actions SET status = :st, result = CAST(:result AS jsonb), "
                " error = :err, result_idempotency_key = :key, result_sha256 = :rsha, "
                " version = version + 1, updated_at = now(), "
                " completed_at = CASE WHEN :done THEN now() ELSE completed_at END "
                "WHERE id = :id RETURNING *"
            ),
            {
                "st": status,
                "result": result_text,
                "err": error,
                "key": key,
                "rsha": request_sha,
                "done": status in ("completed", "failed"),
                "id": aid,
            },
        ).one()
        action = _row(updated)
        event_payload = {
            "action_id": action["id"],
            "subject_id": action["subject_id"],
            "status": status,
            "result": result_obj,
            "error": error,
            "version": action["version"],
            "request_sha256": request_sha,
        }
        event = self._append_event(
            conn,
            subject_id=action["subject_id"],
            event_type="action.result",
            aggregate_type="action",
            aggregate_id=action["id"],
            payload=event_payload,
            idempotency_key=f"action.result:{key}",
        )
        outbox_id = self._insert_outbox(conn, event)
        action["event_id"] = event["id"]
        action["outbox_id"] = outbox_id
        action["replayed"] = False
        return action

    def record_action_result(
        self,
        action_id: Any,
        status: str,
        result: Any = None,
        *,
        idempotency_key: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Update an action's status/result and append an ``action.result`` event.

        ``status`` is one of pending/dispatched/completed/failed/unknown/
        cancelled.  With an explicit ``idempotency_key`` the same key + same
        status/result/error is a replay (no new write, ``replayed=True``);
        different content raises ``ConflictError``.  Without a key every call
        is a new state transition.  An ``unknown`` outcome is recorded as-is
        and never auto-retried by this layer.
        """
        with self.engine.begin() as conn:
            return self._record_action_result_tx(
                conn,
                action_id=action_id,
                status=status,
                result=result,
                idempotency_key=idempotency_key,
                error=error,
            )

    def record_action_attempt(
        self,
        action_id: Any,
        adapter: str,
        external_ref: str | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Append an execution attempt record (event + outbox, same transaction).

        If the action is still ``proposed`` it moves to ``dispatched`` with
        ``version + 1``.  The attempt number is the count of prior
        ``action.attempted`` events for the action plus one.  Returns
        ``{"action", "attempt", "event", "replayed"}``.
        """
        aid = _json_uuid(action_id, "action_id")
        adapter = _clean_text(adapter, "adapter", max_len=200)
        if external_ref is not None:
            external_ref = _clean_text(external_ref, "external_ref", max_len=500)
        key = _clean_text(idempotency_key, "idempotency_key", max_len=256) if idempotency_key else f"auto:{uuid.uuid4()}"
        event_key = f"action.attempt:{key}"
        request = {
            "action_id": str(aid),
            "adapter": adapter,
            "external_ref": external_ref,
        }
        request_sha = _digest(request)
        with self.engine.begin() as conn:
            existing_event = conn.execute(
                text("SELECT * FROM domain_events WHERE idempotency_key = :k"),
                {"k": event_key},
            ).first()
            if existing_event is not None:
                m = existing_event._mapping
                if (
                    m["aggregate_id"] != str(aid)
                    or m["payload"].get("request_sha256") != request_sha
                ):
                    raise ConflictError(f"idempotency_conflict:action_attempt:{key}")
                action_row = self._get_action_row(conn, aid)
                event = _row(existing_event)
                event["outbox_id"] = self._outbox_id(conn, event["id"])
                return {
                    "action": _row(action_row),
                    "attempt": {
                        k: v
                        for k, v in event["payload"].items()
                        if k != "request_sha256"
                    },
                    "event": event,
                    "replayed": True,
                }
            row = conn.execute(
                text("SELECT * FROM actions WHERE id = :id FOR UPDATE"), {"id": aid}
            ).first()
            if row is None:
                raise NotFoundError(f"action_not_found:{aid}")
            m = row._mapping
            attempt_no = int(
                conn.execute(
                    text(
                        "SELECT count(*) FROM domain_events WHERE aggregate_type = 'action' "
                        "AND aggregate_id = :aid AND event_type = 'action.attempted'"
                    ),
                    {"aid": str(aid)},
                ).scalar_one()
            ) + 1
            payload = {
                "action_id": str(aid),
                "subject_id": m["subject_id"],
                "attempt_no": attempt_no,
                "adapter": adapter,
                "external_ref": external_ref,
                "request_sha256": request_sha,
            }
            event = self._append_event(
                conn,
                subject_id=m["subject_id"],
                event_type="action.attempted",
                aggregate_type="action",
                aggregate_id=str(aid),
                payload=payload,
                idempotency_key=event_key,
            )
            outbox_id = self._insert_outbox(conn, event)
            event["outbox_id"] = outbox_id
            if m["status"] == "proposed":
                updated = conn.execute(
                    text(
                        "UPDATE actions SET status = 'dispatched', version = version + 1, "
                        "updated_at = now() WHERE id = :id RETURNING *"
                    ),
                    {"id": aid},
                ).one()
            else:
                updated = row
            action = _row(updated)
            action["event_id"] = event["id"]
            action["outbox_id"] = outbox_id
            attempt = {k: v for k, v in payload.items() if k != "request_sha256"}
            return {"action": action, "attempt": attempt, "event": event, "replayed": False}

    # -- read helpers --------------------------------------------------------
    _MEMORY_SELECT_ORDER = " ORDER BY m.created_at, m.id"

    def _list_goals(self, conn: Connection, subject_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM goals WHERE subject_id = :sid ORDER BY created_at, id"
        params: dict[str, Any] = {"sid": subject_id}
        if limit is not None:
            sql += " LIMIT :lim"
            params["lim"] = int(limit)
        return [_row(r) for r in conn.execute(text(sql), params).all()]

    def _list_memories(self, conn: Connection, subject_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        sql = self._MEMORY_SELECT + " WHERE m.subject_id = :sid" + self._MEMORY_SELECT_ORDER
        params: dict[str, Any] = {"sid": subject_id}
        if limit is not None:
            sql += " LIMIT :lim"
            params["lim"] = int(limit)
        return [_memory_view(r) for r in conn.execute(text(sql), params).all()]

    def _list_actions(self, conn: Connection, subject_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM actions WHERE subject_id = :sid ORDER BY created_at, id"
        params: dict[str, Any] = {"sid": subject_id}
        if limit is not None:
            sql += " LIMIT :lim"
            params["lim"] = int(limit)
        return [_row(r) for r in conn.execute(text(sql), params).all()]

    def get_subject(self, subject_id: str = HUIJI_ID) -> dict[str, Any]:
        """Read a subject row; for ``self:huiji`` ensures the real row exists."""
        with self.engine.begin() as conn:
            if subject_id == HUIJI_ID:
                self._ensure_subject(conn, HUIJI_ID)
            row = conn.execute(
                text("SELECT * FROM subjects WHERE subject_id = :sid"), {"sid": subject_id}
            ).first()
            if row is None:
                raise NotFoundError(f"subject_not_found:{subject_id}")
            return _row(row)

    def list_goals(self, subject_id: str = HUIJI_ID) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            return self._list_goals(conn, subject_id)

    def list_memories(self, subject_id: str = HUIJI_ID) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            return self._list_memories(conn, subject_id)

    def list_actions(self, subject_id: str = HUIJI_ID) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            return self._list_actions(conn, subject_id)

    def get_goal(self, goal_id: Any) -> dict[str, Any]:
        with self.engine.connect() as conn:
            return _row(self._get_goal_row(conn, _json_uuid(goal_id, "goal_id")))

    def get_memory(self, memory_id: Any) -> dict[str, Any]:
        with self.engine.connect() as conn:
            return _memory_view(self._get_memory_row(conn, _json_uuid(memory_id, "memory_id")))

    def get_action(self, action_id: Any) -> dict[str, Any]:
        with self.engine.connect() as conn:
            return _row(self._get_action_row(conn, _json_uuid(action_id, "action_id")))

    def list_events(
        self,
        subject_id: str | None = None,
        *,
        aggregate_type: str | None = None,
        limit: int | None = None,
        ascending: bool = True,
    ) -> list[dict[str, Any]]:
        """Read authoritative domain events (for projections/rebuild/audit).

        With ``subject_id`` events are ordered by that subject's ``seq``;
        without it they are ordered by ``recorded_at, subject_id, seq``.
        ``limit=None`` returns all matching events.
        """
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if subject_id is not None:
            clauses.append("subject_id = :sid")
            params["sid"] = subject_id
        if aggregate_type is not None:
            clauses.append("aggregate_type = :at")
            params["at"] = aggregate_type
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        direction = "ASC" if ascending else "DESC"
        if subject_id is not None:
            order = f"seq {direction}"
        else:
            order = (
                f"recorded_at {direction}, subject_id {direction}, seq {direction}"
            )
        sql = "SELECT * FROM domain_events" + where + " ORDER BY " + order
        if limit is not None:
            if int(limit) < 1 or int(limit) > 100000:
                raise DomainError("invalid_limit")
            sql += " LIMIT :lim"
            params["lim"] = int(limit)
        with self.engine.connect() as conn:
            return [_row(r) for r in conn.execute(text(sql), params).all()]

    def read_subject_state(self, subject_id: str = HUIJI_ID) -> dict[str, Any]:
        """Read back the subject and all goals/memories/actions/events/outbox.

        Lists are capped at 1000 rows each; ``counts`` are the full table
        counts for the subject.  For ``self:huiji`` a missing row is created
        via the real bootstrap inside the read transaction (never rejected).
        """
        with self.engine.begin() as conn:
            if subject_id == HUIJI_ID:
                exists = conn.execute(
                    text("SELECT 1 FROM subjects WHERE subject_id = :sid"),
                    {"sid": subject_id},
                ).first()
                if exists is None:
                    self._bootstrap_huiji_tx(conn)
            subject_row = conn.execute(
                text("SELECT * FROM subjects WHERE subject_id = :sid"),
                {"sid": subject_id},
            ).first()
            if subject_row is None:
                raise NotFoundError(f"subject_not_found:{subject_id}")
            goals = self._list_goals(conn, subject_id, limit=1000)
            memories = self._list_memories(conn, subject_id, limit=1000)
            actions = self._list_actions(conn, subject_id, limit=1000)
            events = [
                _row(r)
                for r in conn.execute(
                    text("SELECT * FROM domain_events WHERE subject_id = :sid ORDER BY seq LIMIT 1000"),
                    {"sid": subject_id},
                ).all()
            ]
            outbox = [
                _row(r)
                for r in conn.execute(
                    text(
                        "SELECT * FROM outbox_events WHERE subject_id = :sid "
                        "ORDER BY created_at, id LIMIT 1000"
                    ),
                    {"sid": subject_id},
                ).all()
            ]
            counts = {}
            for table in ("goals", "memories", "actions", "domain_events", "outbox_events"):
                counts[table] = int(
                    conn.execute(
                        text(f"SELECT count(*) FROM {table} WHERE subject_id = :sid"),
                        {"sid": subject_id},
                    ).scalar_one()
                )
        return {
            "subject": _row(subject_row),
            "goals": goals,
            "memories": memories,
            "actions": actions,
            "events": events,
            "outbox": outbox,
            "counts": counts,
        }

    def get_snapshot(self, subject_id: str = HUIJI_ID) -> dict[str, Any]:
        """Alias of :meth:`read_subject_state`."""
        return self.read_subject_state(subject_id)

    # -- outbox relay surface ------------------------------------------------
    def list_outbox(
        self,
        *,
        status: str | None = None,
        subject_id: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """List outbox rows ordered by (created_at, id); status may filter."""
        if limit < 1 or limit > 100000:
            raise DomainError("invalid_limit")
        clauses: list[str] = []
        params: dict[str, Any] = {"lim": int(limit)}
        if status is not None:
            status = _clean_choice(status, "status", OUTBOX_STATUSES)
            clauses.append("status = :st")
            params["st"] = status
        if subject_id is not None:
            clauses.append("subject_id = :sid")
            params["sid"] = subject_id
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT * FROM outbox_events"
            + where
            + " ORDER BY created_at, id LIMIT :lim"
        )
        with self.engine.connect() as conn:
            return [_row(r) for r in conn.execute(text(sql), params).all()]

    def claim_outbox(self, limit: int = 100, *, include_failed: bool = True) -> list[dict[str, Any]]:
        """Atomically claim pending (and optionally failed) outbox rows.

        Uses ``FOR UPDATE SKIP LOCKED`` so concurrent relays never receive the
        same row.  Each claimed row becomes ``status='claimed'`` with
        ``attempts = attempts + 1``, ``claimed_at = now()`` and
        ``last_error = NULL``.  Rows whose ``available_at`` is in the future
        are skipped.
        """
        limit = int(limit)
        if limit < 1 or limit > 1000:
            raise DomainError("invalid_limit")
        statuses = "('pending','failed')" if include_failed else "('pending')"
        sql = (
            "WITH picked AS ("
            "  SELECT id FROM outbox_events "
            f"  WHERE status IN {statuses} AND available_at <= now() "
            "  ORDER BY created_at, id LIMIT :lim FOR UPDATE SKIP LOCKED"
            ") "
            "UPDATE outbox_events o SET status = 'claimed', attempts = o.attempts + 1, "
            "claimed_at = now(), last_error = NULL FROM picked WHERE o.id = picked.id "
            "RETURNING o.*"
        )
        with self.engine.begin() as conn:
            rows = [_row(r) for r in conn.execute(text(sql), {"lim": limit}).all()]
        rows.sort(key=lambda r: (r["created_at"], r["id"]))
        return rows

    def mark_outbox_published(self, ids: Iterable[Any]) -> list[dict[str, Any]]:
        """Mark outbox rows published; already published rows are returned unchanged.

        Unknown ids are ignored.  Returns the updated rows ordered by
        (created_at, id).
        """
        uuids = [_json_uuid(i, "outbox_id") for i in ids]
        if not uuids:
            return []
        sql = (
            "UPDATE outbox_events SET status = 'published', "
            "published_at = COALESCE(published_at, now()), last_error = NULL "
            "WHERE id = ANY(:ids) RETURNING *"
        )
        with self.engine.begin() as conn:
            rows = [_row(r) for r in conn.execute(text(sql), {"ids": uuids}).all()]
        rows.sort(key=lambda r: (r["created_at"], r["id"]))
        return rows

    def mark_outbox_failed(
        self, ids: Iterable[Any], error: str, *, delay_seconds: float = 0
    ) -> list[dict[str, Any]]:
        """Mark outbox rows failed with ``last_error``; they become claimable again.

        ``delay_seconds`` pushes ``available_at`` into the future for backoff.
        Returns the updated rows ordered by (created_at, id).
        """
        uuids = [_json_uuid(i, "outbox_id") for i in ids]
        if not uuids:
            return []
        if not isinstance(error, str) or not error.strip():
            raise DomainError("invalid_outbox_error")
        if not math.isfinite(float(delay_seconds)) or float(delay_seconds) < 0:
            raise DomainError("invalid_delay_seconds")
        sql = (
            "UPDATE outbox_events SET status = 'failed', last_error = :err, "
            "available_at = now() + make_interval(secs => CAST(:delay AS double precision)) "
            "WHERE id = ANY(:ids) RETURNING *"
        )
        with self.engine.begin() as conn:
            rows = [
                _row(r)
                for r in conn.execute(
                    text(sql),
                    {"err": error[:4000], "delay": float(delay_seconds), "ids": uuids},
                ).all()
            ]
        rows.sort(key=lambda r: (r["created_at"], r["id"]))
        return rows

    # -- event chain verification -------------------------------------------
    def verify_event_chain(self, subject_id: str = HUIJI_ID) -> dict[str, Any]:
        """Recompute and verify the subject's event sequence and SHA-256 hash chain."""
        with self.engine.connect() as conn:
            head = conn.execute(
                text("SELECT * FROM event_chain_heads WHERE subject_id = :sid"),
                {"sid": subject_id},
            ).first()
            rows = [
                _row(r)
                for r in conn.execute(
                    text(
                        "SELECT * FROM domain_events WHERE subject_id = :sid ORDER BY seq"
                    ),
                    {"sid": subject_id},
                ).all()
            ]
        errors: list[str] = []
        expected_prev = GENESIS_HASH
        expected_seq = 1
        for ev in rows:
            if ev["seq"] != expected_seq:
                errors.append(
                    f"seq_gap:expected={expected_seq}:actual={ev['seq']}"
                )
            if ev["prev_hash"] != expected_prev:
                errors.append(f"prev_hash_mismatch:seq={ev['seq']}")
            payload_sha = _digest(ev["payload"])
            if payload_sha != ev["payload_sha256"]:
                errors.append(f"payload_sha256_mismatch:seq={ev['seq']}")
            calc = _sha256(
                f"{ev['prev_hash']}\n{ev['subject_id']}\n{ev['seq']}\n"
                f"{ev['event_type']}\n{ev['aggregate_type']}\n{ev['aggregate_id']}\n"
                f"{ev['payload_sha256']}"
            )
            if calc != ev["event_hash"]:
                errors.append(f"event_hash_mismatch:seq={ev['seq']}")
            expected_prev = ev["event_hash"]
            expected_seq = ev["seq"] + 1
        computed_seq = rows[-1]["seq"] if rows else 0
        computed_hash = rows[-1]["event_hash"] if rows else GENESIS_HASH
        stored_seq = int(head._mapping["last_seq"]) if head is not None else 0
        stored_hash = head._mapping["last_hash"] if head is not None else GENESIS_HASH
        if stored_seq != computed_seq:
            errors.append(
                f"chain_head_seq_mismatch:stored={stored_seq}:computed={computed_seq}"
            )
        if stored_hash != computed_hash:
            errors.append("chain_head_hash_mismatch")
        return {
            "subject_id": subject_id,
            "ok": not errors,
            "count": len(rows),
            "head_seq": computed_seq,
            "head_hash": computed_hash,
            "stored_head_seq": stored_seq,
            "stored_head_hash": stored_hash,
            "errors": errors,
        }

    # -- TimescaleDB telemetry ----------------------------------------------
    def record_telemetry(
        self,
        metric: str,
        value: float,
        *,
        subject_id: str = HUIJI_ID,
        source: str = "runtime",
        recorded_at: datetime | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Insert a time-series telemetry sample into the TimescaleDB hypertable.

        This is operational observation data (not a domain event), so it does
        not write domain_events/outbox.  ``value`` must be finite.
        """
        metric = _clean_text(metric, "metric", max_len=200)
        source = _clean_text(source, "source", max_len=200)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DomainError("invalid_telemetry_value:expected_number")
        fvalue = float(value)
        if not math.isfinite(fvalue):
            raise DomainError("invalid_telemetry_value:non_finite")
        if recorded_at is not None:
            if not isinstance(recorded_at, datetime):
                raise DomainError("invalid_recorded_at:expected_datetime")
            if recorded_at.tzinfo is None:
                recorded_at = recorded_at.replace(tzinfo=timezone.utc)
        payload_obj = _plain_json(payload) if payload is not None else {}
        if not isinstance(payload_obj, dict):
            raise DomainError("telemetry_payload_not_object")
        with self.engine.begin() as conn:
            self._ensure_subject(conn, subject_id)
            if recorded_at is None:
                row = conn.execute(
                    text(
                        "INSERT INTO g1_telemetry "
                        "(recorded_at, sample_id, subject_id, metric, value, source, payload) "
                        "VALUES (now(), :sid_sample, :sid, :metric, :value, :source, "
                        "CAST(:payload AS jsonb)) RETURNING *"
                    ),
                    {
                        "sid_sample": uuid.uuid4(),
                        "sid": subject_id,
                        "metric": metric,
                        "value": fvalue,
                        "source": source,
                        "payload": _json_text(payload_obj),
                    },
                ).one()
            else:
                row = conn.execute(
                    text(
                        "INSERT INTO g1_telemetry "
                        "(recorded_at, sample_id, subject_id, metric, value, source, payload) "
                        "VALUES (:ts, :sid_sample, :sid, :metric, :value, :source, "
                        "CAST(:payload AS jsonb)) RETURNING *"
                    ),
                    {
                        "ts": recorded_at,
                        "sid_sample": uuid.uuid4(),
                        "sid": subject_id,
                        "metric": metric,
                        "value": fvalue,
                        "source": source,
                        "payload": _json_text(payload_obj),
                    },
                ).one()
            return _row(row)

    def telemetry_buckets(
        self,
        subject_id: str = HUIJI_ID,
        *,
        bucket: str = "1 hour",
        metric: str | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate telemetry with TimescaleDB ``time_bucket`` (real SQL query)."""
        import re

        if not isinstance(bucket, str) or not re.fullmatch(
            r"\d+\s+(second|seconds|minute|minutes|hour|hours|day|days)", bucket.strip()
        ):
            raise DomainError("invalid_bucket_interval")
        sql = (
            "SELECT time_bucket(CAST(:bucket AS interval), recorded_at) AS bucket, "
            "metric, count(*)::bigint AS samples, "
            "avg(value)::double precision AS avg_value, min(value) AS min_value, "
            "max(value) AS max_value FROM g1_telemetry WHERE subject_id = :sid "
            "AND (CAST(:metric AS text) IS NULL OR metric = CAST(:metric AS text)) "
            "GROUP BY 1, 2 ORDER BY 1, 2"
        )
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(sql),
                {"bucket": bucket.strip(), "sid": subject_id, "metric": metric},
            ).all()
            return [_row(r) for r in rows]

    # -- pgvector similarity search -----------------------------------------
    def search_memories_by_embedding(
        self,
        query_vector: Sequence[float],
        *,
        subject_id: str = HUIJI_ID,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Nearest memories by pgvector cosine distance (``<=>``); returns memory + ``distance``."""
        q = _embedding_vector(query_vector)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 100:
            raise DomainError("invalid_limit")
        sql = (
            "SELECT m.*, e.embedding::text AS embedding, e.model AS embedding_model, "
            "(e.embedding <=> CAST(:q AS vector)) AS distance "
            "FROM memory_embeddings e JOIN memories m ON m.id = e.memory_id "
            "WHERE m.subject_id = :sid "
            "ORDER BY e.embedding <=> CAST(:q AS vector) ASC, m.id ASC LIMIT :lim"
        )
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(sql),
                {"q": _vector_literal(q), "sid": subject_id, "lim": limit},
            ).all()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = _memory_view(row)
            dist = item.get("distance")
            item["distance"] = float(dist) if dist is not None else None
            out.append(item)
        return out

    # -- material embeddings (rebuildable semantic projection) ---------------
    def upsert_material_embedding(
        self,
        *,
        material_id: str,
        subject_id: str = HUIJI_ID,
        embedding: Sequence[float],
        model: str,
        content_sha256: str,
    ) -> dict[str, Any]:
        """Insert or refresh the rebuildable vector projection for one material.

        This is a derived projection over the SQLite registered-material
        observation; it does not write the authoritative memories ledger.
        """
        vec = _material_embedding_vector(embedding)
        mid = _clean_text(material_id, "material_id", max_len=256)
        model_name = _clean_text(model, "model", max_len=200)
        digest = _clean_text(content_sha256, "content_sha256", max_len=64)
        with self.engine.begin() as conn:
            self._ensure_subject(conn, subject_id)
            conn.execute(
                text(
                    "INSERT INTO material_embeddings "
                    "(material_id, subject_id, embedding, model, content_sha256) "
                    "VALUES (:mid, :sid, CAST(:emb AS vector), :model, :digest) "
                    "ON CONFLICT (material_id) DO UPDATE SET "
                    "subject_id = EXCLUDED.subject_id, embedding = EXCLUDED.embedding, "
                    "model = EXCLUDED.model, content_sha256 = EXCLUDED.content_sha256, "
                    "created_at = now()"
                ),
                {"mid": mid, "sid": subject_id, "emb": _vector_literal(vec),
                 "model": model_name, "digest": digest},
            )
        return {"material_id": mid, "subject_id": subject_id, "model": model_name,
                "content_sha256": digest, "dimension": len(vec)}

    def search_materials_by_embedding(
        self,
        query_vector: Sequence[float],
        *,
        subject_id: str = HUIJI_ID,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Nearest registered-material projections by pgvector cosine distance."""
        q = _material_embedding_vector(query_vector)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 100:
            raise DomainError("invalid_limit")
        sql = (
            "SELECT material_id, subject_id, model, content_sha256, created_at, "
            "(embedding <=> CAST(:q AS vector)) AS distance "
            "FROM material_embeddings "
            "WHERE subject_id = :sid "
            "ORDER BY embedding <=> CAST(:q AS vector) ASC, material_id ASC LIMIT :lim"
        )
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(sql), {"q": _vector_literal(q), "sid": subject_id, "lim": limit},
            ).all()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = _row(row)
            dist = item.get("distance")
            item["distance"] = float(dist) if dist is not None else None
            out.append(item)
        return out


__all__ = [
    "G1Store",
    "HUIJI_ID",
    "GENESIS_HASH",
    "GOAL_STATUSES",
    "MEMORY_TYPES",
    "CERTAINTIES",
    "ACTION_STATUSES",
    "ACTION_RESULT_STATUSES",
    "OUTBOX_STATUSES",
]
