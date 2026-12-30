"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { QRCodeSVG } from "qrcode.react";
import {
  CheckCircle2,
  KeyRound,
  Minus,
  Plus,
  Printer,
  Receipt,
  Search,
  ShoppingBag,
  Trash2,
} from "lucide-react";
import {
  catalogueList,
  createPosTerminal,
  getPosZReport,
  listPosTerminals,
  posCheckout,
  type CatalogueItem,
  type PosSaleRecord,
  type PosTerminal,
} from "@/lib/api/client";
import { useOrg } from "@/lib/hooks/useOrg";
import { formatCurrency } from "@/lib/utils/currency";
import PageHeader from "@/components/shared/PageHeader";
import Modal from "@/components/shared/Modal";
import { cn } from "@/lib/utils/cn";

interface CartLine {
  product_id: string;
  name: string;
  unit_price: number;
  quantity: number;
}

export default function RetailPosPage() {
  const { org } = useOrg();
  const currency = org?.base_currency_code || "PKR";

  const [products, setProducts] = useState<CatalogueItem[]>([]);
  const [search, setSearch] = useState("");
  const [cart, setCart] = useState<CartLine[]>([]);
  const [applyGst, setApplyGst] = useState(false);
  const [paymentMethod, setPaymentMethod] = useState<"CASH" | "CARD" | "MOBILE" | "SPLIT">("CASH");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastReceipt, setLastReceipt] = useState<PosSaleRecord | null>(null);

  const [zReport, setZReport] = useState<{
    sale_date: string;
    receipt_count: number;
    net_sales: number;
    tax_total: number;
    total_collected: number;
    by_payment_method: Record<string, { count: number; total: number }>;
  } | null>(null);

  const [terminalsOpen, setTerminalsOpen] = useState(false);
  const [terminals, setTerminals] = useState<PosTerminal[]>([]);
  const [termName, setTermName] = useState("");
  const [termCode, setTermCode] = useState("");
  const [fbrPosId, setFbrPosId] = useState("");
  const [newApiKey, setNewApiKey] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [prods, z, terms] = await Promise.all([
        catalogueList("products", { status: "ACTIVE" }),
        getPosZReport(),
        listPosTerminals(),
      ]);
      setProducts(prods.items ?? []);
      setZReport(z);
      setTerminals(terms.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load POS data.");
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const filteredProducts = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return products;
    return products.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        (p.product_code || "").toLowerCase().includes(q)
    );
  }, [products, search]);

  const addToCart = (p: CatalogueItem) => {
    const price = Number(p.unit_price ?? 0);
    setCart((prev) => {
      const existing = prev.find((c) => c.product_id === p.id);
      if (existing) {
        return prev.map((c) =>
          c.product_id === p.id ? { ...c, quantity: c.quantity + 1 } : c
        );
      }
      return [...prev, { product_id: p.id, name: p.name, unit_price: price, quantity: 1 }];
    });
  };

  const updateQty = (productId: string, delta: number) => {
    setCart((prev) =>
      prev
        .map((c) => (c.product_id === productId ? { ...c, quantity: c.quantity + delta } : c))
        .filter((c) => c.quantity > 0)
    );
  };

  const subtotal = useMemo(
    () => cart.reduce((sum, c) => sum + c.unit_price * c.quantity, 0),
    [cart]
  );
  const taxTotal = useMemo(
    () => (applyGst ? Math.round(subtotal * 0.18 * 100) / 100 : 0),
    [subtotal, applyGst]
  );
  const grandTotal = subtotal + taxTotal;

  const handleCheckout = async () => {
    if (!cart.length) return;
    setBusy(true);
    setError(null);
    try {
      const res = await posCheckout({
        payment_method: paymentMethod,
        items: cart.map((c) => ({
          product_id: c.product_id,
          name: c.name,
          quantity: c.quantity,
          unit_price: c.unit_price,
          tax_amount: applyGst ? Math.round(c.unit_price * c.quantity * 0.18 * 100) / 100 : 0,
        })),
      });
      setLastReceipt(res.sale);
      setCart([]);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "POS checkout failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateTerminal = async () => {
    if (!termName.trim() || !termCode.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const res = await createPosTerminal({
        terminal_name: termName.trim(),
        terminal_code: termCode.trim(),
        fbr_pos_id: fbrPosId.trim() || undefined,
      });
      setNewApiKey(res.api_key);
      setTermName("");
      setTermCode("");
      setFbrPosId("");
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create POS terminal.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="max-w-7xl mx-auto space-y-5">
      <PageHeader
        title="Retail POS Cashier & Sync"
        subtitle="Fast checkout with instant double-entry GL posting, 80mm receipt view, shift Z-report, and external POS webhook keys."
        actions={
          <button
            type="button"
            onClick={() => {
              setNewApiKey(null);
              setTerminalsOpen(true);
            }}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl border border-border-default bg-bg-surface hover:border-ai-300 text-xs font-medium text-text-primary"
          >
            <KeyRound className="w-3.5 h-3.5" />
            POS Webhook Keys ({terminals.length})
          </button>
        }
      />

      {/* Shift Z-Report Strip */}
      {zReport && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
          <div className="rounded-2xl bg-bg-surface border border-border-subtle p-3.5">
            <p className="text-text-muted">Shift Date</p>
            <p className="text-sm font-semibold text-text-primary">{zReport.sale_date}</p>
          </div>
          <div className="rounded-2xl bg-bg-surface border border-border-subtle p-3.5">
            <p className="text-text-muted">Receipts Today</p>
            <p className="text-sm font-semibold text-text-primary">{zReport.receipt_count}</p>
          </div>
          <div className="rounded-2xl bg-bg-surface border border-border-subtle p-3.5">
            <p className="text-text-muted">Sales Tax (GST)</p>
            <p className="text-sm font-semibold text-text-primary">{formatCurrency(zReport.tax_total, currency)}</p>
          </div>
          <div className="rounded-2xl bg-emerald-50 border border-emerald-200 p-3.5">
            <p className="text-emerald-700">Z-Report Total Collected</p>
            <p className="text-sm font-semibold text-emerald-900">{formatCurrency(zReport.total_collected, currency)}</p>
          </div>
        </div>
      )}

      {error && <p className="text-xs text-error-600 bg-error-50 rounded-xl px-3 py-2">{error}</p>}

      <div className="grid lg:grid-cols-3 gap-5">
        {/* Left: Product Grid */}
        <div className="lg:col-span-2 bg-bg-surface rounded-2xl border border-border-subtle p-4 space-y-4">
          <div className="relative">
            <Search className="w-4 h-4 text-text-muted absolute left-3 top-2.5" />
            <input
              className="w-full pl-9 pr-3 py-2 rounded-xl bg-bg-primary border border-border-default text-sm"
              placeholder="Scan barcode or search product name / SKU..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>

          {filteredProducts.length === 0 ? (
            <p className="text-xs text-text-muted py-8 text-center">
              No active products found. Add products in Catalogue first.
            </p>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
              {filteredProducts.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => addToCart(p)}
                  className="text-left rounded-xl border border-border-subtle bg-bg-primary hover:border-ai-300 p-3 transition-colors"
                >
                  <p className="text-xs font-semibold text-text-primary truncate">{p.name}</p>
                  <p className="text-[11px] text-text-muted mt-0.5">{p.product_code || "SKU"}</p>
                  <p className="text-xs font-bold text-ai-600 mt-2">
                    {formatCurrency(Number(p.unit_price ?? 0), currency)}
                  </p>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Right: Cart & Tender */}
        <div className="bg-bg-surface rounded-2xl border border-border-subtle p-4 flex flex-col justify-between space-y-4">
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <ShoppingBag className="w-4 h-4 text-emerald-600" />
                <h2 className="text-sm font-semibold text-text-primary">Current Cart</h2>
              </div>
              {cart.length > 0 && (
                <button
                  type="button"
                  onClick={() => setCart([])}
                  className="text-xs text-error-600 hover:underline flex items-center gap-1"
                >
                  <Trash2 className="w-3 h-3" /> Clear
                </button>
              )}
            </div>

            {cart.length === 0 ? (
              <p className="text-xs text-text-muted py-6 text-center">Tap products on the left to build a receipt.</p>
            ) : (
              <div className="space-y-2 max-h-64 overflow-y-auto">
                {cart.map((c) => (
                  <div key={c.product_id} className="flex items-center justify-between gap-2 rounded-xl bg-bg-primary px-3 py-2 text-xs">
                    <div className="min-w-0">
                      <p className="font-medium text-text-primary truncate">{c.name}</p>
                      <p className="text-text-muted">{formatCurrency(c.unit_price, currency)}</p>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => updateQty(c.product_id, -1)}
                        className="p-1 rounded-md border border-border-default bg-bg-surface"
                      >
                        <Minus className="w-3 h-3" />
                      </button>
                      <span className="w-5 text-center font-semibold">{c.quantity}</span>
                      <button
                        type="button"
                        onClick={() => updateQty(c.product_id, 1)}
                        className="p-1 rounded-md border border-border-default bg-bg-surface"
                      >
                        <Plus className="w-3 h-3" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="space-y-3 border-t border-border-subtle pt-3">
            <label className="flex items-center gap-2 text-xs text-text-secondary">
              <input
                type="checkbox"
                checked={applyGst}
                onChange={(e) => setApplyGst(e.target.checked)}
                className="rounded border-border-default"
              />
              Apply FBR 18% Sales Tax (GST)
            </label>

            <div className="grid grid-cols-4 gap-1.5">
              {(["CASH", "CARD", "MOBILE", "SPLIT"] as const).map((pm) => (
                <button
                  key={pm}
                  type="button"
                  onClick={() => setPaymentMethod(pm)}
                  className={cn(
                    "py-1.5 rounded-lg border text-[11px] font-medium",
                    paymentMethod === pm
                      ? "border-ai-400 bg-ai-50 text-ai-700"
                      : "border-border-default text-text-secondary"
                  )}
                >
                  {pm}
                </button>
              ))}
            </div>

            <div className="space-y-1 text-xs">
              <div className="flex justify-between text-text-secondary">
                <span>Subtotal</span>
                <span>{formatCurrency(subtotal, currency)}</span>
              </div>
              <div className="flex justify-between text-text-secondary">
                <span>Tax</span>
                <span>{formatCurrency(taxTotal, currency)}</span>
              </div>
              <div className="flex justify-between text-sm font-bold text-text-primary pt-1 border-t border-border-subtle">
                <span>Total</span>
                <span>{formatCurrency(grandTotal, currency)}</span>
              </div>
            </div>

            <button
              type="button"
              disabled={!cart.length || busy}
              onClick={() => void handleCheckout()}
              className="w-full py-2.5 btn-3d btn-shine rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-medium disabled:opacity-40"
            >
              {busy ? "Posting..." : "Complete Sale & Post to GL"}
            </button>
          </div>
        </div>
      </div>

      {/* Last 80mm-Friendly Receipt with FBR QR */}
      {lastReceipt && (
        <div className="bg-white border border-slate-200 rounded-2xl p-4 max-w-sm space-y-2.5">
          <div className="flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-success-700">
              <CheckCircle2 className="w-4 h-4" /> Posted ({lastReceipt.receipt_number})
            </span>
            <button
              type="button"
              onClick={() => window.print()}
              className="inline-flex items-center gap-1 text-xs text-ai-600 hover:underline print:hidden"
            >
              <Printer className="w-3.5 h-3.5" /> Print Receipt
            </button>
          </div>
          <p className="text-[11px] text-slate-500">
            Method: {lastReceipt.payment_method} | Total: {formatCurrency(lastReceipt.total, currency)}
          </p>
          {lastReceipt.fbr_qr_payload && (
            <div className="border-t border-slate-100 pt-2.5 flex items-center gap-3">
              <QRCodeSVG value={lastReceipt.fbr_qr_payload} size={76} />
              <div className="text-[11px] space-y-0.5">
                <p className="font-semibold text-slate-700">FBR Fiscal Receipt</p>
                <p className="font-mono text-slate-600 break-all">{lastReceipt.fbr_invoice_number}</p>
                <span className="inline-block px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 font-medium">
                  {lastReceipt.fbr_status || "FISCALIZED"}
                </span>
              </div>
            </div>
          )}
        </div>
      )}

      {/* POS Webhook Terminals Modal */}
      <Modal open={terminalsOpen} onClose={() => setTerminalsOpen(false)} title="POS Sync Webhook Keys">
        <div className="space-y-4 text-xs">
          <p className="text-text-secondary">
            External POS apps can push receipts to <code className="bg-bg-primary px-1 py-0.5 rounded">POST /api/integrations/pos/sales</code> using header <code className="bg-bg-primary px-1 py-0.5 rounded">X-POS-Key</code>.
          </p>

          {newApiKey && (
            <div className="rounded-xl bg-success-50 border border-success-200 p-3 space-y-1">
              <p className="font-semibold text-success-800">Copy this API key now (shown once):</p>
              <p className="font-mono break-all text-success-900 select-all">{newApiKey}</p>
            </div>
          )}

          <div className="grid grid-cols-3 gap-2">
            <input
              className="px-2.5 py-1.5 rounded-lg border border-border-default bg-bg-primary"
              placeholder="Terminal Name"
              value={termName}
              onChange={(e) => setTermName(e.target.value)}
            />
            <input
              className="px-2.5 py-1.5 rounded-lg border border-border-default bg-bg-primary"
              placeholder="Code (POS-01)"
              value={termCode}
              onChange={(e) => setTermCode(e.target.value)}
            />
            <input
              className="px-2.5 py-1.5 rounded-lg border border-border-default bg-bg-primary"
              placeholder="FBR POS ID (opt)"
              value={fbrPosId}
              onChange={(e) => setFbrPosId(e.target.value)}
            />
          </div>
          <button
            type="button"
            disabled={busy || !termName.trim() || !termCode.trim()}
            onClick={() => void handleCreateTerminal()}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-ai-500 text-white font-medium disabled:opacity-40"
          >
            <Receipt className="w-3.5 h-3.5" /> Generate Terminal Key
          </button>

          {terminals.length > 0 && (
            <div className="border-t border-border-subtle pt-3 space-y-1.5">
              {terminals.map((t) => (
                <div key={t.id} className="flex justify-between items-center rounded-lg bg-bg-primary px-3 py-2">
                  <span>
                    <strong>{t.terminal_name}</strong> ({t.terminal_code})
                  </span>
                  <span className="font-mono text-text-muted">•••• {t.api_key_last4}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </Modal>
    </div>
  );
}
