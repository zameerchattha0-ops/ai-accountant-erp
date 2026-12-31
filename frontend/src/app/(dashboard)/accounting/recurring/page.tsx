"use client";

import { useCallback, useEffect, useState } from "react";
import { CalendarClock, Play, Plus } from "lucide-react";
import {
  createRecurringTemplate,
  listRecurringTemplates,
  runDueRecurring,
  updateRecurringStatus,
  type RecurringTemplateRecord,
} from "@/lib/api/client";
import PageHeader from "@/components/shared/PageHeader";

export default function RecurringPage() {
  const [templates, setTemplates] = useState<RecurringTemplateRecord[]>([]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [frequency, setFrequency] = useState("monthly");
  const [debitCode, setDebitCode] = useState("6100");
  const [creditCode, setCreditCode] = useState("1000");
  const [amount, setAmount] = useState("50000");
  const [autoPost, setAutoPost] = useState(false);

  const loadAll = useCallback(async () => {
    const res = await listRecurringTemplates();
    setTemplates(res.templates || []);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleCreate = async () => {
    const amt = Number(amount);
    if (!name.trim() || amt <= 0 || !debitCode.trim() || !creditCode.trim()) return;
    setBusy(true);
    setMsg(null);
    try {
      const today = new Date().toISOString().slice(0, 10);
      await createRecurringTemplate({
        name: name.trim(),
        frequency,
        start_date: today,
        auto_post: autoPost,
        journal_template: {
          description: name.trim(),
          lines: [
            { account_code: debitCode.trim(), debit: amt, credit: 0 },
            { account_code: creditCode.trim(), debit: 0, credit: amt },
          ],
        },
      });
      setName("");
      setMsg("Recurring template created.");
      await loadAll();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Failed to create template.");
    } finally {
      setBusy(false);
    }
  };

  const handleRunDue = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const res = await runDueRecurring();
      const generatedCount = (res.generated ?? res.executed ?? []).length;
      const failedCount = (res.failed ?? []).length;
      setMsg(`Run complete: ${generatedCount} generated, ${failedCount} failed.`);
      await loadAll();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Run due failed.");
    } finally {
      setBusy(false);
    }
  };

  const toggleStatus = async (tpl: RecurringTemplateRecord) => {
    const next = tpl.status === "active" ? "paused" : "active";
    setBusy(true);
    try {
      await updateRecurringStatus(tpl.id, next);
      await loadAll();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="max-w-5xl mx-auto space-y-5">
      <PageHeader
        title="Recurring Journals & Schedules"
        subtitle="Automate recurring rent, subscriptions, and accrual entries with balanced templates and idempotent due-date execution."
        actions={
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleRunDue()}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-emerald-600 text-white text-xs font-medium disabled:opacity-40"
          >
            <Play className="w-3.5 h-3.5" /> Run Due Now
          </button>
        }
      />

      {msg && (
        <p className="text-xs rounded-xl bg-bg-surface border border-border-default px-3.5 py-2 text-text-primary">
          {msg}
        </p>
      )}

      {/* New Template Form */}
      <div className="bg-bg-surface rounded-2xl border border-border-subtle p-4 space-y-3 text-xs">
        <div className="flex items-center gap-2 text-sm font-semibold text-text-primary">
          <CalendarClock className="w-4 h-4 text-ai-600" />
          New Recurring Journal Template
        </div>
        <div className="grid sm:grid-cols-5 gap-2">
          <input
            className="sm:col-span-2 px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
            placeholder="Template Name (e.g. Monthly Office Rent)"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <select
            className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
            value={frequency}
            onChange={(e) => setFrequency(e.target.value)}
          >
            <option value="weekly">Weekly</option>
            <option value="biweekly">Biweekly</option>
            <option value="monthly">Monthly</option>
            <option value="quarterly">Quarterly</option>
            <option value="yearly">Yearly</option>
          </select>
          <input
            className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
            placeholder="Dr Account Code"
            value={debitCode}
            onChange={(e) => setDebitCode(e.target.value)}
          />
          <input
            className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
            placeholder="Cr Account Code"
            value={creditCode}
            onChange={(e) => setCreditCode(e.target.value)}
          />
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <input
            type="number"
            min="1"
            className="w-40 px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
            placeholder="Amount"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
          />
          <label className="inline-flex items-center gap-1.5 text-text-secondary">
            <input type="checkbox" checked={autoPost} onChange={(e) => setAutoPost(e.target.checked)} />
            Auto-post generated journals
          </label>
          <button
            type="button"
            disabled={busy || !name.trim() || Number(amount) <= 0}
            onClick={() => void handleCreate()}
            className="inline-flex items-center gap-1 px-4 py-2 rounded-xl bg-ai-500 text-white font-medium disabled:opacity-40"
          >
            <Plus className="w-3.5 h-3.5" /> Save Template
          </button>
        </div>
      </div>

      {/* Templates Table */}
      <div className="bg-bg-surface rounded-2xl border border-border-subtle p-4 space-y-3 text-xs">
        <h3 className="text-sm font-semibold text-text-primary">Configured Schedules ({templates.length})</h3>
        <div className="divide-y divide-border-subtle">
          {templates.map((t) => (
            <div key={t.id} className="py-2.5 flex justify-between items-center gap-3">
              <div>
                <p className="font-semibold text-text-primary">{t.name}</p>
                <p className="text-text-muted">
                  Frequency: {t.frequency} | Next Due: {t.next_due_date} | Auto-post: {t.auto_post ? "Yes" : "Draft"}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded-full bg-bg-primary border border-border-default uppercase text-[10px]">
                  {t.status}
                </span>
                {(t.status === "active" || t.status === "paused") && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void toggleStatus(t)}
                    className="px-2.5 py-1 rounded-lg border border-border-default hover:border-ai-300"
                  >
                    {t.status === "active" ? "Pause" : "Resume"}
                  </button>
                )}
              </div>
            </div>
          ))}
          {templates.length === 0 && (
            <p className="py-6 text-center text-text-muted">No recurring templates configured yet.</p>
          )}
        </div>
      </div>
    </div>
  );
}
