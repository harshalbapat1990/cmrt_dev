from typing import List, Optional
from uuid import UUID
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from core.session import get_session
from core.security import get_current_principal, Principal
from core.dataset_authorization import assert_revision_edit_permission
from schemas.background_grade_metrics import (
    BackgroundGradeMetricCreate,
    BackgroundGradeMetricOut,
    BackgroundGradeMetricUpdate,
)
from crud.background_grade_metrics import (
    create_background_grade_metric,
    get_background_grade_metric,
    get_background_grade_metric_orm,
    list_background_grade_metrics,
    supersede_background_grade_metric,
    delete_background_grade_metric,
)
from models.background_grade_metrics import BackgroundGradeMetric
from models.dataset_revisions import DatasetRevision
from models.emissions_categories_new import EmissionsCategoryRecord
from models.jurisdictions import Jurisdiction
from models.metric_types import MetricType
from models.units import Unit
from models.benchmark_mastertypes import BenchmarkMastertype
from models.benchmark_typecasts import BenchmarkTypecast
from models.project import Project
from models.organisation_dataset_taxonomy import OrganisationDatasetTaxonomy

from core.dataset_authorization import protect_dataset_reads

router = APIRouter(prefix="/api/background-grade-metrics", tags=["background-grade-metrics"])


class Grade2BenchmarkDelete(BaseModel):
    dataset_revision_id: UUID
    metric_ids: List[UUID] = Field(min_length=1, max_length=4)


class BackgroundGradeMetricBulkUpload(BaseModel):
    dataset_revision_id: UUID
    grade_id: int = Field(ge=1, le=4)
    rows: List[dict] = Field(min_length=1, max_length=5000)


_UPLOAD_METRICS = {
    1: {"low": ("Low", None), "mid": ("Mid", None), "high": ("High", None)},
    2: {
        "carbon_storage": (None, "carbon_storage"), "a1_a3": (None, "emission_intensity_a1_a3"),
        "a4": (None, "emission_intensity_a4"), "a5": (None, "emission_intensity_a5"),
    },
    3: {
        "carbon_storage": (None, "carbon_storage"), "scope1": (None, "emission_factor_scope1"),
        "scope2": (None, "emission_factor_scope2"), "scope3": (None, "emission_factor_scope3"),
    },
    4: {
        "carbon_storage": (None, "carbon_storage"), "scope1": (None, "emission_factor_scope1"),
        "scope2": (None, "emission_factor_scope2"), "scope3": (None, "emission_factor_scope3"),
    },
}
_UPLOAD_ID_FIELDS = {
    1: {"low": "_low_id", "mid": "_mid_id", "high": "_high_id"},
    2: {"carbon_storage": "_cs_id", "a1_a3": "_a1a3_id", "a4": "_a4_id", "a5": "_a5_id"},
    3: {"carbon_storage": "_cs_id", "scope1": "_s1_id", "scope2": "_s2_id", "scope3": "_s3_id"},
    4: {"carbon_storage": "_cs_id", "scope1": "_s1_id", "scope2": "_s2_id", "scope3": "_s3_id"},
}


async def _revision_organisation_id(db: AsyncSession, revision_id: UUID):
    revision = (await db.execute(select(DatasetRevision).where(DatasetRevision.id == revision_id))).scalar_one_or_none()
    if not revision:
        return None
    if revision.scope_type == "ORG":
        return revision.scope_id
    if revision.scope_type == "PROJECT" and revision.scope_id:
        return (await db.execute(select(Project.proponent_org_id).where(Project.id == revision.scope_id))).scalar_one_or_none()
    return None


async def _validate_category_scope(db: AsyncSession, revision_id: UUID, grade_id: int, category_id, subcategory_id):
    allowed_org_id = await _revision_organisation_id(db, revision_id)
    category_id = UUID(str(category_id)) if category_id else None
    subcategory_id = UUID(str(subcategory_id)) if subcategory_id else None
    for category_id_to_check in (category_id, subcategory_id):
        if category_id_to_check is None:
            continue
        item = (await db.execute(select(EmissionsCategoryRecord).where(EmissionsCategoryRecord.id == category_id_to_check))).scalar_one_or_none()
        if not item or (item.organisation_id is not None and (grade_id != 2 or item.organisation_id != allowed_org_id)):
            raise HTTPException(status_code=422, detail="Category is not available to this dataset revision")
    if category_id and subcategory_id:
        parent_id = (await db.execute(select(EmissionsCategoryRecord.parent_category_id).where(EmissionsCategoryRecord.id == subcategory_id))).scalar_one_or_none()
        if parent_id != category_id:
            raise HTTPException(status_code=422, detail="Subcategory does not belong to the selected category")


