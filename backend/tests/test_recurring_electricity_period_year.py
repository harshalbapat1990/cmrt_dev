from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from models.project_stage_instances import ProjectStage
from services import electricity_activity_emissions as electricity_service


class _ScalarResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _Session:
    def __init__(self, *values):
        self.values = list(values)
        self.calls = 0

    async def execute(self, _query):
        value = self.values[self.calls]
        self.calls += 1
        return _ScalarResult(value)


@pytest.mark.asyncio
async def test_recurring_electricity_calculation_year_comes_from_selected_period(monkeypatch):
    project_id, stage_id, period_id, row_id = (uuid4() for _ in range(4))
    db = _Session(ProjectStage.RECURRING, date(2035, 7, 1))
    project = SimpleNamespace(construction_start_date=None, construction_end_date=None)
    monkeypatch.setattr(electricity_service.ProjectContextHelper, "fetch_project", lambda *_: _async_value(project))
    requested = {}

    async def calculate(_db, request):
        requested["year"] = request.year
        requested["period_id"] = request.submission_period_id
        return SimpleNamespace(
            location_based_total_tco2e=12.5,
            market_based_total_tco2e=13.0,
            scope2_location_based_tco2e=12.0,
            scope2_market_based_tco2e=12.5,
            scope3_location_based_tco2e=0.5,
            scope3_market_based_tco2e=0.5,
        )

    async def update(_db, _row_id, patch):
        row.extra_fields = patch.extra_fields

    async def no_op(*_args, **_kwargs):
        return None

    monkeypatch.setattr(electricity_service._calculator, "calculate", calculate)
    monkeypatch.setattr(electricity_service, "update_activity_data", update)
    monkeypatch.setattr(electricity_service, "upsert_result", no_op)
    row = SimpleNamespace(
        id=row_id,
        project_id=project_id,
        project_stage_instance_id=stage_id,
        submission_period_id=period_id,
        ui_table_key="electricity",
        extra_fields={"emission_source": "Grid Electricity", "quantity_mwh": "25", "unit_display": "MWh"},
        quantity=25,
        lifecycle_module_code="A5",
        dataset_revision_id=uuid4(),
        project_option_id=None,
        unit_id=None,
    )

    result = await electricity_service.recalc_electricity_activity_row(db, row)

    assert requested["year"] is None
    assert requested["period_id"] == period_id
    assert "year" not in row.extra_fields
    assert result is not None and float(result) == 12.5


@pytest.mark.asyncio
async def test_calculator_uses_period_year_and_period_scoped_sumifs_without_row_year(monkeypatch):
    from services.electricity_detailed_calculations import ElectricityDetailedRequest, calculator

    project_id, stage_id, period_id = (uuid4() for _ in range(3))
    db = _Session(ProjectStage.RECURRING, date(2035, 7, 1))
    observed = {}

    async def resolved(value):
        return value

    async def fetch_factors(_db, *, jurisdiction, region, year, dataset_revision_id):
        observed["factor_year"] = year
        return {
            "scope2_location": 0.5,
            "scope3_location": 0.1,
            "scope2_market": 0.4,
            "scope3_market": 0.1,
            "renewable_pct": 0.0,
        }

    async def fetch_sumifs(_db, *, project_stage_instance_id, project_option_id, year, project_id, submission_period_id):
        observed["sumifs_period"] = submission_period_id
        observed["sumifs_year"] = year
        return 25.0

    monkeypatch.setattr("services.electricity_detailed_calculations.ProjectContextHelper.fetch_jurisdiction", lambda *_: resolved("Australia"))
    monkeypatch.setattr("services.electricity_detailed_calculations.ProjectContextHelper.fetch_project_region", lambda *_: resolved("NSW"))
    monkeypatch.setattr("services.electricity_detailed_calculations.ProjectContextHelper.fetch_project_dataset_revision", lambda *_: resolved(None))
    monkeypatch.setattr(calculator, "_fetch_factors", fetch_factors)
    monkeypatch.setattr(calculator, "_fetch_sumifs_from_activity_data", fetch_sumifs)

    response = await calculator.calculate(db, ElectricityDetailedRequest(
        project_id=project_id,
        project_stage_instance_id=stage_id,
        submission_period_id=period_id,
        emission_source="Grid Electricity",
        quantity=25,
        ui_table_key="electricity",
    ))

    assert response.year == 2035
    assert observed == {"factor_year": 2035, "sumifs_period": period_id, "sumifs_year": 2035}


@pytest.mark.asyncio
async def test_recurring_market_based_sumifs_filters_by_submission_period():
    class QueryResult:
        def fetchone(self):
            return SimpleNamespace(total_mwh=25.0)

    class CaptureSession:
        async def execute(self, query, params):
            self.query = str(query)
            self.params = params
            return QueryResult()

    from services.electricity_detailed_calculations import calculator

    db = CaptureSession()
    stage_id, period_id = uuid4(), uuid4()
    result = await calculator._fetch_sumifs_from_activity_data(
        db,
        project_stage_instance_id=stage_id,
        project_option_id=None,
        year=2035,
        submission_period_id=period_id,
    )

    assert result == 25.0
    assert db.params["submission_period_id"] == str(period_id)
    assert "CAST(:submission_period_id AS uuid) IS NOT NULL" in db.query
    assert "ad.submission_period_id = CAST(:submission_period_id AS uuid)" in db.query


def test_electricity_request_can_use_period_without_row_year():
    from services.electricity_detailed_calculations import ElectricityDetailedRequest

    request = ElectricityDetailedRequest(
        project_id=uuid4(),
        project_stage_instance_id=uuid4(),
        submission_period_id=uuid4(),
        emission_source="Grid Electricity",
        quantity=25,
        ui_table_key="electricity",
    )

    assert request.year is None


def test_electricity_request_still_requires_year_without_period():
    from pydantic import ValidationError

    from services.electricity_detailed_calculations import ElectricityDetailedRequest

    with pytest.raises(ValidationError, match="A year is required"):
        ElectricityDetailedRequest(
            project_id=uuid4(),
            project_stage_instance_id=uuid4(),
            emission_source="Grid Electricity",
            quantity=25,
            ui_table_key="electricity",
        )


async def _async_value(value):
    return value
