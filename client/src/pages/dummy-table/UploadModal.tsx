import React, { useEffect, useRef, useState } from "react";

export type UploadModalProps<T> = {
    open: boolean;
    onClose: () => void;
    parseFile: (file: File) => Promise<T[]>;
    validateRows: (rows: T[]) => Promise<{ validRows: T[]; errors: string[] }>;
    onSuccess: (rows: T[]) => Promise<void> | void;
    title?: string;
    /** Context supplied by legacy data-entry upload callers. */
    projectClass?: string | null;
    maxSizeMB?: number;
    accept?: string;
};

function ProgressBar({ value }: { value: number }) {
    return (
        <div className="w-full bg-neutral-200 rounded h-2">
            <div
                className="bg-primary h-2 rounded"
                style={{ width: `${Math.max(0, Math.min(100, value))}%` }}
            />
        </div>
    );
}

export function UploadModal<T>({
    open,
    onClose,
    parseFile,
    validateRows,
    onSuccess,
    title = "Upload dataset rows",
    maxSizeMB = 50,
    accept = ".csv,.xlsx",
}: UploadModalProps<T>) {
    const fileInputRef = useRef<HTMLInputElement>(null);
    const [file, setFile] = useState<File | null>(null);
    const [stage, setStage] = useState<"idle" | "parsing" | "validating" | "uploading" | "done" | "error">("idle");
    const [progress, setProgress] = useState(0);
    const [errors, setErrors] = useState<string[]>([]);
    const [validatedRows, setValidatedRows] = useState<T[] | null>(null);

    useEffect(() => {
        if (!open) {
            setFile(null);
            setErrors([]);
            setValidatedRows(null);
            setStage("idle");
            setProgress(0);
        }
    }, [open]);

    const pickFile = () => fileInputRef.current?.click();

    const onFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        const f = e.target.files?.[0] || null;
        e.target.value = "";
        if (!f) return;

        if (f.size > maxSizeMB * 1024 * 1024) {
            setErrors([`File too large. Max size is ${maxSizeMB} MB.`]);
            setStage("error");
            return;
        }
        setFile(f);
        setErrors([]);
        setValidatedRows(null);
        setStage("idle");
    };

    const validate = async (e?: React.MouseEvent<HTMLButtonElement>) => {
        e?.preventDefault();
        if (!file) return;

        try {
            setStage("parsing");
            setProgress(20);

            const parsed = await parseFile(file);

            setStage("validating");
            setProgress(50);

            const { validRows, errors } = await validateRows(parsed);
            if (errors.length) {
                setErrors(errors);
                setStage("error");
                setProgress(0);
                return;
            }

            if (!validRows.length) {
                setErrors(["No valid data rows found."]);
                setStage("error");
                setProgress(0);
                return;
            }
            setValidatedRows(validRows);
            setProgress(100);
            setStage("done");
        } catch (err: any) {
            setErrors([err?.message || "Upload failed"]);
            setStage("error");
            setProgress(0);
        }
    };

    const apply = async () => {
        if (!validatedRows?.length) return;
        try {
            setStage("uploading");
            setProgress(80);
            await onSuccess(validatedRows);
            setProgress(100);
            setStage("done");
            setTimeout(onClose, 600);
        } catch (err: any) {
            setErrors([err?.response?.data?.detail || err?.message || "Upload failed"]);
            setStage("error");
            setProgress(0);
        }
    };

    if (!open) return null;

    return (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50">
            <div className="bg-white rounded shadow-lg p-6 w-[80vw] h-[80vh] max-w-none overflow-y-auto">
                <h3 className="text-xl font-semibold mb-4">{title}</h3>
                <div className="rounded bg-amber-50 text-amber-900 border border-amber-200 px-3 py-2 mb-3">
                    <span className="font-medium">Uploading a file will overwrite the existing data</span>
                </div>

                <p className="text-sm text-gray-600 mb-4">
                    Max file size is 50 MB. Only <b>.xlsx</b> and <b>.csv</b> files are supported.
                </p>

                <button type="button" className="px-3 py-2 border cursor-pointer rounded" onClick={pickFile}>
                    Add file
                </button>
                {file && (
                    <div className="mt-3 text-sm">
                        <div className="mb-2 text-gray-800">{file.name}</div>
                        {(stage === "parsing" ||
                            stage === "validating" ||
                            stage === "uploading" ||
                            stage === "done") && <ProgressBar value={progress} />}
                    </div>
                )}
                <input ref={fileInputRef} type="file" accept={accept} aria-label="Upload file" onChange={onFileChange} style={{ display: "none" }} />

                {errors.length > 0 && (
                    <div className="mt-4 text-sm text-red-600">
                        <ul className="list-disc pl-5">
                            {errors.map((e, i) => <li key={`error-${i}`}>{e}</li>)}
                        </ul>
                    </div>
                )}

                {validatedRows && validatedRows.length > 0 && stage === "done" && (
                    <div className="mt-4">
                        <p className="mb-2 text-sm font-medium">Validated preview: {validatedRows.length} row(s)</p>
                        <div className="overflow-auto border rounded">
                            <table className="w-full text-xs"><thead><tr>
                                {Object.keys((validatedRows[0] as object) ?? {}).slice(0, 6).map(key => <th key={key} className="border-b p-1 text-left">{key}</th>)}
                            </tr></thead><tbody>
                                {validatedRows.map((row, index) => <tr key={index}>
                                    {Object.keys((validatedRows[0] as object) ?? {}).slice(0, 6).map(key => <td key={key} className="border-b p-1">{String((row as Record<string, unknown>)[key] ?? "")}</td>)}
                                </tr>)}
                            </tbody></table>
                        </div>
                    </div>
                )}

                <div className="flex justify-end gap-3 mt-6">
                    <button type="button" className="px-4 py-2 rounded border cursor-pointer" onClick={onClose}>
                        Cancel
                    </button>
                    <button type="button"
                        className={`px-4 py-2 text-white cursor-pointer rounded ${file ? "bg-primary" : "bg-gray-300"}`}
                        disabled={!file || stage === "parsing" || stage === "validating" || stage === "uploading"}
                        onClick={(e) => validatedRows ? void apply() : void validate(e)}
                    >
                        {validatedRows ? "Apply upload" : "Validate file"}
                    </button>
                </div>
            </div>
        </div>
    );
}
