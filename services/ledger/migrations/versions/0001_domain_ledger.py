"""S1 domain ledger: subjects, observations, claims, permissions, actions, studies, workshop.

Revision ID: 0001_domain_ledger
Revises:
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_domain_ledger"
down_revision = None
branch_labels = None
depends_on = None

APPEND_ONLY_TABLES = [
    "subjects", "observations", "claims", "claim_evidence", "grants", "grant_revocations",
    "action_intents", "action_attempts", "action_outcomes", "studies", "experiment_runs",
    "workshop_lineages", "workshop_revisions", "workshop_events",
]


def upgrade() -> None:
    op.create_table(
        "subjects",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("granted_by", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_subjects"),
        sa.UniqueConstraint("subject_id", name="uq_subjects_subject_id"),
        sa.CheckConstraint("kind IN ('resident','human','institution','service')", name="ck_subjects_kind"),
    )
    op.create_table(
        "observations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column("epistemic_status", sa.Text(), server_default=sa.text("'received_unverified'"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_observations"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.subject_id"], name="fk_observations_subject"),
        sa.UniqueConstraint("idempotency_key", name="uq_observations_idempotency"),
        sa.CheckConstraint("char_length(content) > 0", name="ck_observations_content_nonempty"),
        sa.CheckConstraint("epistemic_status = 'received_unverified'", name="ck_observations_status"),
    )
    op.create_index("ix_observations_subject_recorded", "observations", ["subject_id", "recorded_at"])
    op.create_table(
        "claims",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("revision_of", sa.Uuid(), nullable=True),
        sa.Column("epistemic_status", sa.Text(), server_default=sa.text("'unverified_claim'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_claims"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.subject_id"], name="fk_claims_subject"),
        sa.ForeignKeyConstraint(["revision_of"], ["claims.id"], name="fk_claims_revision_parent"),
        sa.UniqueConstraint("revision_of", name="uq_claims_single_successor"),
        sa.CheckConstraint("kind IN ('question','guess','interpretation','hypothesis')", name="ck_claims_kind"),
        sa.CheckConstraint("char_length(statement) > 0", name="ck_claims_statement_nonempty"),
        sa.CheckConstraint("epistemic_status = 'unverified_claim'", name="ck_claims_status"),
    )
    op.create_index("ix_claims_subject", "claims", ["subject_id"])
    op.create_table(
        "claim_evidence",
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("observation_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("claim_id", "observation_id", name="pk_claim_evidence"),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.id"], name="fk_claim_evidence_claim"),
        sa.ForeignKeyConstraint(["observation_id"], ["observations.id"], name="fk_claim_evidence_observation"),
        sa.CheckConstraint("role IN ('cited','contrary','context')", name="ck_claim_evidence_role"),
    )
    op.create_table(
        "grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("granted_by", sa.Text(), nullable=False),
        sa.Column("grantee", sa.Text(), nullable=False),
        sa.Column("resource_type", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("actions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_grants"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.subject_id"], name="fk_grants_subject"),
        sa.CheckConstraint("char_length(purpose) > 0", name="ck_grants_purpose_nonempty"),
        sa.CheckConstraint("jsonb_typeof(actions) = 'array' AND jsonb_array_length(actions) > 0", name="ck_grants_actions_array"),
    )
    op.create_index("ix_grants_subject", "grants", ["subject_id"])
    op.create_table(
        "grant_revocations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("grant_id", sa.Uuid(), nullable=False),
        sa.Column("revoked_by", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_grant_revocations"),
        sa.ForeignKeyConstraint(["grant_id"], ["grants.id"], name="fk_grant_revocations_grant"),
        sa.UniqueConstraint("grant_id", name="uq_grant_revocations_grant"),
        sa.CheckConstraint("char_length(reason) > 0", name="ck_grant_revocations_reason_nonempty"),
    )
    op.create_table(
        "action_intents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("tool_name", sa.Text(), nullable=False),
        sa.Column("arguments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("request_sha256", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_action_intents"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.subject_id"], name="fk_action_intents_subject"),
        sa.UniqueConstraint("idempotency_key", name="uq_action_intents_idempotency"),
        sa.CheckConstraint("jsonb_typeof(arguments) = 'object'", name="ck_action_intents_arguments_object"),
    )
    op.create_table(
        "action_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("intent_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("adapter", sa.Text(), nullable=False),
        sa.Column("external_ref", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_action_attempts"),
        sa.ForeignKeyConstraint(["intent_id"], ["action_intents.id"], name="fk_action_attempts_intent"),
        sa.UniqueConstraint("intent_id", "attempt_no", name="uq_action_attempts_number"),
        sa.CheckConstraint("attempt_no > 0", name="ck_action_attempts_number_positive"),
    )
    op.create_table(
        "action_outcomes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("outcome_kind", sa.Text(), nullable=False),
        sa.Column("evidence_source", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_action_outcomes"),
        sa.ForeignKeyConstraint(["attempt_id"], ["action_attempts.id"], name="fk_action_outcomes_attempt"),
        sa.UniqueConstraint("attempt_id", "seq", name="uq_action_outcomes_sequence"),
        sa.CheckConstraint("seq > 0", name="ck_action_outcomes_seq_positive"),
        sa.CheckConstraint("outcome_kind IN ('confirmed_success','confirmed_failure','observed_no_change','unknown')", name="ck_action_outcomes_kind"),
        sa.CheckConstraint("char_length(evidence_source) > 0", name="ck_action_outcomes_evidence_nonempty"),
    )
    op.create_table(
        "studies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("preregistration", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("preregistration_sha256", sa.Text(), nullable=False),
        sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_studies"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.subject_id"], name="fk_studies_subject"),
        sa.CheckConstraint("char_length(question) > 0", name="ck_studies_question_nonempty"),
        sa.CheckConstraint("jsonb_typeof(preregistration) = 'object'", name="ck_studies_preregistration_object"),
    )
    op.create_table(
        "experiment_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("run_no", sa.Integer(), nullable=False),
        sa.Column("procedure_version", sa.Text(), nullable=False),
        sa.Column("condition_label", sa.Text(), nullable=False),
        sa.Column("inputs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("disposition", sa.Text(), nullable=False),
        sa.Column("missing", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_experiment_runs"),
        sa.ForeignKeyConstraint(["study_id"], ["studies.id"], name="fk_experiment_runs_study"),
        sa.UniqueConstraint("study_id", "run_no", name="uq_experiment_runs_number"),
        sa.CheckConstraint("run_no > 0", name="ck_experiment_runs_number_positive"),
        sa.CheckConstraint("disposition IN ('completed','failed','stopped_incomplete')", name="ck_experiment_runs_disposition"),
        sa.CheckConstraint("jsonb_typeof(inputs) = 'object'", name="ck_experiment_runs_inputs_object"),
        sa.CheckConstraint("jsonb_typeof(missing) = 'array'", name="ck_experiment_runs_missing_array"),
    )
    op.create_index("ix_experiment_runs_study", "experiment_runs", ["study_id"])
    op.create_table(
        "workshop_lineages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_workshop_lineages"),
        sa.ForeignKeyConstraint(["subject_id"], ["subjects.subject_id"], name="fk_workshop_lineages_subject"),
        sa.CheckConstraint("char_length(title) > 0", name="ck_workshop_lineages_title_nonempty"),
    )
    op.create_table(
        "workshop_revisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("lineage_id", sa.Uuid(), nullable=False),
        sa.Column("parent_revision_id", sa.Uuid(), nullable=True),
        sa.Column("author_subject_id", sa.Text(), nullable=False),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_workshop_revisions"),
        sa.ForeignKeyConstraint(["lineage_id"], ["workshop_lineages.id"], name="fk_workshop_revisions_lineage"),
        sa.ForeignKeyConstraint(["parent_revision_id"], ["workshop_revisions.id"], name="fk_workshop_revisions_parent"),
        sa.ForeignKeyConstraint(["author_subject_id"], ["subjects.subject_id"], name="fk_workshop_revisions_author"),
        sa.CheckConstraint("jsonb_typeof(content) = 'object'", name="ck_workshop_revisions_content_object"),
    )
    op.create_index("ix_workshop_revisions_lineage", "workshop_revisions", ["lineage_id", "created_at"])
    op.create_table(
        "workshop_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("event_kind", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_workshop_events"),
        sa.ForeignKeyConstraint(["revision_id"], ["workshop_revisions.id"], name="fk_workshop_events_revision"),
        sa.CheckConstraint("event_kind IN ('saved','published','withdrawn')", name="ck_workshop_events_kind"),
    )
    op.create_index("ix_workshop_events_revision", "workshop_events", ["revision_id"])

    op.execute(
        """
        CREATE OR REPLACE FUNCTION huiji_reject_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'huiji_append_only:%:%', TG_OP, TG_TABLE_NAME USING ERRCODE = '55000';
        END;
        $$;
        """
    )
    names = ", ".join("'" + name + "'" for name in APPEND_ONLY_TABLES)
    op.execute(
        """
        DO $$
        DECLARE tbl text;
        BEGIN
            FOREACH tbl IN ARRAY ARRAY[%s] LOOP
                EXECUTE format('CREATE TRIGGER huiji_no_update_delete BEFORE UPDATE OR DELETE ON %%I FOR EACH ROW EXECUTE FUNCTION huiji_reject_mutation()', tbl);
                EXECUTE format('CREATE TRIGGER huiji_no_truncate BEFORE TRUNCATE ON %%I FOR EACH STATEMENT EXECUTE FUNCTION huiji_reject_mutation()', tbl);
            END LOOP;
        END;
        $$;
        """ % names
    )


def downgrade() -> None:
    for table in reversed(APPEND_ONLY_TABLES):
        op.drop_table(table)
    op.execute("DROP FUNCTION huiji_reject_mutation()")
