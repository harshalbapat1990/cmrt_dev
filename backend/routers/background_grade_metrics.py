from typing import List, Optional
from uuid import UUID
from decimal import Decimal, InvalidOperation
import unicodedata
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, or_, func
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
from uuid import uuid4

from core.dataset_authorization import protect_dataset_reads

router = APIRouter(prefix="/api/background-grade-metrics", tags=["background-grade-metrics"])


class Grade2BenchmarkDelete(BaseModel):
    dataset_revision_id: UUID
    metric_ids: List[UUID] = Field(min_length=1, max_length=4)


class BackgroundGradeMetricBulkUpload(BaseModel):
    dataset_revision_id: UUID
    grade_id: int = Field(ge=1, le=4)
    rows: List[dict] = Field(min_length=1, max_length=5000)


class BackgroundGradeMetricBulkApply(BackgroundGradeMetricBulkUpload):
    preview_token: str = Field(min_length=32, max_length=64)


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
    category_id = UUID(str(category_id)) if category_id else None
    subcategory_id = UUID(str(subcategory_id)) if subcategory_id else None
    for category_id_to_check in (category_id, subcategory_id):
        if category_id_to_check is None:
            continue
        item = (await db.execute(select(EmissionsCategoryRecord).where(EmissionsCategoryRecord.id == category_id_to_check))).scalar_one_or_none()
        if not item or (item.organisation_id is not None and grade_id != 2):
            raise HTTPException(status_code=422, detail="Category is not available to this dataset revision")
        if item.organisation_id is not None:
            taxonomy_entry = (await db.execute(select(OrganisationDatasetTaxonomy.id).where(
                OrganisationDatasetTaxonomy.dataset_revision_id == revision_id,
                OrganisationDatasetTaxonomy.grade_id == 2,
                OrganisationDatasetTaxonomy.entry_id == item.id,
            ))).scalar_one_or_none()
            if not taxonomy_entry:
                raise HTTPException(status_code=422, detail="Private category is not available to this dataset revision")
    if category_id and subcategory_id:
        parent_id = (await db.execute(select(EmissionsCategoryRecord.parent_category_id).where(EmissionsCategoryRecord.id == subcategory_id))).scalar_one_or_none()
        if parent_id != category_id:
            raise HTTPException(status_code=422, detail="Subcategory does not belong to the selected category")


async def _resolve_taxonomy_category_name(db, revision_id, kind, name, parent_id=None):
    """Resolve a Grade 2 label from the selected revision snapshot or master catalog."""
    normalized = str(name or "").strip()
    if not normalized:
        return None
    scoped = (await db.execute(select(OrganisationDatasetTaxonomy).where(
        OrganisationDatasetTaxonomy.dataset_revision_id == revision_id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == kind,
        OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(parent_id),
        func.lower(func.btrim(OrganisationDatasetTaxonomy.name)) == normalized.casefold(),
    ))).scalars().all()
    ids = {entry.entry_id or entry.master_entry_id or entry.id for entry in scoped}
    query = select(EmissionsCategoryRecord.id).where(
        EmissionsCategoryRecord.is_active.is_(True),
        EmissionsCategoryRecord.organisation_id.is_(None),
        func.lower(func.btrim(EmissionsCategoryRecord.name)) == normalized.casefold(),
        EmissionsCategoryRecord.parent_category_id.is_(None) if kind == "category" else EmissionsCategoryRecord.parent_category_id == parent_id,
    )
    ids.update((await db.execute(query)).scalars().all())
    if len(ids) != 1:
        raise HTTPException(status_code=422, detail=f"{kind.title()} name is missing or ambiguous")
    return next(iter(ids))


async def _canonical_grade2_source(db, revision_id, subcategory_id, displayed_name):
    source_name = str(displayed_name or "").strip()
    if not source_name:
        return source_name or None
    matches = (await db.execute(select(OrganisationDatasetTaxonomy.master_name).where(
        OrganisationDatasetTaxonomy.dataset_revision_id == revision_id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == "source",
        OrganisationDatasetTaxonomy.parent_id == subcategory_id,
        func.lower(func.btrim(OrganisationDatasetTaxonomy.name)) == source_name.casefold(),
        OrganisationDatasetTaxonomy.master_name.is_not(None),
    ))).scalars().all()
    if len(set(matches)) > 1:
        raise HTTPException(status_code=422, detail="Source name is ambiguous in this organisation taxonomy")
    return matches[0] if matches else source_name


