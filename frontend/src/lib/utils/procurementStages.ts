import type { PurchaseOrder, PurchaseOrderChainNode } from "@/lib/api/client";

export type BilledSubFilter = "ALL" | "OPEN" | "PAID" | "DRAFT";

export interface ThreadCurrentStageSummary {
  /** Current overall lifecycle stage of the procurement thread */
  stage: "RFQ" | "ORDERED" | "RECEIVED" | "BILLED" | "CANCELLED";
  /** Sub-status when stage is BILLED (OPEN, PAID, or DRAFT) */
  billSubStatus?: "OPEN" | "PAID" | "DRAFT" | null;
  /** True when the thread's bill has been settled */
  isPaid: boolean;
  /** Latest document number along the chain (e.g. PO-000002, GRN-000002, PUR-000019) */
  latestDocNumber: string;
  /** Latest record ID for direct navigation */
  latestDocId: string;
  /** Whether the latest node is a Purchase Bill */
  isBill: boolean;
  /** True when the thread has advanced beyond the originating document */
  hasPromotedChild: boolean;
  /** Linked settlement payment number (PAY-#) when settled */
  paymentDocNumber?: string | null;
  /** Linked settlement payment ID */
  paymentDocId?: string | null;
  /** Clean short label for the current-stage link */
  ctaLabel: string;
}

export type RfqCurrentStageSummary = ThreadCurrentStageSummary;

/**
 * Determine whether a row represents an originating procurement thread root for `All Stages`.
 * Includes standalone RFQs, standalone POs, and standalone GRNs that have no parent/source link,
 * while excluding promoted child stage docs and BILL projections so chains aren't duplicated.
 */
export function isOriginatingThread(order: PurchaseOrder): boolean {
  if (!order || order.record_type === "BILL") return false;
  if (
    order.parent_order_id ||
    order.source_rfq_id ||
    order.source_po_id ||
    order.source_grn_id
  ) {
    return false;
  }
  return true;
}

export const isOriginatingRfq = isOriginatingThread;

/**
 * Resolve normalized settlement status (`OPEN` | `PAID` | `DRAFT`) for a BILLED row or thread.
 */
export function resolveBilledSubStatus(order: PurchaseOrder): "OPEN" | "PAID" | "DRAFT" {
  const chain: PurchaseOrderChainNode[] = Array.isArray(order.chain) ? order.chain : [];
  const paymentNode = chain.find((n) => n.stage === "PAID" || n.record_type === "PAYMENT");
  const billNode = [...chain].reverse().find((n) => n.record_type === "BILL");
  const rawBillStatus = String(
    billNode?.status || order.bill_status || ""
  ).toUpperCase();

  if (
    paymentNode ||
    order.payment_id ||
    order.payment_number ||
    rawBillStatus === "PAID"
  ) {
    return "PAID";
  }

  if (
    rawBillStatus === "DRAFT" ||
    (order.record_type !== "BILL" &&
      !billNode &&
      !order.accrual_bill_id &&
      !order.promoted_to_bill_id)
  ) {
    return "DRAFT";
  }

  return "OPEN";
}

/**
 * Walk a thread's linked stage chain (or promoted pointers) to resolve its current
 * active stage, bill sub-status, and direct jump destination.
 */
