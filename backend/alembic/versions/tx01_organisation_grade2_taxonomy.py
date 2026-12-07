"""Add organisation-local Grade 2 dataset taxonomy.

Revision ID: tx01_org_grade2_taxonomy
Revises: cm05_materialize_bau_concrete_revisions
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "tx01_org_grade2_taxonomy"
down_revision = "cm05_materialize_bau_concrete_revisions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "emissions_categories",
        sa.Column("organisation_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_emissions_categories_organisation",
        "emissions_categories", "organization", ["organisation_id"], ["id"], ondelete="CASCADE",
    )
    op.create_index("ix_emissions_categories_organisation_id", "emissions_categories", ["organisation_id"])
    op.create_table(
        "organisation_dataset_taxonomy",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("organisation_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("grade_id", sa.SmallInteger(), sa.ForeignKey("grade_definitions.id"), nullable=False, server_default="2"),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("emissions_categories.id", ondelete="CASCADE"), nullable=True),
        sa.Column("master_entry_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("master_name", sa.String(255), nullable=True),
        sa.CheckConstraint("grade_id = 2", name="ck_org_dataset_taxonomy_grade2_only"),
        sa.CheckConstraint("kind IN ('category', 'subcategory', 'source')", name="ck_org_dataset_taxonomy_kind"),
    )
    op.create_index(
        "ix_org_dataset_taxonomy_scope", "organisation_dataset_taxonomy",
        ["organisation_id", "grade_id", "kind", "parent_id"],
    )
    op.create_index(
        "uq_org_dataset_taxonomy_name", "organisation_dataset_taxonomy",
        ["organisation_id", "grade_id", "kind", sa.text("COALESCE(parent_id, '00000000-0000-0000-0000-000000000000'::uuid)"), sa.text("lower(trim(name))")],
        unique=True,
    )
    op.create_index(
        "uq_org_dataset_taxonomy_override", "organisation_dataset_taxonomy",
        ["organisation_id", "grade_id", "kind", sa.text("COALESCE(parent_id, '00000000-0000-0000-0000-000000000000'::uuid)"), "master_entry_id"], unique=True,
        postgresql_where=sa.text("master_entry_id IS NOT NULL"),
    )


def downgrade():
    op.drop_index("uq_org_dataset_taxonomy_override", table_name="organisation_dataset_taxonomy")
    op.drop_index("uq_org_dataset_taxonomy_name", table_name="organisation_dataset_taxonomy")
    op.drop_index("ix_org_dataset_taxonomy_scope", table_name="organisation_dataset_taxonomy")
    op.drop_table("organisation_dataset_taxonomy")
    op.drop_index("ix_emissions_categories_organisation_id", table_name="emissions_categories")
    op.drop_constraint("fk_emissions_categories_organisation", "emissions_categories", type_="foreignkey")
    op.drop_column("emissions_categories", "organisation_id")