async def _ensure_grade2_name(db, revision_id, organisation_id, kind, name, parent_id=None):
    """Resolve a Grade 2 name in this revision, adding a local snapshot term if new."""
    clean = str(name or "").strip()
    if not clean:
        return None
    if kind in {"category", "subcategory"}:
        scoped = (await db.execute(select(OrganisationDatasetTaxonomy).where(
            OrganisationDatasetTaxonomy.dataset_revision_id == revision_id,
            OrganisationDatasetTaxonomy.grade_id == 2,
            OrganisationDatasetTaxonomy.kind == kind,
            OrganisationDatasetTaxonomy.parent_id.is_not_distinct_from(parent_id),
            func.lower(func.btrim(OrganisationDatasetTaxonomy.name)) == clean.casefold(),
        ))).scalars().all()
        scoped_ids = {item.entry_id or item.master_entry_id or item.id for item in scoped}
        masters = (await db.execute(select(EmissionsCategoryRecord).where(
            EmissionsCategoryRecord.is_active.is_(True),
            EmissionsCategoryRecord.organisation_id.is_(None),
            EmissionsCategoryRecord.parent_category_id.is_(None) if kind == "category" else EmissionsCategoryRecord.parent_category_id == parent_id,
            func.lower(func.btrim(EmissionsCategoryRecord.name)) == clean.casefold(),
        ))).scalars().all()
        ids = scoped_ids | {item.id for item in masters}
        if len(ids) > 1:
            raise HTTPException(status_code=422, detail=f"{kind.title()} name is ambiguous in this revision")
        if ids:
            return next(iter(ids))
        if not organisation_id:
            raise HTTPException(status_code=422, detail=f"Custom {kind} names can only be added to organisation or project revisions")
        category = EmissionsCategoryRecord(
            id=uuid4(), name=clean, code=None, scope=None,
            parent_category_id=parent_id if kind == "subcategory" else None,
            organisation_id=organisation_id, is_active=True,
        )
        db.add(category)
        await db.flush()
        db.add(OrganisationDatasetTaxonomy(
            organisation_id=organisation_id, dataset_revision_id=revision_id,
            grade_id=2, kind=kind, name=clean, parent_id=parent_id, entry_id=category.id,
        ))
        return category.id

    if not parent_id:
        raise HTTPException(status_code=422, detail="A sub-category is required for a source")
    scoped = (await db.execute(select(OrganisationDatasetTaxonomy).where(
        OrganisationDatasetTaxonomy.dataset_revision_id == revision_id,
        OrganisationDatasetTaxonomy.grade_id == 2,
        OrganisationDatasetTaxonomy.kind == "source",
        OrganisationDatasetTaxonomy.parent_id == parent_id,
        func.lower(func.btrim(OrganisationDatasetTaxonomy.name)) == clean.casefold(),
    ))).scalars().first()
    if scoped:
        return scoped.master_name or clean
    master_names = (await db.execute(select(BackgroundGradeMetric.emissions_source).join(
        DatasetRevision, DatasetRevision.id == BackgroundGradeMetric.dataset_revision_id, isouter=True,
    ).where(
        BackgroundGradeMetric.grade_id == 2,
        BackgroundGradeMetric.is_active.is_(True),
        BackgroundGradeMetric.emissions_subcategory_id == parent_id,
        BackgroundGradeMetric.emissions_source.is_not(None),
        or_(DatasetRevision.scope_type == "DEFAULT", BackgroundGradeMetric.dataset_revision_id.is_(None)),
        func.lower(func.btrim(BackgroundGradeMetric.emissions_source)) == clean.casefold(),
    ))).scalars().all()
    if len(set(master_names)) > 1:
        raise HTTPException(status_code=422, detail="Source name is ambiguous in the master dataset")
    if master_names:
        return master_names[0]
    if not organisation_id:
        raise HTTPException(status_code=422, detail="Custom source names can only be added to organisation or project revisions")
    db.add(OrganisationDatasetTaxonomy(
        organisation_id=organisation_id, dataset_revision_id=revision_id,
        grade_id=2, kind="source", name=clean, parent_id=parent_id, entry_id=uuid4(),
    ))
    return clean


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


