"""G1 durable domain persistence (PostgreSQL + TimescaleDB + pgvector).

Revision ID: 0002_g1_persistence
Revises: 0001_domain_ledger
Create Date: 2026-12-24

This migration adds the G1 first-class object/event persistence next to the
append-only S1 domain ledger (whose 14 tables, triggers and function are left
untouched):

* subjects / goals / memories / actions / memory_embeddings
* domain_events (append-only, per-subject sequence + SHA-256 hash chain)
* event_chain_heads (per-subject chain head, locked FOR UPDATE by writers)
* outbox_events (written in the same transaction as each business write)
* g1_telemetry (TimescaleDB hypertable, queried with time_bucket)

The G1 runtime requires the extensions ``timescaledb`` and ``vector`` on the
server (``shared_preload_libraries = 'timescaledb'`` for TimescaleDB). The
G1 acceptance environment is PostgreSQL 16.16 + TimescaleDB 2.32.3 + pgvector
1.0.0; there this migration runs ``CREATE EXTENSION timescaledb``, creates the
hypertable ``g1_telemetry`` and the tests assert the hypertable actually exists.

Compatibility note: on a server that does not ship the TimescaleDB extension
at all (for example the legacy S1 pgserver 16.2 runtime used only for old
ledger regression tests), the migration creates ``g1_telemetry`` as a plain
table and skips ``create_hypertable``; no TimescaleDB capability is then
claimed on that server. ``vector`` remains required.

Downgrade drops only the G1 objects and keeps the extensions installed,
because they may be shared with other databases in the same cluster.
"""

from alembic import op
import sqlalchemy as sa

revision = "0002_g1_persistence"
down_revision = "0001_domain_ledger"
branch_labels = None
depends_on = None

APPEND_ONLY_TABLES = ("memories", "domain_events")