async def _resolve_taxonomy_category_name(db, organisation_id, kind, name, parent_id=None):
    """Resolve a displayed Grade 2 name, including a private master-name override."""
    normalized = str(name or "").strip()
    if not normalized:
        return None
    query = select(EmissionsCategoryRecord.id).where(
        EmissionsCategoryRecord.is_active.is_(True),
        func.lower(func.btrim(EmissionsCategoryRecord.name)) == normalized.casefold(),
        EmissionsCategoryRecord.parent_category_id.is_(None) if kind == "category" else EmissionsCategoryRecord.parent_category_id == parent_id,
        or_(EmissionsCategoryRecord.organisation_id.is_(None), EmissionsCategoryRecord.organisation_id == organisation_id),
    )
    ids = set((await db.execute(query)).scalars().all())
    if organisation_id:
        overrides = await db.execute(select(OrganisationDatasetTaxonomy.master_entry_id).where(
            OrganisationDatasetTaxonomy.organisation_id == organisation_id,
            OrganisationDatasetTaxonomy.grade_id == 2,
            OrganisationDatasetTaxonomy.kind == kind,
            func.lower(func.btrim(OrganisationDatasetTaxonomy.name)) == normalized.casefold(),
            OrganisationDatasetTaxonomy.master_entry_id.is_not(None),
            OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(parent_id),
        ))
        ids.update(value for value in overrides.scalars().all() if value)
    if len(ids) != 1:
        raise HTTPException(status_code=422, detail=f"{kind.title()} name is missing or ambiguous")
    return next(iter(ids))


async def _canonical_grade2_source(db, organisation_id, subcategory_id, displayed_name):
    source_name = str(displayed_name or "").strip()
    if not source_name or not organisation_id:
        return source_name or None
    matches = (await db.execute(select(OrganisationDatasetTaxonomy.master_name).where(
        OrganisationDatasetTaxonomy.organisation_id == organisation_id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == "source",
        OrganisationDatasetTaxonomy.parent_id == subcategory_id,
        func.lower(func.btrim(OrganisationDatasetTaxonomy.name)) == source_name.casefold(),
        OrganisationDatasetTaxonomy.master_name.is_not(None),
    ))).scalars().all()
    if len(set(matches)) > 1:
        raise HTTPException(status_code=422, detail="Source name is ambiguous in this organisation taxonomy")
    return matches[0] if matches else source_name


def _upload_decimal(value, row_number: int, field: str):
    if value is None or str(value).strip() == "":
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise HTTPException(status_code=422, detail=f"Row {row_number}: {field} must be numeric")
    if not number.is_finite():
        raise HTTPException(status_code=422, detail=f"Row {row_number}: {field} must be finite")
    return number


def _upload_uuid(value, row_number: int, field: str):
    if value is None or str(value).strip() == "":
        return None
    try:
        return UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=422, detail=f"Row {row_number}: {field} must be a valid ID")


