"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import Papa from "papaparse";
import * as XLSX from "xlsx";
import {
  ArrowLeft,
  Check,
  Database,
  Download,
  FileSpreadsheet,
  Play,
  RotateCcw,
  Upload,
} from "lucide-react";
import {
  analyzeImportHeaders,
  commitImportBatch,
  createImportJob,
  getImportJob,
  retryFailedImportRows,
  validateImportBatch,
  type ImportEntityType,
  type ImportHeaderAnalysis,
  type ImportJobRecord,
} from "@/lib/api/client";
import { useOrg } from "@/lib/hooks/useOrg";
import {
  clearImportPointer,
  clearStagedRows,
  loadImportPointer,
  readBatchFromIndexedDb,
  saveImportPointer,
  stageRowsInIndexedDb,
  type StagedImportPointer,
} from "@/lib/imports/idb-staging";
import PageHeader from "@/components/shared/PageHeader";
import { cn } from "@/lib/utils/cn";

const ENTITY_OPTIONS: { id: ImportEntityType; label: string; hint: string }[] = [
  { id: "CHART_OF_ACCOUNTS", label: "1. Chart of Accounts", hint: "Import account codes, names, and types first" },
  { id: "CUSTOMERS", label: "2. Customers", hint: "Customer master with NTN, STRN, province, and terms" },
  { id: "SUPPLIERS", label: "3. Suppliers", hint: "Vendor master with NTN, STRN, and filer status" },
  { id: "PRODUCTS", label: "4. Products / Inventory", hint: "SKU catalogue with prices, UOM, and FBR HS codes" },
  { id: "OPENING_BALANCES", label: "5. Opening Trial Balance", hint: "Balanced opening Dr/Cr cutover entry (must sum to 0.00 diff)" },
  { id: "FIXED_ASSETS", label: "6. Fixed Assets", hint: "PPE register with purchase cost, life, and depreciation method" },
  { id: "INVOICES", label: "7. Sales Invoices (Multi-line)", hint: "Grouped by invoice_ref so multi-line invoices never split" },
  { id: "PURCHASE_BILLS", label: "8. Purchase Bills (Multi-line)", hint: "Grouped by bill_ref so multi-line vendor bills never split" },
  { id: "JOURNAL_ENTRIES", label: "9. Historical Journals", hint: "Grouped by voucher_no with per-voucher Dr/Cr balance check" },
];

const BATCH_SIZE = 50;

