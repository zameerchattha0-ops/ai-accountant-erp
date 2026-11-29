"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Plus, Search, Trash2, Printer } from "lucide-react";
import { createClient } from "@/lib/supabase/client";
import { useOrg } from "@/lib/hooks/useOrg";
import { useServerList } from "@/lib/hooks/useServerList";
import { documentOrFilter, ilikeAny, sanitizeSearch } from "@/lib/lists/logic";
import { formatCurrency } from "@/lib/utils/currency";
import AccountCombobox from "@/components/shared/AccountCombobox";
import Modal from "@/components/shared/Modal";
import PageHeader from "@/components/shared/PageHeader";
import Pagination from "@/components/shared/Pagination";
import DraftDeleteButton from "@/components/shared/DraftDeleteButton";
import StatusMenu from "@/components/shared/StatusMenu";
import PartyCombobox from "@/components/shared/PartyCombobox";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/shared/States";
import type { PurchaseBill, Account } from "@/lib/types/entities";

const inputCls =
  "w-full px-3 py-2 rounded-xl bg-bg-primary border border-border-default text-sm text-text-primary placeholder:text-text-muted focus:outline-none focus:ring-2 focus:ring-ai-100 focus:border-ai-300 transition-colors";

interface LineDraft {
  description: string;
  quantity: string;
  unit_price: string;
  expense_account_id: string;
}

interface BillForm {
  supplier_id: string;
  bill_date: string;
  payment_terms_days: string;
  supplier_invoice_ref: string;
  notes: string;
  lines: LineDraft[];
}

const today = () => new Date().toISOString().slice(0, 10);
const addDays = (dateStr: string, days: number) => {
  const d = new Date(dateStr);
  d.setDate(d.getDate() + days);
  return d.toISOString().slice(0, 10);
};

type BillRow = PurchaseBill & {
  supplier?: { name?: string } | { name?: string }[] | null;
  source_grn_number?: string | null;
  source_po_number?: string | null;
  source_rfq_number?: string | null;
};
type AccountOption = Pick<Account, "id" | "code" | "name" | "account_type" | "parent_account_id">;

