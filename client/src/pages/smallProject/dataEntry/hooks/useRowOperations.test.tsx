import { act, renderHook } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import ActivityDataService from "@/services/ActivityData.service";
import type { ActivityDataOut } from "@/services/ActivityData.service";
import type { DataEntryRow } from "../dataEntryTypes";
import type { UploadKey } from "../stageConstants";
import { useRowOperations } from "./useRowOperations";

vi.mock("@/services/ActivityData.service", () => ({
    default: {
        createRow: vi.fn().mockResolvedValue({ id: "saved-row" }),
        deleteRow: vi.fn().mockResolvedValue(undefined),
    },
}));

function createParams() {
    return {
        activeStageInstance: null,
        projectId: "project-1",
        activeOptionId: null,
        activePeriod: null,
        constructionStartDate: "2020-03-15",
        constructionEndDate: "2025-10-31",
        opsStartYear: 2022,
        operationalLifeYears: 10,
        user: null,
        fugitiveList: [],
        getRows: () => [] as DataEntryRow[],
        updateRows: vi.fn(),
        setErrorForKey: vi.fn(),
        resolveMetricId: async (_row: DataEntryRow, _key: UploadKey) => null,
        apiRowToUiRow: (_row: ActivityDataOut) => ({} as DataEntryRow),
        computeEmissionsForRow: async (_key: UploadKey, _row: DataEntryRow) => null,
        getCalcConfig: (_key: UploadKey) => null,
        refreshOptionTotals: async () => undefined,
        recalcElectricitySiblings: async () => undefined,
    };
}

describe("useRowOperations validation", () => {
    it("deletes a Construction Component row and checks linked replacement rows", async () => {
        const params = createParams();
        const getRows = vi.fn((key: UploadKey) => key === "componentRepl"
            ? [{ id: "replacement-1", _syncedSourceId: "component-1" } as DataEntryRow]
            : []);
        params.getRows = getRows;
        const { result } = renderHook(() => useRowOperations(params));

        act(() => result.current.setDeleteTarget({ id: "component-1", tableKey: "component" }));
        await act(async () => result.current.doDeleteRow());

        expect(getRows).toHaveBeenCalledWith("componentRepl");
        expect(ActivityDataService.deleteRow).toHaveBeenCalledWith("component-1");
        expect(params.updateRows).toHaveBeenCalledWith("component", expect.any(Function));
    });

    it("saves recurring Electricity boundaries with period context and no row year", async () => {
        const params = createParams();
        params.activeStageInstance = { id: "recurring-stage", stage: "RECURRING" };
        params.activePeriod = {
            id: "period-2035",
            project_id: "project-1",
            stage_instance_id: "recurring-stage",
            frequency: "monthly",
            period_label: "July 2035",
            period_start_date: "2035-07-01",
            period_end_date: "2035-07-31",
            due_date: null,
            status: "in_progress",
            submitted_by: null,
            submitted_at: null,
            decision_by: null,
            decision_at: null,
            rejection_reason: null,
            reopen_requested_by: null,
            reopen_requested_at: null,
            reopen_reason: null,
            created_on: null,
            updated_on: null,
            period_emissions_tco2e: null,
            previous_period_emissions_tco2e: null,
            all_periods_emissions_tco2e: null,
        };
        const { result } = renderHook(() => useRowOperations(params));

        await act(async () => result.current.handleSaveBoundaryRow(
            "__BOUNDARY_boundary-1__",
            "electricity",
            {
                emission_source: "Grid Electricity",
                quantity_mwh: 25,
                year: 2035,
                stage_or_activity: "Vehicle fleet",
                _fromBoundary: true,
            },
            vi.fn(),
        ));

        expect(ActivityDataService.createRow).toHaveBeenCalledWith(expect.objectContaining({
            ui_table_key: "electricity",
            submission_period_id: "period-2035",
            quantity: 25,
            extra_fields: expect.objectContaining({ stage_or_activity: "Vehicle fleet" }),
        }));
        const payload = vi.mocked(ActivityDataService.createRow).mock.calls.at(-1)?.[0];
        expect(payload?.extra_fields).not.toHaveProperty("year");
    });

    it("refreshes totals after saving a reporting-boundary row", async () => {
        const params = createParams();
        params.activeStageInstance = { id: "recurring-stage", stage: "RECURRING" };
        params.activePeriod = {
            id: "period-1",
            project_id: "project-1",
            stage_instance_id: "recurring-stage",
            frequency: "monthly",
            period_label: "January 2025",
            period_start_date: "2025-01-01",
            period_end_date: "2025-01-31",
            due_date: null,
            status: "in_progress",
            submitted_by: null,
            submitted_at: null,
            decision_by: null,
            decision_at: null,
            rejection_reason: null,
            reopen_requested_by: null,
            reopen_requested_at: null,
            reopen_reason: null,
            created_on: null,
            updated_on: null,
            period_emissions_tco2e: null,
            previous_period_emissions_tco2e: null,
            all_periods_emissions_tco2e: null,
        };
        params.apiRowToUiRow = () => ({ id: "saved-row", _fromApi: true });
        const refreshOptionTotals = vi.fn().mockResolvedValue(undefined);
        params.refreshOptionTotals = refreshOptionTotals;
        const { result } = renderHook(() => useRowOperations(params));

        await act(async () => {
            await result.current.handleSaveBoundaryRow(
                "__BOUNDARY_boundary-1__",
                "recurringG3",
                { quantity: 1, _fromBoundary: true },
                vi.fn(),
            );
        });

        expect(ActivityDataService.createRow).toHaveBeenCalled();
        expect(refreshOptionTotals).toHaveBeenCalledOnce();
    });

    it("validates electricity years against their stage-specific year windows", () => {
        const { result } = renderHook(() => useRowOperations(createParams()));

        expect(result.current.validateElectricityYear("electricity", { year: 2019 })).toContain("between 2020 and 2025");
        expect(result.current.validateElectricityYear("electricity", { year: 2024 })).toBeNull();
        expect(result.current.validateElectricityYear("opEnergyElectricity", { year: 2032 })).toBeNull();
        expect(result.current.validateElectricityYear("component", { year: 1900 })).toBeNull();
    });

    it("rejects replacement life outside the project operational life", () => {
        const { result } = renderHook(() => useRowOperations(createParams()));

        expect(result.current.validateComponentReplLife("componentRepl", { life: 0 })).toContain("positive number");
        expect(result.current.validateComponentReplLife("componentRepl", { life: 11 })).toContain("operational life");
        expect(result.current.validateComponentReplLife("componentRepl", { life: 10 })).toBeNull();
        expect(result.current.validateComponentReplLife("component", { life: 20 })).toBeNull();
    });

    it("updates local row data for a non-calculating edit", async () => {
        const params = createParams();
        const initialRow: DataEntryRow = { id: "row-1", quantity: 2, _fromApi: false };
        const { result } = renderHook(() => {
            const [rows, setRows] = useState([initialRow]);
            return { rows, setRows, operations: useRowOperations(params) };
        });

        await act(async () => {
            await result.current.operations.onCellChange("asset", result.current.setRows)({
                id: "row-1",
                key: "quantity",
                value: 4,
                item: initialRow,
            });
        });

        expect(result.current.rows[0].quantity).toBe(4);
    });
});
