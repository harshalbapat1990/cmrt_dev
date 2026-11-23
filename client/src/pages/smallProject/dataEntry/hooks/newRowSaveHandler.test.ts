import { beforeEach, describe, expect, it, vi } from "vitest";
import ActivityDataService from "@/services/ActivityData.service";
import { resolveTableConfig } from "../tableConfigRegistry";
import { createNewRowSaveHandler } from "./newRowSaveHandler";

vi.mock("@/services/ActivityData.service", () => ({
  default: { createRow: vi.fn() },
}));
vi.mock("../tableConfigRegistry", () => ({
  resolveTableConfig: vi.fn(),
}));

describe("createNewRowSaveHandler server calculation result", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows the persisted calculation instead of an optimistic asset preview", async () => {
    vi.mocked(resolveTableConfig).mockReturnValue({ rules: [] } as never);
    vi.mocked(ActivityDataService.createRow).mockResolvedValue({
      id: "saved-asset",
      emissions_tco2e: "24322.5",
      extra_fields: {},
    } as never);
    const updateRows = vi.fn();
    const refreshRecurringPeriodRows = vi.fn().mockResolvedValue(undefined);
    const handler = createNewRowSaveHandler({
      activeStageInstance: { id: "stage-1", stage: "BUSINESS_CASE" } as never,
      projectId: "project-1",
      activeOptionId: "option-1",
      activePeriod: null,
      user: null,
      getRows: () => [],
      updateRows,
      setErrorForKey: vi.fn(),
      resolveMetricId: vi.fn().mockResolvedValue("metric-1"),
      apiRowToUiRow: (row) => ({ id: row.id, emissions_tco2e: row.emissions_tco2e }),
      computeEmissionsForRow: vi.fn().mockResolvedValue({ total_emissions_tco2e: 68550 }),
      refreshOptionTotals: vi.fn().mockResolvedValue(undefined),
      validateComponentReplLife: () => null,
      validateElectricityYear: () => null,
      recalcElectricitySiblings: vi.fn().mockResolvedValue(undefined),
      refreshRecurringPeriodRows,
    });

    await expect(handler({
      quantity: 150000000,
      mastertype: "Road",
      typecast: "Low Use Road",
      sensitivity: "Mid",
      functional_unit: "CAPEX",
    }, "asset")).resolves.toBe(true);

    const addRow = updateRows.mock.calls[0]?.[1] as (rows: unknown[]) => unknown[];
    expect(addRow([])).toEqual([expect.objectContaining({
      id: "saved-asset",
      emissions_tco2e: "24322.5",
      total_emissions_tco2e: "24322.5",
    })]);
  });

  it("saves recurring electricity without a row year when calculation is unavailable", async () => {
    vi.mocked(resolveTableConfig).mockReturnValue({ rules: [
      { key: "year", label: "year", required: true },
      { key: "emission_source", label: "source", required: true },
      { key: "quantity_mwh", label: "quantity", required: true },
    ] } as never);
    vi.mocked(ActivityDataService.createRow).mockResolvedValue({
      id: "saved-electricity",
      quantity: 25,
      emissions_tco2e: null,
      extra_fields: { emission_source: "Grid Electricity", quantity_mwh: 25 },
    } as never);
    const updateRows = vi.fn();
    const refreshRecurringPeriodRows = vi.fn().mockResolvedValue(undefined);
    const handler = createNewRowSaveHandler({
      activeStageInstance: { id: "recurring-stage", stage: "RECURRING" } as never,
      projectId: "project-1",
      activeOptionId: null,
      activePeriod: { id: "period-2035", period_start_date: "2035-04-01" } as never,
      user: null,
      getRows: () => [],
      updateRows,
      setErrorForKey: vi.fn(),
      resolveMetricId: vi.fn().mockResolvedValue(null),
      apiRowToUiRow: (row) => ({ id: row.id, ...row.extra_fields }),
      computeEmissionsForRow: vi.fn().mockResolvedValue(null),
      refreshOptionTotals: vi.fn().mockResolvedValue(undefined),
      validateComponentReplLife: () => null,
      validateElectricityYear: () => null,
      recalcElectricitySiblings: vi.fn().mockResolvedValue(undefined),
      refreshRecurringPeriodRows,
    });

    await expect(handler({
      emission_source: "Grid Electricity",
      quantity_mwh: 25,
      unit_display: "MWh",
      stage_or_activity: "Vehicle fleet",
      extra_fields: { stage_or_activity: "Vehicle fleet" },
    }, "electricity")).resolves.toBe(true);

    const savedPayload = vi.mocked(ActivityDataService.createRow).mock.calls[0][0];
    expect(savedPayload).toMatchObject({
      ui_table_key: "electricity",
      submission_period_id: "period-2035",
      quantity: 25,
    });
    expect(savedPayload.extra_fields).not.toHaveProperty("year");
    expect(savedPayload.extra_fields).not.toHaveProperty("extra_fields");
    expect(savedPayload.extra_fields).toMatchObject({ stage_or_activity: "Vehicle fleet" });
    expect(refreshRecurringPeriodRows).toHaveBeenCalledOnce();
    const addRow = updateRows.mock.calls.find(([key]) => key === "electricity")?.[1] as
      (rows: Array<Record<string, unknown>>) => Array<Record<string, unknown>>;
    const [savedUiRow] = addRow([]);
    expect(savedUiRow).toMatchObject({
      id: "saved-electricity",
      stage_or_activity: "Vehicle fleet",
      extra_fields: { emission_source: "Grid Electricity", quantity_mwh: 25 },
    });
  });
});