export default function PurchaseBillsPage() {
  const { org, loading: orgLoading } = useOrg();
  const [statusFilter, setStatusFilter] = useState("ALL");

  const [expenseAccounts, setExpenseAccounts] = useState<AccountOption[]>([]);
  const [modalOpen, setModalOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [form, setForm] = useState<BillForm>({
    supplier_id: "",
    bill_date: today(),
    payment_terms_days: "30",
    supplier_invoice_ref: "",
    notes: "",
    lines: [{ description: "", quantity: "1", unit_price: "", expense_account_id: "" }],
  });

  // SERVER-SIDE LIST: status + search (bill number, supplier ref, matching
  // supplier) run in the database; the browser holds one page of rows (§4–§6).
  const {
    rows, error, refreshing, search, setSearch,
    page, setPage, pageSize, count, refresh,
  } = useServerList<BillRow>({
    enabled: !!org,
    filters: [statusFilter],
    fetchPage: async ({ page, pageSize, search, signal }) => {
      if (!org) return { rows: [], count: 0 };
      const supabase = createClient();

      let partyIds: string[] = [];
      if (sanitizeSearch(search)) {
        const { data: matches } = await supabase
          .from("suppliers")
          .select("id")
          .eq("organization_id", org.organization_id)
          .or(ilikeAny(["name", "supplier_code"], search))
          .limit(200)
          .abortSignal(signal);
        partyIds = (matches ?? []).map((m) => (m as { id: string }).id);
      }

      let query = supabase
        .from("purchase_bills")
        .select(
          "id, bill_number, supplier_id, supplier_invoice_ref, source_order_id, source_rfq_id, source_po_id, source_grn_id, status, bill_date, total, amount_paid, currency_code, created_at, supplier:suppliers(name)",
          { count: "exact" }
        )
        .eq("organization_id", org.organization_id)
        .order("created_at", { ascending: false })
        .order("id", { ascending: true })
        .range(page * pageSize, page * pageSize + pageSize - 1)
        .abortSignal(signal);
      if (statusFilter !== "ALL") query = query.eq("status", statusFilter);
      const expr = documentOrFilter(
        ["bill_number", "supplier_invoice_ref"],
        "supplier_id",
        search,
        partyIds
      );
      if (expr) query = query.or(expr);
      const { data, error: dbError, count: total } = await query;
      if (dbError) throw new Error(dbError.message || "Failed to load purchase bills.");

      const rawBills = (data ?? []) as unknown as BillRow[];
      const linkedOrderIds = Array.from(
        new Set(
          rawBills.flatMap((b) =>
            [b.source_order_id, b.source_grn_id, b.source_po_id, b.source_rfq_id].filter(
              (x): x is string => Boolean(x)
            )
          )
        )
      );
      const orderNumById = new Map<string, string>();
      if (linkedOrderIds.length > 0) {
        const { data: poRefs } = await supabase
          .from("purchase_orders")
          .select("id, po_number")
          .eq("organization_id", org.organization_id)
          .in("id", linkedOrderIds)
          .abortSignal(signal);
        for (const r of (poRefs ?? []) as { id: string; po_number: string }[]) {
          orderNumById.set(r.id, r.po_number);
        }
      }

      const enriched = rawBills.map((b) => ({
        ...b,
        source_grn_number: b.source_grn_id ? orderNumById.get(b.source_grn_id) ?? null : null,
        source_po_number: b.source_po_id ? orderNumById.get(b.source_po_id) ?? null : null,
        source_rfq_number: b.source_rfq_id ? orderNumById.get(b.source_rfq_id) ?? null : null,
      }));
      return { rows: enriched, count: total ?? null };
    },
  });

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const q = params.get("search");
    if (q) setSearch(q);
  }, [setSearch]);

  const shownError = error ?? actionError;
  const afterMutation = () => {
    setActionError(null);
    refresh();
  };

  useEffect(() => {
    if (!org) return;
    const supabase = createClient();
    supabase
      .from("accounts")
      .select("id, code, name, account_type, parent_account_id")
      .eq("organization_id", org.organization_id)
      .eq("account_type", "EXPENSE")
      .eq("is_active", true)
      .order("code")
      .then(({ data }) => setExpenseAccounts((data as AccountOption[]) ?? []));
  }, [org]);

  const total = useMemo(
    () => form.lines.reduce((s, l) => s + (Number(l.quantity) || 0) * (Number(l.unit_price) || 0), 0),
    [form.lines]
  );

  const setLine = (i: number, patch: Partial<LineDraft>) =>
    setForm((f) => ({
      ...f,
      lines: f.lines.map((l, idx) => (idx === i ? { ...l, ...patch } : l)),
    }));

  const handleSave = async () => {
    if (!org || !form.supplier_id) { setFormError("Select a supplier"); return; }
    const validLines = form.lines.filter(
      (l) => l.description.trim() && Number(l.quantity) > 0 && Number(l.unit_price) >= 0
    );
    if (validLines.length === 0) { setFormError("Add at least one line"); return; }

    setSaving(true);
    setFormError(null);
    const supabase = createClient();
    const { data: { user } } = await supabase.auth.getUser();
    const subtotal = validLines.reduce((s, l) => s + Number(l.quantity) * Number(l.unit_price), 0);
    const terms = Number(form.payment_terms_days) || 0;

    const { data: bill, error: insertError } = await supabase
      .from("purchase_bills")
      .insert({
        organization_id: org.organization_id,
        supplier_id: form.supplier_id,
        status: "DRAFT",
        bill_date: form.bill_date,
        due_date: terms > 0 ? addDays(form.bill_date, terms) : null,
        payment_terms_days: terms > 0 ? terms : null,
        supplier_invoice_ref: form.supplier_invoice_ref.trim() || null,
        currency_code: org.base_currency_code,
        subtotal,
        discount_total: 0,
        tax_total: 0,
        total: subtotal,
        amount_paid: 0,
        notes: form.notes.trim() || null,
        created_by: user?.id ?? null,
      })
      .select("id")
      .single();

    if (insertError || !bill) {
      setSaving(false);
      setFormError(insertError?.message ?? "Failed to create bill");
      return;
    }

    const { error: itemsError } = await supabase.from("purchase_bill_items").insert(
      validLines.map((l, i) => ({
        organization_id: org.organization_id,
        bill_id: bill.id,
        line_number: i + 1,
        description: l.description.trim(),
        quantity: Number(l.quantity),
        unit_price: Number(l.unit_price),
        discount_amount: 0,
        tax_amount: 0,
        line_total: Number(l.quantity) * Number(l.unit_price),
        expense_account_id: l.expense_account_id || null,
      }))
    );

    setSaving(false);
    if (itemsError) { setFormError(itemsError.message); return; }
    setModalOpen(false);
    setForm({
      supplier_id: "", bill_date: today(), payment_terms_days: "30",
      supplier_invoice_ref: "", notes: "",
      lines: [{ description: "", quantity: "1", unit_price: "", expense_account_id: "" }],
    });
    refresh();
  };

  return (
    <div className="max-w-6xl mx-auto space-y-6">
      <PageHeader
        title="Purchase Bills"
        subtitle="Supplier bills you've recorded"
        actions={
          <button
            onClick={() => { setFormError(null); setModalOpen(true); }}
            className="flex items-center gap-1.5 px-4 py-2 btn-3d btn-shine rounded-xl bg-ai-500 hover:bg-ai-600 text-white text-sm font-medium transition-colors"
          >
            <Plus className="w-4 h-4" /> New Bill
          </button>
        }
      />

      <div className="flex flex-col sm:flex-row gap-3">
        <div className="relative flex-1 max-w-sm">
          <Search className="w-4 h-4 text-text-muted absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            id="purchase-bills-search"
            name="purchase-bills-search"
            className={`${inputCls} pl-9`}
            placeholder="Search by number or supplier…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            aria-label="Search purchase bills"
          />
        </div>
        <select
          id="purchase-bills-status"
          name="purchase-bills-status"
          className={`${inputCls} max-w-40`}
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          aria-label="Filter by status"
        >
          {["ALL", "DRAFT", "OPEN", "PARTIALLY_PAID", "PAID", "OVERDUE", "VOIDED"].map((s) => (
            <option key={s} value={s}>{s === "ALL" ? "All statuses" : s}</option>
          ))}
        </select>
      </div>

      {orgLoading || (!rows && !shownError) ? (
        <TableSkeleton cols={6} />
      ) : shownError ? (
        <ErrorState message={shownError} onRetry={afterMutation} />
      ) : (rows ?? []).length === 0 ? (
        <EmptyState
          title={search || statusFilter !== "ALL" ? "No bills match your filters" : "No purchase bills yet"}
          hint={search ? undefined : "Record one here, or tell the AI: \"I bought a laptop from ABC Computers for Rs. 150,000 on credit\"."}
        />
      ) : (
        <div className={`bg-bg-surface rounded-2xl border border-border-subtle overflow-x-auto transition-opacity ${refreshing ? "opacity-60" : ""}`}>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[11px] uppercase tracking-wide text-text-muted border-b border-border-subtle">
                <th className="px-4 py-3 font-medium">Number</th>
                <th className="px-4 py-3 font-medium">Supplier</th>
                <th className="px-4 py-3 font-medium">Ref / Traceability</th>
                <th className="px-4 py-3 font-medium">Date</th>
                <th className="px-4 py-3 font-medium text-right">Total</th>
                <th className="px-4 py-3 font-medium text-right">Balance</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium text-right print:hidden">Actions</th>
              </tr>
            </thead>
            <tbody>
              {(rows ?? []).map((bill) => {
                const supplierName = Array.isArray(bill.supplier)
                  ? bill.supplier[0]?.name
                  : bill.supplier?.name;
                const balance = bill.total - bill.amount_paid;
                const chainLinks = [
                  bill.source_grn_number
                    ? { label: bill.source_grn_number, tab: "RECEIVED" }
                    : null,
                  bill.source_po_number
                    ? { label: bill.source_po_number, tab: "ORDERED" }
                    : null,
                  bill.source_rfq_number
                    ? { label: bill.source_rfq_number, tab: "RFQ" }
                    : null,
                ].filter((x): x is { label: string; tab: string } => Boolean(x));

                return (
                  <tr key={bill.id} className="border-b border-border-subtle/60 last:border-0 hover:bg-bg-muted/50 transition-colors">
                    <td className="px-4 py-3">
                      <Link
                        href={`/purchases/bills/${bill.id}`}
                        className="font-medium text-ai-600 hover:text-ai-700 tabular-nums transition-colors"
                      >
                        {bill.bill_number}
                      </Link>
                    </td>
                    <td className="px-4 py-3 text-text-primary">{supplierName ?? "-"}</td>
                    <td className="px-4 py-3 text-text-secondary">
                      <div>{bill.supplier_invoice_ref ?? "-"}</div>
                      {chainLinks.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1 mt-0.5 text-[10.5px] text-text-muted">
                          {chainLinks.map((lnk, idx) => (
                            <span key={`${lnk.tab}-${lnk.label}`} className="inline-flex items-center gap-1">
                              {idx > 0 && <span>←</span>}
                              <Link
                                href={`/purchases/orders?tab=${lnk.tab}&doc=${encodeURIComponent(lnk.label)}`}
                                className="font-mono text-ai-600 hover:underline"
                              >
                                {lnk.label}
                              </Link>
                            </span>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 text-text-secondary tabular-nums">{bill.bill_date}</td>
                    <td className="px-4 py-3 text-right text-text-primary tabular-nums font-medium">
                      {formatCurrency(bill.total, bill.currency_code)}
                    </td>
                    <td className="px-4 py-3 text-right text-text-secondary tabular-nums">
                      {balance > 0.005 ? formatCurrency(balance, bill.currency_code) : "-"}
                    </td>
                    <td className="px-4 py-3">
                      <StatusMenu
                        table="purchase_bills"
                        documentId={bill.id}
                        status={bill.status}
                        transitions={{
                          DRAFT: ["OPEN"],
                          OPEN: ["VOIDED"],
                        }}
                        onUpdated={afterMutation}
                        onError={setActionError}
                      />
                    </td>
                    <td className="px-4 py-3 text-right print:hidden">
                      {bill.status === "DRAFT" && (
                        <DraftDeleteButton
                          table="purchase_bills"
                          documentId={bill.id}
                          label="draft bill"
                          onDeleted={afterMutation}
                          onError={setActionError}
                        />
                      )}
                      <Link
                        href={`/purchases/bills/${bill.id}`}
                        aria-label={`Print bill ${bill.bill_number}`}
                        className="inline-flex items-center gap-1 ml-3 text-xs font-medium text-text-muted hover:text-ai-600 transition-colors"
                      >
                        <Printer className="w-3.5 h-3.5" /> Print
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <Pagination
        page={page}
        pageSize={pageSize}
        count={count}
        onPageChange={setPage}
        refreshing={refreshing}
      />

      {/* New Bill Modal */}
      <Modal open={modalOpen} onClose={() => setModalOpen(false)} title="New Purchase Bill" wide>
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <div>
              <label htmlFor="bill-supplier" className="text-xs font-medium text-text-secondary">Supplier *</label>
              <div className="mt-1.5">
                <PartyCombobox
                  kind="supplier"
                  organizationId={org?.organization_id ?? ""}
                  value={form.supplier_id}
                  onChange={(id) => setForm((f) => ({ ...f, supplier_id: id }))}
                  inputId="bill-supplier"
                  label="Supplier"
                  baseCurrency={org?.base_currency_code}
                />
              </div>
            </div>
            <div className="grid grid-cols-3 gap-3">
              <div>
                <label htmlFor="bill-date" className="text-xs font-medium text-text-secondary">Bill date</label>
                <input id="bill-date" name="bill_date" type="date" className={`${inputCls} mt-1.5`} value={form.bill_date}
                  onChange={(e) => setForm({ ...form, bill_date: e.target.value })} />
              </div>
              <div>
                <label htmlFor="bill-terms" className="text-xs font-medium text-text-secondary">Terms</label>
                <input id="bill-terms" name="payment_terms_days" type="number" min={0} className={`${inputCls} mt-1.5`} value={form.payment_terms_days}
                  onChange={(e) => setForm({ ...form, payment_terms_days: e.target.value })} />
              </div>
              <div>
                <label htmlFor="bill-supplier-ref" className="text-xs font-medium text-text-secondary">Supplier ref</label>
                <input id="bill-supplier-ref" name="supplier_invoice_ref" className={`${inputCls} mt-1.5`} value={form.supplier_invoice_ref}
                  onChange={(e) => setForm({ ...form, supplier_invoice_ref: e.target.value })}
                  placeholder="Their inv #" />
              </div>
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between mb-2">
              <label className="text-xs font-medium text-text-secondary">Line items</label>
              <button
                onClick={() => setForm((f) => ({ ...f, lines: [...f.lines, { description: "", quantity: "1", unit_price: "", expense_account_id: "" }] }))}
                className="text-xs font-medium text-ai-600 hover:text-ai-700"
              >
                + Add line
              </button>
            </div>
            <div className="space-y-2">
              {form.lines.map((line, i) => (
                <div key={i} className="grid grid-cols-12 gap-2 items-center">
                  <input id={`bill-line-desc-${i}`} name={`bill_line_desc_${i}`} aria-label={`Line ${i + 1} description`} className={`${inputCls} col-span-5`} placeholder="Description"
                    value={line.description}
                    onChange={(e) => setLine(i, { description: e.target.value })} />
                  <AccountCombobox
                    className="col-span-3"
                    inputId={`bill-line-account-${i}`}
                    label={`Line ${i + 1} expense account`}
                    placeholder="Search expense account…"
                    accounts={expenseAccounts}
                    organizationId={org?.organization_id ?? ""}
                    value={line.expense_account_id}
                    onChange={(id) => setLine(i, { expense_account_id: id })}
                    createTypes={["EXPENSE"]}
                    onCreated={(acc) =>
                      setExpenseAccounts((prev) =>
                        [...prev, acc as AccountOption].sort((x, y) =>
                          x.code.localeCompare(y.code)
                        )
                      )
                    }
                  />
                  <input id={`bill-line-qty-${i}`} name={`bill_line_qty_${i}`} aria-label={`Line ${i + 1} quantity`} className={`${inputCls} col-span-1 text-right`} type="number" min="0" step="any" placeholder="Qty"
                    value={line.quantity}
                    onChange={(e) => setLine(i, { quantity: e.target.value })} />
                  <input id={`bill-line-price-${i}`} name={`bill_line_price_${i}`} aria-label={`Line ${i + 1} unit price`} className={`${inputCls} col-span-2 text-right`} type="number" min="0" step="any" placeholder="Price"
                    value={line.unit_price}
                    onChange={(e) => setLine(i, { unit_price: e.target.value })} />
                  <button
                    onClick={() => setForm((f) => ({ ...f, lines: f.lines.filter((_, idx) => idx !== i) }))}
                    disabled={form.lines.length === 1}
                    className="col-span-1 p-2 rounded-lg text-text-muted hover:text-error-600 hover:bg-error-50 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                    aria-label="Remove line"
                  >
                    <Trash2 className="w-4 h-4 mx-auto" />
                  </button>
                </div>
              ))}
            </div>
          </div>

          <div>
            <label htmlFor="bill-notes" className="text-xs font-medium text-text-secondary">Notes</label>
            <textarea id="bill-notes" name="notes" className={`${inputCls} mt-1.5 min-h-16 resize-y`} value={form.notes}
              onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </div>

          <div className="flex items-center justify-between rounded-xl bg-bg-muted px-4 py-3 text-sm">
            <span className="text-text-secondary">Total</span>
            <span className="font-semibold text-text-primary tabular-nums">
              {formatCurrency(total, org?.base_currency_code)}
            </span>
          </div>

          <p className="text-[11px] text-text-muted">
            Bills are recorded in DRAFT. The payable journal entry is created by
            the AI agent when posting (double-entry enforced by the database).
          </p>
          {formError && <p className="text-xs text-error-600 bg-error-50 rounded-xl px-3 py-2">{formError}</p>}

          <div className="flex justify-end gap-2">
            <button onClick={() => setModalOpen(false)}
              className="px-4 py-2 rounded-xl text-sm font-medium text-text-secondary hover:text-text-primary transition-colors">
              Cancel
            </button>
            <button onClick={handleSave} disabled={saving}
              className="px-5 py-2 btn-3d btn-shine rounded-xl bg-ai-500 hover:bg-ai-600 text-white text-sm font-medium disabled:opacity-40 disabled:cursor-not-allowed transition-colors">
              {saving ? "Creating…" : "Create Draft Bill"}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