async function sha256Hex(buffer: ArrayBuffer): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", buffer);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export default function ErpImportWizardPage() {
  const { org } = useOrg();
  const [entityType, setEntityType] = useState<ImportEntityType>("CUSTOMERS");
  const [analysis, setAnalysis] = useState<ImportHeaderAnalysis | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [sampleRows, setSampleRows] = useState<Record<string, unknown>[]>([]);
  const [pointer, setPointer] = useState<StagedImportPointer | null>(null);
  const [job, setJob] = useState<ImportJobRecord | null>(null);
  const [failedSample, setFailedSample] = useState<
    { row_index: number; status: string; error_message?: string | null; payload?: Record<string, unknown> }[]
  >([]);
  const [tbDiff, setTbDiff] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [phaseLabel, setPhaseLabel] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [resumeBanner, setResumeBanner] = useState<StagedImportPointer | null>(null);

  useEffect(() => {
    const saved = loadImportPointer();
    if (saved && org && saved.organizationId === org.organization_id) {
      setResumeBanner(saved);
    }
  }, [org]);

  const handleFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !org) return;
    setBusy(true);
    setError(null);
    setPhaseLabel("Parsing file locally into IndexedDB...");
    try {
      const buf = await file.arrayBuffer();
      const fileHash = await sha256Hex(buf);
      let parsedRows: Record<string, unknown>[] = [];
      let headers: string[] = [];

      if (file.name.toLowerCase().endsWith(".csv")) {
        const text = new TextDecoder("utf-8").decode(buf);
        const res = Papa.parse<Record<string, unknown>>(text, {
          header: true,
          skipEmptyLines: true,
        });
        parsedRows = res.data || [];
        headers = res.meta.fields || (parsedRows[0] ? Object.keys(parsedRows[0]) : []);
      } else {
        const wb = XLSX.read(buf, { type: "array" });
        const firstSheet = wb.Sheets[wb.SheetNames[0]];
        parsedRows = XLSX.utils.sheet_to_json<Record<string, unknown>>(firstSheet, { defval: "" });
        headers = parsedRows[0] ? Object.keys(parsedRows[0]) : [];
      }

      if (!parsedRows.length || !headers.length) {
        throw new Error("No data rows or column headers found in the uploaded file.");
      }

      const localKey = `${org.organization_id}:${fileHash.slice(0, 16)}:${Date.now()}`;
      await stageRowsInIndexedDb(localKey, parsedRows);

      const newPtr: StagedImportPointer = {
        localKey,
        jobId: null,
        organizationId: org.organization_id,
        entityType,
        filename: file.name,
        fileSha256: fileHash,
        headers,
        totalRows: parsedRows.length,
        lastValidatedBatch: 0,
        lastCommittedBatch: 0,
        updatedAt: new Date().toISOString(),
      };
      saveImportPointer(newPtr);
      setPointer(newPtr);
      setResumeBanner(null);
      setSampleRows(parsedRows.slice(0, 5));
      setJob(null);
      setFailedSample([]);
      setTbDiff(null);

      setPhaseLabel("Running AI header analysis (headers + 5 sample rows only)...");
      const headerRes = await analyzeImportHeaders({
        entity_type: entityType,
        headers,
        sample_rows: parsedRows.slice(0, 5),
      });
      setAnalysis(headerRes);
      setMapping(headerRes.proposed_mapping);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not parse file.");
    } finally {
      setBusy(false);
      setPhaseLabel(null);
    }
  };

  const runValidationBatches = useCallback(
    async (ptr: StagedImportPointer, activeJobId: string) => {
      let currentPtr = { ...ptr, jobId: activeJobId };
      for (let start = currentPtr.lastValidatedBatch * BATCH_SIZE; start < currentPtr.totalRows; start += BATCH_SIZE) {
        setPhaseLabel(
          `Validating rows ${start + 1} to ${Math.min(start + BATCH_SIZE, currentPtr.totalRows)} of ${currentPtr.totalRows}...`
        );
        const batch = await readBatchFromIndexedDb(currentPtr.localKey, start, BATCH_SIZE);
        if (!batch.length) break;
        const res = await validateImportBatch(activeJobId, batch);
        setTbDiff(res.trial_balance_diff);
        currentPtr = {
          ...currentPtr,
          lastValidatedBatch: Math.floor(start / BATCH_SIZE) + 1,
          updatedAt: new Date().toISOString(),
        };
        saveImportPointer(currentPtr);
        setPointer(currentPtr);
      }
      const details = await getImportJob(activeJobId);
      setJob(details.job);
      setFailedSample(details.failed_sample);
    },
    []
  );

  const handleCreateAndValidate = async () => {
    if (!pointer || !analysis) return;
    setBusy(true);
    setError(null);
    try {
      setPhaseLabel("Creating import job...");
      const { job: created } = await createImportJob({
        entity_type: analysis.entity_type,
        filename: pointer.filename,
        file_sha256: pointer.fileSha256,
        column_mapping: mapping,
        total_rows: pointer.totalRows,
      });
      setJob(created);
      await runValidationBatches(pointer, created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Validation failed.");
    } finally {
      setBusy(false);
      setPhaseLabel(null);
    }
  };

  const handleCommitBatches = async () => {
    if (!job || !pointer) return;
    setBusy(true);
    setError(null);
    try {
      const totalBatches = Math.ceil(pointer.totalRows / BATCH_SIZE);
      for (let b = pointer.lastCommittedBatch; b < totalBatches; b += 1) {
        setPhaseLabel(`Committing batch ${b + 1} of ${totalBatches} (per-row idempotent)...`);
        const res = await commitImportBatch(job.id);
        const updatedPtr: StagedImportPointer = {
          ...pointer,
          lastCommittedBatch: b + 1,
          updatedAt: new Date().toISOString(),
        };
        saveImportPointer(updatedPtr);
        setPointer(updatedPtr);
        if (res.committed === 0 && res.failed === 0) {
          break;
        }
      }
      const details = await getImportJob(job.id);
      setJob(details.job);
      setFailedSample(details.failed_sample);
      if (details.job.status === "COMPLETED") {
        await clearStagedRows(pointer.localKey);
        clearImportPointer();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Commit failed.");
    } finally {
      setBusy(false);
      setPhaseLabel(null);
    }
  };

  const handleResume = async () => {
    if (!resumeBanner) return;
    setPointer(resumeBanner);
    setEntityType(resumeBanner.entityType as ImportEntityType);
    setResumeBanner(null);
    if (resumeBanner.jobId) {
      setBusy(true);
      try {
        const details = await getImportJob(resumeBanner.jobId);
        setJob(details.job);
        setFailedSample(details.failed_sample);
        setTbDiff(details.job.trial_balance_diff);
        if (resumeBanner.lastValidatedBatch * BATCH_SIZE < resumeBanner.totalRows) {
          await runValidationBatches(resumeBanner, resumeBanner.jobId);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not resume import job.");
      } finally {
        setBusy(false);
        setPhaseLabel(null);
      }
    }
  };

  const downloadErrorsCsv = () => {
    if (!failedSample.length) return;
    const rows = failedSample.map((f) => ({
      row_index: f.row_index + 1,
      status: f.status,
      error_message: f.error_message || "",
      payload_json: JSON.stringify(f.payload || {}),
    }));
    const csv = Papa.unparse(rows);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${pointer?.filename || "import"}-errors.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="max-w-4xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-3">
        <Link href="/settings" className="text-sm text-ai-600 hover:text-ai-700 flex items-center gap-1.5">
          <ArrowLeft className="w-4 h-4" /> Back to Settings
        </Link>
      </div>

      <PageHeader
        title="AI-Assisted ERP Data Import"
        subtitle="Stage large CSV or Excel exports locally in IndexedDB, map columns once with AI, dry-run validate, and commit each transaction idempotently."
      />

      {resumeBanner && (
        <div className="bg-ai-50 border border-ai-200 rounded-2xl p-4 flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs text-text-primary">
            <strong>Interrupted import detected:</strong> {resumeBanner.filename} ({resumeBanner.totalRows} rows, {resumeBanner.entityType})
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleResume()}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-ai-500 text-white text-xs font-medium"
            >
              <RotateCcw className="w-3.5 h-3.5" /> Resume
            </button>
            <button
              type="button"
              onClick={() => {
                void clearStagedRows(resumeBanner.localKey);
                clearImportPointer();
                setResumeBanner(null);
              }}
              className="px-3 py-1.5 rounded-xl border border-border-default bg-bg-surface text-xs text-text-secondary"
            >
              Discard
            </button>
          </div>
        </div>
      )}

      {/* Step 1: Entity type & file upload */}
      <div className="bg-bg-surface rounded-2xl border border-border-subtle p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Database className="w-4 h-4 text-ai-600" />
          <h2 className="text-sm font-semibold text-text-primary">Step 1: Choose Data Type & Upload File</h2>
        </div>

        <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
          {ENTITY_OPTIONS.map((opt) => (
            <button
              key={opt.id}
              type="button"
              disabled={busy}
              onClick={() => setEntityType(opt.id)}
              className={cn(
                "text-left rounded-xl border p-3 transition-colors disabled:opacity-60",
                entityType === opt.id
                  ? "border-ai-300 bg-ai-50/60 ring-2 ring-ai-100"
                  : "border-border-subtle hover:border-ai-200"
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-text-primary">{opt.label}</span>
                {entityType === opt.id && <Check className="w-3.5 h-3.5 text-ai-600 shrink-0" />}
              </div>
              <p className="text-[11px] text-text-secondary mt-1">{opt.hint}</p>
            </button>
          ))}
        </div>

        <label className="flex items-center justify-center gap-2 px-4 py-6 rounded-xl border border-dashed border-border-default bg-bg-primary hover:border-ai-300 cursor-pointer text-xs text-text-secondary transition-colors">
          <Upload className="w-4 h-4" />
          <span>{pointer ? `Staged locally: ${pointer.filename} (${pointer.totalRows} rows)` : "Select .csv, .xlsx, or .xls export from Tally, QuickBooks, Xero, Odoo, or Excel"}</span>
          <input
            type="file"
            accept=".csv,.xlsx,.xls"
            className="hidden"
            disabled={busy}
            onChange={(e) => void handleFile(e)}
          />
        </label>
      </div>

      {/* Step 2: Column Mapping */}
      {analysis && pointer && !job && (
        <div className="bg-bg-surface rounded-2xl border border-border-subtle p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-text-primary">Step 2: Confirm Column Mapping</h2>
              <p className="text-xs text-text-secondary">
                Mapping source: {analysis.mapping_source === "ai_assisted" ? "AI header analyzer" : "Deterministic matcher"} (only headers + 5 sample rows inspected).
              </p>
            </div>
            <span className="text-xs text-text-muted">{pointer.totalRows} rows staged in IndexedDB</span>
          </div>

          <div className="grid sm:grid-cols-2 gap-3">
            {analysis.headers.map((col) => (
              <div key={col} className="flex items-center justify-between gap-2 rounded-xl border border-border-subtle bg-bg-primary px-3 py-2">
                <span className="text-xs font-medium text-text-primary truncate">{col}</span>
                <select
                  className="px-2 py-1 rounded-lg border border-border-default bg-bg-surface text-xs text-text-primary"
                  value={mapping[col] || ""}
                  disabled={busy}
                  onChange={(e) =>
                    setMapping((prev) => {
                      const next = { ...prev };
                      if (e.target.value) next[col] = e.target.value;
                      else delete next[col];
                      return next;
                    })
                  }
                >
                  <option value="">-- Ignore column --</option>
                  {analysis.allowed_fields.map((f) => (
                    <option key={f} value={f}>
                      {f}{analysis.required_fields.includes(f) ? " *" : ""}
                    </option>
                  ))}
                </select>
              </div>
            ))}
          </div>

          {sampleRows.length > 0 && (
            <div className="overflow-x-auto rounded-xl border border-border-subtle">
              <table className="w-full text-xs">
                <thead className="bg-bg-primary border-b border-border-subtle">
                  <tr>
                    {Object.values(mapping).map((tgt) => (
                      <th key={tgt} className="px-3 py-2 text-left font-medium text-text-secondary">{tgt}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {sampleRows.map((r, i) => (
                    <tr key={i} className="border-b border-border-subtle last:border-0">
                      {Object.entries(mapping).map(([src, tgt]) => (
                        <td key={tgt} className="px-3 py-1.5 text-text-primary truncate max-w-44">
                          {String(r[src] ?? "")}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <button
            type="button"
            disabled={busy}
            onClick={() => void handleCreateAndValidate()}
            className="inline-flex items-center gap-1.5 px-4 py-2 btn-3d btn-shine rounded-xl bg-ai-500 hover:bg-ai-600 text-white text-sm font-medium disabled:opacity-40"
          >
            <FileSpreadsheet className="w-4 h-4" />
            Validate in Batches ({BATCH_SIZE} rows/batch)
          </button>
        </div>
      )}

      {/* Step 3 & 4: Validation & Idempotent Batch Commit */}
      {job && (
        <div className="bg-bg-surface rounded-2xl border border-border-subtle p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-text-primary">
              Step 3 & 4: Dry-Run Validation & Idempotent Commit
            </h2>
            <span className="px-2.5 py-1 rounded-full text-xs font-medium bg-bg-primary border border-border-default">
              Status: {job.status}
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
            <div className="rounded-xl bg-bg-primary p-3 border border-border-subtle">
              <p className="text-text-muted">Total Rows</p>
              <p className="text-base font-semibold text-text-primary">{job.total_rows}</p>
            </div>
            <div className="rounded-xl bg-bg-primary p-3 border border-border-subtle">
              <p className="text-text-muted">Validated</p>
              <p className="text-base font-semibold text-text-primary">{job.validated_rows}</p>
            </div>
            <div className="rounded-xl bg-success-50 p-3 border border-success-200">
              <p className="text-success-700">Imported</p>
              <p className="text-base font-semibold text-success-800">{job.imported_rows}</p>
            </div>
            <div className="rounded-xl bg-error-50 p-3 border border-error-200">
              <p className="text-error-700">Invalid / Failed</p>
              <p className="text-base font-semibold text-error-800">{job.failed_rows}</p>
            </div>
          </div>

          {tbDiff !== null && (
            <p className={cn("text-xs rounded-xl px-3 py-2", tbDiff === 0 ? "bg-success-50 text-success-700" : "bg-error-50 text-error-700")}>
              Trial Balance Difference (Debit - Credit): {tbDiff.toFixed(2)} {tbDiff === 0 ? "(Balanced - ready to post)" : "(Must equal 0.00 before commit)"}
            </p>
          )}

          <div className="flex flex-wrap items-center gap-2.5">
            {job.status === "READY" || job.status === "IMPORTING" ? (
              <button
                type="button"
                disabled={busy || (tbDiff !== null && tbDiff !== 0)}
                onClick={() => void handleCommitBatches()}
                className="inline-flex items-center gap-1.5 px-4 py-2 btn-3d btn-shine rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-medium disabled:opacity-40"
              >
                <Play className="w-4 h-4" />
                Commit Valid Rows Individually
              </button>
            ) : null}

            {job.failed_rows > 0 && (
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  void (async () => {
                    setBusy(true);
                    setError(null);
                    try {
                      await retryFailedImportRows(job.id);
                      const details = await getImportJob(job.id);
                      setJob(details.job);
                      setFailedSample(details.failed_sample);
                    } catch (err) {
                      setError(err instanceof Error ? err.message : "Retry failed.");
                    } finally {
                      setBusy(false);
                    }
                  })();
                }}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-ai-200 bg-ai-50 text-xs font-medium text-ai-700"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                Retry Failed
              </button>
            )}

            {failedSample.length > 0 && (
              <button
                type="button"
                onClick={downloadErrorsCsv}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-border-default bg-bg-primary text-xs font-medium text-text-primary"
              >
                <Download className="w-3.5 h-3.5" />
                Download Error CSV ({failedSample.length})
              </button>
            )}
          </div>
        </div>
      )}

      {phaseLabel && <p className="text-xs text-ai-600">{phaseLabel}</p>}
      {error && <p className="text-xs text-error-600 bg-error-50 rounded-xl px-3 py-2">{error}</p>}
    </div>
  );
}
