"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  FolderTree,
  Lock,
  Plus,
  Search,
  ShieldCheck,
} from "lucide-react";
import { createClient } from "@/lib/supabase/client";
import { useOrg } from "@/lib/hooks/useOrg";
import Modal from "@/components/shared/Modal";
import PageHeader from "@/components/shared/PageHeader";
import StatusBadge from "@/components/shared/StatusBadge";
import { ErrorState, TableSkeleton } from "@/components/shared/States";
import { cn } from "@/lib/utils/cn";
import { allowedParentHeads } from "@/lib/accounting/parent-heads";
import {
  buildCoaTree,
  defaultExpandedIds,
  visibleCoaNodes,
} from "@/lib/accounting/coa-tree";
import type { Account, AccountType } from "@/lib/types/entities";

const inputCls =
  "w-full px-3 py-2 rounded-xl bg-bg-primary border border-border-default text-sm text-text-primary placeholder:text-text-muted focus:outline-none focus:ring-2 focus:ring-ai-100 focus:border-ai-300 transition-colors";

const TYPE_ORDER: AccountType[] = ["ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"];

// DB check constraint: normal_balance must match account_type
const normalBalanceFor = (t: AccountType): "DEBIT" | "CREDIT" =>
  t === "ASSET" || t === "EXPENSE" ? "DEBIT" : "CREDIT";

interface AccountForm {
  code: string;
  name: string;
  account_type: AccountType;
  parent_account_id: string;
  description: string;
}

