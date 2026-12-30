"""G1 outbox relay + real Apache Kafka projection (read model).

This module connects the durable G1 write model in PostgreSQL (``G1Store``)
to a real Kafka broker and an independent, disposable read model:

* :class:`G1ProjectionService` claims committed outbox rows from the
  authoritative PostgreSQL ``outbox_events`` table (written in the same
  transaction as each business row and ``domain_events`` row), publishes one
  canonical JSON envelope per event to a real Kafka topic with ``acks=all``,
  and only marks an outbox row ``published`` after the broker acknowledged
  that exact record (topic/partition/offset receipt).
* :meth:`G1ProjectionService.run_once` consumes the topic with a real Kafka
  consumer group (manual offset commit) and projects the events into a
  separate SQLite read model (:class:`ProjectionReadModel`).
* :meth:`G1ProjectionService.rebuild` discards the read model and replays the
  durable topic from its earliest available offset with a manually assigned
  consumer (no business write is repeated, PostgreSQL is never consulted).

Integrity rules enforced by the read model:
  * every envelope carries the payload SHA-256; a mismatch is rejected;
  * only the known G1 event types are projected; unknown event types, broken
    JSON, invalid envelopes and apply/version errors are recorded in
    ``projection_errors`` and never touch already projected state;
  * ``event_id`` is the deduplication key: redelivering the identical envelope
    is a counted no-op; reusing an ``event_id`` with a different envelope is
    rejected as a conflict;
  * per-aggregate versions/attempt numbers are checked so skipped or
    out-of-order records are rejected instead of silently corrupting state.

Boundary: ``memory.added`` events only carry ``content_sha256`` (not the
memory text) by G1 core design, so the projection stores the digest, never the
plaintext.  The authoritative business data remains the PostgreSQL store; the
SQLite file is a disposable derived read model and proves rebuildability, not
production deployment, HA or exactly-once delivery (at-least-once delivery +
idempotent projection is the contract).
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from kafka import KafkaAdminClient, KafkaConsumer, KafkaProducer, TopicPartition
from kafka.admin import NewTopic
from kafka.errors import KafkaError, TopicAlreadyExistsError

PROJECTION_FORMAT = "huiji.g1.kafka-projection/1"
ENVELOPE_SPEC = "huiji.g1.outbox-envelope/1"
DEFAULT_TOPIC = "huiji.g1.events"
DEFAULT_GROUP_ID = "huiji-g1-projection"

SUPPORTED_EVENT_TYPES = (
    "subject.registered",
    "goal.created",
    "goal.updated",
    "memory.added",
    "action.proposed",
    "action.attempted",
    "action.result",
)
_AGGREGATE_BY_EVENT = {
    "subject.registered": "subject",
    "goal.created": "goal",
    "goal.updated": "goal",
    "memory.added": "memory",
    "action.proposed": "action",
    "action.attempted": "action",
    "action.result": "action",
}
_ID_FIELD_BY_EVENT = {
    "subject.registered": "subject_id",
    "goal.created": "goal_id",
    "goal.updated": "goal_id",
    "memory.added": "memory_id",
    "action.proposed": "action_id",
    "action.attempted": "action_id",
    "action.result": "action_id",
}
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


# --------------------------------------------------------------------- errors
class KafkaProjectionError(RuntimeError):
    """Base error for relay/consumption/projection failures."""


class KafkaUnavailableError(KafkaProjectionError):
    """The Kafka broker could not be reached or did not acknowledge a record."""


class ProjectionStateError(KafkaProjectionError):
    """The local read model or its receipt/offset state is inconsistent."""


class EnvelopeValidationError(ValueError):
    """A consumed record is not a valid G1 outbox envelope."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class ProjectionApplyError(ValueError):
    """A valid envelope could not be applied (missing aggregate, bad version...)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# --------------------------------------------------------------------- helpers
def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    return hashlib.sha256(raw).hexdigest()


def canonical_json(value: Any) -> str:
    """The same canonical JSON form used by G1Store for payload digests."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


# ------------------------------------------------------------------- envelope
def build_envelope(outbox_row: Mapping[str, Any]) -> dict[str, Any]:
    """Build the canonical Kafka envelope for one claimed outbox row."""
    payload = outbox_row.get("payload")
    if not isinstance(payload, Mapping):
        raise EnvelopeValidationError("invalid_outbox_payload", "payload is not an object")
    payload_obj = json.loads(canonical_json(dict(payload)))
    return {
        "spec_version": ENVELOPE_SPEC,
        "outbox_id": str(outbox_row["id"]),
        "event_id": str(outbox_row["event_id"]),
        "subject_id": str(outbox_row["subject_id"]),
        "event_seq": int(outbox_row["event_seq"]),
        "event_type": str(outbox_row["event_type"]),
        "aggregate_type": str(outbox_row["aggregate_type"]),
        "aggregate_id": str(outbox_row["aggregate_id"]),
        "payload": payload_obj,
        "payload_sha256": sha256_hex(canonical_json(payload_obj)),
        "outbox_created_at": _iso(outbox_row["created_at"]),
    }


def serialize_envelope(envelope: Mapping[str, Any]) -> bytes:
    return canonical_json(dict(envelope)).encode("utf-8")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and len(value.strip()) > 0


