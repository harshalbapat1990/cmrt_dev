import { useCallback, useEffect, useRef } from "react";
import type { SetStateAction } from "react";
import ActivityDataService, { type ActivityDataOut } from "@/services/ActivityData.service";
import LookupsService from "@/services/Lookups.service";
import type { DataEntryRow, LookupChoice, ReportingBoundary, StageInstance } from "../dataEntryTypes";
import { GRADE34_IDS } from "../rowTransforms";

interface Params {
    activeStageInstance: StageInstance | null;
    periodId: string | null;
    projectId: string;
    reportingBoundaries: ReportingBoundary[];
    apiRowToUiRow: (row: ActivityDataOut) => DataEntryRow;
    updateRows: (key: "recurringG3", rows: SetStateAction<DataEntryRow[]>) => void;
    updateElectricityRows?: (rows: SetStateAction<DataEntryRow[]>) => void;
}

/** Loads recurring emissions rows and creates blank rows for uncovered boundaries. */
export function useRecurringPeriodRows({
    activeStageInstance,
    periodId,
    projectId,
    reportingBoundaries,
    apiRowToUiRow,
    updateRows,
    updateElectricityRows,
}: Params): () => Promise<void> {
    const reportingBoundariesRef = useRef(reportingBoundaries);
    reportingBoundariesRef.current = reportingBoundaries;
    const requestVersion = useRef(0);
    const boundarySignature = JSON.stringify(reportingBoundaries.map((boundary) => [
        boundary.id,
        boundary.stage_or_activity,
        boundary.category,
        boundary.sub_category,
        boundary.source,
    ]));
    const stageInstanceId = activeStageInstance?.id ?? null;
    const activeContext = useRef({ stageInstanceId, periodId, projectId });
    activeContext.current = { stageInstanceId, periodId, projectId };

    const refreshRows = useCallback(async () => {
        if (!stageInstanceId || !periodId) return;
        if (activeContext.current.stageInstanceId !== stageInstanceId
            || activeContext.current.periodId !== periodId
            || activeContext.current.projectId !== projectId) return;
        const version = ++requestVersion.current;
        const currentBoundaries = reportingBoundariesRef.current;
        try {
            const [rawRows, electricityRaw] = await Promise.all([
                ActivityDataService.fetchRows(stageInstanceId, "recurringG3", undefined, periodId),
                ActivityDataService.fetchRows(stageInstanceId, "electricity", undefined, periodId),
            ]);
            if (version !== requestVersion.current
                || activeContext.current.stageInstanceId !== stageInstanceId
                || activeContext.current.periodId !== periodId
                || activeContext.current.projectId !== projectId) return;

            const rows = (Array.isArray(rawRows) ? rawRows : []).map(apiRowToUiRow);
            const existingBoundaryIds = new Set(rows.map((row) =>
                row.reporting_boundary_id ?? row.extra_fields?.reporting_boundary_id,
            ).filter((id): id is string => Boolean(id)));
            const placeholders = await Promise.all(currentBoundaries
                .filter((boundary) => boundary.category.trim().toLowerCase() !== "electricity" && !existingBoundaryIds.has(boundary.id))
                .map((boundary) => createBoundaryPlaceholder(boundary, projectId)));

            const electricityRows = (Array.isArray(electricityRaw) ? electricityRaw : []).map((apiRow) => {
                const row = apiRowToUiRow(apiRow);
                delete row.year;
                if (row.extra_fields) {
                    row.extra_fields = { ...row.extra_fields };
                    delete row.extra_fields.year;
                }
                return row;
            });
            const existingElectricityBoundaryIds = new Set(electricityRows.map((row) =>
                row.reporting_boundary_id ?? row.extra_fields?.reporting_boundary_id,
            ).filter((id): id is string => Boolean(id)));
            const electricityPlaceholders = currentBoundaries
                .filter((boundary) => boundary.category.trim().toLowerCase() === "electricity" && !existingElectricityBoundaryIds.has(boundary.id))
                .map((boundary) => electricityBoundaryRow(boundary));

            if (version !== requestVersion.current
                || activeContext.current.stageInstanceId !== stageInstanceId
                || activeContext.current.periodId !== periodId
                || activeContext.current.projectId !== projectId) return;
            updateRows("recurringG3", (currentRows) => replacePeriodRows(currentRows, rows, placeholders));
            updateElectricityRows?.((currentRows) => replacePeriodRows(currentRows, electricityRows, electricityPlaceholders));
        } catch (error) {
            if (version === requestVersion.current) throw error;
        }
    }, [stageInstanceId, periodId, projectId, apiRowToUiRow, updateRows, updateElectricityRows]);

    useEffect(() => {
        if (!stageInstanceId || !periodId) return;
        void refreshRows().catch((error) => console.error("Failed to load recurring period rows:", error));
        return () => { requestVersion.current += 1; };
    }, [stageInstanceId, periodId, boundarySignature, refreshRows]);

    return refreshRows;
}

