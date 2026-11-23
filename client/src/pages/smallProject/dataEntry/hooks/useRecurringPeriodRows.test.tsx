import { act, renderHook, waitFor } from "@testing-library/react";
import { useCallback, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ActivityDataService from "@/services/ActivityData.service";
import LookupsService from "@/services/Lookups.service";
import { useRecurringPeriodRows } from "./useRecurringPeriodRows";

vi.mock("@/services/ActivityData.service", () => ({
    default: { fetchRows: vi.fn() },
}));
vi.mock("@/services/Lookups.service", () => ({
    default: {
        fetchBgmCategories: vi.fn(),
        fetchBgmSubcategories: vi.fn(),
        fetchBgmSources: vi.fn(),
    },
}));

describe("useRecurringPeriodRows", () => {
    beforeEach(() => vi.clearAllMocks());

    it("loads period rows and fills in uncovered reporting boundaries", async () => {
        vi.mocked(ActivityDataService.fetchRows).mockResolvedValue([]);
        vi.mocked(LookupsService.fetchBgmCategories).mockResolvedValue([{ id: "category-id", name: "Transport" }]);
        vi.mocked(LookupsService.fetchBgmSubcategories).mockResolvedValue([{ id: "subcategory-id", name: "Road" }]);
        vi.mocked(LookupsService.fetchBgmSources).mockResolvedValue([{ id: "source-id", name: "Freight" }]);
        const updateRows = vi.fn();
        const stageInstance = { id: "recurring-stage", stage: "RECURRING" as const };
        const boundaries = [{
            id: "boundary-1",
            stage_or_activity: "Recurring",
            category: "Transport",
            sub_category: "Road",
            source: "Freight",
        }];

        renderHook(() => useRecurringPeriodRows({
            activeStageInstance: stageInstance,
            periodId: "period-1",
            projectId: "project-1",
            reportingBoundaries: boundaries,
            apiRowToUiRow: (row) => ({ ...row }),
            updateRows,
        }));

        await waitFor(() => {
            const lastUpdate = updateRows.mock.calls.at(-1)?.[1];
            expect(typeof lastUpdate).toBe("function");
            expect((lastUpdate as (rows: DataEntryRow[]) => DataEntryRow[])([])).toEqual([expect.objectContaining({
                id: "__BOUNDARY_boundary-1__",
                reporting_boundary_id: "boundary-1",
                emissions_category_id: "category-id",
                emissions_subcategory_id: "subcategory-id",
                emissions_source: "source-id",
            })]);
        });
        expect(ActivityDataService.fetchRows).toHaveBeenCalledWith("recurring-stage", "recurringG3", undefined, "period-1");
    });

    it("loads electricity rows by the selected period and creates group-linked electricity placeholders", async () => {
        vi.mocked(ActivityDataService.fetchRows).mockResolvedValue([]);
        const updateElectricityRows = vi.fn();
        const stageInstance = { id: "recurring-stage", stage: "RECURRING" as const };
        const boundaries = [{
            id: "electricity-boundary",
            stage_or_activity: "Vehicle fleet",
            category: "Electricity",
            sub_category: "Electricity",
            source: "Grid Electricity",
        }];

        renderHook(() => useRecurringPeriodRows({
            activeStageInstance: stageInstance,
            periodId: "period-2035",
            projectId: "project-1",
            reportingBoundaries: boundaries,
            apiRowToUiRow: (row) => ({ ...row }),
            updateRows: vi.fn(),
            updateElectricityRows,
        }));

        await waitFor(() => {
            const lastUpdate = updateElectricityRows.mock.calls.at(-1)?.[0];
            expect(typeof lastUpdate).toBe("function");
            expect((lastUpdate as (rows: DataEntryRow[]) => DataEntryRow[])([])).toEqual([expect.objectContaining({
                id: "__BOUNDARY_electricity-boundary__",
                reporting_boundary_id: "electricity-boundary",
                stage_or_activity: "Vehicle fleet",
                emission_source: "Grid Electricity",
                emissions_subcategory: "Electricity",
                unit_display: "MWh",
            })]);
        });
        expect(ActivityDataService.fetchRows).toHaveBeenCalledWith(
            "recurring-stage", "electricity", undefined, "period-2035",
        );
        expect(LookupsService.fetchBgmCategories).not.toHaveBeenCalled();
    });

    it("does not reload or clear period rows when equivalent boundary data is recreated", async () => {
        vi.mocked(ActivityDataService.fetchRows).mockResolvedValue([]);
        const boundaries = [{
            id: "electricity-boundary",
            stage_or_activity: "Vehicle fleet",
            category: "Electricity",
            sub_category: "Electricity",
            source: "Grid Electricity",
        }];
        const updateRows = vi.fn();
        const updateElectricityRows = vi.fn();
        const stageInstance = { id: "recurring-stage", stage: "RECURRING" as const };
        const apiRowToUiRow = (row: ActivityDataOut) => ({ ...row });
        const { rerender } = renderHook(
            ({ currentBoundaries }) => useRecurringPeriodRows({
                activeStageInstance: stageInstance,
                periodId: "period-1",
                projectId: "project-1",
                reportingBoundaries: currentBoundaries,
                apiRowToUiRow,
                updateRows,
                updateElectricityRows,
            }),
            { initialProps: { currentBoundaries: boundaries } },
        );
        await waitFor(() => expect(updateElectricityRows).toHaveBeenCalled());
        const callsAfterLoad = vi.mocked(ActivityDataService.fetchRows).mock.calls.length;
        const rowUpdatesAfterLoad = updateElectricityRows.mock.calls.length;

        rerender({ currentBoundaries: boundaries.map((boundary) => ({ ...boundary })) });

        expect(ActivityDataService.fetchRows).toHaveBeenCalledTimes(callsAfterLoad);
        expect(updateElectricityRows).toHaveBeenCalledTimes(rowUpdatesAfterLoad);
    });

    it("keeps an Electricity row saved while the period load is still in flight", async () => {
        let resolveElectricityRows!: (rows: never[]) => void;
        const electricityLoad = new Promise<never[]>((resolve) => {
            resolveElectricityRows = resolve;
        });
        vi.mocked(ActivityDataService.fetchRows).mockImplementation(async (_stageId, tableKey) =>
            tableKey === "electricity" ? electricityLoad : [],
        );
        const boundaries = [{
            id: "electricity-boundary",
            stage_or_activity: "Vehicle fleet",
            category: "Electricity",
            sub_category: "Electricity",
            source: "Grid Electricity",
        }];
        const stageInstance = { id: "recurring-stage", stage: "RECURRING" as const };
        const apiRowToUiRow = (row: ActivityDataOut) => ({ ...row });
        const ignoreRecurringRows = () => undefined;
        const { result } = renderHook(() => {
            const [electricityRows, setElectricityRows] = useState<DataEntryRow[]>([]);
            useRecurringPeriodRows({
                activeStageInstance: stageInstance,
                periodId: "period-2035",
                projectId: "project-1",
                reportingBoundaries: boundaries,
                apiRowToUiRow,
                updateRows: ignoreRecurringRows,
                updateElectricityRows: setElectricityRows,
            });
            return { electricityRows, setElectricityRows };
        });

        await waitFor(() => expect(ActivityDataService.fetchRows).toHaveBeenCalledWith(
            "recurring-stage", "electricity", undefined, "period-2035",
        ));
        act(() => result.current.setElectricityRows([{
            id: "saved-electricity-row",
            reporting_boundary_id: "electricity-boundary",
            stage_or_activity: "Vehicle fleet",
            emission_source: "Grid Electricity",
            quantity_mwh: 12,
            emissions_tco2e: 3,
        }]));

        await act(async () => resolveElectricityRows([]));

        expect(result.current.electricityRows).toEqual([
            expect.objectContaining({ id: "saved-electricity-row", quantity_mwh: 12 }),
        ]);
    });

    it("refreshes both period tables together without clearing current rows while requests are pending", async () => {
        let resolveG3!: (rows: ActivityDataOut[]) => void;
        let resolveElectricity!: (rows: ActivityDataOut[]) => void;
        const g3Load = new Promise<ActivityDataOut[]>((resolve) => { resolveG3 = resolve; });
        const electricityLoad = new Promise<ActivityDataOut[]>((resolve) => { resolveElectricity = resolve; });
        vi.mocked(ActivityDataService.fetchRows).mockImplementation(async (_stageId, tableKey) =>
            tableKey === "electricity" ? electricityLoad : g3Load,
        );
        const stageInstance = { id: "recurring-stage", stage: "RECURRING" as const };
        const apiRowToUiRow = (row: ActivityDataOut) => ({ id: row.id, _fromApi: true, ...row.extra_fields });
        const { result } = renderHook(() => {
            const [g3Rows, setG3Rows] = useState<DataEntryRow[]>([{ id: "old-g3", _fromApi: true }]);
            const [electricityRows, setElectricityRows] = useState<DataEntryRow[]>([{ id: "old-electricity", _fromApi: true }]);
            const updateG3Rows = useCallback((_key: "recurringG3", updater: React.SetStateAction<DataEntryRow[]>) => setG3Rows(updater), []);
            const refreshRows = useRecurringPeriodRows({
                activeStageInstance: stageInstance,
                periodId: "period-1",
                projectId: "project-1",
                reportingBoundaries: [],
                apiRowToUiRow,
                updateRows: updateG3Rows,
                updateElectricityRows: setElectricityRows,
            });
            return { g3Rows, electricityRows, refreshRows };
        });

        await waitFor(() => expect(ActivityDataService.fetchRows).toHaveBeenCalledTimes(2));
        expect(result.current.g3Rows).toEqual([{ id: "old-g3", _fromApi: true }]);
        expect(result.current.electricityRows).toEqual([{ id: "old-electricity", _fromApi: true }]);

        await act(async () => {
            resolveG3([{
                id: "new-g3",
                project_id: "project-1",
                project_stage_instance_id: "recurring-stage",
                ui_table_key: "recurringG3",
                quantity: 1,
                extra_fields: { stage_or_activity: "Temporary sites / camps" },
            } as ActivityDataOut]);
            resolveElectricity([{
                id: "new-electricity",
                project_id: "project-1",
                project_stage_instance_id: "recurring-stage",
                ui_table_key: "electricity",
                quantity: 10,
                extra_fields: { extra_fields: { stage_or_activity: "Temporary sites / camps" } },
            } as ActivityDataOut]);
            await result.current.refreshRows();
        });

        expect(ActivityDataService.fetchRows).toHaveBeenCalledWith("recurring-stage", "recurringG3", undefined, "period-1");
        expect(ActivityDataService.fetchRows).toHaveBeenCalledWith("recurring-stage", "electricity", undefined, "period-1");
        expect(result.current.g3Rows).toEqual([expect.objectContaining({ id: "new-g3" })]);
        expect(result.current.electricityRows).toEqual([expect.objectContaining({ id: "new-electricity" })]);
    });
});