def validate_envelope(envelope: Any) -> dict[str, Any]:
    """Validate structure/digests/identity of a decoded envelope.

    Returns a normalised shallow copy.  Raises EnvelopeValidationError with a
    stable error code on any violation; nothing is written on rejection.
    """
    if not isinstance(envelope, dict):
        raise EnvelopeValidationError("invalid_envelope", "envelope is not a JSON object")
    spec = envelope.get("spec_version")
    if spec != ENVELOPE_SPEC:
        raise EnvelopeValidationError(
            "unsupported_envelope_version", f"expected {ENVELOPE_SPEC}, got {spec!r}"
        )
    for key in ("outbox_id", "event_id", "subject_id", "aggregate_type", "aggregate_id"):
        if not _nonempty_str(envelope.get(key)):
            raise EnvelopeValidationError("invalid_envelope", f"{key} must be a non-empty string")
    if not _is_int(envelope.get("event_seq")) or envelope["event_seq"] < 1:
        raise EnvelopeValidationError("invalid_envelope", "event_seq must be a positive integer")
    if not _nonempty_str(envelope.get("event_type")):
        raise EnvelopeValidationError("invalid_envelope", "event_type must be a non-empty string")
    if not _nonempty_str(envelope.get("outbox_created_at")):
        raise EnvelopeValidationError("invalid_envelope", "outbox_created_at must be a non-empty string")
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise EnvelopeValidationError("invalid_envelope", "payload must be a JSON object")
    digest = envelope.get("payload_sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        raise EnvelopeValidationError("invalid_envelope", "payload_sha256 must be a sha256 hex digest")
    try:
        computed = sha256_hex(canonical_json(payload))
    except (TypeError, ValueError) as exc:
        raise EnvelopeValidationError("invalid_payload_json", str(exc)) from exc
    if computed != digest:
        raise EnvelopeValidationError(
            "payload_sha256_mismatch", f"declared {digest} != computed {computed}"
        )
    event_type = envelope["event_type"]
    if event_type not in _AGGREGATE_BY_EVENT:
        raise EnvelopeValidationError("unknown_event_type", f"unsupported event_type {event_type!r}")
    expected_aggregate = _AGGREGATE_BY_EVENT[event_type]
    if envelope["aggregate_type"] != expected_aggregate:
        raise EnvelopeValidationError(
            "aggregate_type_mismatch",
            f"{event_type} requires aggregate_type {expected_aggregate!r}",
        )
    id_field = _ID_FIELD_BY_EVENT[event_type]
    if payload.get(id_field) != envelope["aggregate_id"]:
        raise EnvelopeValidationError(
            "aggregate_id_mismatch",
            f"payload.{id_field} must equal aggregate_id {envelope['aggregate_id']}",
        )
    if "subject_id" in payload and payload["subject_id"] != envelope["subject_id"]:
        raise EnvelopeValidationError(
            "subject_mismatch", "payload.subject_id differs from envelope subject_id"
        )
    return envelope


# ------------------------------------------------------------- read model DDL
_SCHEMA = """
CREATE TABLE IF NOT EXISTS projection_events (
    event_id TEXT PRIMARY KEY,
    outbox_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    event_seq INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    aggregate_type TEXT NOT NULL,
    aggregate_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    envelope_sha256 TEXT NOT NULL,
    outbox_created_at TEXT NOT NULL,
    kafka_topic TEXT NOT NULL,
    kafka_partition INTEGER NOT NULL,
    kafka_offset INTEGER NOT NULL,
    kafka_timestamp INTEGER
);
CREATE TABLE IF NOT EXISTS projection_subjects (
    subject_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    kind TEXT NOT NULL,
    registered_event_id TEXT NOT NULL,
    registered_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projection_goals (
    goal_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_event_id TEXT NOT NULL,
    last_event_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projection_memories (
    memory_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL,
    memory_type TEXT NOT NULL,
    source TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    certainty TEXT NOT NULL,
    version INTEGER NOT NULL,
    supersedes_memory_id TEXT,
    created_at TEXT NOT NULL,
    added_event_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projection_actions (
    action_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL,
    goal_id TEXT,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    result_json TEXT,
    error TEXT,
    version INTEGER NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_attempt_no INTEGER,
    last_adapter TEXT,
    last_external_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    proposed_event_id TEXT NOT NULL,
    last_event_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projection_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kafka_topic TEXT NOT NULL,
    kafka_partition INTEGER NOT NULL,
    kafka_offset INTEGER NOT NULL,
    key_text TEXT,
    error_code TEXT NOT NULL,
    error_message TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE (kafka_topic, kafka_partition, kafka_offset, error_code)
);
CREATE TABLE IF NOT EXISTS projection_checkpoints (
    topic TEXT NOT NULL,
    partition INTEGER NOT NULL,
    next_offset INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (topic, partition)
);
CREATE TABLE IF NOT EXISTS projection_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_RESET_TABLES = (
    "projection_events",
    "projection_subjects",
    "projection_goals",
    "projection_memories",
    "projection_actions",
    "projection_errors",
    "projection_checkpoints",
    "projection_meta",
)


# --------------------------------------------------------------- read model
class ProjectionReadModel:
    """Independent SQLite read model derived only from Kafka envelopes."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    def _init(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA)
        finally:
            conn.close()

    # -- lifecycle for rebuild ------------------------------------------------
    def reset(self) -> None:
        """Discard all projected state and delivery bookkeeping (rebuild start)."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for table in _RESET_TABLES:
                conn.execute(f"DELETE FROM {table}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # -- applying one validated envelope atomically ---------------------------
    def apply_envelope(
        self,
        envelope: Mapping[str, Any],
        *,
        topic: str,
        partition: int,
        offset: int,
        timestamp_ms: int | None = None,
    ) -> str:
        """Apply one envelope; returns ``'applied'`` or ``'duplicate'``.

        Raises ProjectionApplyError(code, message) for a conflicting
        ``event_id`` or an invalid state transition; in that case the
        transaction is rolled back so nothing is projected.
        """
        envelope_sha = sha256_hex(canonical_json(envelope))
        payload = envelope["payload"]
        event_type = envelope["event_type"]
        event_id = envelope["event_id"]
        aggregate_id = envelope["aggregate_id"]
        subject_id = envelope["subject_id"]
        event_time = envelope["outbox_created_at"]
        payload_text = canonical_json(payload)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT envelope_sha256 FROM projection_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if existing is not None:
                if existing["envelope_sha256"] != envelope_sha:
                    raise ProjectionApplyError(
                        "event_id_conflict",
                        f"event_id {event_id} was already projected with a different envelope",
                    )
                conn.execute("ROLLBACK")
                return "duplicate"

            if event_type == "subject.registered":
                self._apply_subject(conn, envelope)
            else:
                self._require_subject(conn, subject_id, event_type)
                if event_type == "goal.created":
                    self._apply_goal_created(conn, envelope)
                elif event_type == "goal.updated":
                    self._apply_goal_updated(conn, envelope)
                elif event_type == "memory.added":
                    self._apply_memory_added(conn, envelope)
                elif event_type == "action.proposed":
                    self._apply_action_proposed(conn, envelope)
                elif event_type == "action.attempted":
                    self._apply_action_attempted(conn, envelope)
                elif event_type == "action.result":
                    self._apply_action_result(conn, envelope)
                else:  # pragma: no cover - validate_envelope filters this
                    raise ProjectionApplyError("unknown_event_type", event_type)

            conn.execute(
                "INSERT INTO projection_events (event_id, outbox_id, subject_id, event_seq, "
                "event_type, aggregate_type, aggregate_id, payload_json, payload_sha256, "
                "envelope_sha256, outbox_created_at, kafka_topic, kafka_partition, kafka_offset, "
                "kafka_timestamp) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    event_id,
                    envelope["outbox_id"],
                    subject_id,
                    envelope["event_seq"],
                    event_type,
                    envelope["aggregate_type"],
                    aggregate_id,
                    payload_text,
                    envelope["payload_sha256"],
                    envelope_sha,
                    event_time,
                    topic,
                    int(partition),
                    int(offset),
                    timestamp_ms,
                ),
            )
            conn.execute("COMMIT")
            return "applied"
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    # -- per-event projectors -------------------------------------------------
    @staticmethod
    def _require_subject(conn: sqlite3.Connection, subject_id: str, event_type: str) -> None:
        row = conn.execute(
            "SELECT 1 FROM projection_subjects WHERE subject_id = ?", (subject_id,)
        ).fetchone()
        if row is None:
            raise ProjectionApplyError(
                "subject_not_projected",
                f"{event_type} references subject {subject_id} before subject.registered",
            )

    @staticmethod
    def _require_str(payload: Mapping[str, Any], key: str, *, allow_none: bool = False) -> Any:
        value = payload.get(key)
        if value is None and allow_none:
            return None
        if not isinstance(value, str):
            raise ProjectionApplyError("invalid_payload", f"{key} must be a string")
        return value

    @staticmethod
    def _require_choice(payload: Mapping[str, Any], key: str, choices: Iterable[str]) -> str:
        value = payload.get(key)
        allowed = tuple(choices)
        if value not in allowed:
            raise ProjectionApplyError(
                "invalid_payload", f"{key}={value!r} is not one of {allowed}"
            )
        return value

    @staticmethod
    def _require_version(payload: Mapping[str, Any], key: str, *, minimum: int = 1) -> int:
        value = payload.get(key)
        if not _is_int(value) or value < minimum:
            raise ProjectionApplyError("invalid_payload", f"{key} must be an integer >= {minimum}")
        return value

    def _apply_subject(self, conn: sqlite3.Connection, envelope: Mapping[str, Any]) -> None:
        payload = envelope["payload"]
        subject_id = envelope["aggregate_id"]
        display_name = self._require_str(payload, "display_name")
        granted_by = self._require_str(payload, "granted_by")
        kind = self._require_str(payload, "kind")
        exists = conn.execute(
            "SELECT 1 FROM projection_subjects WHERE subject_id = ?", (subject_id,)
        ).fetchone()
        if exists is not None:
            raise ProjectionApplyError(
                "subject_already_registered", f"subject {subject_id} is already projected"
            )
        conn.execute(
            "INSERT INTO projection_subjects (subject_id, display_name, granted_by, kind, "
            "registered_event_id, registered_at) VALUES (?,?,?,?,?,?)",
            (
                subject_id,
                display_name,
                granted_by,
                kind,
                envelope["event_id"],
                envelope["outbox_created_at"],
            ),
        )

    def _apply_goal_created(self, conn: sqlite3.Connection, envelope: Mapping[str, Any]) -> None:
        payload = envelope["payload"]
        goal_id = envelope["aggregate_id"]
        title = self._require_str(payload, "title")
        description = self._require_str(payload, "description")
        status = self._require_choice(payload, "status", GOAL_STATUSES)
        version = self._require_version(payload, "version")
        exists = conn.execute(
            "SELECT 1 FROM projection_goals WHERE goal_id = ?", (goal_id,)
        ).fetchone()
        if exists is not None:
            raise ProjectionApplyError("goal_already_exists", f"goal {goal_id} already projected")
        conn.execute(
            "INSERT INTO projection_goals (goal_id, subject_id, title, description, status, "
            "version, created_at, updated_at, created_event_id, last_event_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                goal_id,
                envelope["subject_id"],
                title,
                description,
                status,
                version,
                envelope["outbox_created_at"],
                envelope["outbox_created_at"],
                envelope["event_id"],
                envelope["event_id"],
            ),
        )

    def _apply_goal_updated(self, conn: sqlite3.Connection, envelope: Mapping[str, Any]) -> None:
        payload = envelope["payload"]
        goal_id = envelope["aggregate_id"]
        row = conn.execute(
            "SELECT version FROM projection_goals WHERE goal_id = ?", (goal_id,)
        ).fetchone()
        if row is None:
            raise ProjectionApplyError("goal_not_found", f"goal.updated for unknown goal {goal_id}")
        title = self._require_str(payload, "title")
        description = self._require_str(payload, "description")
        status = self._require_choice(payload, "status", GOAL_STATUSES)
        version = self._require_version(payload, "version")
        if version != int(row["version"]) + 1:
            raise ProjectionApplyError(
                "goal_version_out_of_order",
                f"goal {goal_id} expected version {int(row['version']) + 1}, got {version}",
            )
        conn.execute(
            "UPDATE projection_goals SET title = ?, description = ?, status = ?, version = ?, "
            "updated_at = ?, last_event_id = ? WHERE goal_id = ?",
            (
                title,
                description,
                status,
                version,
                envelope["outbox_created_at"],
                envelope["event_id"],
                goal_id,
            ),
        )

    def _apply_memory_added(self, conn: sqlite3.Connection, envelope: Mapping[str, Any]) -> None:
        payload = envelope["payload"]
        memory_id = envelope["aggregate_id"]
        memory_type = self._require_choice(payload, "memory_type", MEMORY_TYPES)
        source = self._require_str(payload, "source")
        content_sha256 = self._require_str(payload, "content_sha256")
        if len(content_sha256) != 64:
            raise ProjectionApplyError("invalid_payload", "content_sha256 must be 64 hex chars")
        certainty = self._require_choice(payload, "certainty", CERTAINTIES)
        version = self._require_version(payload, "version")
        supersedes = self._require_str(payload, "supersedes_memory_id", allow_none=True)
        exists = conn.execute(
            "SELECT 1 FROM projection_memories WHERE memory_id = ?", (memory_id,)
        ).fetchone()
        if exists is not None:
            raise ProjectionApplyError(
                "memory_already_exists", f"memory {memory_id} already projected"
            )
        conn.execute(
            "INSERT INTO projection_memories (memory_id, subject_id, memory_type, source, "
            "content_sha256, certainty, version, supersedes_memory_id, created_at, added_event_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                memory_id,
                envelope["subject_id"],
                memory_type,
                source,
                content_sha256,
                certainty,
                version,
                supersedes,
                envelope["outbox_created_at"],
                envelope["event_id"],
            ),
        )

    def _apply_action_proposed(self, conn: sqlite3.Connection, envelope: Mapping[str, Any]) -> None:
        payload = envelope["payload"]
        action_id = envelope["aggregate_id"]
        goal_id = self._require_str(payload, "goal_id", allow_none=True)
        kind = self._require_str(payload, "kind")
        target = self._require_str(payload, "target")
        action_payload = payload.get("payload")
        if not isinstance(action_payload, dict):
            raise ProjectionApplyError("invalid_payload", "action payload.payload must be an object")
        status = self._require_choice(payload, "status", ACTION_STATUSES)
        version = self._require_version(payload, "version")
        exists = conn.execute(
            "SELECT 1 FROM projection_actions WHERE action_id = ?", (action_id,)
        ).fetchone()
        if exists is not None:
            raise ProjectionApplyError(
                "action_already_exists", f"action {action_id} already projected"
            )
        conn.execute(
            "INSERT INTO projection_actions (action_id, subject_id, goal_id, kind, target, "
            "payload_json, status, result_json, error, version, attempt_count, last_attempt_no, "
            "last_adapter, last_external_ref, created_at, updated_at, completed_at, "
            "proposed_event_id, last_event_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                action_id,
                envelope["subject_id"],
                goal_id,
                kind,
                target,
                canonical_json(action_payload),
                status,
                None,
                None,
                version,
                0,
                None,
                None,
                None,
                envelope["outbox_created_at"],
                envelope["outbox_created_at"],
                None,
                envelope["event_id"],
                envelope["event_id"],
            ),
        )

    def _apply_action_attempted(self, conn: sqlite3.Connection, envelope: Mapping[str, Any]) -> None:
        payload = envelope["payload"]
        action_id = envelope["aggregate_id"]
        row = conn.execute(
            "SELECT status, version, attempt_count FROM projection_actions WHERE action_id = ?",
            (action_id,),
        ).fetchone()
        if row is None:
            raise ProjectionApplyError(
                "action_not_found", f"action.attempted for unknown action {action_id}"
            )
        attempt_no = self._require_version(payload, "attempt_no")
        adapter = self._require_str(payload, "adapter")
        external_ref = self._require_str(payload, "external_ref", allow_none=True)
        if attempt_no != int(row["attempt_count"]) + 1:
            raise ProjectionApplyError(
                "action_attempt_out_of_order",
                f"action {action_id} expected attempt_no {int(row['attempt_count']) + 1}, got {attempt_no}",
            )
        new_status = str(row["status"])
        new_version = int(row["version"])
        if new_status == "proposed":
            new_status = "dispatched"
            new_version += 1
        conn.execute(
            "UPDATE projection_actions SET status = ?, version = ?, attempt_count = ?, "
            "last_attempt_no = ?, last_adapter = ?, last_external_ref = ?, updated_at = ?, "
            "last_event_id = ? WHERE action_id = ?",
            (
                new_status,
                new_version,
                int(row["attempt_count"]) + 1,
                attempt_no,
                adapter,
                external_ref,
                envelope["outbox_created_at"],
                envelope["event_id"],
                action_id,
            ),
        )

    def _apply_action_result(self, conn: sqlite3.Connection, envelope: Mapping[str, Any]) -> None:
        payload = envelope["payload"]
        action_id = envelope["aggregate_id"]
        row = conn.execute(
            "SELECT version, completed_at FROM projection_actions WHERE action_id = ?",
            (action_id,),
        ).fetchone()
        if row is None:
            raise ProjectionApplyError(
                "action_not_found", f"action.result for unknown action {action_id}"
            )
        status = self._require_choice(payload, "status", ACTION_RESULT_STATUSES)
        version = self._require_version(payload, "version")
        if version != int(row["version"]) + 1:
            raise ProjectionApplyError(
                "action_version_out_of_order",
                f"action {action_id} expected version {int(row['version']) + 1}, got {version}",
            )
        result = payload.get("result")
        result_json = canonical_json(result) if result is not None else None
        error = payload.get("error")
        if error is not None and not isinstance(error, str):
            raise ProjectionApplyError("invalid_payload", "error must be a string or null")
        completed_at = row["completed_at"]
        if status in ("completed", "failed"):
            completed_at = envelope["outbox_created_at"]
        conn.execute(
            "UPDATE projection_actions SET status = ?, result_json = ?, error = ?, version = ?, "
            "updated_at = ?, completed_at = ?, last_event_id = ? WHERE action_id = ?",
            (
                status,
                result_json,
                error,
                version,
                envelope["outbox_created_at"],
                completed_at,
                envelope["event_id"],
                action_id,
            ),
        )

    # -- errors / checkpoints ------------------------------------------------
    def record_error(
        self,
        *,
        topic: str,
        partition: int,
        offset: int,
        key: str | None,
        code: str,
        message: str,
        raw_sha256: str,
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO projection_errors (kafka_topic, kafka_partition, "
                "kafka_offset, key_text, error_code, error_message, raw_sha256, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    topic,
                    int(partition),
                    int(offset),
                    key,
                    code,
                    message[:2000],
                    raw_sha256,
                    _utcnow_iso(),
                ),
            )
        finally:
            conn.close()

    def get_checkpoint(self, topic: str, partition: int) -> int | None:
        """Next offset to consume for a partition, or None if never advanced."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT next_offset FROM projection_checkpoints WHERE topic = ? AND partition = ?",
                (topic, int(partition)),
            ).fetchone()
            return None if row is None else int(row["next_offset"])
        finally:
            conn.close()

    def set_checkpoint(self, topic: str, partition: int, next_offset: int) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO projection_checkpoints (topic, partition, next_offset, updated_at) "
                "VALUES (?,?,?,?) ON CONFLICT(topic, partition) DO UPDATE SET "
                "next_offset = excluded.next_offset, updated_at = excluded.updated_at",
                (topic, int(partition), int(next_offset), _utcnow_iso()),
            )
        finally:
            conn.close()

    # -- reads ----------------------------------------------------------------
    def counts(self) -> dict[str, int]:
        conn = self._connect()
        try:
            counts = {
                table: int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
                for table in (
                    "projection_subjects",
                    "projection_goals",
                    "projection_memories",
                    "projection_actions",
                    "projection_events",
                    "projection_errors",
                )
            }
        finally:
            conn.close()
        return {
            "subjects": counts["projection_subjects"],
            "goals": counts["projection_goals"],
            "memories": counts["projection_memories"],
            "actions": counts["projection_actions"],
            "events": counts["projection_events"],
            "errors": counts["projection_errors"],
        }

    def list_events(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM projection_events ORDER BY subject_id, event_seq, event_id"
            ).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            out.append(item)
        return out

    def list_errors(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT kafka_topic, kafka_partition, kafka_offset, key_text, error_code, "
                "error_message, raw_sha256 FROM projection_errors "
                "ORDER BY kafka_topic, kafka_partition, kafka_offset, error_code"
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def subjects(self) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM projection_subjects ORDER BY subject_id")

    def goals(self, subject_id: str | None = None) -> list[dict[str, Any]]:
        if subject_id is None:
            return self._rows("SELECT * FROM projection_goals ORDER BY goal_id")
        return self._rows(
            "SELECT * FROM projection_goals WHERE subject_id = ? ORDER BY goal_id", (subject_id,)
        )

    def memories(self, subject_id: str | None = None) -> list[dict[str, Any]]:
        if subject_id is None:
            return self._rows("SELECT * FROM projection_memories ORDER BY memory_id")
        return self._rows(
            "SELECT * FROM projection_memories WHERE subject_id = ? ORDER BY memory_id",
            (subject_id,),
        )

    def actions(self, subject_id: str | None = None) -> list[dict[str, Any]]:
        rows = (
            self._rows("SELECT * FROM projection_actions ORDER BY action_id")
            if subject_id is None
            else self._rows(
                "SELECT * FROM projection_actions WHERE subject_id = ? ORDER BY action_id",
                (subject_id,),
            )
        )
        out = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            item["result"] = (
                json.loads(item["result_json"]) if item["result_json"] is not None else None
            )
            item.pop("result_json", None)
            out.append(item)
        return out

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def state(self) -> dict[str, Any]:
        """Deterministic projection state + its SHA-256 fingerprint."""
        events = self.list_events()
        subjects = self.subjects()
        goals = self.goals()
        memories = self.memories()
        actions = self.actions()
        counts = {
            "subjects": len(subjects),
            "goals": len(goals),
            "memories": len(memories),
            "actions": len(actions),
            "events": len(events),
        }
        events_projection = [
            {
                "event_id": e["event_id"],
                "outbox_id": e["outbox_id"],
                "subject_id": e["subject_id"],
                "event_seq": e["event_seq"],
                "event_type": e["event_type"],
                "aggregate_type": e["aggregate_type"],
                "aggregate_id": e["aggregate_id"],
                "payload_sha256": e["payload_sha256"],
                "envelope_sha256": e["envelope_sha256"],
            }
            for e in events
        ]
        business = {
            "subjects": subjects,
            "goals": goals,
            "memories": memories,
            "actions": actions,
        }
        state_doc = {
            "format": PROJECTION_FORMAT,
            "counts": counts,
            "events": events_projection,
            "subjects": subjects,
            "goals": goals,
            "memories": memories,
            "actions": actions,
        }
        errors = self.list_errors()
        return {
            "format": PROJECTION_FORMAT,
            "counts": {**counts, "errors": len(errors)},
            "state_hash": sha256_hex(canonical_json(state_doc)),
            "events_digest": sha256_hex(canonical_json(events_projection)),
            "business_digest": sha256_hex(canonical_json(business)),
            "events": events_projection,
            "subjects": subjects,
            "goals": goals,
            "memories": memories,
            "actions": actions,
            "errors": errors,
        }


# ------------------------------------------------------------------ reports
@dataclass
class RelayReport:
    claimed: int = 0
    published: list[dict[str, Any]] = field(default_factory=list)
    acks: list[dict[str, Any]] = field(default_factory=list)
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    batches: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "claimed": self.claimed,
            "published_count": len(self.published),
            "published": self.published,
            "acks": self.acks,
            "failed": self.failed,
            "errors": self.errors,
            "batches": self.batches,
        }


