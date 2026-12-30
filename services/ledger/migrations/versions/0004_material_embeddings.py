"""Material embeddings: rebuildable semantic projection for registered materials.

Revision ID: 0004_material_embeddings
Revises: 0003_g5_research_workshop
Create Date: 2026-12-28

This is a *rebuildable runtime projection* over the 0 registered materials
that SubjectMemory reads from the SQLite observations projection. It deliberately
does NOT reuse the G1 ``memory_embeddings`` table: that one is locked to the
8-dimensional G1 test-fixture contract by existing G1 backup/restore and
projection tests. The authoritative memory ledger remains PG ``memories``; this
table can be rebuilt from the SQLite projection + embedding model at any time and
is not an independent fact source.

Dimension 1024 matches the bge-m3 embedding spike (see review 2026-12-27 audit
§5.7.9). No ivfflat/HNSW index is created yet: row count is in the thousands and
a full cosine scan is acceptable; an index can be added after a latency spike.
"""
from alembic import op

revision = "0004_material_embeddings"
down_revision = "0003_g5_research_workshop"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE material_embeddings (
            material_id text PRIMARY KEY,
            subject_id text NOT NULL REFERENCES subjects(subject_id),
            embedding vector(1024) NOT NULL,
            model text NOT NULL,
            content_sha256 text NOT NULL CHECK (length(content_sha256) = 64),
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX material_embeddings_subject_idx ON material_embeddings (subject_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS material_embeddings")
