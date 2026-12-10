"""Snapshot Grade 2 names into dataset revision lineages.

Revision ID: tx02_revision_grade2_taxonomy
Revises: tx01_org_grade2_taxonomy
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "tx02_revision_grade2_taxonomy"
down_revision = "tx01_org_grade2_taxonomy"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "organisation_dataset_taxonomy",
        sa.Column("dataset_revision_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "organisation_dataset_taxonomy",
        sa.Column("entry_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_org_dataset_taxonomy_revision", "organisation_dataset_taxonomy",
        "dataset_revisions", ["dataset_revision_id"], ["id"], ondelete="CASCADE",
    )

    # The previous indexes enforce uniqueness across the whole organisation.
    # Drop them before snapshotting: otherwise each copied revision row conflicts
    # with its organisation-wide source row even though the new uniqueness scope
    # is one dataset revision.
    op.drop_index("uq_org_dataset_taxonomy_override", table_name="organisation_dataset_taxonomy")
    op.drop_index("uq_org_dataset_taxonomy_name", table_name="organisation_dataset_taxonomy")
    op.drop_index("ix_org_dataset_taxonomy_scope", table_name="organisation_dataset_taxonomy")

    # Preserve the options users currently see by snapshotting each organisation's
    # catalog into every existing organisation/project revision owned by it.
    op.execute(sa.text("""
        INSERT INTO organisation_dataset_taxonomy
            (id, organisation_id, grade_id, kind, name, parent_id,
             master_entry_id, master_name, dataset_revision_id, entry_id)
        SELECT gen_random_uuid(), t.organisation_id, t.grade_id, t.kind, t.name,
               t.parent_id, t.master_entry_id, t.master_name, r.id,
               COALESCE(t.master_entry_id, t.id)
        FROM organisation_dataset_taxonomy t
        JOIN dataset_revisions r ON
            (r.scope_type = 'ORG' AND r.scope_id = t.organisation_id)
            OR (r.scope_type = 'PROJECT' AND EXISTS (
                SELECT 1 FROM project p
                WHERE p.id = r.scope_id AND p.proponent_org_id = t.organisation_id
            ))
        WHERE t.dataset_revision_id IS NULL
    """))
    op.execute(sa.text("""
        UPDATE organisation_dataset_taxonomy
        SET entry_id = COALESCE(master_entry_id, id)
        WHERE dataset_revision_id IS NULL
    """))

    op.create_index(
        "ix_org_dataset_taxonomy_scope", "organisation_dataset_taxonomy",
        ["dataset_revision_id", "grade_id", "kind", "parent_id"],
    )
    op.create_index(
        "uq_org_dataset_taxonomy_name", "organisation_dataset_taxonomy",
        ["dataset_revision_id", "grade_id", "kind",
         sa.text("COALESCE(parent_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
         sa.text("lower(trim(name))")], unique=True,
        postgresql_where=sa.text("dataset_revision_id IS NOT NULL"),
    )
    op.create_index(
        "uq_org_dataset_taxonomy_override", "organisation_dataset_taxonomy",
        ["dataset_revision_id", "grade_id", "kind",
         sa.text("COALESCE(parent_id, '00000000-0000-0000-0000-000000000000'::uuid)"), "master_entry_id"],
        unique=True,
        postgresql_where=sa.text("master_entry_id IS NOT NULL AND dataset_revision_id IS NOT NULL"),
    )


def downgrade():
    # A downgrade cannot safely merge divergent branch-specific labels back into
    # one organisation-wide catalog. Keep the snapshot rows and remove the new
    # indexes/columns only after an operator has reconciled them manually.
    raise RuntimeError("Cannot downgrade revision-scoped taxonomy without reconciling branch-specific names")
