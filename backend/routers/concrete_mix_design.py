"""FastAPI router for the BAU concrete mix designs dataset."""
from typing import Optional, List
from decimal import Decimal, InvalidOperation
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from core.session import get_session
from core.security import get_current_principal, Principal
from core.dataset_authorization import assert_revision_edit_permission
from crud.audit_logs import write_audit_event
from crud.concrete_mix_design import (
    ensure_assumptions,
    ensure_mix_designs,
    get_mix_design,
    recompute_calculated_rows,
    update_assumptions,
    update_mix_design,
)
from models.concrete_mix_design import (
    CALCULATED_COMPONENT_CODES,
    TOTAL_CEMENTITIOUS_CODE,
    ConcreteMixDesign,
    INPUT_COMPONENT_DEFINITIONS,
    STRENGTH_FIELDS,
    normalize_concrete_mix_component_code,
)
from schemas.concrete_mix_design import (
    ConcreteMixAssumptionOut,
    ConcreteMixAssumptionsUpdateResult,
    ConcreteMixAssumptionUpdate,
    ConcreteMixDesignBundle,
    ConcreteMixDesignOut,
    ConcreteMixDesignUpdate,
    ConcreteMixDesignUpdateResult,
)


from core.dataset_authorization import protect_dataset_reads

router = APIRouter(prefix="/api/concrete-mix-designs", tags=["concrete-mix-designs"])


class ConcreteMixBulkUpload(BaseModel):
    dataset_revision_id: UUID
    rows: List[dict] = Field(min_length=1, max_length=1000)