@router.post("/bulk-upsert")
async def bulk_upsert_background_grade_metrics(
    payload: BackgroundGradeMetricBulkUpload,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    """Validate a pivoted Grade 1–4 upload completely, then apply atomically."""
    await assert_revision_edit_permission(
        db=db, principal=principal, dataset_revision_id=payload.dataset_revision_id,
        dataset_type="background_grade_metrics",
    )
    revision = (await db.execute(select(DatasetRevision).where(DatasetRevision.id == payload.dataset_revision_id))).scalar_one()
    organisation_id = revision.scope_id if revision.scope_type == "ORG" else None
    if revision.scope_type == "PROJECT" and revision.scope_id:
        organisation_id = (await db.execute(select(Project.proponent_org_id).where(Project.id == revision.scope_id))).scalar_one_or_none()

    metric_codes = {name for _, name in _UPLOAD_METRICS[payload.grade_id].values() if name}
    metric_result = await db.execute(select(MetricType).where(MetricType.code.in_(metric_codes)))
    metric_by_code = {item.code: item for item in metric_result.scalars().all()}
    if set(metric_by_code) != metric_codes:
        raise HTTPException(status_code=500, detail="Metric type configuration is incomplete for this grade")

    operations = []
    seen = set()
    mentioned_ids = []
    for row_index, raw in enumerate(payload.rows, start=2):
        row = dict(raw)
        if row.get("_dataset_revision_id") and str(row["_dataset_revision_id"]) != str(payload.dataset_revision_id):
            raise HTTPException(status_code=422, detail=f"Row {row_index}: row belongs to a different dataset revision")
        if row.get("_grade_id") not in (None, "", payload.grade_id, str(payload.grade_id)):
            raise HTTPException(status_code=422, detail=f"Row {row_index}: row grade does not match the selected grade")

        def resolve_named(model, field, display_value, *, org_filter=False):
            if not display_value:
                return None
            stmt = select(model.id).where(func.lower(func.btrim(getattr(model, field))) == str(display_value).strip().casefold())
            if org_filter and hasattr(model, "organisation_id"):
                stmt = stmt.where(or_(model.organisation_id.is_(None), model.organisation_id == organisation_id))
            return stmt

        async def resolve_id(model, field, display_value, label, *, org_filter=False):
            stmt = resolve_named(model, field, display_value, org_filter=org_filter)
            if stmt is None:
                return None
            ids = (await db.execute(stmt)).scalars().all()
            if len(ids) != 1:
                raise HTTPException(status_code=422, detail=f"Row {row_index}: {label} is missing or ambiguous")
            return ids[0]

        jurisdiction_id = _upload_uuid(row.get("_jurisdiction_id"), row_index, "jurisdiction ID") or await resolve_id(Jurisdiction, "name", row.get("jurisdiction"), "Jurisdiction")
        unit_id = _upload_uuid(row.get("_unit_id"), row_index, "unit ID") or await resolve_id(Unit, "code", row.get("unit"), "Unit")
        category_id = _upload_uuid(row.get("_cat_id"), row_index, "category ID")
        subcategory_id = _upload_uuid(row.get("_subcat_id"), row_index, "subcategory ID")
        if payload.grade_id in (2, 3, 4):
            if not category_id:
                category_id = await _resolve_taxonomy_category_name(
                    db, organisation_id if payload.grade_id == 2 else None,
                    "category", row.get("emissions_category"),
                )
            if not subcategory_id:
                subcategory_id = await _resolve_taxonomy_category_name(
                    db, organisation_id if payload.grade_id == 2 else None,
                    "subcategory", row.get("emissions_subcategory"), category_id,
                )
            try:
                await _validate_category_scope(db, payload.dataset_revision_id, payload.grade_id, category_id, subcategory_id)
            except HTTPException as exc:
                raise HTTPException(status_code=422, detail=f"Row {row_index}: {exc.detail}")
        mastertype_id = _upload_uuid(row.get("_mastertype_id"), row_index, "mastertype ID")
        typecast_id = _upload_uuid(row.get("_typecast_id"), row_index, "typecast ID")
        row_metric_type = None
        if payload.grade_id == 1:
            mastertype_id = mastertype_id or await resolve_id(BenchmarkMastertype, "name", row.get("mastertype"), "Mastertype")
            if typecast_id:
                cast = (await db.execute(select(BenchmarkTypecast).where(BenchmarkTypecast.id == typecast_id))).scalar_one_or_none()
                if not cast or cast.mastertype_id != mastertype_id:
                    raise HTTPException(status_code=422, detail=f"Row {row_index}: typecast does not belong to mastertype")
            else:
                typecast_id = await resolve_id(BenchmarkTypecast, "name", row.get("typecast"), "Typecast")
            metric_type_id = _upload_uuid(row.get("_metric_type_id"), row_index, "metric type ID")
            if metric_type_id:
                try:
                    row_metric_type = (await db.execute(select(MetricType).where(MetricType.id == metric_type_id))).scalar_one_or_none()
                except (ValueError, TypeError):
                    row_metric_type = None
            else:
                metric_name = str(row.get("metric") or "").strip()
                found_metrics = (await db.execute(select(MetricType).where(
                    (MetricType.name.ilike(metric_name)) | (MetricType.code.ilike(metric_name)),
                ))).scalars().all()
                row_metric_type = found_metrics[0] if len(found_metrics) == 1 else None
            if not row_metric_type:
                raise HTTPException(status_code=422, detail=f"Row {row_index}: metric is missing or ambiguous")
            metric_by_code[row_metric_type.code] = row_metric_type

        identity = {
            "dataset_revision_id": payload.dataset_revision_id,
            "grade_id": payload.grade_id,
            "jurisdiction_id": jurisdiction_id,
            "unit_id": unit_id,
            "emissions_category_id": category_id,
            "emissions_subcategory_id": subcategory_id,
            "emissions_source": str(row.get("emissions_source") or "").strip() or None,
            "mastertype_id": mastertype_id,
            "typecast_id": typecast_id,
        }
        if payload.grade_id == 1 and not (identity["mastertype_id"] and identity["typecast_id"] and identity["unit_id"]):
            raise HTTPException(status_code=422, detail=f"Row {row_index}: mastertype, typecast, and unit are required")
        if payload.grade_id != 1 and not (identity["emissions_category_id"] and identity["emissions_subcategory_id"] and identity["emissions_source"] and identity["unit_id"]):
            raise HTTPException(status_code=422, detail=f"Row {row_index}: category, subcategory, source, and unit are required")
        if payload.grade_id == 2:
            identity["emissions_source"] = await _canonical_grade2_source(
                db, organisation_id, identity["emissions_subcategory_id"], identity["emissions_source"],
            )

        for value_key, (band, metric_code) in _UPLOAD_METRICS[payload.grade_id].items():
            id_field = _UPLOAD_ID_FIELDS[payload.grade_id][value_key]
            row_id = str(row.get(id_field) or "").strip()
            value = _upload_decimal(row.get(value_key), row_index, value_key)
            if not row_id and value is None:
                continue
            code = row_metric_type.code if row_metric_type else metric_code
            if not code or code not in metric_by_code:
                raise HTTPException(status_code=422, detail=f"Row {row_index}: unsupported metric type")
            metric_type = metric_by_code[code]
            existing = None
            if row_id:
                try:
                    existing_id = UUID(row_id)
                except ValueError:
                    raise HTTPException(status_code=422, detail=f"Row {row_index}: invalid record ID")
                existing = (await db.execute(select(BackgroundGradeMetric).where(BackgroundGradeMetric.id == existing_id))).scalar_one_or_none()
                if not existing or not existing.is_active or existing.dataset_revision_id != payload.dataset_revision_id or existing.grade_id != payload.grade_id:
                    raise HTTPException(status_code=422, detail=f"Row {row_index}: ID is not an active record in the selected revision and grade")
                if existing.metric_type_id != metric_type.id:
                    raise HTTPException(status_code=422, detail=f"Row {row_index}: ID does not match the metric column")
                if existing.band_code != band:
                    raise HTTPException(status_code=422, detail=f"Row {row_index}: ID does not match the sensitivity band")
                for field, expected in identity.items():
                    if field in {"dataset_revision_id", "grade_id"}:
                        continue
                    if getattr(existing, field) != expected:
                        raise HTTPException(status_code=422, detail=f"Row {row_index}: ID does not match the uploaded benchmark identity")
                mentioned_ids.append(existing.id)
            natural = tuple(identity.get(field) for field in ("dataset_revision_id", "grade_id", "jurisdiction_id", "mastertype_id", "typecast_id", "emissions_category_id", "emissions_subcategory_id", "emissions_source", "unit_id", "band_code")) + (band, metric_type.id)
            if natural in seen:
                raise HTTPException(status_code=422, detail=f"Row {row_index}: duplicate benchmark metric in upload")
            seen.add(natural)
            if not existing:
                duplicate_query = select(BackgroundGradeMetric.id).where(
                    BackgroundGradeMetric.dataset_revision_id == payload.dataset_revision_id,
                    BackgroundGradeMetric.grade_id == payload.grade_id,
                    BackgroundGradeMetric.metric_type_id == metric_type.id,
                    BackgroundGradeMetric.is_active.is_(True),
                )
                duplicate_query = duplicate_query.where(
                    BackgroundGradeMetric.band_code.is_(None) if band is None else BackgroundGradeMetric.band_code == band
                )
                for field, expected in identity.items():
                    if field in {"dataset_revision_id", "grade_id"}:
                        continue
                    duplicate_query = duplicate_query.where(
                        getattr(BackgroundGradeMetric, field).is_(None) if expected is None else getattr(BackgroundGradeMetric, field) == expected
                    )
                if (await db.execute(duplicate_query.limit(1))).scalar_one_or_none():
                    raise HTTPException(status_code=409, detail=f"Row {row_index}: matching metric already exists; include its exported ID to update it")
            operations.append((row_index, existing, identity, metric_type, band, value, _upload_decimal(row.get("quantity"), row_index, "Qty") if payload.grade_id == 2 else None, str(row.get("source") or "").strip() or None))

    # No writes occur until every row and every supplied ID has passed validation.
    for _row_index, existing, identity, metric_type, band, value, quantity, source in operations:
        data = {
            **identity,
            "metric_type_id": metric_type.id,
            "band_code": band,
            "ghg_scope_id": None,
            "value": value,
            "assumed_quantity_default": quantity,
            "source": source,
        }
        if existing:
            await supersede_background_grade_metric(db, existing, data)
        else:
            db.add(BackgroundGradeMetric(**data))
    await db.commit()
    return {"created_or_updated": len(operations), "revision_id": str(payload.dataset_revision_id)}


@router.post("", response_model=BackgroundGradeMetricOut, status_code=status.HTTP_201_CREATED)
async def create_new_background_grade_metric(
    payload: BackgroundGradeMetricCreate,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    await assert_revision_edit_permission(
        db=db,
        principal=principal,
        dataset_revision_id=payload.dataset_revision_id,
        dataset_type="background_grade_metrics",
    )
    await _validate_category_scope(
        db, payload.dataset_revision_id, payload.grade_id,
        payload.emissions_category_id, payload.emissions_subcategory_id,
    )
    if payload.grade_id == 2 and payload.dataset_revision_id and payload.emissions_source:
        organisation_id = await _revision_organisation_id(db, payload.dataset_revision_id)
        canonical_source = await _canonical_grade2_source(
            db, organisation_id, payload.emissions_subcategory_id, payload.emissions_source,
        )
        payload = payload.model_copy(update={"emissions_source": canonical_source})
    obj = await create_background_grade_metric(db, payload)
    await db.commit()
    row = await get_background_grade_metric(db, obj.id)
    return BackgroundGradeMetricOut.model_validate(row)


@router.get("", response_model=List[BackgroundGradeMetricOut])
async def get_background_grade_metrics(
    dataset_revision_id: Optional[UUID] = Query(None),
    dataset_revision_ids: List[UUID] = Query(default=[], description="Filter by multiple dataset revision IDs (multi-value)"),
    grade_id: Optional[int] = Query(None),
    jurisdiction_name: Optional[str] = Query(None, description="Filter by single jurisdiction name (deprecated, use jurisdiction_names)"),
    jurisdiction_names: List[str] = Query(default=[], description="Filter by jurisdiction names (multi-value)"),
    mastertype_id: Optional[UUID] = Query(None, description="Filter by mastertype ID"),
    typecast_id: Optional[UUID] = Query(None, description="Filter by typecast ID"),
    band_code: Optional[str] = Query(None, description="Filter by sensitivity band code (e.g. Mid, High)"),
    emissions_category_id: Optional[UUID] = Query(None, description="Filter by emissions category UUID"),
    emissions_subcategory_id: Optional[UUID] = Query(None, description="Filter by emissions subcategory UUID"),
    emissions_category: List[str] = Query(default=[], description="Filter by emissions category name"),
    emissions_subcategory: List[str] = Query(default=[], description="Filter by emissions sub-category name"),
    emissions_source: Optional[str] = Query(None, description="Text search for emissions source"),
    lifecycle_module_code: Optional[str] = Query(None),
    unit_codes: List[str] = Query(default=[], description="Filter by unit code"),
    metric_type_codes: List[str] = Query(default=[], description="Filter by metric type code"),
    skip: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=20000),
    db: AsyncSession = Depends(get_session),
):
    rows = await list_background_grade_metrics(
        db,
        dataset_revision_id=dataset_revision_id,
        dataset_revision_ids=dataset_revision_ids,
        grade_id=grade_id,
        jurisdiction_name=jurisdiction_name,
        jurisdiction_names=jurisdiction_names,
        mastertype_id=mastertype_id,
        typecast_id=typecast_id,
        band_code=band_code,
        emissions_category_id=emissions_category_id,
        emissions_subcategory_id=emissions_subcategory_id,
        emissions_categories=emissions_category,
        emissions_subcategories=emissions_subcategory,
        emissions_source=emissions_source,
        lifecycle_module_code=lifecycle_module_code,
        unit_codes=unit_codes,
        metric_type_codes=metric_type_codes,
        skip=skip,
        limit=limit,
    )
    return [BackgroundGradeMetricOut.model_validate(r) for r in rows]


@router.get("/{metric_id}", response_model=BackgroundGradeMetricOut)
async def get_background_grade_metric_by_id(metric_id: UUID, db: AsyncSession = Depends(get_session)):
    row = await get_background_grade_metric(db, metric_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Background grade metric not found")
    return BackgroundGradeMetricOut.model_validate(row)


@router.patch("/{metric_id}", response_model=BackgroundGradeMetricOut)
async def patch_background_grade_metric(
    metric_id: UUID,
    payload: BackgroundGradeMetricUpdate,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    obj = await get_background_grade_metric_orm(db, metric_id)
    if not obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Background grade metric not found")
    await assert_revision_edit_permission(
        db=db,
        principal=principal,
        dataset_revision_id=obj.dataset_revision_id,
        dataset_type="background_grade_metrics",
    )
    new_obj = await supersede_background_grade_metric(db, obj, payload.model_dump(exclude_unset=True))
    await db.commit()
    row = await get_background_grade_metric(db, new_obj.id)
    return BackgroundGradeMetricOut.model_validate(row)


@router.delete("/{metric_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_background_grade_metric(
    metric_id: UUID,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    obj = await get_background_grade_metric_orm(db, metric_id)
    if not obj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Background grade metric not found")
    await assert_revision_edit_permission(
        db=db,
        principal=principal,
        dataset_revision_id=obj.dataset_revision_id,
        dataset_type="background_grade_metrics",
    )
    ok = await delete_background_grade_metric(db, obj.id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Background grade metric not found")
    await db.commit()
    return None


@router.post("/delete-grade2-benchmark", status_code=status.HTTP_200_OK)
async def delete_grade2_benchmark(
    payload: Grade2BenchmarkDelete,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    """Deactivate all active metric rows for one displayed Grade 2 benchmark."""
    await assert_revision_edit_permission(
        db=db,
        principal=principal,
        dataset_revision_id=payload.dataset_revision_id,
        dataset_type="background_grade_metrics",
    )
    if len(set(payload.metric_ids)) != len(payload.metric_ids):
        raise HTTPException(status_code=422, detail="Duplicate metric IDs were supplied")

    selected = (await db.execute(select(BackgroundGradeMetric).where(
        BackgroundGradeMetric.id.in_(payload.metric_ids),
    ))).scalars().all()
    if len(selected) != len(payload.metric_ids):
        raise HTTPException(status_code=404, detail="One or more benchmark metric rows were not found")
    first = selected[0]
    if first.grade_id != 2 or first.dataset_revision_id != payload.dataset_revision_id:
        raise HTTPException(status_code=409, detail="The selected rows do not belong to Grade 2 in this revision")
    identity_fields = (
        "jurisdiction_id", "emissions_category_id", "emissions_subcategory_id",
        "emissions_source", "unit_id", "source",
    )
    for row in selected:
        if not row.is_active or row.grade_id != 2 or row.dataset_revision_id != payload.dataset_revision_id:
            raise HTTPException(status_code=409, detail="All selected rows must be active Grade 2 rows in the selected revision")
        if any(getattr(row, field) != getattr(first, field) for field in identity_fields):
            raise HTTPException(status_code=409, detail="Selected rows do not share one complete benchmark identity")

    matching = (await db.execute(select(BackgroundGradeMetric).where(
        BackgroundGradeMetric.dataset_revision_id == payload.dataset_revision_id,
        BackgroundGradeMetric.grade_id == 2,
        BackgroundGradeMetric.is_active.is_(True),
        *(getattr(BackgroundGradeMetric, field).is_(None) if getattr(first, field) is None else getattr(BackgroundGradeMetric, field) == getattr(first, field) for field in identity_fields),
    ))).scalars().all()
    if {row.id for row in matching} != set(payload.metric_ids):
        raise HTTPException(
            status_code=409,
            detail="The benchmark identity is incomplete or ambiguous; refresh the table before deleting it",
        )
    for row in matching:
        row.is_active = False
    await db.commit()
    return {"deactivated_count": len(matching), "dataset_revision_id": str(payload.dataset_revision_id)}

protect_dataset_reads(router)
