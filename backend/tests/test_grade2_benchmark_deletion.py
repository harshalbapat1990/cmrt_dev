from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from core.security import Principal
from routers.background_grade_metrics import Grade2BenchmarkDelete, delete_grade2_benchmark
from conftest import FakeSession


def _metric(metric_type_id, **overrides):
    values = {
        "id": uuid4(),
        "dataset_revision_id": REVISION_ID,
        "grade_id": 2,
        "jurisdiction_id": JURISDICTION_ID,
        "emissions_category_id": CATEGORY_ID,
        "emissions_subcategory_id": SUBCATEGORY_ID,
        "emissions_source": "Concrete panel",
        "unit_id": UNIT_ID,
        "source": "Reviewed source",
        "metric_type_id": metric_type_id,
        "is_active": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


REVISION_ID = uuid4()
JURISDICTION_ID = uuid4()
CATEGORY_ID = uuid4()
SUBCATEGORY_ID = uuid4()
UNIT_ID = uuid4()
PRINCIPAL = Principal(user_id=uuid4(), email="admin@example.test")


@pytest.mark.asyncio
async def test_delete_grade2_benchmark_deactivates_all_matching_metric_rows(monkeypatch):
    import routers.background_grade_metrics as router

    monkeypatch.setattr(router, "assert_revision_edit_permission", _allow_edit)
    rows = [_metric(uuid4()) for _ in range(4)]
    db = FakeSession(execute_returns=[rows, rows])

    result = await delete_grade2_benchmark(
        Grade2BenchmarkDelete(dataset_revision_id=REVISION_ID, metric_ids=[row.id for row in rows]),
        db,
        PRINCIPAL,
    )

    assert result["deactivated_count"] == 4
    assert all(row.is_active is False for row in rows)


@pytest.mark.asyncio
async def test_delete_grade2_benchmark_rejects_partial_or_ambiguous_identity():
    rows = [_metric(uuid4()), _metric(uuid4(), source="Different provenance")]
    db = FakeSession(execute_returns=[rows, rows])

    with pytest.raises(HTTPException) as error:
        await delete_grade2_benchmark(
            Grade2BenchmarkDelete(dataset_revision_id=REVISION_ID, metric_ids=[row.id for row in rows]),
            db,
            PRINCIPAL,
        )

    assert error.value.status_code == 409
    assert all(row.is_active for row in rows)


async def _allow_edit(**_kwargs):
    return None
