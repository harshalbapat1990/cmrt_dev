"""Keep construction component rows and their generated B2-B5 rows aligned."""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.activity_data import ActivityData


_MIRRORED_FIELDS = (
    "emissions_category",
    "emissions_category_id",
    "emissions_subcategory",
    "emissions_subcategory_id",
    "emissions_source",
    "emissions_source_name",
    "source",
    "unit_code",
    "canonical_unit_code",
    "reporting_boundary_id",
)
_PRIVATE_FIELDS = ("life", "notes", "notes_author", "notes_date")


def _text(value: object) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def component_identity(row: ActivityData) -> tuple[str, ...]:
    """Business identity excluding quantity, which is expected to change."""
    extra = row.extra_fields or {}
    return (
        _text(extra.get("reporting_boundary_id")),
        _text(extra.get("emissions_category_id") or extra.get("emissions_category")),
        _text(extra.get("emissions_subcategory_id") or extra.get("emissions_subcategory")),
        _text(extra.get("emissions_source") or extra.get("emissions_source_name")),
        _text(row.unit_id or extra.get("unit_code") or extra.get("canonical_unit_code")),
    )


def _private_values(row: ActivityData) -> tuple[object, ...]:
    extra = row.extra_fields or {}
    return tuple(extra.get(field) for field in _PRIVATE_FIELDS)


def _latest_first(rows: Iterable[ActivityData]) -> list[ActivityData]:
    return sorted(
        rows,
        key=lambda row: (row.updated_at or row.created_at, str(row.id)),
        reverse=True,
    )


async def _scoped_rows(
    db: AsyncSession,
    *,
    stage_instance_id: UUID,
    option_id: Optional[UUID],
    table_key: str,
) -> list[ActivityData]:
    query = select(ActivityData).where(
        ActivityData.project_stage_instance_id == stage_instance_id,
        ActivityData.ui_table_key == table_key,
        ActivityData.project_mitigation_id.is_(None),
    )
    query = query.where(
        ActivityData.project_option_id.is_(None)
        if option_id is None
        else ActivityData.project_option_id == option_id
    )
    if table_key == "componentRepl":
        query = query.where(ActivityData.extra_fields["_syncedFromConstruction"].astext == "true")
    result = await db.execute(query)
    return list(result.scalars().all())


def _copy_source_fields(source: ActivityData, replacement: ActivityData) -> dict:
    source_extra = source.extra_fields or {}
    previous_extra = replacement.extra_fields or {}
    updated = {field: source_extra.get(field) for field in _MIRRORED_FIELDS if field in source_extra}
    updated.update({field: previous_extra.get(field) for field in _PRIVATE_FIELDS})
    updated["_syncedSourceId"] = str(source.id)
    updated["_syncedFromConstruction"] = True
    updated["quantity"] = str(source.quantity) if source.quantity is not None else None
    return updated


async def reconcile_component_replacements(
    db: AsyncSession,
    *,
    stage_instance_id: UUID,
    option_id: Optional[UUID],
    project_id: UUID,
    explicit_old_source_ids: Optional[dict[UUID, UUID]] = None,
) -> None:
    """Reconcile generated replacement children against the current component table.

    Exact source links and upload-supplied record IDs preserve Life and Notes. A
    unique business-key match is the fallback for older uploads. Ambiguous
    matches get fresh linked rows with Life and Notes cleared.
    """
    sources = await _scoped_rows(
        db, stage_instance_id=stage_instance_id, option_id=option_id, table_key="component"
    )
    children = await _scoped_rows(
        db, stage_instance_id=stage_instance_id, option_id=option_id, table_key="componentRepl"
    )

    children_by_source: dict[str, list[ActivityData]] = defaultdict(list)
    for child in children:
        source_id = (child.extra_fields or {}).get("_syncedSourceId")
        if source_id:
            children_by_source[str(source_id)].append(child)

    matched: dict[UUID, ActivityData] = {}
    used_child_ids: set[UUID] = set()
    reset_private_fields: set[UUID] = set()
    ambiguous_sources: set[UUID] = set()

    def take_direct(source: ActivityData, source_ids: list[ActivityData]) -> None:
        ordered = _latest_first(source_ids)
        keeper = ordered[0]
        if len(ordered) > 1:
            private_values = [_private_values(row) for row in ordered]
            if any(values != private_values[0] for values in private_values[1:]):
                reset_private_fields.add(keeper.id)
        matched[source.id] = keeper
        used_child_ids.add(keeper.id)

    # First preserve explicit links, including the stable row ID from an export.
    old_id_map = explicit_old_source_ids or {}
    for source in sources:
        direct = children_by_source.get(str(source.id), [])
        if direct:
            take_direct(source, direct)
            continue
        old_id = old_id_map.get(source.id)
        if old_id:
            linked = children_by_source.get(str(old_id), [])
            if linked:
                take_direct(source, linked)

    remaining_sources = [source for source in sources if source.id not in matched]
    remaining_children = [child for child in children if child.id not in used_child_ids]
    source_groups: dict[tuple[str, ...], list[ActivityData]] = defaultdict(list)
    child_groups: dict[tuple[str, ...], list[ActivityData]] = defaultdict(list)
    for source in remaining_sources:
        source_groups[component_identity(source)].append(source)
    for child in remaining_children:
        child_groups[component_identity(child)].append(child)

    for identity, grouped_sources in source_groups.items():
        grouped_children = child_groups.get(identity, [])
        if len(grouped_sources) == 1 and len(grouped_children) == 1:
            source, child = grouped_sources[0], grouped_children[0]
            matched[source.id] = child
            used_child_ids.add(child.id)
        elif grouped_children:
            ambiguous_sources.update(source.id for source in grouped_sources)
            # No old private values are attached to an arbitrary duplicate.

    # Clean duplicate or stale generated rows and refresh their emissions ledger.
    for child in children:
        if child.id not in used_child_ids:
            await db.delete(child)

    await db.flush()

    from services.emissions_calculator import calculate_and_store

    for source in sources:
        replacement = matched.get(source.id)
        if replacement is None:
            extra = {
                field: (source.extra_fields or {}).get(field)
                for field in _MIRRORED_FIELDS
                if field in (source.extra_fields or {})
            }
            extra.update({
                **{field: None for field in _PRIVATE_FIELDS},
                "_syncedSourceId": str(source.id),
                "_syncedFromConstruction": True,
                "quantity": str(source.quantity) if source.quantity is not None else None,
            })
            replacement = ActivityData(
                project_id=project_id,
                project_stage_instance_id=stage_instance_id,
                project_option_id=option_id,
                dataset_revision_id=source.dataset_revision_id,
                metric_natural_key=source.metric_natural_key,
                quantity=source.quantity,
                unit_id=source.unit_id,
                ui_table_key="componentRepl",
                extra_fields=extra,
            )
            db.add(replacement)
        else:
            replacement.project_id = project_id
            replacement.project_stage_instance_id = stage_instance_id
            replacement.project_option_id = option_id
            replacement.dataset_revision_id = source.dataset_revision_id
            replacement.metric_natural_key = source.metric_natural_key
            replacement.quantity = source.quantity
            replacement.unit_id = source.unit_id
            replacement.extra_fields = _copy_source_fields(source, replacement)
            replacement.updated_at = None

        if source.id in ambiguous_sources or replacement.id in reset_private_fields:
            replacement.extra_fields = {
                **(replacement.extra_fields or {}),
                **{field: None for field in _PRIVATE_FIELDS},
            }
        await db.flush()
        await calculate_and_store(db, replacement)

