"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRightLeft, Building2, Plus, Sparkles } from "lucide-react";
import {
  catalogueList,
  createStockTransfer,
  createWarehouse,
  listStockTransfers,
  listWarehouses,
  listWarehouseStock,
  seedDemoShowcase,
  type CatalogueItem,
  type StockTransferRecord,
  type WarehouseRecord,
  type WarehouseStockRow,
} from "@/lib/api/client";
import PageHeader from "@/components/shared/PageHeader";

export default function WarehousesPage() {
  const [warehouses, setWarehouses] = useState<WarehouseRecord[]>([]);
  const [stock, setStock] = useState<WarehouseStockRow[]>([]);
  const [transfers, setTransfers] = useState<StockTransferRecord[]>([]);
  const [products, setProducts] = useState<CatalogueItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [address, setAddress] = useState("");

  const [fromWh, setFromWh] = useState("");
  const [toWh, setToWh] = useState("");
  const [prodId, setProdId] = useState("");
  const [qty, setQty] = useState("1");
  const [notes, setNotes] = useState("");

  const loadAll = useCallback(async () => {
    const [whRes, stRes, trRes, prodRes] = await Promise.all([
      listWarehouses(),
      listWarehouseStock(),
      listStockTransfers(),
      catalogueList("products", { status: "ACTIVE" }).catch(() => ({ items: [] as CatalogueItem[] })),
    ]);
    setWarehouses(whRes.warehouses || []);
    setStock(stRes.stock || []);
    setTransfers(trRes.transfers || []);
    setProducts(prodRes.items || []);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const whNameMap = useMemo(() => {
    const m: Record<string, string> = {};
    warehouses.forEach((w) => {
      m[w.id] = `${w.code} - ${w.name}`;
    });
    return m;
  }, [warehouses]);

  const prodNameMap = useMemo(() => {
    const m: Record<string, string> = {};
    products.forEach((p) => {
      m[p.id] = p.name;
    });
    return m;
  }, [products]);

  const handleCreateWarehouse = async () => {
    if (!code.trim() || !name.trim()) return;
    setBusy(true);
    setMsg(null);
    try {
      await createWarehouse({
        code: code.trim(),
        name: name.trim(),
        address: address.trim() || undefined,
        is_default: warehouses.length === 0,
      });
      setCode("");
      setName("");
      setAddress("");
      setMsg("Warehouse created.");
      await loadAll();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Failed to create warehouse.");
    } finally {
      setBusy(false);
    }
  };

  const handleTransfer = async () => {
    if (!fromWh || !toWh || !prodId || Number(qty) <= 0) return;
    setBusy(true);
    setMsg(null);
    try {
      const tr = await createStockTransfer({
        from_warehouse_id: fromWh,
        to_warehouse_id: toWh,
        lines: [{ product_id: prodId, quantity: Number(qty) }],
        notes: notes.trim() || undefined,
      });
      setNotes("");
      setMsg(`Transfer ${tr.transfer_number} posted.`);
      await loadAll();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Transfer failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleSeedDemo = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const res = await seedDemoShowcase();
      setMsg(`Demo Showcase ready. Seeded: ${res.seeded.join(", ") || "already populated"}.`);
      await loadAll();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Demo seeding failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="max-w-6xl mx-auto space-y-5">
      <PageHeader
        title="Multi-Warehouse & Branch Stock Transfers"
        subtitle="Manage store branches and godowns, track per-branch stock on hand, and post inter-branch stock transfers."
        actions={
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleSeedDemo()}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-ai-300 bg-ai-50 text-ai-700 text-xs font-medium hover:bg-ai-100 disabled:opacity-40"
          >
            <Sparkles className="w-3.5 h-3.5" />
            Seed Demo Showcase
          </button>
        }
      />

      {msg && (
        <p className="text-xs rounded-xl bg-bg-surface border border-border-default px-3.5 py-2 text-text-primary">
          {msg}
        </p>
      )}

      <div className="grid lg:grid-cols-2 gap-5">
        {/* Add Warehouse */}
        <div className="bg-bg-surface rounded-2xl border border-border-subtle p-4 space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-text-primary">
            <Building2 className="w-4 h-4 text-ai-600" />
            Warehouses & Branches ({warehouses.length})
          </div>
          <div className="grid grid-cols-3 gap-2 text-xs">
            <input
              className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
              placeholder="Code (WH-01)"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
            <input
              className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary col-span-2"
              placeholder="Branch / Warehouse Name"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="flex gap-2 text-xs">
            <input
              className="flex-1 px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
              placeholder="Address (optional)"
              value={address}
              onChange={(e) => setAddress(e.target.value)}
            />
            <button
              type="button"
              disabled={busy || !code.trim() || !name.trim()}
              onClick={() => void handleCreateWarehouse()}
              className="inline-flex items-center gap-1 px-3.5 py-2 rounded-xl bg-ai-500 text-white font-medium disabled:opacity-40"
            >
              <Plus className="w-3.5 h-3.5" /> Add
            </button>
          </div>
          <div className="divide-y divide-border-subtle text-xs pt-1">
            {warehouses.map((w) => (
              <div key={w.id} className="py-2 flex justify-between items-center">
                <div>
                  <span className="font-semibold text-text-primary">{w.name}</span>{" "}
                  <span className="text-text-muted">({w.code})</span>
                  {w.address && <p className="text-[11px] text-text-muted">{w.address}</p>}
                </div>
                {w.is_default && (
                  <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-medium">
                    Default
                  </span>
                )}
              </div>
            ))}
            {warehouses.length === 0 && (
              <p className="py-4 text-text-muted text-center">No warehouses yet.</p>
            )}
          </div>
        </div>

        {/* Inter-Branch Transfer */}
        <div className="bg-bg-surface rounded-2xl border border-border-subtle p-4 space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-text-primary">
            <ArrowRightLeft className="w-4 h-4 text-emerald-600" />
            New Stock Transfer
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs">
            <select
              className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
              value={fromWh}
              onChange={(e) => setFromWh(e.target.value)}
            >
              <option value="">From Warehouse...</option>
              {warehouses.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.code} - {w.name}
                </option>
              ))}
            </select>
            <select
              className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
              value={toWh}
              onChange={(e) => setToWh(e.target.value)}
            >
              <option value="">To Warehouse...</option>
              {warehouses.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.code} - {w.name}
                </option>
              ))}
            </select>
          </div>
          <div className="grid grid-cols-3 gap-2 text-xs">
            <select
              className="col-span-2 px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
              value={prodId}
              onChange={(e) => setProdId(e.target.value)}
            >
              <option value="">Select Product...</option>
              {products.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
            <input
              type="number"
              min="1"
              className="px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
              placeholder="Qty"
              value={qty}
              onChange={(e) => setQty(e.target.value)}
            />
          </div>
          <div className="flex gap-2 text-xs">
            <input
              className="flex-1 px-2.5 py-2 rounded-xl border border-border-default bg-bg-primary"
              placeholder="Notes (optional)"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
            <button
              type="button"
              disabled={busy || !fromWh || !toWh || !prodId || Number(qty) <= 0}
              onClick={() => void handleTransfer()}
              className="px-4 py-2 rounded-xl bg-emerald-600 text-white font-medium disabled:opacity-40"
            >
              Post Transfer
            </button>
          </div>
        </div>
      </div>

      {/* Stock On Hand by Warehouse */}
      <div className="bg-bg-surface rounded-2xl border border-border-subtle p-4 space-y-3">
        <h3 className="text-sm font-semibold text-text-primary">Branch Stock Levels</h3>
        <div className="overflow-x-auto text-xs">
          <table className="w-full text-left">
            <thead className="border-b border-border-subtle text-text-muted">
              <tr>
                <th className="py-2 pr-3">Warehouse</th>
                <th className="py-2 pr-3">Product</th>
                <th className="py-2 text-right">Qty On Hand</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {stock.map((s) => (
                <tr key={s.id}>
                  <td className="py-2 pr-3">{whNameMap[s.warehouse_id] || s.warehouse_id}</td>
                  <td className="py-2 pr-3">{prodNameMap[s.product_id] || s.product_id}</td>
                  <td className="py-2 text-right font-semibold">{s.quantity_on_hand}</td>
                </tr>
              ))}
              {stock.length === 0 && (
                <tr>
                  <td colSpan={3} className="py-6 text-center text-text-muted">
                    No branch stock balances recorded yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Recent Transfers */}
      {transfers.length > 0 && (
        <div className="bg-bg-surface rounded-2xl border border-border-subtle p-4 space-y-3">
          <h3 className="text-sm font-semibold text-text-primary">Recent Transfers</h3>
          <div className="divide-y divide-border-subtle text-xs">
            {transfers.map((t) => (
              <div key={t.id} className="py-2 flex justify-between items-center">
                <div>
                  <span className="font-mono font-semibold">{t.transfer_number}</span>{" "}
                  <span className="text-text-muted">({t.transfer_date})</span>
                  <p className="text-text-secondary">
                    {whNameMap[t.from_warehouse_id] || t.from_warehouse_id} to{" "}
                    {whNameMap[t.to_warehouse_id] || t.to_warehouse_id} ({t.lines.length} line(s))
                  </p>
                </div>
                <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-medium">
                  {t.status}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