@dataclass
class ConsumeReport:
    mode: str
    records_seen: int = 0
    applied: int = 0
    duplicates: int = 0
    errors: int = 0
    by_event_type: dict[str, int] = field(default_factory=dict)
    topic_offsets: dict[str, dict[str, Any]] = field(default_factory=dict)
    error_samples: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "records_seen": self.records_seen,
            "applied": self.applied,
            "duplicates": self.duplicates,
            "errors": self.errors,
            "by_event_type": dict(self.by_event_type),
            "topic_offsets": self.topic_offsets,
            "error_samples": self.error_samples,
        }


# ------------------------------------------------------------------ service
class G1ProjectionService:
    """Outbox relay + Kafka consumer/projection over a real broker.

    ``store_or_url`` may be an existing ``G1Store`` or a PostgreSQL URL.
    ``projection_path`` is the independent SQLite read model file; it is
    required for consumer operations and never shares storage with ``G1Store``.

    Delivery model: the relay claims outbox rows, publishes them to the real
    Kafka topic and marks a row published only after the broker acknowledged
    it. The consumer is a real ``KafkaConsumer`` with manual partition
    assignment (no consumer-group subscription); it resumes at the next
    offset stored in its own read model (``projection_checkpoints``) and
    deduplicates redelivered envelopes by ``event_id``. ``group_id`` is a
    caller-facing logical projection identity recorded in reports, not a
    Kafka consumer-group id.
    """

    def __init__(
        self,
        store_or_url: Any,
        kafka_bootstrap: str | Iterable[str],
        topic: str = DEFAULT_TOPIC,
        group_id: str = DEFAULT_GROUP_ID,
        projection_path: str | os.PathLike[str] | None = None,
        *,
        request_timeout_ms: int = 20000,
        session_timeout_ms: int = 6000,
        num_partitions: int = 1,
        replication_factor: int = 1,
    ):
        if isinstance(store_or_url, str):
            from .g1 import G1Store

            self._owns_store = True
            self.store = G1Store(store_or_url)
        else:
            self._owns_store = False
            self.store = store_or_url
        if isinstance(kafka_bootstrap, str):
            self.kafka_bootstrap: list[str] | str = kafka_bootstrap
        else:
            self.kafka_bootstrap = list(kafka_bootstrap)
        if not topic or not isinstance(topic, str):
            raise ValueError("topic must be a non-empty string")
        if not group_id or not isinstance(group_id, str):
            raise ValueError("group_id must be a non-empty string")
        self.topic = topic
        self.group_id = group_id
        self.projection_path = Path(projection_path) if projection_path is not None else None
        self.request_timeout_ms = int(request_timeout_ms)
        self.session_timeout_ms = int(session_timeout_ms)
        self.num_partitions = int(num_partitions)
        self.replication_factor = int(replication_factor)
        self._model: ProjectionReadModel | None = None

    # -- lifecycle ------------------------------------------------------------
    def close(self) -> None:
        if self._owns_store:
            self.store.close()

    def __enter__(self) -> "G1ProjectionService":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def read_model(self) -> ProjectionReadModel:
        if self.projection_path is None:
            raise ProjectionStateError(
                "projection_path is not configured; a separate read-model file is required"
            )
        if self._model is None:
            self._model = ProjectionReadModel(self.projection_path)
        return self._model

    def projection_state(self) -> dict[str, Any]:
        return self.read_model().state()

    # -- kafka plumbing -------------------------------------------------------
    def _client_kwargs(self) -> dict[str, Any]:
        return {
            "bootstrap_servers": self.kafka_bootstrap,
            "request_timeout_ms": self.request_timeout_ms,
            "api_version_auto_timeout_ms": min(5000, self.request_timeout_ms),
        }

    def ensure_topic(self) -> dict[str, Any]:
        """Create the topic (single partition by default) if it is missing."""
        admin = None
        try:
            try:
                admin = KafkaAdminClient(
                    client_id="huiji-g1-projection-admin", **self._client_kwargs()
                )
                existing = admin.list_topics()
                created = False
                if self.topic not in existing:
                    try:
                        admin.create_topics(
                            [
                                NewTopic(
                                    name=self.topic,
                                    num_partitions=self.num_partitions,
                                    replication_factor=self.replication_factor,
                                )
                            ],
                            validate_only=False,
                        )
                        created = True
                    except TopicAlreadyExistsError:
                        created = False
                described = admin.describe_topics([self.topic])
                partitions = []
                if described:
                    partitions = sorted(
                        int(p.get("partition", i))
                        for i, p in enumerate(described[0].get("partitions", []))
                    )
                return {
                    "topic": self.topic,
                    "created": created,
                    "partitions": partitions or list(range(self.num_partitions)),
                }
            except KafkaProjectionError:
                raise
            except Exception as exc:  # kafka.errors.KafkaError & friends
                raise KafkaUnavailableError(
                    f"kafka admin unavailable at {self.kafka_bootstrap}: {type(exc).__name__}: {exc}"
                ) from exc
        finally:
            if admin is not None:
                try:
                    admin.close()
                except Exception:
                    pass

    def _new_producer(self, timeout: float) -> KafkaProducer:
        kwargs = self._client_kwargs()
        kwargs.update(
            acks="all",
            retries=3,
            linger_ms=0,
            max_block_ms=max(1000, int(timeout * 1000)),
            request_timeout_ms=max(self.request_timeout_ms, int(timeout * 1000)),
            client_id="huiji-g1-projection-producer",
        )
        return KafkaProducer(**kwargs)

    def _new_consumer(self) -> KafkaConsumer:
        """Real KafkaConsumer with manual partition assignment.

        No consumer-group subscription is used: kafka-python-ng 2.2.3 on
        Windows can raise ``Invalid file descriptor: -1`` when its heartbeat
        thread closes a coordinator socket while ``select()`` is polling
        (observed in this isolated suite).  Offsets are tracked deterministically
        in the projection read model's own ``projection_checkpoints`` table
        (at-least-once delivery; event_id dedupe absorbs redelivery).
        """
        return KafkaConsumer(
            **self._client_kwargs(),
            group_id=None,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            max_poll_records=100,
            client_id="huiji-g1-projection-consumer",
        )

    # -- outbox relay ---------------------------------------------------------
    def relay_once(self, limit: int = 100, timeout: float = 10.0) -> RelayReport:
        """Claim outbox rows, publish them to Kafka, then mark them published.

        A row is marked ``published`` only after ``FutureRecordMetadata.get``
        returned the broker acknowledgement for that record.  On any send
        failure, already acknowledged rows are still recorded as published,
        and every unacknowledged claimed row is marked ``failed`` (with the
        error) so it is claimable again; KafkaUnavailableError is raised.
        """
        rows = self.store.claim_outbox(limit=limit)
        report = RelayReport(claimed=len(rows))
        if not rows:
            return report
        producer: KafkaProducer | None = None
        acked_ids: list[str] = []
        try:
            try:
                producer = self._new_producer(timeout)
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"[:4000]
                self.store.mark_outbox_failed([r["id"] for r in rows], err)
                report.failed = len(rows)
                report.errors.append(err)
                raise KafkaUnavailableError(
                    f"kafka producer unavailable at {self.kafka_bootstrap}: {err}"
                ) from exc
            for idx, row in enumerate(rows):
                try:
                    envelope = build_envelope(row)
                    value = serialize_envelope(envelope)
                    key = envelope["aggregate_id"].encode("utf-8")
                    future = producer.send(self.topic, key=key, value=value)
                    metadata = future.get(timeout=timeout)
                except Exception as exc:
                    err = f"{type(exc).__name__}: {exc}"[:4000]
                    acked_ids_now = list(acked_ids)
                    unsent_ids = [r["id"] for r in rows[idx:]]
                    self.store.mark_outbox_failed(unsent_ids, err)
                    report.failed = len(unsent_ids)
                    report.errors.append(err)
                    # Acknowledged earlier rows are still finalized in finally.
                    raise KafkaUnavailableError(
                        f"kafka publish failed for outbox {row.get('id')}: {err}; "
                        f"already_acked={len(acked_ids_now)} marked_failed={len(unsent_ids)}"
                    ) from exc
                acked_ids.append(str(row["id"]))
                report.acks.append(
                    {
                        "outbox_id": str(row["id"]),
                        "event_id": str(row["event_id"]),
                        "event_type": str(row["event_type"]),
                        "topic": metadata.topic,
                        "partition": int(metadata.partition),
                        "offset": int(metadata.offset),
                        "timestamp": getattr(metadata, "timestamp", None),
                    }
                )
            return report
        finally:
            if producer is not None:
                try:
                    producer.flush(timeout=max(1.0, float(timeout)))
                except Exception:
                    pass
                try:
                    producer.close(timeout=2.0)
                except Exception:
                    pass
            if acked_ids:
                updated = self.store.mark_outbox_published(acked_ids)
                by_id = {str(r["id"]): r for r in updated}
                for oid in acked_ids:
                    row = by_id.get(oid)
                    if row is None or row.get("status") != "published":
                        raise ProjectionStateError(
                            f"outbox {oid} was acknowledged by Kafka but could not be marked published"
                        )
                    report.published.append(
                        {
                            "outbox_id": oid,
                            "event_id": str(row["event_id"]),
                            "status": row["status"],
                            "attempts": row["attempts"],
                            "published_at": _iso(row["published_at"]),
                        }
                    )

    def relay_all(
        self, limit: int = 100, timeout: float = 10.0, max_batches: int = 1000
    ) -> RelayReport:
        """Relay until no claimable outbox rows remain."""
        total = RelayReport()
        for _ in range(max_batches):
            part = self.relay_once(limit=limit, timeout=timeout)
            total.batches += 1
            total.claimed += part.claimed
            total.published.extend(part.published)
            total.acks.extend(part.acks)
            total.failed += part.failed
            total.errors.extend(part.errors)
            if part.claimed == 0:
                break
        return total

    # -- consuming ------------------------------------------------------------
    def _handle_record(
        self,
        model: ProjectionReadModel,
        topic: str,
        partition: int,
        offset: int,
        timestamp_ms: int | None,
        key_bytes: Any,
        value_bytes: Any,
        report: ConsumeReport,
    ) -> None:
        report.records_seen += 1
        key_text: str | None = None
        if isinstance(key_bytes, (bytes, bytearray)):
            key_text = bytes(key_bytes).decode("utf-8", errors="replace")
        elif key_bytes is not None:
            key_text = str(key_bytes)

        def reject(code: str, message: str, raw_sha: str) -> None:
            model.record_error(
                topic=topic,
                partition=partition,
                offset=offset,
                key=key_text,
                code=code,
                message=message,
                raw_sha256=raw_sha,
            )
            report.errors += 1
            if len(report.error_samples) < 20:
                report.error_samples.append(
                    {
                        "partition": partition,
                        "offset": offset,
                        "error_code": code,
                        "error_message": message[:500],
                    }
                )

        if value_bytes is None:
            reject("empty_value", "record has no value", sha256_hex(b""))
            return
        if not isinstance(value_bytes, (bytes, bytearray)):
            value_bytes = str(value_bytes).encode("utf-8")
        raw = bytes(value_bytes)
        raw_sha = sha256_hex(raw)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            reject("invalid_utf8", str(exc), raw_sha)
            return
        try:
            decoded = json.loads(text)
        except (json.JSONDecodeError, ValueError) as exc:
            reject("malformed_json", str(exc), raw_sha)
            return
        try:
            envelope = validate_envelope(decoded)
        except EnvelopeValidationError as exc:
            reject(exc.code, exc.message, raw_sha)
            return
        try:
            outcome = model.apply_envelope(
                envelope,
                topic=topic,
                partition=partition,
                offset=offset,
                timestamp_ms=timestamp_ms,
            )
        except ProjectionApplyError as exc:
            reject(exc.code, exc.message, raw_sha)
            return
        except sqlite3.Error as exc:
            raise ProjectionStateError(f"projection read model error: {exc}") from exc
        if outcome == "duplicate":
            report.duplicates += 1
            return
        report.applied += 1
        et = envelope["event_type"]
        report.by_event_type[et] = report.by_event_type.get(et, 0) + 1

    def run_once(
        self,
        *,
        idle_ms: int = 1200,
        max_messages: int | None = None,
        join_timeout_ms: int = 15000,
        group_id: str | None = None,
        commit: bool = True,
    ) -> ConsumeReport:
        """Consume currently available records with a real manual-assign consumer.

        The read model's checkpoint advances after each applied or rejected
        record (at-least-once). A crash before the checkpoint update
        redelivers the record, which the event_id dedupe absorbs. No offsets
        are committed to Kafka's ``__consumer_offsets``.
        """
        model = self.read_model()
        report = ConsumeReport(mode="run_once")
        consumer: KafkaConsumer | None = None
        poll_ms = 250
        try:
            try:
                consumer = self._new_consumer()
            except Exception as exc:
                raise KafkaUnavailableError(
                    f"kafka consumer unavailable at {self.kafka_bootstrap}: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            try:
                topics = consumer.topics()
                parts = consumer.partitions_for_topic(self.topic) if self.topic in topics else None
                if not parts:
                    raise ProjectionStateError(f"topic_not_found_or_no_partitions:{self.topic}")
                tps = [TopicPartition(self.topic, int(p)) for p in sorted(parts)]
                consumer.assign(tps)
                beginning = consumer.beginning_offsets(tps)
                end = consumer.end_offsets(tps)
                for tp in tps:
                    begin = int(beginning[tp])
                    stored = model.get_checkpoint(tp.topic, tp.partition)
                    # First run reads from the earliest durable record. Later
                    # runs resume at the read model's own checkpoint; a
                    # checkpoint outside the retained range falls back to the
                    # earliest available offset (at-least-once, dedupe absorbs).
                    start = begin if stored is None or stored < begin or stored > int(end[tp]) else int(stored)
                    consumer.seek(tp, start)
                    report.topic_offsets[f"{tp.topic}:{tp.partition}"] = {
                        "partition": tp.partition,
                        "begin_offset": begin,
                        "start_offset": start,
                        "end_offset": int(end[tp]),
                        "records_seen": 0,
                        "last_offset": None,
                    }
            except ProjectionStateError:
                raise
            except Exception as exc:
                raise KafkaUnavailableError(
                    f"kafka consumer metadata/assignment failed at {self.kafka_bootstrap}: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            started = time.monotonic()
            last_data = started
            while True:
                if max_messages is not None and report.records_seen >= max_messages:
                    break
                try:
                    batch = consumer.poll(timeout_ms=poll_ms)
                except Exception as exc:
                    raise KafkaUnavailableError(
                        f"kafka poll failed at {self.kafka_bootstrap}: {type(exc).__name__}: {exc}"
                    ) from exc
                now = time.monotonic()
                if not batch:
                    if (now - last_data) * 1000.0 >= idle_ms:
                        break
                    continue
                last_data = now
                for tp, records in batch.items():
                    info = report.topic_offsets.setdefault(
                        f"{tp.topic}:{tp.partition}",
                        {"partition": tp.partition, "records_seen": 0, "last_offset": None},
                    )
                    for rec in records:
                        if max_messages is not None and report.records_seen >= max_messages:
                            break
                        self._handle_record(
                            model,
                            tp.topic,
                            tp.partition,
                            rec.offset,
                            getattr(rec, "timestamp", None),
                            rec.key,
                            rec.value,
                            report,
                        )
                        info["records_seen"] += 1
                        info["last_offset"] = rec.offset
                        try:
                            model.set_checkpoint(tp.topic, tp.partition, rec.offset + 1)
                        except sqlite3.Error as exc:
                            raise ProjectionStateError(f"checkpoint write failed: {exc}") from exc
            return report
        finally:
            if consumer is not None:
                try:
                    consumer.close(autocommit=False)
                except Exception:
                    pass

    def rebuild(
        self,
        *,
        idle_ms: int = 20000,
        poll_ms: int = 250,
    ) -> ConsumeReport:
        """Discard the read model and replay the durable topic from earliest.

        No business method is called; the authoritative PostgreSQL store is
        not read.  Completes when every partition's captured end offset has
        been consumed, or raises ProjectionStateError if progress stalls.
        """
        model = self.read_model()
        report = ConsumeReport(mode="rebuild")
        model.reset()
        consumer: KafkaConsumer | None = None
        try:
            try:
                consumer = KafkaConsumer(
                    **self._client_kwargs(),
                    group_id=None,
                    enable_auto_commit=False,
                    client_id="huiji-g1-projection-rebuilder",
                    max_poll_records=100,
                )
            except Exception as exc:
                raise KafkaUnavailableError(
                    f"kafka rebuild consumer unavailable at {self.kafka_bootstrap}: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            try:
                topics = consumer.topics()
            except Exception as exc:
                raise KafkaUnavailableError(
                    f"kafka metadata request failed: {type(exc).__name__}: {exc}"
                ) from exc
            if self.topic not in topics:
                raise ProjectionStateError(f"topic_not_found:{self.topic}")
            parts = consumer.partitions_for_topic(self.topic)
            if not parts:
                raise ProjectionStateError(f"topic_has_no_partitions:{self.topic}")
            tps = [TopicPartition(self.topic, int(p)) for p in sorted(parts)]
            try:
                consumer.assign(tps)
                beginning = consumer.beginning_offsets(tps)
                end = consumer.end_offsets(tps)
                for tp in tps:
                    consumer.seek(tp, int(beginning[tp]))
            except Exception as exc:
                raise KafkaUnavailableError(
                    f"kafka offset lookup/seek failed: {type(exc).__name__}: {exc}"
                ) from exc
            remaining: dict[TopicPartition, int] = {}
            for tp in tps:
                info = {
                    "partition": tp.partition,
                    "begin_offset": int(beginning[tp]),
                    "end_offset": int(end[tp]),
                    "consumed": 0,
                    "last_offset": None,
                }
                report.topic_offsets[f"{self.topic}:{tp.partition}"] = info
                remaining[tp] = int(end[tp]) - int(beginning[tp])
            last_progress = time.monotonic()
            while any(value > 0 for value in remaining.values()):
                try:
                    batch = consumer.poll(timeout_ms=poll_ms)
                except Exception as exc:
                    raise KafkaUnavailableError(
                        f"kafka rebuild poll failed: {type(exc).__name__}: {exc}"
                    ) from exc
                progressed = False
                for tp, records in batch.items():
                    info = report.topic_offsets.get(f"{tp.topic}:{tp.partition}")
                    if info is None or remaining.get(tp, 0) <= 0:
                        continue
                    for rec in records:
                        if remaining[tp] <= 0:
                            break
                        if rec.offset >= info["end_offset"] or rec.offset < info["begin_offset"]:
                            continue
                        self._handle_record(
                            model,
                            tp.topic,
                            tp.partition,
                            rec.offset,
                            getattr(rec, "timestamp", None),
                            rec.key,
                            rec.value,
                            report,
                        )
                        info["consumed"] += 1
                        info["last_offset"] = rec.offset
                        remaining[tp] -= 1
                        progressed = True
                        try:
                            model.set_checkpoint(tp.topic, tp.partition, rec.offset + 1)
                        except sqlite3.Error as exc:
                            raise ProjectionStateError(f"checkpoint write failed: {exc}") from exc
                now = time.monotonic()
                if progressed:
                    last_progress = now
                elif (now - last_progress) * 1000.0 >= idle_ms:
                    pending = {
                        f"{tp.topic}:{tp.partition}": remaining[tp]
                        for tp in tps
                        if remaining[tp] > 0
                    }
                    raise ProjectionStateError(
                        f"rebuild_stalled: pending records by partition {pending}"
                    )
            return report
        finally:
            if consumer is not None:
                try:
                    consumer.close(autocommit=False)
                except Exception:
                    pass