/** Replace server rows after a successful refresh, retaining unsaved local drafts. */
function replacePeriodRows(
    currentRows: DataEntryRow[],
    loadedRows: DataEntryRow[],
    placeholders: DataEntryRow[],
): DataEntryRow[] {
    const loadedIds = new Set(loadedRows.map((row) => row.id).filter((id): id is string => typeof id === "string"));
    const loadedBoundaryIds = new Set(
        loadedRows.map((row) => row.reporting_boundary_id ?? row.extra_fields?.reporting_boundary_id)
            .filter((id): id is string => typeof id === "string"),
    );
    const localRows = currentRows.filter((row) => {
        if (row._fromApi || (typeof row.id === "string" && row.id.startsWith("__BOUNDARY_"))) return false;
        const boundaryId = row.reporting_boundary_id ?? row.extra_fields?.reporting_boundary_id;
        return !(boundaryId && (loadedBoundaryIds.has(boundaryId) || currentRows.some((candidate) =>
            candidate !== row
            && candidate.id !== row.id
            && (candidate.reporting_boundary_id ?? candidate.extra_fields?.reporting_boundary_id) === boundaryId
            && !candidate._fromBoundary
            && !String(candidate.id ?? "").startsWith("__BOUNDARY_"),
        ))) && !(typeof row.id === "string" && loadedIds.has(row.id));
    });
    const localBoundaryIds = new Set(localRows
        .map((row) => row.reporting_boundary_id ?? row.extra_fields?.reporting_boundary_id)
        .filter((id): id is string => typeof id === "string"));
    const missingPlaceholders = placeholders.filter((row) => {
        const boundaryId = row.reporting_boundary_id ?? row.extra_fields?.reporting_boundary_id;
        return !boundaryId || (!loadedBoundaryIds.has(boundaryId) && !localBoundaryIds.has(boundaryId));
    });
    return [...loadedRows, ...localRows, ...missingPlaceholders];
}

function electricityBoundaryRow(boundary: ReportingBoundary): DataEntryRow {
    return {
        id: `__BOUNDARY_${boundary.id}__`,
        _fromBoundary: true,
        reporting_boundary_id: boundary.id,
        stage_or_activity: boundary.stage_or_activity,
        emissions_category: "Electricity",
        emissions_subcategory: "Electricity",
        emission_source: boundary.source ?? "",
        quantity_mwh: null,
        unit_display: "MWh",
        unit_code: "MWh",
        emissions_tco2e: null,
        total_emissions_tco2e: null,
    };
}

async function createBoundaryPlaceholder(boundary: ReportingBoundary, projectId: string): Promise<DataEntryRow> {
    const normalize = (value: string) => value.trim().toLowerCase();
    const matchByName = (raw: string, list: LookupChoice[]) =>
        list.find((choice) => normalize(choice.name ?? choice.label ?? "") === normalize(raw));
    try {
        const categories = await LookupsService.fetchBgmCategories(GRADE34_IDS, projectId);
        const category = matchByName(boundary.category, categories);
        const categoryId = category?.id ?? category?.value ?? null;
        let subcategoryId: string | null = null;
        if (categoryId) {
            const subcategories = await LookupsService.fetchBgmSubcategories(GRADE34_IDS, categoryId, projectId);
            const subcategory = matchByName(boundary.sub_category, subcategories);
            subcategoryId = subcategory?.id ?? subcategory?.value ?? null;
        }
        let sourceId: string | null = null;
        if (subcategoryId && boundary.source) {
            const sources = await LookupsService.fetchBgmSources(GRADE34_IDS, subcategoryId, projectId);
            const source = matchByName(boundary.source, sources);
            sourceId = source?.id ?? source?.value ?? null;
        }
        return boundaryRow(boundary, categoryId, subcategoryId, sourceId);
    } catch {
        return boundaryRow(boundary, null, null, null);
    }
}

function boundaryRow(
    boundary: ReportingBoundary,
    categoryId: string | null,
    subcategoryId: string | null,
    sourceId: string | null,
): DataEntryRow {
    return {
        id: `__BOUNDARY_${boundary.id}__`,
        _fromBoundary: true,
        reporting_boundary_id: boundary.id,
        emissions_category: boundary.category,
        emissions_subcategory: boundary.sub_category,
        emissions_source_name: boundary.source ?? "",
        emissions_category_id: categoryId,
        emissions_subcategory_id: subcategoryId,
        emissions_source: sourceId,
        unit_code: null,
        unit_id: null,
        quantity: null,
        emissions_tco2e: null,
        total_emissions_tco2e: null,
    };
}
