from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.result_ledger import concrete_baseline_delta
from routers.concrete_mix_register_calculations import _attach_bau_baseline


@pytest.mark.parametrize(
    ("baseline", "actual", "expected"),
    [
        ("100", "70", Decimal("30")),
        ("70", "100", Decimal("-30")),
        ("100", "100", Decimal("0")),
    ],
)
def test_concrete_baseline_delta_keeps_signed_savings(baseline, actual, expected):
    assert concrete_baseline_delta(
        {"base_case_emissions_tco2e": baseline, "total_emissions_tco2e": actual},
        None,
    ) == expected


def test_concrete_baseline_delta_falls_back_to_activity_emissions():
    assert concrete_baseline_delta({"base_case_emissions_tco2e": "12.5"}, "8.25") == Decimal("4.25")


def test_concrete_baseline_delta_prefers_authoritative_activity_emissions():
    assert concrete_baseline_delta(
        {
            "base_case_emissions_tco2e": "12.5",
            "total_emissions_tco2e": "9",
        },
        "8.25",
    ) == Decimal("4.25")


def test_concrete_baseline_delta_is_unavailable_without_a_bau_value():
    assert concrete_baseline_delta({"baseline_calculation_error": "missing BAU row"}, "8") is None


@pytest.mark.asyncio
async def test_detailed_concrete_response_uses_same_revision_bau_request(monkeypatch):
    import routers.concrete_mix_register_calculations as router

    calculate = AsyncMock(return_value=SimpleNamespace(base_case_emissions_tco2e=Decimal("15")))
    monkeypatch.setattr(router, "calculate_simplified_register", calculate)
    project_id = uuid4()
    result = SimpleNamespace(
        project_id=project_id,
        mix_type="Precast",
        strength_mpa=50,
        volume_m3=10,
        base_case_emissions_tco2e=None,
        baseline_calculation_error=None,
    )

    await _attach_bau_baseline(object(), result)

    request = calculate.await_args.args[1]
    assert request.project_id == project_id
    assert request.mix_type == "Precast"
    assert request.strength_mpa == 50
    assert request.scm_pct == 0
    assert request.volume_m3 == 10
    assert result.base_case_emissions_tco2e == Decimal("15")
    assert result.baseline_calculation_error is None


@pytest.mark.asyncio
async def test_detailed_actual_result_is_kept_when_bau_baseline_fails(monkeypatch):
    import routers.concrete_mix_register_calculations as router

    monkeypatch.setattr(
        router,
        "calculate_simplified_register",
        AsyncMock(side_effect=ValueError("missing BAU total row")),
    )
    result = SimpleNamespace(
        project_id=uuid4(),
        mix_type="Ready-mix",
        strength_mpa=32,
        volume_m3=5,
        total_emissions_tco2e=Decimal("3"),
        base_case_emissions_tco2e=Decimal("4"),
        baseline_calculation_error=None,
    )

    await _attach_bau_baseline(object(), result)

    assert result.total_emissions_tco2e == Decimal("3")
    assert result.base_case_emissions_tco2e is None
    assert "missing BAU total row" in result.baseline_calculation_error