def _norm_text(value):
    text = str(value or "")
    # CSV/Excel round-trips may decode UTF-8 bytes as Latin-1 (e.g. "mÂ²"
    # or "Signals â"). Reverse that only when the bytes form valid UTF-8.
    for _ in range(2):
        try:
            repaired = text.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            break
        if repaired == text:
            break
        text = repaired
    text = text.replace("ï¿½", "�")
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _norm_unit(value):
    """Normalize known unit codes and their user-facing labels for upload review."""
    # NFKC maps m² to m2; Excel/CSV encoding can leave a stray Â before it.
    normalized = _norm_text(value).replace("\u00c2", "")
    aliases = {
        "m2/week": "m2 per week",
        "m2_per_week": "m2 per week",
        "each/week": "each per week",
        "each_per_week": "each per week",
        "each mix": "each mix",
        "each_mix": "each mix",
    }
    return aliases.get(normalized, normalized.replace("_", " "))


def _normalized_decimal(value):
    """Compare CSV/Excel numbers numerically, independent of display precision."""
    if value is None or str(value).strip() == "":
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return str(value).strip()
    return number.normalize() if number.is_finite() else str(value).strip()


def _same_factor_value(upload_value, stored_value):
    """Treat differences below the Grade 2 export precision as unchanged.

    The dataset table/export presents factor values to nine decimal places.
    Excel round-trips may therefore shorten a stored Decimal while preserving
    the value users can see and edit. Skipping these rows also preserves the
    higher-precision stored value on apply.
    """
    uploaded = _normalized_decimal(upload_value)
    stored = _normalized_decimal(stored_value)
    if isinstance(uploaded, Decimal) and isinstance(stored, Decimal):
        precision = Decimal("0.000000001")
        return uploaded.quantize(precision) == stored.quantize(precision)
    return uploaded == stored


