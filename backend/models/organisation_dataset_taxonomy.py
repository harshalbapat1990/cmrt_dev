import uuid as _uuid

from sqlalchemy import Column, ForeignKey, SmallInteger, String, Index, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from core.base import Base


class OrganisationDatasetTaxonomy(Base):
    """Grade 2 labels/overrides captured in a dataset revision snapshot."""

    __tablename__ = "organisation_dataset_taxonomy"

    id = Column(UUID(as_uuid=True), primary_key=True, default=_uuid.uuid4, server_default=func.gen_random_uuid())
    organisation_id = Column(UUID(as_uuid=True), ForeignKey("organization.id", ondelete="CASCADE"), nullable=False)
    dataset_revision_id = Column(UUID(as_uuid=True), ForeignKey("dataset_revisions.id", ondelete="CASCADE"), nullable=True)
    # Stable taxonomy identity copied forward when a revision is branched.
    entry_id = Column(UUID(as_uuid=True), nullable=True)
    grade_id = Column(SmallInteger, ForeignKey("grade_definitions.id"), nullable=False, server_default="2")
    kind = Column(String(20), nullable=False)  # category, subcategory, source
    name = Column(String(255), nullable=False)
    parent_id = Column(UUID(as_uuid=True), ForeignKey("emissions_categories.id", ondelete="CASCADE"), nullable=True)
    master_entry_id = Column(UUID(as_uuid=True), nullable=True)
    master_name = Column(String(255), nullable=True)

    __table_args__ = (
        Index("ix_org_dataset_taxonomy_scope", "dataset_revision_id", "grade_id", "kind", "parent_id"),
        Index(
            "uq_org_dataset_taxonomy_name", "dataset_revision_id", "grade_id", "kind",
            func.coalesce(parent_id, text("'00000000-0000-0000-0000-000000000000'::uuid")),
            func.lower(func.btrim(name)), unique=True,
            postgresql_where=text("dataset_revision_id IS NOT NULL"),
        ),
        Index(
            "uq_org_dataset_taxonomy_override", "dataset_revision_id", "grade_id", "kind",
            func.coalesce(parent_id, text("'00000000-0000-0000-0000-000000000000'::uuid")), "master_entry_id",
            unique=True, postgresql_where=text("master_entry_id IS NOT NULL AND dataset_revision_id IS NOT NULL"),
        ),
    )
