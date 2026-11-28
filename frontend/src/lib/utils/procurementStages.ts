import type { PurchaseOrder, PurchaseOrderChainNode } from "@/lib/api/client";

export interface RfqCurrentStageSummary {
  /** Current overall lifecycle stage of the procurement thread */
  stage: "RFQ" | "ORDERED" | "RECEIVED" | "BILLED" | "CANCELLED";
  /** Latest document number along the chain (e.g. PO-000002, GRN-000002, PUR-000019) */
  latestDocNumber: string;
  /** Latest record ID for direct navigation */
  latestDocId: string;
  /** Whether the latest node is a Purchase Bill */
  isBill: boolean;
  /** True when the thread has advanced beyond the initial RFQ document */
  hasPromotedChild: boolean;
  /** Linked settlement payment number (PAY-#) when settled */
  paymentDocNumber?: string | null;
  /** Linked settlement payment ID */
  paymentDocId?: string | null;
  /** Clean short label for the current-stage link */
  ctaLabel: string;
}

/**
 * Determine whether a row represents an originating RFQ row for the `All Stages` tab.
 * Stage documents (PO-#, GRN-#, PUR-#) promoted from an RFQ belong in their own
 * stage tabs (`Ordered (PO)`, `Received (GRN)`, `Billed`), never flattened in `All Stages`.
 */
export function isOriginatingRfq(order: PurchaseOrder): boolean {
  if (!order || order.record_type === "BILL") return false;
  if (order.parent_order_id || order.source_rfq_id || order.source_po_id) return false;
  const statusUpper = String(order.status || "").toUpperCase();
  const numUpper = String(order.po_number || "").toUpperCase();
  return statusUpper === "RFQ" || numUpper.startsWith("RFQ-");
}

/**
 * Walk an RFQ's linked stage chain (or promoted pointers) to resolve its current
 * active stage and direct jump destination.
 */
export function resolveRfqCurrentStage(order: PurchaseOrder): RfqCurrentStageSummary {
  const chain: PurchaseOrderChainNode[] = Array.isArray(order.chain) ? order.chain : [];
  const paymentNode = chain.find((n) => n.stage === "PAID" || n.record_type === "PAYMENT");
  const docChain = chain.filter((n) => n.stage !== "PAID" && n.record_type !== "PAYMENT");
  const latest: PurchaseOrderChainNode | undefined =
    docChain.length > 0 ? docChain[docChain.length - 1] : undefined;

  if (latest) {
    const cancelled = String(latest.status || "").toUpperCase() === "CANCELLED";
    const stageRaw = cancelled ? "CANCELLED" : String(latest.stage || order.status || "RFQ").toUpperCase();
    const stage = (
      ["RFQ", "ORDERED", "RECEIVED", "BILLED", "CANCELLED"].includes(stageRaw)
        ? stageRaw
        : "RFQ"
    ) as RfqCurrentStageSummary["stage"];
    const isBill = latest.record_type === "BILL";
    const hasPromotedChild = latest.id !== order.id && latest.doc_number !== order.po_number;
    return {
      stage,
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

  // Fallback if chain was omitted (e.g., partial projection or legacy single-row RFQ)
  if (order.promoted_to_bill_id && order.promoted_to_bill_number) {
    return {
      stage: "BILLED",
      latestDocNumber: order.promoted_to_bill_number,
      latestDocId: order.promoted_to_bill_id,
      isBill: true,
      hasPromotedChild: true,
      ctaLabel: `Open ${order.promoted_to_bill_number}`,
    };
  }
  if (order.promoted_to_order_id && order.promoted_to_po_number) {
    const promotedStage = String(order.promoted_to_status || "ORDERED").toUpperCase();
    const stage = (
      ["RFQ", "ORDERED", "RECEIVED", "BILLED", "CANCELLED"].includes(promotedStage)
        ? promotedStage
        : "ORDERED"
    ) as RfqCurrentStageSummary["stage"];
    return {
      stage,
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
  ) as RfqCurrentStageSummary["stage"];
  return {
    stage,
    latestDocNumber: order.po_number,
    latestDocId: order.id,
    isBill: false,
    hasPromotedChild: false,
    ctaLabel: `Open ${order.po_number}`,
  };
}

/**
 * Filter rows for the selected stage tab & search query:
 * - `ALL`: returns ONLY originating RFQs (each displaying its current lifecycle stage).
 * - Other tabs (`RFQ`, `ORDERED`, `RECEIVED`, `BILLED`, `CANCELLED`): returns stage documents matching that tab.
 */
export function filterPurchaseOrdersForTab(
  orders: PurchaseOrder[] | null,
  statusFilter: string,
  search: string
): PurchaseOrder[] {
  if (!orders) return [];
  const tabUpper = String(statusFilter || "ALL").toUpperCase();
  const byTab =
    tabUpper === "ALL"
      ? orders.filter(isOriginatingRfq)
      : orders.filter((o) => String(o.status || "").toUpperCase() === tabUpper);

  const q = search.trim().toLowerCase();
  if (!q) return byTab;

  return byTab.filter((o) => {
    const chainText = (o.chain || []).map((c) => c.doc_number).join(" ").toLowerCase();
    return (
      o.po_number.toLowerCase().includes(q) ||
      Boolean(o.supplier_name && o.supplier_name.toLowerCase().includes(q)) ||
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