async def _grade2_preview(db: AsyncSession, payload: BackgroundGradeMetricBulkUpload):
    if payload.grade_id != 2:
        raise HTTPException(status_code=422, detail="Grouped review is currently supported for Grade 2 uploads")
    current = await list_background_grade_metrics(
        db, dataset_revision_id=payload.dataset_revision_id, grade_id=2, limit=20000,
    )
    by_id = {str(row["id"]): row for row in current}
    groups = {"new": [], "changed": [], "unchanged": [], "ambiguous": []}
    seen_ids: set[str] = set()
    identity_fields = ("jurisdiction_name", "emissions_category", "emissions_subcategory", "emissions_source", "unit_code", "source")
    metric_columns = {"carbon_storage": "carbon_storage", "a1_a3": "a1_a3", "a4": "a4", "a5": "a5"}
    for index, raw in enumerate(payload.rows, start=2):
        row = dict(raw)
        record_ids = [str(row.get(field) or "").strip() for field in _UPLOAD_ID_FIELDS[2].values()]
        record_ids = [record_id for record_id in record_ids if record_id]
        item = {"row_number": index, "row": row, "changes": [], "label": " / ".join(str(row.get(key) or "").strip() for key in ("emissions_category", "emissions_subcategory", "emissions_source") if str(row.get(key) or "").strip()) or f"Upload row {index}"}
        if not record_ids:
            candidate = [existing for existing in current if all(
                    (_norm_unit(existing.get(field)) == _norm_unit(row.get(upload_field)))
                    if field == "unit_code" else
                    (_norm_text(existing.get(field)) == _norm_text(row.get(upload_field)))
                for field, upload_field in (
                    ("jurisdiction_name", "jurisdiction"),
                    ("emissions_category", "emissions_category"),
                    ("emissions_subcategory", "emissions_subcategory"),
                    ("emissions_source", "emissions_source"),
                    ("unit_code", "unit"),
                    ("source", "source"),
                )
            )]
            benchmark_ids = {tuple(str(existing.get(field) or "") for field in ("jurisdiction_id", "emissions_category_id", "emissions_subcategory_id", "emissions_source", "unit_id", "source")) for existing in candidate}
            if candidate:
                item["reason"] = "A matching benchmark already exists; include its exported record IDs to identify updates safely."
                item["candidate_count"] = len(benchmark_ids)
                groups["ambiguous"].append(item)
            else:
                groups["new"].append(item)
            continue
        if any(record_id in seen_ids for record_id in record_ids):
            item["reason"] = "A record ID is repeated across upload rows."
            groups["ambiguous"].append(item)
            continue
        seen_ids.update(record_ids)
        if any(record_id not in by_id for record_id in record_ids):
            item["reason"] = "One or more IDs do not identify an active Grade 2 record in this revision."
            groups["ambiguous"].append(item)
            continue
        matched = [by_id[record_id] for record_id in record_ids]
        benchmark_keys = {tuple(str(record.get(field) or "") for field in ("jurisdiction_id", "emissions_category_id", "emissions_subcategory_id", "emissions_source", "unit_id", "source")) for record in matched}
        if len(benchmark_keys) != 1:
            item["reason"] = "The supplied IDs point to more than one benchmark identity."
            groups["ambiguous"].append(item)
            continue
        changed_fields = []
        for record in matched:
            metric_code = record.get("metric_type_code")
            upload_key = next((key for key in metric_columns if metric_columns[key] == metric_code), None)
            if upload_key is None:
                continue
            proposed = row.get(upload_key)
            proposed_value = _normalized_decimal(proposed)
            current_value = _normalized_decimal(record.get("value"))
            if not _same_factor_value(proposed, record.get("value")):
                changed_fields.append(f"{upload_key}: {current_value if current_value is not None else 'blank'} → {proposed_value if proposed_value is not None else 'blank'}")
        representative = matched[0]
        for field, upload_field in (
            ("jurisdiction_name", "jurisdiction"), ("emissions_category", "emissions_category"),
            ("emissions_subcategory", "emissions_subcategory"), ("emissions_source", "emissions_source"),
            ("unit_code", "unit"), ("source", "source"),
        ):
            values_match = (
                _norm_unit(representative.get(field)) == _norm_unit(row.get(upload_field))
                if field == "unit_code"
                else _norm_text(representative.get(field)) == _norm_text(row.get(upload_field))
            )
            if not values_match:
                changed_fields.append(f"{upload_field}: {representative.get(field) or 'blank'} → {row.get(upload_field) or 'blank'}")
        # Older Grade 2 exports did not include Qty. Treat an omitted column as
        # unchanged; an included-but-empty cell remains an explicit blank value.
        if "quantity" in row and _normalized_decimal(row.get("quantity")) != _normalized_decimal(representative.get("assumed_quantity_default")):
            changed_fields.append(f"quantity: {representative.get('assumed_quantity_default') if representative.get('assumed_quantity_default') is not None else 'blank'} → {row.get('quantity') if row.get('quantity') is not None and str(row.get('quantity')).strip() else 'blank'}")
        if changed_fields:
            item["changes"] = changed_fields
            groups["changed"].append(item)
        else:
            groups["unchanged"].append(item)

    taxonomy = (await db.execute(select(
        OrganisationDatasetTaxonomy.entry_id, OrganisationDatasetTaxonomy.kind,
        OrganisationDatasetTaxonomy.name, OrganisationDatasetTaxonomy.parent_id,
        OrganisationDatasetTaxonomy.master_entry_id,
    ).where(OrganisationDatasetTaxonomy.dataset_revision_id == payload.dataset_revision_id).order_by(
        OrganisationDatasetTaxonomy.kind, OrganisationDatasetTaxonomy.name,
    ))).all()
    revision_state = json.dumps(
        [(str(row.get("id")), str(row.get("value")), str(row.get("is_active"))) for row in current]
        + [(str(entry.entry_id), entry.kind, entry.name, str(entry.parent_id), str(entry.master_entry_id)) for entry in taxonomy],
        sort_keys=True,
    )
    request_state = json.dumps({"revision": str(payload.dataset_revision_id), "grade": 2, "rows": payload.rows}, sort_keys=True, default=str)
    token = hashlib.sha256((revision_state + request_state).encode("utf-8")).hexdigest()
    return {"groups": groups, "counts": {key: len(value) for key, value in groups.items()}, "preview_token": token}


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
        if payload.grade_id == 2:
            category_id = await _ensure_grade2_name(
                db, payload.dataset_revision_id, organisation_id, "category",
                row.get("emissions_category"),
            )
            subcategory_id = await _ensure_grade2_name(
                db, payload.dataset_revision_id, organisation_id, "subcategory",
                row.get("emissions_subcategory"), category_id,
            )
            grade2_source = await _ensure_grade2_name(
                db, payload.dataset_revision_id, organisation_id, "source",
                row.get("emissions_source"), subcategory_id,
            )
        elif payload.grade_id in (3, 4):
            if not category_id:
                category_id = await _resolve_taxonomy_category_name(
                    db, payload.dataset_revision_id,
                    "category", row.get("emissions_category"),
                )
            if not subcategory_id:
                subcategory_id = await _resolve_taxonomy_category_name(
                    db, payload.dataset_revision_id,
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
            identity["emissions_source"] = grade2_source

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
                    if field in {"dataset_revision_id", "grade_id"} or payload.grade_id == 2:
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
            quantity = None
            if payload.grade_id == 2:
                if "quantity" in row:
                    quantity = _upload_decimal(row.get("quantity"), row_index, "Qty")
                elif existing is not None:
                    quantity = existing.assumed_quantity_default
            operations.append((row_index, existing, identity, metric_type, band, value, quantity, str(row.get("source") or "").strip() or None))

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


@router.post("/bulk-preview")
async def preview_background_grade_metrics_upload(
    payload: BackgroundGradeMetricBulkUpload,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    await assert_revision_edit_permission(
        db=db, principal=principal, dataset_revision_id=payload.dataset_revision_id,
        dataset_type="background_grade_metrics",
    )
    return await _grade2_preview(db, payload)


@router.post("/bulk-apply")
async def apply_reviewed_background_grade_metrics_upload(
    payload: BackgroundGradeMetricBulkApply,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    await assert_revision_edit_permission(
        db=db, principal=principal, dataset_revision_id=payload.dataset_revision_id,
        dataset_type="background_grade_metrics",
    )
    preview = await _grade2_preview(db, BackgroundGradeMetricBulkUpload(
        dataset_revision_id=payload.dataset_revision_id, grade_id=payload.grade_id, rows=payload.rows,
    ))
    if preview["preview_token"] != payload.preview_token:
        raise HTTPException(status_code=409, detail="Dataset rows changed after preview. Validate the upload again.")
    if preview["counts"]["ambiguous"]:
        raise HTTPException(status_code=422, detail="Resolve all ambiguous rows and validate the upload again.")
    reviewed_rows = [
        item["row"] for group_name in ("new", "changed")
        for item in preview["groups"][group_name]
    ]
    if not reviewed_rows:
        return {"created_or_updated": 0, "unchanged": preview["counts"]["unchanged"], "revision_id": str(payload.dataset_revision_id)}
    result = await bulk_upsert_background_grade_metrics(
        BackgroundGradeMetricBulkUpload(
            dataset_revision_id=payload.dataset_revision_id,
            grade_id=payload.grade_id,
            rows=reviewed_rows,
        ), db, principal,
    )
    result["unchanged"] = preview["counts"]["unchanged"]
    result["created"] = preview["counts"]["new"]
    result["changed"] = preview["counts"]["changed"]
    return result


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
        canonical_source = await _canonical_grade2_source(
            db, payload.dataset_revision_id, payload.emissions_subcategory_id, payload.emissions_source,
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
    updates = payload.model_dump(exclude_unset=True)
    if obj.grade_id == 2:
        category_id = updates.get("emissions_category_id", obj.emissions_category_id)
        subcategory_id = updates.get("emissions_subcategory_id", obj.emissions_subcategory_id)
        await _validate_category_scope(db, obj.dataset_revision_id, obj.grade_id, category_id, subcategory_id)
        if "emissions_source" in updates:
            updates["emissions_source"] = await _canonical_grade2_source(
                db, obj.dataset_revision_id, subcategory_id, updates["emissions_source"],
            )
    new_obj = await supersede_background_grade_metric(db, obj, updates)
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
