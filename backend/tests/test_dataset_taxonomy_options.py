from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from routers import dataset_taxonomy


class _ScalarResult:
    def __init__(self, values):
        self._values = values

    def all(self):
        return self._values


class _QueryResult:
    def __init__(self, *, rows=(), scalars=()):
        self._rows = rows
        self._scalars = scalars

    def all(self):
        return self._rows

    def scalars(self):
        return _ScalarResult(self._scalars)


class _OptionsSession:
    def __init__(self, master_rows, overrides, local_rows):
        self.results = [
            _QueryResult(rows=master_rows),
            _QueryResult(scalars=overrides),
            _QueryResult(scalars=local_rows),
        ]
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return self.results.pop(0)


@pytest.mark.asyncio
async def test_grade2_category_options_scope_master_names_to_active_factors_in_revision(monkeypatch):
    revision_id = uuid4()
    master_category_id = uuid4()
    local_category_id = uuid4()
    master_row = SimpleNamespace(id=master_category_id, name="Grade 2 master category")
    local_row = SimpleNamespace(
        id=uuid4(), entry_id=local_category_id, name="Organisation-specific category"
    )
    db = _OptionsSession(
        master_rows=[master_row],
        overrides=[],
        local_rows=[local_row],
    )

    async def allow_revision_read(_db, _principal, requested_revision_id):
        assert requested_revision_id == revision_id
        return SimpleNamespace(id=revision_id), uuid4()

    monkeypatch.setattr(dataset_taxonomy, "_scope", allow_revision_read)

    result = await dataset_taxonomy.list_taxonomy_options(
        dataset_revision_id=revision_id,
        kind="category",
        parent_id=None,
        db=db,
        principal=SimpleNamespace(user_id=uuid4()),
    )

    assert {item["id"] for item in result} == {master_category_id, local_category_id}
    assert {item["name"] for item in result} == {
        "Grade 2 master category",
        "Organisation-specific category",
    }

    master_query = db.statements[0]
    compiled = master_query.compile(dialect=postgresql.dialect())
    assert "background_grade_metrics" in str(compiled)
    assert compiled.params["grade_id_1"] == 2
    assert compiled.params["dataset_revision_id_1"] == revision_id
    assert "background_grade_metrics.is_active IS true" in str(compiled)


@pytest.mark.asyncio
async def test_grade2_category_options_keep_revision_specific_master_rename(monkeypatch):
    revision_id = uuid4()
    master_category_id = uuid4()
    override = SimpleNamespace(master_entry_id=master_category_id, name="Renamed for this revision")
    db = _OptionsSession(
        master_rows=[SimpleNamespace(id=master_category_id, name="Master category")],
        overrides=[override],
        local_rows=[],
    )

    async def allow_revision_read(_db, _principal, requested_revision_id):
        assert requested_revision_id == revision_id
        return SimpleNamespace(id=revision_id), uuid4()

    monkeypatch.setattr(dataset_taxonomy, "_scope", allow_revision_read)

    result = await dataset_taxonomy.list_taxonomy_options(
        dataset_revision_id=revision_id,
        kind="category",
        parent_id=None,
        db=db,
        principal=SimpleNamespace(user_id=uuid4()),
    )

    assert result == [{
        "id": master_category_id,
        "name": "Renamed for this revision",
        "kind": "category",
        "private": True,
    }]
