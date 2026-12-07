from __future__ import annotations

from typing import Literal, Optional
from uuid import UUID, uuid5, NAMESPACE_URL

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, distinct, or_
from sqlalchemy.ext.asyncio import AsyncSession

from core.dataset_authorization import get_dataset_revision, assert_revision_view_permission
from core.rbac import ORG_ADMIN, get_org_scoped_role_names
from core.security import Principal, get_current_principal
from core.session import get_session
from crud.audit_logs import write_audit_event
from models.background_grade_metrics import BackgroundGradeMetric
from models.dataset_revisions import DatasetRevision
from models.emissions_categories_new import EmissionsCategoryRecord
from models.organisation_dataset_taxonomy import OrganisationDatasetTaxonomy
from models.organizations import Organization
from models.project import Project

router = APIRouter(prefix="/api/dataset-taxonomy", tags=["dataset-taxonomy"])

KINDS = {"category", "subcategory", "source"}


class TaxonomyEntryIn(BaseModel):
    dataset_revision_id: UUID
    kind: Literal["category", "subcategory", "source"]
    name: str = Field(min_length=1, max_length=255)
    parent_id: Optional[UUID] = None
    master_entry_id: Optional[UUID] = None
    master_name: Optional[str] = Field(default=None, max_length=255)


async def _scope(db: AsyncSession, principal: Principal, revision_id: UUID, *, write: bool = False):
    revision = await get_dataset_revision(db, revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Dataset revision not found")
    await assert_revision_view_permission(db, principal, revision)
    scope_type = (revision.scope_type or "DEFAULT").upper()
    organisation_id = None
    if scope_type == "ORG":
        organisation_id = revision.scope_id
    elif scope_type == "PROJECT" and revision.scope_id:
        organisation_id = (await db.execute(
            select(Project.proponent_org_id).where(Project.id == revision.scope_id)
        )).scalar_one_or_none()
    if write:
        if not organisation_id:
            raise HTTPException(status_code=403, detail="Only organisation datasets can change their private taxonomy")
        roles = await get_org_scoped_role_names(db, principal.user_id, organisation_id)
        if ORG_ADMIN not in set(roles or ()):
            raise HTTPException(status_code=403, detail="Only the owning Organisation Admin can change this taxonomy")
    return revision, organisation_id


def _source_identity(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, "cmrt-grade2-source:" + name.strip().casefold())


@router.get("/options")
async def list_taxonomy_options(
    dataset_revision_id: UUID,
    kind: Literal["category", "subcategory", "source"],
    parent_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    _, organisation_id = await _scope(db, principal, dataset_revision_id)
    if kind in {"category", "subcategory"}:
        category = EmissionsCategoryRecord
        # Keep organisation_id in the selected row: below we mark private
        # category/subcategory options so the manager can distinguish them
        # from platform master labels.
        query = select(category.id, category.name, category.organisation_id).where(category.is_active.is_(True))
        query = query.where(category.parent_category_id.is_(None) if kind == "category" else category.parent_category_id == parent_id)
        # Platform master and local records are separate lists; private records
        # belonging to any other organisation are never returned.
        query = query.where(category.organisation_id.is_(None) if not organisation_id else or_(category.organisation_id.is_(None), category.organisation_id == organisation_id))
        rows = (await db.execute(query.order_by(category.name))).all()
        result = {row.id: {"id": row.id, "name": row.name, "kind": kind, "private": False} for row in rows}
        if organisation_id:
            overrides = (await db.execute(select(OrganisationDatasetTaxonomy).where(
                OrganisationDatasetTaxonomy.organisation_id == organisation_id,
                OrganisationDatasetTaxonomy.grade_id == 2,
                OrganisationDatasetTaxonomy.kind == kind,
                OrganisationDatasetTaxonomy.master_entry_id.is_not(None),
                OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(parent_id),
            ))).scalars().all()
            for override in overrides:
                result[override.master_entry_id] = {"id": override.master_entry_id, "name": override.name, "kind": kind, "private": True, "override": True}
            for row in rows:
                if row.id in result and result[row.id].get("override"):
                    continue
                if row.organisation_id == organisation_id:
                    result[row.id]["private"] = True
        return sorted(result.values(), key=lambda item: item["name"].casefold())

    # Source names in the master dataset are stored on Grade 2 factor rows;
    # private names and overrides are held in the organisation catalog.
    q = select(distinct(BackgroundGradeMetric.emissions_source)).where(
        BackgroundGradeMetric.grade_id == 2,
        BackgroundGradeMetric.is_active.is_(True),
        BackgroundGradeMetric.emissions_source.is_not(None),
        BackgroundGradeMetric.emissions_subcategory_id == parent_id,
    )
    q = q.join(DatasetRevision, DatasetRevision.id == BackgroundGradeMetric.dataset_revision_id, isouter=True).where(
        (DatasetRevision.scope_type == "DEFAULT") | (BackgroundGradeMetric.dataset_revision_id.is_(None))
    )
    master_names = list((await db.execute(q.order_by(BackgroundGradeMetric.emissions_source))).scalars().all())
    result = {_source_identity(name): {"id": _source_identity(name), "name": name, "kind": kind, "private": False} for name in master_names if name}
    if organisation_id:
        local = (await db.execute(select(OrganisationDatasetTaxonomy).where(
            OrganisationDatasetTaxonomy.organisation_id == organisation_id,
            OrganisationDatasetTaxonomy.grade_id == 2,
            OrganisationDatasetTaxonomy.kind == "source",
            OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(parent_id),
        ))).scalars().all()
        for entry in local:
            if entry.master_name:
                result[_source_identity(entry.master_name)] = {"id": _source_identity(entry.master_name), "name": entry.name, "kind": kind, "private": True, "override": True}
            else:
                result[entry.id] = {"id": entry.id, "name": entry.name, "kind": kind, "private": True}
    return sorted(result.values(), key=lambda item: item["name"].casefold())


@router.post("/entries", status_code=status.HTTP_201_CREATED)
async def create_taxonomy_entry(
    payload: TaxonomyEntryIn,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    revision, organisation_id = await _scope(db, principal, payload.dataset_revision_id, write=True)
    if (revision.scope_type or "").upper() == "PROJECT":
        # Project editors can select org terms but may not mutate the shared catalog.
        roles = await get_org_scoped_role_names(db, principal.user_id, organisation_id)
        if ORG_ADMIN not in set(roles or ()):
            raise HTTPException(status_code=403, detail="Project users cannot change organisation taxonomy")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name cannot be blank")
    if payload.kind in {"category", "subcategory"}:
        parent_id = payload.parent_id if payload.kind == "subcategory" else None
        if payload.kind == "subcategory":
            parent = (await db.execute(select(EmissionsCategoryRecord).where(
                EmissionsCategoryRecord.id == parent_id,
                EmissionsCategoryRecord.is_active.is_(True),
                (EmissionsCategoryRecord.organisation_id.is_(None) | (EmissionsCategoryRecord.organisation_id == organisation_id)),
            ))).scalar_one_or_none()
            if not parent or parent.parent_category_id is not None:
                raise HTTPException(status_code=422, detail="Choose an available top-level category")
        if payload.master_entry_id:
            master = (await db.execute(select(EmissionsCategoryRecord).where(
                EmissionsCategoryRecord.id == payload.master_entry_id,
                EmissionsCategoryRecord.organisation_id.is_(None),
                EmissionsCategoryRecord.is_active.is_(True),
            ))).scalar_one_or_none()
            if not master:
                raise HTTPException(status_code=404, detail="Master taxonomy entry not found")
            parent_id = master.parent_category_id
            entry = OrganisationDatasetTaxonomy(
                organisation_id=organisation_id, grade_id=2, kind=payload.kind,
                name=name, parent_id=parent_id, master_entry_id=master.id,
            )
        else:
            category = EmissionsCategoryRecord(
                name=name, code=None, scope=None, parent_category_id=parent_id,
                organisation_id=organisation_id, is_active=True,
            )
            db.add(category)
            await db.flush()
            entry = OrganisationDatasetTaxonomy(
                id=category.id, organisation_id=organisation_id, grade_id=2,
                kind=payload.kind, name=name, parent_id=parent_id,
            )
    else:
        if not payload.parent_id:
            raise HTTPException(status_code=422, detail="A subcategory is required for a source")
        if payload.master_entry_id:
            master_name = (await db.execute(select(distinct(BackgroundGradeMetric.emissions_source)).select_from(BackgroundGradeMetric).outerjoin(
                DatasetRevision, DatasetRevision.id == BackgroundGradeMetric.dataset_revision_id,
            ).where(
                BackgroundGradeMetric.grade_id == 2,
                BackgroundGradeMetric.is_active.is_(True),
                BackgroundGradeMetric.emissions_subcategory_id == payload.parent_id,
                or_(DatasetRevision.scope_type == "DEFAULT", BackgroundGradeMetric.dataset_revision_id.is_(None)),
            ))).scalars().all()
            expected = next((item for item in master_name if item and _source_identity(item) == payload.master_entry_id), None)
            if not expected:
                raise HTTPException(status_code=404, detail="Master source not found")
            entry = OrganisationDatasetTaxonomy(
                organisation_id=organisation_id, grade_id=2, kind="source", name=name,
                parent_id=payload.parent_id, master_entry_id=payload.master_entry_id, master_name=expected,
            )
        else:
            entry = OrganisationDatasetTaxonomy(
                organisation_id=organisation_id, grade_id=2, kind="source", name=name,
                parent_id=payload.parent_id,
            )
    db.add(entry)
    await db.flush()
    await write_audit_event(
        db, entity_type="organisation_dataset_taxonomy", entity_id=entry.id,
        action="CREATE", performed_by=principal.user_id,
        entity_name=name, field_name=payload.kind,
        new_value=name, metadata={"organisation_id": str(organisation_id), "grade_id": 2, "master_entry_id": str(payload.master_entry_id) if payload.master_entry_id else None},
    )
    await db.commit()
    return {"id": payload.master_entry_id or entry.id, "name": name, "kind": payload.kind, "private": True}


@router.patch("/entries/{entry_id}")
async def rename_taxonomy_entry(
    entry_id: UUID,
    payload: TaxonomyEntryIn,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    _, organisation_id = await _scope(db, principal, payload.dataset_revision_id, write=True)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name cannot be blank")
    entry_query = select(OrganisationDatasetTaxonomy).where(
        OrganisationDatasetTaxonomy.organisation_id == organisation_id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        (OrganisationDatasetTaxonomy.id == entry_id) | (OrganisationDatasetTaxonomy.master_entry_id == entry_id),
    )
    if payload.kind == "source":
        entry_query = entry_query.where(OrganisationDatasetTaxonomy.parent_id == payload.parent_id)
    entry = (await db.execute(entry_query)).scalar_one_or_none()
    if entry:
        old_name = entry.name
        entry.name = name
        if entry.kind in {"category", "subcategory"} and entry.master_entry_id is None:
            category = (await db.execute(select(EmissionsCategoryRecord).where(EmissionsCategoryRecord.id == entry.id))).scalar_one_or_none()
            if category:
                category.name = name
    else:
        # A master label can be renamed only by creating an org-local override.
        master = (await db.execute(select(EmissionsCategoryRecord).where(
            EmissionsCategoryRecord.id == entry_id,
            EmissionsCategoryRecord.organisation_id.is_(None),
            EmissionsCategoryRecord.is_active.is_(True),
        ))).scalar_one_or_none()
        if master:
            kind = "category" if master.parent_category_id is None else "subcategory"
            parent_id = master.parent_category_id
            entry = OrganisationDatasetTaxonomy(
                organisation_id=organisation_id, grade_id=2, kind=kind,
                name=name, parent_id=parent_id, master_entry_id=master.id,
            )
            old_name = master.name
            db.add(entry)
        else:
            # Grade 2 source names are strings in BGM rows, so use a stable
            # UUIDv5 derived from the master string as their master identity.
            source_names = (await db.execute(select(distinct(BackgroundGradeMetric.emissions_source)).select_from(BackgroundGradeMetric).outerjoin(
                DatasetRevision, DatasetRevision.id == BackgroundGradeMetric.dataset_revision_id,
            ).where(
                BackgroundGradeMetric.grade_id == 2,
                BackgroundGradeMetric.is_active.is_(True),
                BackgroundGradeMetric.emissions_source.is_not(None),
                BackgroundGradeMetric.emissions_subcategory_id == payload.parent_id,
                or_(DatasetRevision.scope_type == "DEFAULT", BackgroundGradeMetric.dataset_revision_id.is_(None)),
            ))).scalars().all()
            master_source = next((value for value in source_names if value and _source_identity(value) == entry_id), None)
            if not master_source:
                raise HTTPException(status_code=404, detail="Organisation taxonomy entry not found")
            entry = OrganisationDatasetTaxonomy(
                organisation_id=organisation_id, grade_id=2, kind="source", name=name,
                parent_id=payload.parent_id, master_entry_id=entry_id, master_name=master_source,
            )
            old_name = master_source
            db.add(entry)
    await db.flush()
    await write_audit_event(
        db, entity_type="organisation_dataset_taxonomy", entity_id=entry.id,
        action="RENAME", performed_by=principal.user_id, entity_name=name,
        field_name=entry.kind, old_value=old_name, new_value=name,
        metadata={"organisation_id": str(organisation_id), "grade_id": 2, "master_entry_id": str(entry.master_entry_id) if entry.master_entry_id else None},
    )
    await db.commit()
    return {"id": entry.master_entry_id or entry.id, "name": name, "kind": entry.kind, "private": True}