def upgrade() -> None:
    has_timescaledb = bool(
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_available_extensions "
                "WHERE name = 'timescaledb')"
            )
        )
        .scalar()
    )
    if has_timescaledb:
        op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    else:
        op.execute(
            "DO $$ BEGIN RAISE NOTICE 'huiji 0002: timescaledb extension not "
            "shipped by this server; g1_telemetry created as a plain table'; END $$"
        )
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # ------------------------------------------------------------------ goals
    op.execute(
        """
        CREATE TABLE goals (
            id uuid PRIMARY KEY,
            subject_id text NOT NULL REFERENCES subjects(subject_id),
            title text NOT NULL CHECK (length(title) > 0),
            description text NOT NULL DEFAULT '',
            status text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'completed', 'abandoned')),
            version integer NOT NULL DEFAULT 1 CHECK (version > 0),
            idempotency_key text NOT NULL UNIQUE CHECK (length(idempotency_key) > 0),
            payload_sha256 text NOT NULL CHECK (length(payload_sha256) = 64),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX goals_subject_created_idx ON goals (subject_id, created_at, id)"
    )

    # --------------------------------------------------------------- memories
    op.execute(
        """
        CREATE TABLE memories (
            id uuid PRIMARY KEY,
            subject_id text NOT NULL REFERENCES subjects(subject_id),
            memory_type text NOT NULL
                CHECK (memory_type IN ('experience', 'knowledge', 'interpretation')),
            source text NOT NULL CHECK (length(source) > 0),
            content text NOT NULL CHECK (length(content) > 0),
            content_sha256 text NOT NULL CHECK (length(content_sha256) = 64),
            certainty text NOT NULL DEFAULT 'unverified'
                CHECK (certainty IN ('unverified', 'confirmed', 'disputed')),
            version integer NOT NULL DEFAULT 1 CHECK (version > 0),
            supersedes_memory_id uuid REFERENCES memories(id),
            idempotency_key text NOT NULL UNIQUE CHECK (length(idempotency_key) > 0),
            payload_sha256 text NOT NULL CHECK (length(payload_sha256) = 64),
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX memories_subject_created_idx ON memories (subject_id, created_at, id)"
    )
    op.execute("CREATE INDEX memories_supersedes_idx ON memories (supersedes_memory_id)")

    op.execute(
        """
        CREATE TABLE memory_embeddings (
            memory_id uuid PRIMARY KEY REFERENCES memories(id),
            embedding vector(8) NOT NULL,
            model text NOT NULL DEFAULT 'caller_supplied',
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    # ---------------------------------------------------------------- actions
    op.execute(
        """
        CREATE TABLE actions (
            id uuid PRIMARY KEY,
            subject_id text NOT NULL REFERENCES subjects(subject_id),
            goal_id uuid REFERENCES goals(id),
            kind text NOT NULL CHECK (length(kind) > 0),
            target text NOT NULL CHECK (length(target) > 0),
            payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
            idempotency_key text NOT NULL UNIQUE CHECK (length(idempotency_key) > 0),
            payload_sha256 text NOT NULL CHECK (length(payload_sha256) = 64),
            status text NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed', 'pending', 'dispatched', 'completed',
                                  'failed', 'unknown', 'cancelled')),
            result jsonb,
            error text,
            version integer NOT NULL DEFAULT 1 CHECK (version > 0),
            result_idempotency_key text UNIQUE,
            result_sha256 text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            completed_at timestamptz
        )
        """
    )
    op.execute(
        "CREATE INDEX actions_subject_created_idx ON actions (subject_id, created_at, id)"
    )
    op.execute("CREATE INDEX actions_goal_idx ON actions (goal_id)")

    # --------------------------------------------------- event chain + events
    op.execute(
        """
        CREATE TABLE event_chain_heads (
            subject_id text PRIMARY KEY REFERENCES subjects(subject_id),
            last_seq bigint NOT NULL DEFAULT 0 CHECK (last_seq >= 0),
            last_hash text NOT NULL DEFAULT 'GENESIS',
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE domain_events (
            id uuid PRIMARY KEY,
            subject_id text NOT NULL REFERENCES subjects(subject_id),
            seq bigint NOT NULL CHECK (seq > 0),
            event_type text NOT NULL CHECK (length(event_type) > 0),
            aggregate_type text NOT NULL CHECK (length(aggregate_type) > 0),
            aggregate_id text NOT NULL CHECK (length(aggregate_id) > 0),
            payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
            payload_sha256 text NOT NULL CHECK (length(payload_sha256) = 64),
            idempotency_key text NOT NULL UNIQUE CHECK (length(idempotency_key) > 0),
            prev_hash text NOT NULL,
            event_hash text NOT NULL CHECK (length(event_hash) = 64),
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (subject_id, seq)
        )
        """
    )
    op.execute(
        "CREATE INDEX domain_events_subject_seq_idx ON domain_events (subject_id, seq)"
    )
    op.execute(
        "CREATE INDEX domain_events_aggregate_idx ON domain_events (aggregate_type, aggregate_id)"
    )
    op.execute(
        "CREATE INDEX domain_events_recorded_idx ON domain_events (recorded_at, subject_id, seq)"
    )

    # ----------------------------------------------------------- outbox_events
    op.execute(
        """
        CREATE TABLE outbox_events (
            id uuid PRIMARY KEY,
            event_id uuid NOT NULL UNIQUE REFERENCES domain_events(id),
            subject_id text NOT NULL REFERENCES subjects(subject_id),
            event_seq bigint NOT NULL CHECK (event_seq > 0),
            event_type text NOT NULL,
            aggregate_type text NOT NULL,
            aggregate_id text NOT NULL,
            payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
            status text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'claimed', 'published', 'failed')),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            last_error text,
            available_at timestamptz NOT NULL DEFAULT now(),
            claimed_at timestamptz,
            published_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX outbox_events_status_created_idx ON outbox_events (status, created_at, id)"
    )
    op.execute(
        "CREATE INDEX outbox_events_subject_seq_idx ON outbox_events (subject_id, event_seq)"
    )

    # Outbox rows may advance delivery state, but their identity and payload are
    # immutable so a Kafka projection can always be checked against the event.
    op.execute(
        """
        CREATE FUNCTION huiji_outbox_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.event_id IS DISTINCT FROM OLD.event_id
               OR NEW.subject_id IS DISTINCT FROM OLD.subject_id
               OR NEW.event_seq IS DISTINCT FROM OLD.event_seq
               OR NEW.event_type IS DISTINCT FROM OLD.event_type
               OR NEW.aggregate_type IS DISTINCT FROM OLD.aggregate_type
               OR NEW.aggregate_id IS DISTINCT FROM OLD.aggregate_id
               OR NEW.payload IS DISTINCT FROM OLD.payload
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'huiji_outbox_immutable:%', OLD.id
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER huiji_outbox_immutable BEFORE UPDATE ON outbox_events "
        "FOR EACH ROW EXECUTE FUNCTION huiji_outbox_guard()"
    )

    # ---------------------------------------------------- append-only triggers
    # Reuse the S1 function huiji_reject_mutation() created by 0001 so the
    # error code/message ('huiji_append_only:<table>:<op>', ERRCODE 55000) is
    # identical across the ledger.
    for table in APPEND_ONLY_TABLES:
        op.execute(
            f"CREATE TRIGGER huiji_no_update_delete BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION huiji_reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER huiji_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION huiji_reject_mutation()"
        )

    # -------------------------------------------------- TimescaleDB hypertable
    # Operational memory/internal-state telemetry is a time-series; it is kept
    # separate from authoritative domain_events. No FK from a hypertable.
    op.execute(
        """
        CREATE TABLE g1_telemetry (
            recorded_at timestamptz NOT NULL,
            sample_id uuid NOT NULL,
            subject_id text NOT NULL,
            metric text NOT NULL CHECK (length(metric) > 0),
            value double precision NOT NULL,
            source text NOT NULL DEFAULT 'runtime',
            payload jsonb NOT NULL DEFAULT '{}'::jsonb
                CHECK (jsonb_typeof(payload) = 'object'),
            CONSTRAINT g1_telemetry_finite CHECK (
                value::text NOT IN ('NaN', 'Infinity', '-Infinity')
            )
        )
        """
    )
    if has_timescaledb:
        op.execute(
            "SELECT create_hypertable('g1_telemetry', 'recorded_at', "
            "chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE)"
        )
    op.execute(
        "CREATE UNIQUE INDEX g1_telemetry_sample_idx ON g1_telemetry (sample_id, recorded_at)"
    )
    op.execute(
        "CREATE INDEX g1_telemetry_subject_time_idx ON g1_telemetry (subject_id, recorded_at DESC)"
    )
    # Append-only triggers on the hypertable, created after the table exists.
    # TimescaleDB cascades these triggers to chunks.  Retention/compression
    # jobs are not configured here.
    op.execute(
        "CREATE TRIGGER huiji_no_update_delete BEFORE UPDATE OR DELETE ON g1_telemetry "
        "FOR EACH ROW EXECUTE FUNCTION huiji_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER huiji_no_truncate BEFORE TRUNCATE ON g1_telemetry "
        "FOR EACH STATEMENT EXECUTE FUNCTION huiji_reject_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS g1_telemetry")
    op.execute("DROP TABLE IF EXISTS outbox_events")
    op.execute("DROP FUNCTION IF EXISTS huiji_outbox_guard()")
    op.execute("DROP TABLE IF EXISTS domain_events")
    op.execute("DROP TABLE IF EXISTS event_chain_heads")
    op.execute("DROP TABLE IF EXISTS memory_embeddings")
    op.execute("DROP TABLE IF EXISTS actions")
    op.execute("DROP TABLE IF EXISTS memories")
    op.execute("DROP TABLE IF EXISTS goals")
