from __future__ import annotations

from typing import Literal, Optional
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, distinct, or_, func
from sqlalchemy.ext.asyncio import AsyncSession

from core.dataset_authorization import get_dataset_revision, assert_revision_view_permission, assert_revision_edit_permission
from core.security import Principal, get_current_principal
from core.session import get_session
from crud.audit_logs import write_audit_event
from models.background_grade_metrics import BackgroundGradeMetric
from models.dataset_revisions import DatasetRevision
from models.emissions_categories_new import EmissionsCategoryRecord
from models.organisation_dataset_taxonomy import OrganisationDatasetTaxonomy
from models.project import Project

router = APIRouter(prefix="/api/dataset-taxonomy", tags=["dataset-taxonomy"])
Kind = Literal["category", "subcategory", "source"]


class TaxonomyEntryIn(BaseModel):
    dataset_revision_id: UUID
    kind: Kind
    name: str = Field(min_length=1, max_length=255)
    parent_id: Optional[UUID] = None
    entry_id: Optional[UUID] = None
    master_entry_id: Optional[UUID] = None


async def _scope(db: AsyncSession, principal: Principal, revision_id: UUID, *, write: bool = False):
    revision = await get_dataset_revision(db, revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Dataset revision not found")
    if write:
        await assert_revision_edit_permission(db, principal, revision_id, "background_grade_metrics")
    else:
        await assert_revision_view_permission(db, principal, revision)
    scope_type = (revision.scope_type or "DEFAULT").upper()
    organisation_id = revision.scope_id if scope_type == "ORG" else None
    if scope_type == "PROJECT" and revision.scope_id:
        organisation_id = (await db.execute(select(Project.proponent_org_id).where(Project.id == revision.scope_id))).scalar_one_or_none()
    return revision, organisation_id


def _source_identity(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, "cmrt-grade2-source:" + name.strip().casefold())


async def _master_source_names(db: AsyncSession, parent_id: UUID) -> list[str]:
    return list((await db.execute(
        select(distinct(BackgroundGradeMetric.emissions_source))
        .join(DatasetRevision, DatasetRevision.id == BackgroundGradeMetric.dataset_revision_id, isouter=True)
        .where(
            BackgroundGradeMetric.grade_id == 2,
            BackgroundGradeMetric.is_active.is_(True),
            BackgroundGradeMetric.emissions_source.is_not(None),
            BackgroundGradeMetric.emissions_subcategory_id == parent_id,
            or_(DatasetRevision.scope_type == "DEFAULT", BackgroundGradeMetric.dataset_revision_id.is_(None)),
        )
    )).scalars().all())


@router.get("/options")
async def list_taxonomy_options(
    dataset_revision_id: UUID,
    kind: Kind,
    parent_id: Optional[UUID] = None,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    _, _organisation_id = await _scope(db, principal, dataset_revision_id)
    if kind in {"category", "subcategory"}:
        query = select(EmissionsCategoryRecord.id, EmissionsCategoryRecord.name).where(
            EmissionsCategoryRecord.is_active.is_(True),
            EmissionsCategoryRecord.organisation_id.is_(None),
            EmissionsCategoryRecord.parent_category_id.is_(None) if kind == "category" else EmissionsCategoryRecord.parent_category_id == parent_id,
        )
        if kind == "category":
            # Master categories are shared across grades, but the Grade 2
            # editor should only offer master names represented by an active
            # Grade 2 factor in this revision. Organisation-local Grade 2
            # names are appended below, including names not yet used by a row.
            query = (
                query.join(
                    BackgroundGradeMetric,
                    BackgroundGradeMetric.emissions_category_id == EmissionsCategoryRecord.id,
                )
                .where(
                    BackgroundGradeMetric.dataset_revision_id == dataset_revision_id,
                    BackgroundGradeMetric.grade_id == 2,
                    BackgroundGradeMetric.is_active.is_(True),
                )
                .distinct()
            )
        master_rows = (await db.execute(query.order_by(EmissionsCategoryRecord.name))).all()
        overrides = (await db.execute(select(OrganisationDatasetTaxonomy).where(
            OrganisationDatasetTaxonomy.dataset_revision_id == dataset_revision_id,
            OrganisationDatasetTaxonomy.grade_id == 2,
            OrganisationDatasetTaxonomy.kind == kind,
            OrganisationDatasetTaxonomy.master_entry_id.is_not(None),
            OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(parent_id),
        ))).scalars().all()
        override_by_master = {row.master_entry_id: row.name for row in overrides}
        results = [{"id": row.id, "name": override_by_master.get(row.id, row.name), "kind": kind, "private": row.id in override_by_master} for row in master_rows]
        local_rows = (await db.execute(select(OrganisationDatasetTaxonomy).where(
            OrganisationDatasetTaxonomy.dataset_revision_id == dataset_revision_id,
            OrganisationDatasetTaxonomy.grade_id == 2,
            OrganisationDatasetTaxonomy.kind == kind,
            OrganisationDatasetTaxonomy.master_entry_id.is_(None),
            OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(parent_id),
        ))).scalars().all()
        results.extend({"id": row.entry_id or row.id, "name": row.name, "kind": kind, "private": True} for row in local_rows)
        return sorted(results, key=lambda item: item["name"].casefold())

    if not parent_id:
        return []
    master_names = await _master_source_names(db, parent_id)
    overrides = (await db.execute(select(OrganisationDatasetTaxonomy).where(
        OrganisationDatasetTaxonomy.dataset_revision_id == dataset_revision_id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == "source",
        OrganisationDatasetTaxonomy.master_entry_id.is_not(None),
        OrganisationDatasetTaxonomy.parent_id == parent_id,
    ))).scalars().all()
    override_by_id = {row.master_entry_id: row.name for row in overrides}
    results = [{"id": _source_identity(name), "name": override_by_id.get(_source_identity(name), name), "kind": kind, "private": _source_identity(name) in override_by_id} for name in master_names if name]
    local_rows = (await db.execute(select(OrganisationDatasetTaxonomy).where(
        OrganisationDatasetTaxonomy.dataset_revision_id == dataset_revision_id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == "source",
        OrganisationDatasetTaxonomy.master_entry_id.is_(None),
        OrganisationDatasetTaxonomy.parent_id == parent_id,
    ))).scalars().all()
    results.extend({"id": row.entry_id or row.id, "name": row.name, "kind": kind, "private": True} for row in local_rows)
    return sorted(results, key=lambda item: item["name"].casefold())


async def _master_category(db: AsyncSession, entry_id: UUID, kind: str, parent_id: Optional[UUID]):
    query = select(EmissionsCategoryRecord).where(
        EmissionsCategoryRecord.id == entry_id,
        EmissionsCategoryRecord.organisation_id.is_(None),
        EmissionsCategoryRecord.is_active.is_(True),
        EmissionsCategoryRecord.parent_category_id.is_(None) if kind == "category" else EmissionsCategoryRecord.parent_category_id == parent_id,
    )
    return (await db.execute(query)).scalar_one_or_none()


async def _resolve_or_create(db: AsyncSession, principal: Principal, payload: TaxonomyEntryIn):
    revision, organisation_id = await _scope(db, principal, payload.dataset_revision_id, write=True)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name cannot be blank")
    if payload.kind != "category" and not payload.parent_id:
        raise HTTPException(status_code=422, detail="Select the parent category before entering a sub-category or source")
    if payload.kind == "subcategory":
        parent = (await db.execute(select(EmissionsCategoryRecord).where(
            EmissionsCategoryRecord.id == payload.parent_id,
            EmissionsCategoryRecord.is_active.is_(True),
            EmissionsCategoryRecord.parent_category_id.is_(None),
            or_(EmissionsCategoryRecord.organisation_id.is_(None), EmissionsCategoryRecord.organisation_id == organisation_id),
        ))).scalar_one_or_none()
        if not parent:
            raise HTTPException(status_code=422, detail="Selected parent category is not available in this revision")

    if payload.entry_id:
        if not organisation_id:
            raise HTTPException(status_code=403, detail="Platform master names cannot be renamed from a default dataset")
        current = (await db.execute(select(OrganisationDatasetTaxonomy).where(
            OrganisationDatasetTaxonomy.dataset_revision_id == revision.id,
            OrganisationDatasetTaxonomy.kind == payload.kind,
            OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(payload.parent_id),
            or_(OrganisationDatasetTaxonomy.entry_id == payload.entry_id, OrganisationDatasetTaxonomy.master_entry_id == payload.entry_id),
        ))).scalars().first()
        if current:
            old_name = current.name
            current.name = name
            entry = current
        else:
            master = await _master_category(db, payload.entry_id, payload.kind, payload.parent_id) if payload.kind in {"category", "subcategory"} else None
            master_source = None
            if payload.kind == "source" and payload.parent_id:
                master_source = next((value for value in await _master_source_names(db, payload.parent_id) if value and _source_identity(value) == payload.entry_id), None)
            if not master and not master_source:
                raise HTTPException(status_code=404, detail="Existing name is not available in this revision")
            entry = OrganisationDatasetTaxonomy(
                organisation_id=organisation_id or revision.scope_id or uuid4(),
                dataset_revision_id=revision.id, grade_id=2, kind=payload.kind,
                name=name, parent_id=payload.parent_id, entry_id=payload.entry_id,
                master_entry_id=payload.entry_id, master_name=master_source,
            )
            old_name = master.name if master else master_source
            db.add(entry)
        await db.flush()
        await write_audit_event(
            db, entity_type="dataset_revision_taxonomy", entity_id=entry.id,
            action="RENAME", performed_by=principal.user_id, entity_name=name,
            field_name=payload.kind, old_value=old_name, new_value=name,
            metadata={"dataset_revision_id": str(revision.id), "grade_id": 2},
        )
        await db.commit()
        return {"id": entry.entry_id or entry.master_entry_id or entry.id, "name": name, "kind": payload.kind, "private": True}

    existing = (await db.execute(select(OrganisationDatasetTaxonomy).where(
        OrganisationDatasetTaxonomy.dataset_revision_id == revision.id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == payload.kind,
        OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(payload.parent_id),
        func.lower(func.btrim(OrganisationDatasetTaxonomy.name)) == name.casefold(),
    ))).scalars().first()
    if existing:
        return {"id": existing.entry_id or existing.master_entry_id or existing.id, "name": existing.name, "kind": payload.kind, "private": existing.master_entry_id is None}

    if payload.kind in {"category", "subcategory"}:
        master_query = select(EmissionsCategoryRecord).where(
            EmissionsCategoryRecord.is_active.is_(True),
            EmissionsCategoryRecord.organisation_id.is_(None),
            EmissionsCategoryRecord.parent_category_id.is_(None) if payload.kind == "category" else EmissionsCategoryRecord.parent_category_id == payload.parent_id,
            func.lower(func.btrim(EmissionsCategoryRecord.name)) == name.casefold(),
        )
        masters = (await db.execute(master_query)).scalars().all()
        if len(masters) > 1:
            raise HTTPException(status_code=409, detail="This name matches multiple master entries; choose an existing option")
        if masters:
            master = masters[0]
            if not organisation_id:
                return {"id": master.id, "name": master.name, "kind": payload.kind, "private": False}
            entry = OrganisationDatasetTaxonomy(
                organisation_id=organisation_id or master.organisation_id or revision.scope_id,
                dataset_revision_id=revision.id, grade_id=2, kind=payload.kind, name=name,
                parent_id=payload.parent_id, master_entry_id=master.id, entry_id=master.id,
            )
            db.add(entry)
            await db.flush()
            return {"id": master.id, "name": name, "kind": payload.kind, "private": False}
        if not organisation_id:
            raise HTTPException(status_code=403, detail="Custom Grade 2 names require an organisation or project dataset")
        category = EmissionsCategoryRecord(
            id=uuid4(), name=name, code=None, scope=None,
            parent_category_id=payload.parent_id if payload.kind == "subcategory" else None,
            organisation_id=organisation_id, is_active=True,
        )
        db.add(category)
        await db.flush()
        entry = OrganisationDatasetTaxonomy(
            organisation_id=organisation_id, dataset_revision_id=revision.id,
            grade_id=2, kind=payload.kind, name=name, parent_id=payload.parent_id,
            entry_id=category.id,
        )
    else:
        masters = [source for source in await _master_source_names(db, payload.parent_id) if source and source.strip().casefold() == name.casefold()]
        if len(masters) > 1:
            raise HTTPException(status_code=409, detail="This source matches multiple master entries")
        if masters and not organisation_id:
            return {"id": _source_identity(masters[0]), "name": masters[0], "kind": payload.kind, "private": False}
        entry = OrganisationDatasetTaxonomy(
            organisation_id=organisation_id or revision.scope_id or uuid4(),
            dataset_revision_id=revision.id, grade_id=2, kind="source", name=name,
            parent_id=payload.parent_id,
            master_entry_id=_source_identity(masters[0]) if masters else None,
            master_name=masters[0] if masters else None,
            entry_id=_source_identity(masters[0]) if masters else uuid4(),
        )
    db.add(entry)
    await db.flush()
    await write_audit_event(
        db, entity_type="dataset_revision_taxonomy", entity_id=entry.id,
        action="CREATE", performed_by=principal.user_id, entity_name=name,
        field_name=payload.kind, new_value=name,
        metadata={"dataset_revision_id": str(revision.id), "grade_id": 2},
    )
    await db.commit()
    return {"id": entry.entry_id or entry.id, "name": name, "kind": payload.kind, "private": True}


@router.post("/resolve", status_code=status.HTTP_200_OK)
async def resolve_or_create_taxonomy_entry(
    payload: TaxonomyEntryIn,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    return await _resolve_or_create(db, principal, payload)


@router.post("/entries", status_code=status.HTTP_201_CREATED)
async def create_taxonomy_entry(
    payload: TaxonomyEntryIn,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    return await _resolve_or_create(db, principal, payload)


@router.patch("/entries/{entry_id}")
async def rename_taxonomy_entry(
    entry_id: UUID,
    payload: TaxonomyEntryIn,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    revision, organisation_id = await _scope(db, principal, payload.dataset_revision_id, write=True)
    if not organisation_id:
        raise HTTPException(status_code=403, detail="Platform master names cannot be changed in a default dataset")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name cannot be blank")
    entry = (await db.execute(select(OrganisationDatasetTaxonomy).where(
        OrganisationDatasetTaxonomy.dataset_revision_id == revision.id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == payload.kind,
        or_(OrganisationDatasetTaxonomy.entry_id == entry_id, OrganisationDatasetTaxonomy.master_entry_id == entry_id),
        OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(payload.parent_id),
    ))).scalars().first()
    if entry:
        old_name = entry.name
        entry.name = name
    else:
        master = await _master_category(db, entry_id, payload.kind, payload.parent_id) if payload.kind in {"category", "subcategory"} else None
        master_source = None
        if payload.kind == "source" and payload.parent_id:
            master_source = next((value for value in await _master_source_names(db, payload.parent_id) if value and _source_identity(value) == entry_id), None)
        if not master and not master_source:
            raise HTTPException(status_code=404, detail="Name is not available in this revision")
        entry = OrganisationDatasetTaxonomy(
            organisation_id=organisation_id or revision.scope_id or uuid4(),
            dataset_revision_id=revision.id, grade_id=2, kind=payload.kind,
            name=name, parent_id=payload.parent_id, entry_id=entry_id,
            master_entry_id=entry_id, master_name=master_source,
        )
        old_name = master.name if master else master_source
        db.add(entry)
    await db.flush()
    await write_audit_event(
        db, entity_type="dataset_revision_taxonomy", entity_id=entry.id,
        action="RENAME", performed_by=principal.user_id, entity_name=name,
        field_name=entry.kind, old_value=old_name, new_value=name,
        metadata={"dataset_revision_id": str(revision.id), "grade_id": 2},
    )
    await db.commit()
    return {"id": entry.entry_id or entry.master_entry_id or entry.id, "name": name, "kind": entry.kind, "private": True}