@router.post("/bulk-upsert")
async def bulk_upsert_concrete_mix_designs(
    payload: ConcreteMixBulkUpload,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    await assert_revision_edit_permission(
        db=db, principal=principal, dataset_revision_id=payload.dataset_revision_id,
        dataset_type="concrete_mix_designs",
    )
    existing_rows = (await db.execute(select(ConcreteMixDesign).where(
        ConcreteMixDesign.dataset_revision_id == payload.dataset_revision_id,
        ConcreteMixDesign.is_active.is_(True),
    ))).scalars().all()
    by_code = {normalize_concrete_mix_component_code(row.component_code): row for row in existing_rows}
    labels_to_code = {label.casefold(): code for code, label, _order in INPUT_COMPONENT_DEFINITIONS}
    validated = []
    seen_codes = set()
    for row_number, row in enumerate(payload.rows, start=2):
        code = normalize_concrete_mix_component_code(str(row.get("component_code") or ""))
        label = str(row.get("component_label") or row.get("Component") or "").strip()
        if not code and label:
            code = labels_to_code.get(label.casefold(), "")
        if not code:
            raise HTTPException(status_code=422, detail=f"Row {row_number}: component code or known component label is required")
        if code in CALCULATED_COMPONENT_CODES:
            raw_id = str(row.get("id") or "").strip()
            if raw_id:
                try:
                    calculated_id = UUID(raw_id)
                except ValueError:
                    raise HTTPException(status_code=422, detail=f"Row {row_number}: invalid record ID")
                if not any(item.id == calculated_id and normalize_concrete_mix_component_code(item.component_code) == code for item in existing_rows):
                    raise HTTPException(status_code=422, detail=f"Row {row_number}: calculated row ID is outside this revision")
            # Calculated rows are included in downloads for display parity, but
            # their values are regenerated from inputs and assumptions below.
            continue
        if code in seen_codes:
            raise HTTPException(status_code=422, detail=f"Row {row_number}: duplicate component '{label or code}'")
        seen_codes.add(code)
        target = None
        raw_id = str(row.get("id") or "").strip()
        if raw_id:
            try:
                record_id = UUID(raw_id)
            except ValueError:
                raise HTTPException(status_code=422, detail=f"Row {row_number}: invalid record ID")
            target = next((item for item in existing_rows if item.id == record_id), None)
            if target is None or normalize_concrete_mix_component_code(target.component_code) != code:
                raise HTTPException(status_code=422, detail=f"Row {row_number}: ID is outside this revision or does not match the component")
        else:
            if code in by_code:
                raise HTTPException(status_code=422, detail=f"Row {row_number}: component already exists; include its exported ID to update it")
        strengths = {}
        for field in STRENGTH_FIELDS:
            raw = row.get(field, row.get(next((key for key in row if key.casefold() == field.replace("_", " ").casefold()), field)))
            if raw is None or str(raw).strip() == "":
                strengths[field] = None
                continue
            try:
                value = Decimal(str(raw).strip())
            except (InvalidOperation, ValueError):
                raise HTTPException(status_code=422, detail=f"Row {row_number}: {field} must be numeric")
            if not value.is_finite():
                raise HTTPException(status_code=422, detail=f"Row {row_number}: {field} must be finite")
            strengths[field] = value
        validated.append((row_number, code, label or code.replace("_", " "), target, strengths))

    for row_number, code, label, target, strengths in validated:
        if target is None:
            target = ConcreteMixDesign(
                dataset_revision_id=payload.dataset_revision_id,
                component_code=code, component_label=label, display_order=999,
            )
            db.add(target)
        for field, value in strengths.items():
            setattr(target, field, value)
        if label:
            target.component_label = label
    await db.flush()
    await recompute_calculated_rows(db, payload.dataset_revision_id)
    await db.commit()
    return {"created_or_updated": len(validated), "revision_id": str(payload.dataset_revision_id)}


@router.get("", response_model=ConcreteMixDesignBundle)
async def get_concrete_mix_designs(
    dataset_revision_id: Optional[UUID] = Query(
        None,
        description="Scope to a specific dataset revision; omit for global rows",
    ),
    db: AsyncSession = Depends(get_session),
):
   
    assumptions = await ensure_assumptions(db, dataset_revision_id)
    rows = await ensure_mix_designs(db, dataset_revision_id)
    await db.commit()
    await db.refresh(assumptions)
    return ConcreteMixDesignBundle(
        assumptions=ConcreteMixAssumptionOut.model_validate(assumptions),
        rows=[ConcreteMixDesignOut.model_validate(r) for r in rows],
    )


@router.get("/assumptions", response_model=ConcreteMixAssumptionOut)
async def get_concrete_mix_assumptions(
    dataset_revision_id: Optional[UUID] = Query(None),
    db: AsyncSession = Depends(get_session),
):
    obj = await ensure_assumptions(db, dataset_revision_id)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.patch("/assumptions", response_model=ConcreteMixAssumptionsUpdateResult)
async def update_concrete_mix_assumptions(
    payload: ConcreteMixAssumptionUpdate,
    dataset_revision_id: Optional[UUID] = Query(None),
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    await assert_revision_edit_permission(
        db=db,
        principal=principal,
        dataset_revision_id=dataset_revision_id,
        dataset_type="concrete_mix_designs",
    )
    obj = await ensure_assumptions(db, dataset_revision_id)
    patch = payload.model_dump(exclude_unset=True)
    if not patch:
        recalc = await recompute_calculated_rows(db, dataset_revision_id)
        await db.commit()
        await db.refresh(obj)
        return ConcreteMixAssumptionsUpdateResult(
            assumptions=ConcreteMixAssumptionOut.model_validate(obj),
            recalculated_rows=[ConcreteMixDesignOut.model_validate(r) for r in recalc],
        )

    new_obj = await update_assumptions(db, obj, patch)
    await write_audit_event(
        db,
        entity_type="concrete_mix_assumptions",
        entity_id=new_obj.id,
        action="UPDATE",
        field_name=",".join(patch.keys()),
        new_value=str({k: str(v) for k, v in patch.items()}),
    )
    # An assumption change always triggers recomputation of every
    # calculated cell across all eight strengths.
    recalc = await recompute_calculated_rows(db, dataset_revision_id)
    await db.commit()
    await db.refresh(new_obj)
    return ConcreteMixAssumptionsUpdateResult(
        assumptions=ConcreteMixAssumptionOut.model_validate(new_obj),
        recalculated_rows=[ConcreteMixDesignOut.model_validate(r) for r in recalc],
    )


@router.patch("/{record_id}", response_model=ConcreteMixDesignUpdateResult)
async def update_concrete_mix_design_row(
    record_id: UUID,
    payload: ConcreteMixDesignUpdate,
    db: AsyncSession = Depends(get_session),
    principal: Principal = Depends(get_current_principal),
):
    obj = await get_mix_design(db, record_id)
    if not obj or not obj.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Concrete mix design row not found",
        )
    await assert_revision_edit_permission(
        db=db,
        principal=principal,
        dataset_revision_id=obj.dataset_revision_id,
        dataset_type="concrete_mix_designs",
    )
    if obj.component_code.strip().lower() in CALCULATED_COMPONENT_CODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"'{obj.component_label}' is a calculated row and cannot be edited "
                "directly; update 'Total cementitious content' or the assumptions instead"
            ),
        )

    patch = payload.model_dump(exclude_unset=True)
    if not patch:
        return ConcreteMixDesignUpdateResult(
            row=ConcreteMixDesignOut.model_validate(obj),
            recalculated_rows=[],
        )

    new_obj = await update_mix_design(db, obj, patch)
    await write_audit_event(
        db,
        entity_type="concrete_mix_designs",
        entity_id=new_obj.id,
        action="UPDATE",
        field_name=",".join(patch.keys()),
        new_value=str({k: str(v) for k, v in patch.items()}),
    )
    # Recompute calculated rows when the edited row is the trigger
    # (total_cementitious_content). Other input rows don't affect calc.
    recalc: list = []
    if new_obj.component_code.strip().lower() == TOTAL_CEMENTITIOUS_CODE:
        recalc = await recompute_calculated_rows(db, new_obj.dataset_revision_id)
    await db.commit()
    await db.refresh(new_obj)
    return ConcreteMixDesignUpdateResult(
        row=ConcreteMixDesignOut.model_validate(new_obj),
        recalculated_rows=[ConcreteMixDesignOut.model_validate(r) for r in recalc],
    )

protect_dataset_reads(router)
