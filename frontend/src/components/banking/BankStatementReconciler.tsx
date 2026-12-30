"use client";

import { useEffect, useState } from "react";
import Papa from "papaparse";
import * as XLSX from "xlsx";
import { CheckCircle2, FileSpreadsheet, Upload } from "lucide-react";
import {
  importBankStatement,
  postBankStatementLine,
  type BankStatementLineResult,
} from "@/lib/api/client";
import { createClient } from "@/lib/supabase/client";
import { formatCurrency } from "@/lib/utils/currency";
import { cn } from "@/lib/utils/cn";

interface SimpleAccount {
  id: string;
  code: string;
  name: string;
  account_type: string;
}

export default function BankStatementReconciler({
  bankAccountId,
  organizationId,
  currencyCode,
  onReconciled,
}: {
  bankAccountId: string;
  organizationId: string;
  currencyCode: string;
  onReconciled: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [lines, setLines] = useState<BankStatementLineResult[] | null>(null);
  const [summary, setSummary] = useState<{ matched: number; unmatched: number } | null>(null);
  const [accounts, setAccounts] = useState<SimpleAccount[]>([]);
  const [pickedAccounts, setPickedAccounts] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const supabase = createClient();
    supabase
      .from("accounts")
      .select("id, code, name, account_type")
      .eq("organization_id", organizationId)
      .eq("is_active", true)
      .eq("is_control_account", false)
      .order("code")
      .then(({ data }) => setAccounts((data as SimpleAccount[]) ?? []));
  }, [organizationId]);

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      const buf = await file.arrayBuffer();
      let rawRows: Record<string, unknown>[] = [];
      if (file.name.toLowerCase().endsWith(".csv")) {
        const text = new TextDecoder("utf-8").decode(buf);
        rawRows = Papa.parse<Record<string, unknown>>(text, { header: true, skipEmptyLines: true }).data || [];
      } else {
        const wb = XLSX.read(buf, { type: "array" });
        rawRows = XLSX.utils.sheet_to_json<Record<string, unknown>>(wb.Sheets[wb.SheetNames[0]], { defval: "" });
      }

      const normalized = rawRows.map((r) => {
        const lower: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(r)) {
          lower[k.trim().toLowerCase()] = v;
        }
        return {
          transaction_date: lower.date ?? lower["transaction date"] ?? lower["value date"] ?? "",
          description: lower.description ?? lower.particulars ?? lower.narration ?? lower.details ?? "",
          reference: lower.reference ?? lower["ref no"] ?? lower["cheque no"] ?? "",
          debit: lower.debit ?? lower.withdrawal ?? lower.dr ?? 0,
          credit: lower.credit ?? lower.deposit ?? lower.cr ?? 0,
          amount: lower.amount ?? 0,
          balance_after: lower.balance ?? lower["running balance"] ?? null,
        };
      });

      const res = await importBankStatement(bankAccountId, {
        file_name: file.name,
        lines: normalized,
      });
      setLines(res.lines);
      setSummary({ matched: res.matched_count, unmatched: res.unmatched_count });
      if (res.matched_count > 0) onReconciled();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not import bank statement.");
    } finally {
      setBusy(false);
    }
  };

  const handlePostLine = async (line: BankStatementLineResult) => {
    const counterId = pickedAccounts[line.id];
    if (!counterId) {
      setError("Select a counter GL account before posting.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await postBankStatementLine(line.id, {
        counter_account_id: counterId,
        description: line.description ?? undefined,
      });
      setLines((prev) =>
        prev
          ? prev.map((l) => (l.id === line.id ? { ...l, is_matched: true } : l))
          : null
      );
      setSummary((prev) =>
        prev ? { matched: prev.matched + 1, unmatched: Math.max(0, prev.unmatched - 1) } : prev
      );
      onReconciled();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not post statement line.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mb-3 rounded-xl border border-border-subtle bg-bg-surface p-3.5 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FileSpreadsheet className="w-4 h-4 text-sky-600" />
          <span className="text-xs font-semibold text-text-primary">
            Bank Statement Import & Auto-Reconciliation
          </span>
          {summary && (
            <span className="text-[11px] text-text-secondary">
              ({summary.matched} auto-matched, {summary.unmatched} unmatched)
            </span>
          )}
        </div>
        <label className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-border-default bg-bg-primary hover:border-ai-300 text-xs font-medium text-text-primary cursor-pointer">
          <Upload className="w-3.5 h-3.5" />
          <span>{busy ? "Matching..." : "Upload Statement (.csv/.xlsx)"}</span>
          <input
            type="file"
            accept=".csv,.xlsx,.xls"
            className="hidden"
            disabled={busy}
            onChange={(e) => void handleUpload(e)}
          />
        </label>
      </div>

      {error && <p className="text-xs text-error-600">{error}</p>}

      {lines && lines.length > 0 && (
        <div className="overflow-x-auto max-h-64 overflow-y-auto rounded-lg border border-border-subtle">
          <table className="w-full text-xs">
            <thead className="bg-bg-primary border-b border-border-subtle">
              <tr>
                <th className="px-2.5 py-1.5 text-left font-medium text-text-muted">Date</th>
                <th className="px-2.5 py-1.5 text-left font-medium text-text-muted">Description</th>
                <th className="px-2.5 py-1.5 text-right font-medium text-text-muted">Amount</th>
                <th className="px-2.5 py-1.5 text-left font-medium text-text-muted">Reconcile Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {lines.map((ln) => (
                <tr key={ln.id}>
                  <td className="px-2.5 py-1.5 text-text-secondary whitespace-nowrap">{ln.transaction_date}</td>
                  <td className="px-2.5 py-1.5 text-text-primary max-w-56 truncate">{ln.description || "-"}</td>
                  <td
                    className={cn(
                      "px-2.5 py-1.5 text-right font-medium whitespace-nowrap",
                      ln.direction === "IN" ? "text-success-600" : "text-error-600"
                    )}
                  >
                    {ln.direction === "IN" ? "+" : "-"}
                    {formatCurrency(ln.amount, currencyCode)}
                  </td>
                  <td className="px-2.5 py-1.5">
                    {ln.is_matched ? (
                      <span className="inline-flex items-center gap-1 text-success-700 font-medium">
                        <CheckCircle2 className="w-3.5 h-3.5" /> Reconciled
                      </span>
                    ) : (
                      <div className="flex items-center gap-1.5">
                        <select
                          className="px-2 py-1 rounded-md border border-border-default bg-bg-primary text-[11px] max-w-44"
                          value={pickedAccounts[ln.id] || ""}
                          onChange={(e) =>
                            setPickedAccounts((p) => ({ ...p, [ln.id]: e.target.value }))
                          }
                        >
                          <option value="">Pick counter account...</option>
                          {accounts.map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.code} - {a.name}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handlePostLine(ln)}
                          className="px-2 py-1 rounded-md bg-ai-500 hover:bg-ai-600 text-white text-[11px] font-medium disabled:opacity-40"
                        >
                          Post
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