export default function ChartOfAccountsPage() {
  const { org, loading: orgLoading } = useOrg();
  const [rows, setRows] = useState<Account[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState("ALL");
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [hasInitExpand, setHasInitExpand] = useState(false);

  const [modalOpen, setModalOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [form, setForm] = useState<AccountForm>({
    code: "",
    name: "",
    account_type: "EXPENSE",
    parent_account_id: "",
    description: "",
  });

  const load = useCallback(async () => {
    if (!org) return;
    const supabase = createClient();
    const { data, error: dbError } = await supabase
      .from("accounts")
      .select("*")
      .eq("organization_id", org.organization_id)
      .order("code");
    if (dbError) {
      setError(dbError.message);
    } else {
      const list = data ?? [];
      setRows(list);
      if (!hasInitExpand) {
        setExpandedIds(defaultExpandedIds(list));
        setHasInitExpand(true);
      }
    }
  }, [org, hasInitExpand]);

  useEffect(() => {
    load();
  }, [load]);

  const byType = useMemo(() => {
    const map = new Map<AccountType, Account[]>();
    for (const t of TYPE_ORDER) map.set(t, []);
    for (const a of rows ?? []) map.get(a.account_type)?.push(a);
    return map;
  }, [rows]);

  const treeByType = useMemo(() => {
    const out = new Map<
      AccountType,
      ReturnType<typeof buildCoaTree> & { visible: ReturnType<typeof visibleCoaNodes> }
    >();
    const activeSearch = search.trim();
    for (const t of TYPE_ORDER) {
      if (typeFilter !== "ALL" && t !== typeFilter) continue;
      const list = byType.get(t) ?? [];
      const built = buildCoaTree(list, activeSearch);
      const effectiveExpanded = activeSearch
        ? new Set([...expandedIds, ...built.autoExpandIds])
        : expandedIds;
      const visible = visibleCoaNodes(built.nodes, effectiveExpanded);
      out.set(t, { ...built, visible });
    }
    return out;
  }, [byType, typeFilter, search, expandedIds]);

  const allParentIds = useMemo(() => {
    const ids = new Set<string>();
    for (const tree of treeByType.values()) {
      for (const pid of tree.parentIds) ids.add(pid);
    }
    return ids;
  }, [treeByType]);

  const totalMatches = useMemo(() => {
    let n = 0;
    for (const tree of treeByType.values()) n += tree.nodes.length;
    return n;
  }, [treeByType]);

  const toggleNode = (id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const expandAll = () => setExpandedIds(new Set(allParentIds));
  const collapseAll = () => setExpandedIds(new Set());

  // CONTEXT-SENSITIVE PARENTS (Critical COA rule): offer category headings
  // rooted under each type's allowed statement heads.
  const parentOptions = useMemo(() => {
    const sameType = (rows ?? []).filter(
      (a) => a.account_type === form.account_type && a.is_active
    );
    const byId = new Map(sameType.map((a) => [a.id, a]));
    const childIds = new Set(
      sameType.map((a) => a.parent_account_id).filter(Boolean)
    );
    const headSet = new Set(
      allowedParentHeads(form.account_type).map((h) => h.trim().toLowerCase())
    );
    const rootNameOf = (a: Account): string => {
      let cur: Account | undefined = a;
      const seen = new Set<string>();
      while (cur?.parent_account_id && !seen.has(cur.id)) {
        seen.add(cur.id);
        const next: Account | undefined = byId.get(cur.parent_account_id);
        if (!next) break;
        cur = next;
      }
      return (cur?.name ?? a.name).trim().toLowerCase();
    };
    return sameType.filter((a) => {
      const own = (a.name ?? "").trim().toLowerCase();
      if (headSet.has(own)) return true;
      const isCategory = childIds.has(a.id) || a.is_control_account;
      return isCategory && headSet.has(rootNameOf(a));
    });
  }, [rows, form.account_type]);

  const handleSave = async () => {
    if (!org) return;
    if (!form.code.trim() || !form.name.trim()) {
      setFormError("Code and name are required");
      return;
    }
    setSaving(true);
    setFormError(null);
    const supabase = createClient();
    const { error: insertError } = await supabase.from("accounts").insert({
      organization_id: org.organization_id,
      code: form.code.trim(),
      name: form.name.trim(),
      account_type: form.account_type,
      normal_balance: normalBalanceFor(form.account_type),
      parent_account_id: form.parent_account_id || null,
      description: form.description.trim() || null,
    });
    setSaving(false);
    if (insertError) {
      setFormError(insertError.message);
      return;
    }
    setModalOpen(false);
    if (form.parent_account_id) {
      setExpandedIds((prev) => new Set([...prev, form.parent_account_id]));
    }
    setForm({
      code: "",
      name: "",
      account_type: "EXPENSE",
      parent_account_id: "",
      description: "",
    });
    load();
  };

  return (
    <div className="max-w-6xl mx-auto space-y-6">
      <PageHeader
        title="Chart of Accounts"
        subtitle="Hierarchical general ledger tree organized by financial statement categories"
        actions={
          <button
            onClick={() => {
              setFormError(null);
              setModalOpen(true);
            }}
            className="flex items-center gap-1.5 px-4 py-2 btn-3d btn-shine rounded-xl bg-ai-500 hover:bg-ai-600 text-white text-sm font-medium transition-colors"
          >
            <Plus className="w-4 h-4" /> Add Account
          </button>
        }
      />

      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex flex-col sm:flex-row gap-3 flex-1">
          <div className="relative flex-1 max-w-sm">
            <Search className="w-4 h-4 text-text-muted absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              id="coa-search"
              name="coa-search"
              aria-label="Search accounts by code or name"
              className={`${inputCls} pl-9`}
              placeholder="Search by code or name…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <select
            id="coa-type-filter"
            name="coa-type-filter"
            aria-label="Filter accounts by type"
            className={`${inputCls} max-w-44`}
            value={typeFilter}
            onChange={(e) => setTypeFilter(e.target.value)}
          >
            {["ALL", ...TYPE_ORDER].map((t) => (
              <option key={t} value={t}>
                {t === "ALL" ? "All types" : t}
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={expandAll}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-border-default bg-bg-surface hover:bg-bg-muted text-xs font-medium text-text-secondary transition-colors"
          >
            <ChevronsUpDown className="w-3.5 h-3.5" /> Expand All
          </button>
          <button
            type="button"
            onClick={collapseAll}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-border-default bg-bg-surface hover:bg-bg-muted text-xs font-medium text-text-secondary transition-colors"
          >
            <ChevronsDownUp className="w-3.5 h-3.5" /> Collapse All
          </button>
        </div>
      </div>

      {orgLoading || (!rows && !error) ? (
        <TableSkeleton rows={10} cols={5} />
      ) : error ? (
        <ErrorState message={error} />
      ) : (
        <div className="space-y-5">
          {TYPE_ORDER.map((t) => {
            const tree = treeByType.get(t);
            if (!tree || tree.nodes.length === 0) return null;
            const activeSearch = search.trim();
            const effectiveExpanded = activeSearch
              ? new Set([...expandedIds, ...tree.autoExpandIds])
              : expandedIds;

            return (
              <div
                key={t}
                className="bg-bg-surface rounded-2xl border border-border-subtle overflow-hidden"
              >
                <div className="flex items-center justify-between px-4 py-3 bg-bg-muted/60 border-b border-border-subtle">
                  <div className="flex items-center gap-2">
                    <StatusBadge status={t} />
                    <span className="text-xs text-text-muted">
                      {normalBalanceFor(t) === "DEBIT" ? "Debit" : "Credit"} normal balance
                    </span>
                  </div>
                  <span className="text-xs text-text-muted">
                    {tree.nodes.length} accounts
                  </span>
                </div>
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-[11px] uppercase tracking-wide text-text-muted border-b border-border-subtle">
                      <th className="px-4 py-2.5 font-medium w-44">Code</th>
                      <th className="px-4 py-2.5 font-medium">Account Hierarchy</th>
                      <th className="px-4 py-2.5 font-medium w-28">Type</th>
                      <th className="px-4 py-2.5 font-medium w-44">Flags</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tree.visible.map(({ account: a, depth, hasChildren, subtreeCount }) => {
                      const isExpanded = effectiveExpanded.has(a.id);
                      const isGroupHeader = hasChildren || a.is_control_account;
                      return (
                        <tr
                          key={a.id}
                          className={cn(
                            "border-b border-border-subtle/60 last:border-0 transition-colors",
                            isGroupHeader && depth === 0
                              ? "bg-bg-muted/30 hover:bg-bg-muted/60"
                              : "hover:bg-bg-muted/40",
                            !a.is_active && "opacity-60"
                          )}
                        >
                          <td className="px-4 py-2.5 font-medium text-text-primary tabular-nums whitespace-nowrap align-top">
                            <span
                              className={cn(
                                "inline-block",
                                depth > 0 && "text-text-secondary font-normal"
                              )}
                              style={{ paddingLeft: `${depth * 14}px` }}
                            >
                              {a.code}
                            </span>
                          </td>
                          <td className="px-4 py-2.5 text-text-primary align-top">
                            <div
                              className="flex items-start gap-2"
                              style={{ paddingLeft: `${depth * 22}px` }}
                            >
                              {hasChildren ? (
                                <button
                                  type="button"
                                  onClick={() => toggleNode(a.id)}
                                  aria-label={`${isExpanded ? "Collapse" : "Expand"} ${a.name}`}
                                  aria-expanded={isExpanded}
                                  className="mt-0.5 p-0.5 rounded-md hover:bg-bg-muted text-text-secondary hover:text-text-primary transition-colors shrink-0"
                                >
                                  {isExpanded ? (
                                    <ChevronDown className="w-4 h-4" />
                                  ) : (
                                    <ChevronRight className="w-4 h-4" />
                                  )}
                                </button>
                              ) : depth > 0 ? (
                                <span
                                  aria-hidden="true"
                                  className="mt-2 w-2.5 h-px bg-border-default shrink-0 ml-1"
                                />
                              ) : (
                                <span className="w-5 shrink-0" />
                              )}

                              <div className="min-w-0 flex-1">
                                <div className="flex flex-wrap items-center gap-2">
                                  {hasChildren && depth === 0 && (
                                    <FolderTree className="w-3.5 h-3.5 text-ai-500 shrink-0" />
                                  )}
                                  <span
                                    onClick={hasChildren ? () => toggleNode(a.id) : undefined}
                                    className={cn(
                                      isGroupHeader ? "font-semibold text-text-primary" : "font-normal",
                                      hasChildren && "cursor-pointer hover:text-ai-600"
                                    )}
                                  >
                                    {a.name}
                                  </span>
                                  {hasChildren && (
                                    <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium bg-bg-muted text-text-secondary border border-border-subtle">
                                      {subtreeCount}{" "}
                                      {a.is_control_account || a.code === "1100" || a.code === "2010"
                                        ? "sub-ledgers"
                                        : subtreeCount === 1
                                        ? "sub-account"
                                        : "sub-accounts"}
                                    </span>
                                  )}
                                </div>
                                {a.description && (
                                  <span className="block text-xs text-text-muted mt-0.5">
                                    {a.description}
                                  </span>
                                )}
                              </div>
                            </div>
                          </td>
                          <td className="px-4 py-2.5 align-top">
                            <StatusBadge status={a.account_type} />
                          </td>
                          <td className="px-4 py-2.5 align-top">
                            <div className="flex flex-wrap items-center gap-2 text-[11px] text-text-muted">
                              {a.is_control_account && (
                                <span className="inline-flex items-center gap-1 text-ai-600 font-medium">
                                  <ShieldCheck className="w-3.5 h-3.5" /> Control
                                </span>
                              )}
                              {hasChildren && !a.is_control_account && (
                                <span className="inline-flex items-center gap-1 text-text-secondary font-medium">
                                  Group
                                </span>
                              )}
                              {a.is_system && (
                                <span className="inline-flex items-center gap-1">
                                  <Lock className="w-3.5 h-3.5" /> System
                                </span>
                              )}
                              {!a.is_active && (
                                <span className="text-warning-600">Inactive</span>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            );
          })}
          {totalMatches === 0 && (
            <p className="text-sm text-text-secondary text-center py-8">
              No accounts match your filters.
            </p>
          )}
        </div>
      )}

      {/* Add Account Modal */}
      <Modal open={modalOpen} onClose={() => setModalOpen(false)} title="Add Account">
        <div className="space-y-4">
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label htmlFor="coa-new-code" className="text-xs font-medium text-text-secondary">
                Code *
              </label>
              <input
                id="coa-new-code"
                name="coa-new-code"
                className={`${inputCls} mt-1.5`}
                value={form.code}
                onChange={(e) => setForm({ ...form, code: e.target.value })}
                placeholder="e.g. 4000-008"
              />
              <p className="text-[11px] text-text-muted mt-1">Unique per organization</p>
            </div>
            <div className="col-span-2">
              <label htmlFor="coa-new-name" className="text-xs font-medium text-text-secondary">
                Name *
              </label>
              <input
                id="coa-new-name"
                name="coa-new-name"
                className={`${inputCls} mt-1.5`}
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="e.g. Hardware Accessories Sales"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label htmlFor="coa-new-type" className="text-xs font-medium text-text-secondary">
                Type *
              </label>
              <select
                id="coa-new-type"
                name="coa-new-type"
                className={`${inputCls} mt-1.5`}
                value={form.account_type}
                onChange={(e) =>
                  setForm({
                    ...form,
                    account_type: e.target.value as AccountType,
                    parent_account_id: "",
                  })
                }
              >
                {TYPE_ORDER.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
              <p className="text-[11px] text-text-muted mt-1">
                Normal balance: {normalBalanceFor(form.account_type)}
              </p>
            </div>
            <div>
              <label htmlFor="coa-new-parent" className="text-xs font-medium text-text-secondary">
                Parent account
              </label>
              <select
                id="coa-new-parent"
                name="coa-new-parent"
                className={`${inputCls} mt-1.5`}
                value={form.parent_account_id}
                onChange={(e) =>
                  setForm({ ...form, parent_account_id: e.target.value })
                }
              >
                <option value="">None (top level)</option>
                {parentOptions.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} - {a.name}
                  </option>
                ))}
              </select>
              <p className="text-[11px] text-text-muted mt-1">
                Allowed heads: {allowedParentHeads(form.account_type).join(", ") || "—"}
              </p>
            </div>
          </div>

          <div>
            <label htmlFor="coa-new-desc" className="text-xs font-medium text-text-secondary">
              Description
            </label>
            <input
              id="coa-new-desc"
              name="coa-new-desc"
              className={`${inputCls} mt-1.5`}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
            />
          </div>

          <p className="text-[11px] text-text-muted">
            Deleting or deactivating accounts with posted activity should be done
            by the AI agent so ledger history stays intact.
          </p>
          {formError && (
            <p className="text-xs text-error-600 bg-error-50 rounded-xl px-3 py-2">
              {formError}
            </p>
          )}

          <div className="flex justify-end gap-2">
            <button
              onClick={() => setModalOpen(false)}
              className="px-4 py-2 rounded-xl text-sm font-medium text-text-secondary hover:text-text-primary transition-colors"
            >
              Cancel
            </button>
            <button
              onClick={handleSave}
              disabled={saving}
              className="px-5 py-2 btn-3d btn-shine rounded-xl bg-ai-500 hover:bg-ai-600 text-white text-sm font-medium disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              {saving ? "Saving…" : "Add Account"}
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
