from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from models.activity_data import ActivityData
from services import component_replacement_sync


def _row(
    row_id: UUID,
    table_key: str,
    *,
    extra: dict | None = None,
    quantity: Decimal = Decimal("10"),
) -> ActivityData:
    return ActivityData(
        id=row_id,
        project_id=UUID("00000000-0000-0000-0000-000000000001"),
        project_stage_instance_id=UUID("00000000-0000-0000-0000-000000000002"),
        project_option_id=UUID("00000000-0000-0000-0000-000000000003"),
        dataset_revision_id=UUID("00000000-0000-0000-0000-000000000004"),
        quantity=quantity,
        ui_table_key=table_key,
        extra_fields=extra or {},
        created_at=datetime(2026, 1, 1),
    )


def _identity_fields(*, quantity: str = "10") -> dict:
    return {
        "reporting_boundary_id": "boundary-1",
        "emissions_category_id": "category-1",
        "emissions_category": "Materials",
        "emissions_subcategory_id": "subcategory-1",
        "emissions_subcategory": "Pavements",
        "emissions_source": "source-1",
        "emissions_source_name": "Asphalt",
        "unit_code": "m2",
        "quantity": quantity,
    }


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return SimpleNamespace(all=lambda: self.rows)


class _Session:
    def __init__(self, source_rows, child_rows):
        self.results = [source_rows, child_rows]
        self.deleted = []
        self.added = []

    async def execute(self, _query):
        return _Result(self.results.pop(0))

    async def delete(self, row):
        self.deleted.append(row)

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        for row in self.added:
            if row.id is None:
                row.id = uuid4()


@pytest.fixture
def calculation_spy(monkeypatch):
    calculated = []

    async def calculate(_db, row):
        calculated.append(row)

    monkeypatch.setattr("services.emissions_calculator.calculate_and_store", calculate)
    return calculated


@pytest.mark.asyncio
async def test_unique_identity_match_preserves_life_and_notes_and_refreshes_source_fields(calculation_spy):
    source = _row(uuid4(), "component", extra=_identity_fields(quantity="24"), quantity=Decimal("24"))
    child = _row(
        uuid4(),
        "componentRepl",
        extra={
            **_identity_fields(quantity="10"),
            "life": "20",
            "notes": "keep this replacement note",
            "notes_author": "Project Editor",
            "notes_date": "2026-01-02T00:00:00Z",
            "_syncedSourceId": str(uuid4()),
            "_syncedFromConstruction": True,
        },
    )
    db = _Session([source], [child])

    await component_replacement_sync.reconcile_component_replacements(
        db,
        stage_instance_id=source.project_stage_instance_id,
        option_id=source.project_option_id,
        project_id=source.project_id,
    )

    assert db.deleted == []
    assert db.added == []
    assert child.quantity == Decimal("24")
    assert child.extra_fields["_syncedSourceId"] == str(source.id)
    assert child.extra_fields["life"] == "20"
    assert child.extra_fields["notes"] == "keep this replacement note"
    assert child.extra_fields["notes_author"] == "Project Editor"
    assert child.extra_fields["notes_date"] == "2026-01-02T00:00:00Z"
    assert calculation_spy == [child]


@pytest.mark.asyncio
async def test_exported_component_id_preserves_replacement_values_when_upload_recreates_source(calculation_spy):
    old_source_id = uuid4()
    source = _row(uuid4(), "component", extra=_identity_fields(quantity="24"), quantity=Decimal("24"))
    child = _row(
        uuid4(),
        "componentRepl",
        extra={
            **_identity_fields(),
            "life": "18",
            "notes": "preserve by exported id",
            "_syncedSourceId": str(old_source_id),
            "_syncedFromConstruction": True,
        },
    )
    db = _Session([source], [child])

    await component_replacement_sync.reconcile_component_replacements(
        db,
        stage_instance_id=source.project_stage_instance_id,
        option_id=source.project_option_id,
        project_id=source.project_id,
        explicit_old_source_ids={source.id: old_source_id},
    )

    assert db.deleted == []
    assert db.added == []
    assert child.extra_fields["_syncedSourceId"] == str(source.id)
    assert child.extra_fields["life"] == "18"
    assert child.extra_fields["notes"] == "preserve by exported id"
    assert child.quantity == Decimal("24")
    assert calculation_spy == [child]


@pytest.mark.asyncio
async def test_ambiguous_business_match_creates_fresh_rows_and_resets_private_fields(calculation_spy):
    source_rows = [
        _row(uuid4(), "component", extra=_identity_fields(), quantity=Decimal("10")),
        _row(uuid4(), "component", extra=_identity_fields(), quantity=Decimal("20")),
    ]
    old_children = [
        _row(
            uuid4(),
            "componentRepl",
            extra={
                **_identity_fields(),
                "life": str(15 + index),
                "notes": f"old note {index}",
                "_syncedSourceId": str(uuid4()),
                "_syncedFromConstruction": True,
            },
        )
        for index in range(2)
    ]
    db = _Session(source_rows, old_children)

    await component_replacement_sync.reconcile_component_replacements(
        db,
        stage_instance_id=source_rows[0].project_stage_instance_id,
        option_id=source_rows[0].project_option_id,
        project_id=source_rows[0].project_id,
    )

    assert set(db.deleted) == set(old_children)
    assert len(db.added) == 2
    assert all(row.extra_fields["life"] is None for row in db.added)
    assert all(row.extra_fields["notes"] is None for row in db.added)
    assert {row.extra_fields["_syncedSourceId"] for row in db.added} == {
        str(source.id) for source in source_rows
    }
    assert len(calculation_spy) == 2


@pytest.mark.asyncio
async def test_obsolete_generated_rows_are_removed(calculation_spy):
    child = _row(
        uuid4(),
        "componentRepl",
        extra={
            **_identity_fields(),
            "life": "20",
            "_syncedSourceId": str(uuid4()),
            "_syncedFromConstruction": True,
        },
    )
    db = _Session([], [child])

    await component_replacement_sync.reconcile_component_replacements(
        db,
        stage_instance_id=child.project_stage_instance_id,
        option_id=child.project_option_id,
        project_id=child.project_id,
    )

    assert db.deleted == [child]
    assert db.added == []
    assert calculation_spy == []


@pytest.mark.asyncio
async def test_duplicate_direct_links_keep_one_row_and_reset_conflicting_life_and_notes(calculation_spy):
    source = _row(uuid4(), "component", extra=_identity_fields())
    first = _row(
        uuid4(), "componentRepl", extra={
            **_identity_fields(),
            "life": "20",
            "notes": "first",
            "notes_author": "One",
            "_syncedSourceId": str(source.id),
            "_syncedFromConstruction": True,
        }
    )
    second = _row(
        uuid4(), "componentRepl", extra={
            **_identity_fields(),
            "life": "25",
            "notes": "second",
            "notes_author": "Two",
            "_syncedSourceId": str(source.id),
            "_syncedFromConstruction": True,
        }
    )
    db = _Session([source], [first, second])

    await component_replacement_sync.reconcile_component_replacements(
        db,
        stage_instance_id=source.project_stage_instance_id,
        option_id=source.project_option_id,
        project_id=source.project_id,
    )

    assert len(db.deleted) == 1
    assert db.deleted[0] in (first, second)
    keeper = first if first not in db.deleted else second
    assert keeper.extra_fields["life"] is None
    assert keeper.extra_fields["notes"] is None
    assert keeper.extra_fields["notes_author"] is None
    assert keeper.extra_fields["notes_date"] is None
    assert calculation_spy == [keeper]