export function resolveThreadCurrentStage(order: PurchaseOrder): ThreadCurrentStageSummary {
  const chain: PurchaseOrderChainNode[] = Array.isArray(order.chain) ? order.chain : [];
  const paymentNode = chain.find((n) => n.stage === "PAID" || n.record_type === "PAYMENT");
  const docChain = chain.filter((n) => n.stage !== "PAID" && n.record_type !== "PAYMENT");
  const latest: PurchaseOrderChainNode | undefined =
    docChain.length > 0 ? docChain[docChain.length - 1] : undefined;

  if (latest) {
    const cancelled = String(latest.status || "").toUpperCase() === "CANCELLED";
    const stageRaw = cancelled
      ? "CANCELLED"
      : String(latest.stage || order.status || "RFQ").toUpperCase();
    const stage = (
      ["RFQ", "ORDERED", "RECEIVED", "BILLED", "CANCELLED"].includes(stageRaw)
        ? stageRaw
        : "RFQ"
    ) as ThreadCurrentStageSummary["stage"];
    const isBill = latest.record_type === "BILL";
    const hasPromotedChild = latest.id !== order.id && latest.doc_number !== order.po_number;
    const billSubStatus = stage === "BILLED" ? resolveBilledSubStatus(order) : null;
    return {
      stage,
      billSubStatus,
      isPaid: billSubStatus === "PAID",
      latestDocNumber: latest.doc_number || order.po_number,
      latestDocId: latest.id || order.id,
      isBill,
      hasPromotedChild,
      paymentDocNumber: paymentNode?.doc_number || order.payment_number || null,
      paymentDocId: paymentNode?.id || order.payment_id || null,
      ctaLabel: isBill
        ? `Open ${latest.doc_number}`
        : stage === "RECEIVED"
        ? `View ${latest.doc_number}`
        : `Open ${latest.doc_number}`,
    };
  }

  // Fallback if chain was omitted (e.g., partial projection or legacy single-row doc)
  if (order.promoted_to_bill_id && order.promoted_to_bill_number) {
    const billSubStatus = resolveBilledSubStatus(order);
    return {
      stage: "BILLED",
      billSubStatus,
      isPaid: billSubStatus === "PAID",
      latestDocNumber: order.promoted_to_bill_number,
      latestDocId: order.promoted_to_bill_id,
      isBill: true,
      hasPromotedChild: true,
      paymentDocNumber: order.payment_number || null,
      paymentDocId: order.payment_id || null,
      ctaLabel: `Open ${order.promoted_to_bill_number}`,
    };
  }
  if (order.promoted_to_order_id && order.promoted_to_po_number) {
    const promotedStage = String(order.promoted_to_status || "ORDERED").toUpperCase();
    const stage = (
      ["RFQ", "ORDERED", "RECEIVED", "BILLED", "CANCELLED"].includes(promotedStage)
        ? promotedStage
        : "ORDERED"
    ) as ThreadCurrentStageSummary["stage"];
    const billSubStatus = stage === "BILLED" ? resolveBilledSubStatus(order) : null;
    return {
      stage,
      billSubStatus,
      isPaid: billSubStatus === "PAID",
      latestDocNumber: order.promoted_to_po_number,
      latestDocId: order.promoted_to_order_id,
      isBill: false,
      hasPromotedChild: true,
      ctaLabel: `Open ${order.promoted_to_po_number}`,
    };
  }

  const fallbackStageRaw = String(order.status || "RFQ").toUpperCase();
  const stage = (
    ["RFQ", "ORDERED", "RECEIVED", "BILLED", "CANCELLED"].includes(fallbackStageRaw)
      ? fallbackStageRaw
      : "RFQ"
  ) as ThreadCurrentStageSummary["stage"];
  const billSubStatus = stage === "BILLED" ? resolveBilledSubStatus(order) : null;
  return {
    stage,
    billSubStatus,
    isPaid: billSubStatus === "PAID",
    latestDocNumber: order.po_number,
    latestDocId: order.id,
    isBill: order.record_type === "BILL",
    hasPromotedChild: false,
    paymentDocNumber: order.payment_number || null,
    paymentDocId: order.payment_id || null,
    ctaLabel: `Open ${order.po_number}`,
  };
}

export const resolveRfqCurrentStage = resolveThreadCurrentStage;

export function countBilledSubStatuses(orders: PurchaseOrder[] | null): {
  all: number;
  open: number;
  paid: number;
  draft: number;
} {
  if (!orders) return { all: 0, open: 0, paid: 0, draft: 0 };
  const billed = orders.filter((o) => String(o.status || "").toUpperCase() === "BILLED");
  let open = 0;
  let paid = 0;
  let draft = 0;
  for (const row of billed) {
    const sub = resolveBilledSubStatus(row);
    if (sub === "PAID") paid += 1;
    else if (sub === "DRAFT") draft += 1;
    else open += 1;
  }
  return { all: billed.length, open, paid, draft };
}

/**
 * Filter rows for the selected stage tab, optional Billed sub-filter & search query:
 * - `ALL`: returns originating threads (standalone RFQs + standalone POs/GRNs, without duplicated child docs).
 * - Other tabs (`RFQ`, `ORDERED`, `RECEIVED`, `BILLED`, `CANCELLED`): returns stage documents matching that tab.
 */
export function filterPurchaseOrdersForTab(
  orders: PurchaseOrder[] | null,
  statusFilter: string,
  search: string,
  billedSubFilter: BilledSubFilter = "ALL"
): PurchaseOrder[] {
  if (!orders) return [];
  const tabUpper = String(statusFilter || "ALL").toUpperCase();
  let byTab =
    tabUpper === "ALL"
      ? orders.filter(isOriginatingThread)
      : orders.filter((o) => String(o.status || "").toUpperCase() === tabUpper);

  if (tabUpper === "BILLED" && billedSubFilter !== "ALL") {
    byTab = byTab.filter((o) => resolveBilledSubStatus(o) === billedSubFilter);
  }

  const q = search.trim().toLowerCase();
  if (!q) return byTab;

  return byTab.filter((o) => {
    const chainText = (o.chain || []).map((c) => c.doc_number).join(" ").toLowerCase();
    return (
      o.po_number.toLowerCase().includes(q) ||
      Boolean(o.supplier_name && o.supplier_name.toLowerCase().includes(q)) ||
      Boolean(o.item_summary && o.item_summary.toLowerCase().includes(q)) ||
      Boolean(o.notes && o.notes.toLowerCase().includes(q)) ||
      Boolean(o.promoted_to_po_number && o.promoted_to_po_number.toLowerCase().includes(q)) ||
      Boolean(o.promoted_to_bill_number && o.promoted_to_bill_number.toLowerCase().includes(q)) ||
      Boolean(o.source_rfq_number && o.source_rfq_number.toLowerCase().includes(q)) ||
      Boolean(o.source_po_number && o.source_po_number.toLowerCase().includes(q)) ||
      Boolean(o.source_grn_number && o.source_grn_number.toLowerCase().includes(q)) ||
      Boolean(o.accrual_bill_number && o.accrual_bill_number.toLowerCase().includes(q)) ||
      Boolean(o.payment_number && o.payment_number.toLowerCase().includes(q)) ||
      chainText.includes(q)
    );
  });
}
