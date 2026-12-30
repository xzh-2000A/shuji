"""G5 research & community workshop ledger on the existing G1 PostgreSQL authority.

Revision ID: 0003_g5_research_workshop
Revises: 0002_g1_persistence
Create Date: 2026-12-26
"""
from alembic import op

revision = "0003_g5_research_workshop"
down_revision = "0002_g1_persistence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Research ledger ------------------------------------------------------
    op.execute("""
        CREATE TABLE g5_questions (
            question_id text PRIMARY KEY, subject_id text NOT NULL REFERENCES subjects(subject_id),
            title text NOT NULL CHECK (length(title) > 0), question text NOT NULL CHECK (length(question) > 0),
            status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed','archived')),
            created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_hypotheses (
            hypothesis_id text PRIMARY KEY, question_id text NOT NULL REFERENCES g5_questions(question_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), statement text NOT NULL,
            prediction text NOT NULL DEFAULT '', competes_with jsonb NOT NULL DEFAULT '[]'::jsonb,
            status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','preregistered','tested','rejected')),
            created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_preregistrations (
            preregistration_id text PRIMARY KEY, question_id text NOT NULL REFERENCES g5_questions(question_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), version integer NOT NULL CHECK (version > 0),
            status text NOT NULL CHECK (status IN ('draft','frozen','amended_after_start','withdrawn')),
            hypothesis_ids jsonb NOT NULL, planned_analyses jsonb NOT NULL, stopping_rule text NOT NULL DEFAULT '',
            deviation_of text, reason_for_change text NOT NULL DEFAULT '', content_sha256 text NOT NULL CHECK (length(content_sha256)=64),
            recorded_at timestamptz NOT NULL, frozen_at timestamptz, payload jsonb NOT NULL,
            UNIQUE (question_id, version))
    """)
    op.execute("""
        CREATE TABLE g5_deviations (
            deviation_id text PRIMARY KEY, question_id text NOT NULL REFERENCES g5_questions(question_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), original_preregistration_id text NOT NULL REFERENCES g5_preregistrations(preregistration_id),
            amended_preregistration_id text REFERENCES g5_preregistrations(preregistration_id),
            description text NOT NULL, reason text NOT NULL, impact text NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_counterexamples (
            counterexample_id text PRIMARY KEY, question_id text NOT NULL REFERENCES g5_questions(question_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), statement text NOT NULL, source_ref text NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_experiments (
            experiment_id text PRIMARY KEY, question_id text NOT NULL REFERENCES g5_questions(question_id),
            preregistration_id text NOT NULL REFERENCES g5_preregistrations(preregistration_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), title text NOT NULL,
            status text NOT NULL DEFAULT 'created' CHECK (status IN ('created','running','completed','failed')),
            created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_cutpoints (
            cutpoint_id text PRIMARY KEY, experiment_id text NOT NULL REFERENCES g5_experiments(experiment_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), dataset_ref text NOT NULL,
            total_records integer NOT NULL, digest text NOT NULL CHECK (length(digest)=64),
            summary jsonb NOT NULL, exclusions jsonb NOT NULL DEFAULT '[]'::jsonb,
            captured_from timestamptz, captured_to timestamptz, created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_runs (
            run_id text PRIMARY KEY, experiment_id text NOT NULL REFERENCES g5_experiments(experiment_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id),
            mode text NOT NULL CHECK (mode IN ('record_replay','recompute','new_run')),
            code_version text NOT NULL, environment_ref text NOT NULL, inputs_digest text NOT NULL,
            parameters jsonb NOT NULL, random_seed integer, outcome text NOT NULL, result jsonb NOT NULL,
            output_digest text NOT NULL CHECK (length(output_digest)=64), stack_trace text,
            started_at timestamptz NOT NULL, finished_at timestamptz, replay_of text,
            workflow_id text, trace_ref text, created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_findings (
            finding_id text PRIMARY KEY, subject_id text NOT NULL REFERENCES subjects(subject_id),
            question_id text NOT NULL REFERENCES g5_questions(question_id), run_ids jsonb NOT NULL,
            statement text NOT NULL, status text NOT NULL, provenance_ref text NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_reproduction_packs (
            pack_id text PRIMARY KEY, finding_id text NOT NULL REFERENCES g5_findings(finding_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), manifest_key text NOT NULL, manifest_sha256 text NOT NULL,
            bundle_key text NOT NULL, bundle_sha256 text NOT NULL, finding_sha256 text NOT NULL,
            bundle_etag text, bundle_version_id text, dataset_digests jsonb NOT NULL DEFAULT '[]'::jsonb,
            contribution_ids jsonb NOT NULL DEFAULT '[]'::jsonb, created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_reproduction_verifications (
            verification_id text PRIMARY KEY, pack_id text NOT NULL REFERENCES g5_reproduction_packs(pack_id),
            subject_id text NOT NULL REFERENCES subjects(subject_id), mode text NOT NULL CHECK (mode IN ('record_replay','recompute','new_run')),
            matches boolean NOT NULL, difference jsonb NOT NULL DEFAULT '{}'::jsonb, output_digest text NOT NULL,
            started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL, created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_contributions (
            contribution_id text PRIMARY KEY, subject_id text NOT NULL REFERENCES subjects(subject_id),
            contributor_id text NOT NULL, target_type text NOT NULL, target_ref text NOT NULL, role text NOT NULL,
            detail text NOT NULL DEFAULT '', attribution_status text NOT NULL DEFAULT 'recorded',
            created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)

    # Community workshop ledger -------------------------------------------
    op.execute("""
        CREATE TABLE g5_workshop_drafts (
            draft_id text PRIMARY KEY, subject_id text NOT NULL REFERENCES subjects(subject_id),
            research_question_id text, parent_draft_id text REFERENCES g5_workshop_drafts(draft_id),
            branch_of text, base_version integer NOT NULL DEFAULT 0, version integer NOT NULL CHECK (version > 0),
            status text NOT NULL CHECK (status IN ('draft','review','accepted','rejected','archived')),
            title text NOT NULL, description text NOT NULL DEFAULT '', body jsonb NOT NULL,
            created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    # root_draft_id is added after table creation to keep the FK self-contained.
    op.execute("ALTER TABLE g5_workshop_drafts ADD COLUMN root_draft_id text REFERENCES g5_workshop_drafts(draft_id)")
    op.execute("ALTER TABLE g5_workshop_drafts ALTER COLUMN root_draft_id SET NOT NULL")
    op.execute("CREATE UNIQUE INDEX g5_workshop_drafts_root_version_key ON g5_workshop_drafts (root_draft_id, version)")
    op.execute("CREATE INDEX g5_workshop_drafts_root_idx ON g5_workshop_drafts (root_draft_id, version)")
    op.execute("""
        CREATE TABLE g5_workshop_comparisons (
            comparison_id text PRIMARY KEY, subject_id text NOT NULL REFERENCES subjects(subject_id),
            base_draft_id text NOT NULL REFERENCES g5_workshop_drafts(draft_id), target_draft_id text NOT NULL REFERENCES g5_workshop_drafts(draft_id),
            changed_fields jsonb NOT NULL, summary text NOT NULL, created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)
    op.execute("""
        CREATE TABLE g5_workshop_restorations (
            restoration_id text PRIMARY KEY, subject_id text NOT NULL REFERENCES subjects(subject_id),
            draft_id text NOT NULL REFERENCES g5_workshop_drafts(draft_id), from_version integer NOT NULL,
            restored_version integer NOT NULL, restored_draft_id text NOT NULL REFERENCES g5_workshop_drafts(draft_id),
            reason text NOT NULL, created_at timestamptz NOT NULL, payload jsonb NOT NULL)
    """)

    # Immutability guards for pack/verification/contribution history.
    op.execute("""
        CREATE OR REPLACE FUNCTION huiji_g5_reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'huiji_g5_append_only:%', TG_TABLE_NAME; END $$;
    """)
    for table in ("g5_preregistrations", "g5_cutpoints", "g5_reproduction_packs", "g5_reproduction_verifications", "g5_contributions", "g5_workshop_restorations"):
        op.execute(f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION huiji_g5_reject_mutation()")


def downgrade() -> None:
    for table in (
        "g5_workshop_restorations", "g5_workshop_comparisons", "g5_workshop_drafts", "g5_contributions",
        "g5_reproduction_verifications", "g5_reproduction_packs", "g5_findings", "g5_runs", "g5_cutpoints",
        "g5_experiments", "g5_counterexamples", "g5_deviations", "g5_preregistrations", "g5_hypotheses", "g5_questions",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS huiji_g5_reject_mutation()")
