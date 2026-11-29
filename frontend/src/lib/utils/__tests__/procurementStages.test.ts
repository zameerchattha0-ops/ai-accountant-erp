import { describe, it, expect } from "vitest";
import type { PurchaseOrder } from "@/lib/api/client";
import {
  countBilledSubStatuses,
  filterPurchaseOrdersForTab,
  isOriginatingRfq,
  isOriginatingThread,
  resolveBilledSubStatus,
  resolveRfqCurrentStage,
  resolveThreadCurrentStage,
} from "../procurementStages";

function makeOrder(overrides: Partial<PurchaseOrder>): PurchaseOrder {
  return {
    id: "id-1",
    organization_id: "org-1",
    po_number: "RFQ-000001",
    status: "RFQ",
    order_date: "2026-11-28",
    currency_code: "PKR",
    subtotal: 30000,
    tax_total: 0,
    total: 30000,
    created_at: "2026-11-28T10:00:00Z",
    updated_at: "2026-11-28T10:00:00Z",
    ...overrides,
  };
}

describe("procurementStages", () => {
  const rfqPromotedToGrn = makeOrder({
    id: "rfq-5",
    po_number: "RFQ-000005",
    status: "RFQ",
    supplier_name: "Tech Depot",
    is_promoted: true,
    promoted_to_order_id: "po-2",
    promoted_to_po_number: "PO-000002",
    chain: [
      { id: "rfq-5", doc_number: "RFQ-000005", stage: "RFQ", status: "RFQ", record_type: "ORDER", total: 30000, is_current: true },
      { id: "po-2", doc_number: "PO-000002", stage: "ORDERED", status: "ORDERED", record_type: "ORDER", total: 30000 },
      { id: "grn-2", doc_number: "GRN-000002", stage: "RECEIVED", status: "RECEIVED", record_type: "ORDER", total: 30000 },
    ],
  });

  const po2 = makeOrder({
    id: "po-2",
    po_number: "PO-000002",
    status: "ORDERED",
    parent_order_id: "rfq-5",
    source_rfq_id: "rfq-5",
    supplier_name: "Tech Depot",
    is_promoted: true,
    promoted_to_order_id: "grn-2",
    promoted_to_po_number: "GRN-000002",
  });

  const grn2 = makeOrder({
    id: "grn-2",
    po_number: "GRN-000002",
    status: "RECEIVED",
    parent_order_id: "po-2",
    source_rfq_id: "rfq-5",
    source_po_id: "po-2",
    supplier_name: "Tech Depot",
    is_promoted: false,
  });

  const rfqBilled = makeOrder({
    id: "rfq-4",
    po_number: "RFQ-000004",
    status: "RFQ",
    supplier_name: "ElectroMart",
    is_promoted: true,
    chain: [
      { id: "rfq-4", doc_number: "RFQ-000004", stage: "RFQ", status: "RFQ", record_type: "ORDER", total: 36000, is_current: true },
      { id: "po-1", doc_number: "PO-000001", stage: "ORDERED", status: "ORDERED", record_type: "ORDER", total: 36000 },
      { id: "grn-1", doc_number: "GRN-000001", stage: "RECEIVED", status: "RECEIVED", record_type: "ORDER", total: 36000 },
      { id: "bill-19", doc_number: "PUR-000019", stage: "BILLED", status: "DRAFT", record_type: "BILL", total: 36000 },
    ],
  });

  const billProj = makeOrder({
    id: "bill-19",
    po_number: "PUR-000019",
    record_type: "BILL",
    status: "BILLED",
    bill_status: "DRAFT",
    source_rfq_id: "rfq-4",
    supplier_name: "ElectroMart",
  });

  const legacyBilledRfq = makeOrder({
    id: "rfq-3",
    po_number: "RFQ-000003",
    status: "BILLED",
    supplier_name: "Global IT",
    chain: [
      { id: "rfq-3", doc_number: "RFQ-000003", stage: "BILLED", status: "BILLED", record_type: "ORDER", total: 25000, is_current: true },
    ],
  });

  const standalonePo = makeOrder({
    id: "po-8",
    po_number: "PO-000008",
    status: "ORDERED",
    supplier_name: "Direct Vendor",
    item_summary: "2 x Network Switch",
    chain: [
      { id: "po-8", doc_number: "PO-000008", stage: "ORDERED", status: "ORDERED", record_type: "ORDER", total: 40000, is_current: true },
    ],
  });

  const openBillProj = makeOrder({
    id: "bill-22",
    po_number: "PUR-000022",
    record_type: "BILL",
    status: "BILLED",
    bill_status: "OPEN",
    source_po_id: "po-8",
    supplier_name: "Direct Vendor",
  });

  const paidBillProj = makeOrder({
    id: "bill-23",
    po_number: "PUR-000023",
    record_type: "BILL",
    status: "BILLED",
    bill_status: "PAID",
    payment_id: "pay-23",
    payment_number: "PAY-000023",
    source_rfq_id: "rfq-8",
    supplier_name: "ElectroMart",
  });

  const allRows = [rfqPromotedToGrn, po2, grn2, rfqBilled, billProj, legacyBilledRfq, standalonePo, openBillProj, paidBillProj];

  it("shows originating RFQs AND standalone POs on ALL without flattening child PO/GRN/PUR rows", () => {
    expect(isOriginatingThread(rfqPromotedToGrn)).toBe(true);
    expect(isOriginatingThread(standalonePo)).toBe(true);
    expect(isOriginatingRfq(standalonePo)).toBe(true);
    expect(isOriginatingThread(po2)).toBe(false);
    expect(isOriginatingThread(grn2)).toBe(false);
    expect(isOriginatingThread(billProj)).toBe(false);
    expect(isOriginatingThread(legacyBilledRfq)).toBe(true);

    const allTab = filterPurchaseOrdersForTab(allRows, "ALL", "");
    expect(allTab.map((r) => r.po_number)).toEqual([
      "RFQ-000005",
      "RFQ-000004",
      "RFQ-000003",
      "PO-000008",
    ]);
    expect(filterPurchaseOrdersForTab(allRows, "ALL", "Network Switch").map((r) => r.po_number)).toEqual([
      "PO-000008",
    ]);
  });

  it("keeps stage-specific tabs showing their stage documents and segregates Billed Open/Paid/Draft", () => {
    expect(filterPurchaseOrdersForTab(allRows, "ORDERED", "").map((r) => r.po_number)).toEqual(["PO-000002", "PO-000008"]);
    expect(filterPurchaseOrdersForTab(allRows, "RECEIVED", "").map((r) => r.po_number)).toEqual(["GRN-000002"]);
    expect(filterPurchaseOrdersForTab(allRows, "BILLED", "").map((r) => r.po_number)).toEqual([
      "PUR-000019",
      "RFQ-000003",
      "PUR-000022",
      "PUR-000023",
    ]);
    expect(filterPurchaseOrdersForTab(allRows, "BILLED", "", "OPEN").map((r) => r.po_number)).toEqual([
      "PUR-000022",
    ]);
    expect(filterPurchaseOrdersForTab(allRows, "BILLED", "", "PAID").map((r) => r.po_number)).toEqual([
      "PUR-000023",
    ]);
    expect(filterPurchaseOrdersForTab(allRows, "BILLED", "", "DRAFT").map((r) => r.po_number)).toEqual([
      "PUR-000019",
      "RFQ-000003",
    ]);
    expect(countBilledSubStatuses(allRows)).toEqual({ all: 4, open: 1, paid: 1, draft: 2 });
    expect(resolveBilledSubStatus(openBillProj)).toBe("OPEN");
    expect(resolveBilledSubStatus(paidBillProj)).toBe("PAID");
    expect(resolveBilledSubStatus(legacyBilledRfq)).toBe("DRAFT");
  });

  it("resolves current lifecycle stage, billSubStatus, and direct link along thread chain", () => {
    const grnStage = resolveRfqCurrentStage(rfqPromotedToGrn);
    expect(grnStage.stage).toBe("RECEIVED");
    expect(grnStage.latestDocNumber).toBe("GRN-000002");
    expect(grnStage.hasPromotedChild).toBe(true);
    expect(grnStage.isBill).toBe(false);

    const standaloneStage = resolveThreadCurrentStage(standalonePo);
    expect(standaloneStage.stage).toBe("ORDERED");
    expect(standaloneStage.latestDocNumber).toBe("PO-000008");
    expect(standaloneStage.hasPromotedChild).toBe(false);

    const billedStage = resolveThreadCurrentStage(rfqBilled);
    expect(billedStage.stage).toBe("BILLED");
    expect(billedStage.billSubStatus).toBe("DRAFT");
    expect(billedStage.isPaid).toBe(false);
    expect(billedStage.latestDocNumber).toBe("PUR-000019");
    expect(billedStage.hasPromotedChild).toBe(true);
    expect(billedStage.isBill).toBe(true);

    const openRfqStage = resolveRfqCurrentStage(makeOrder({ id: "rfq-6", po_number: "RFQ-000006", status: "RFQ" }));
    expect(openRfqStage.stage).toBe("RFQ");
    expect(openRfqStage.hasPromotedChild).toBe(false);

    const cancelledStage = resolveRfqCurrentStage(
      makeOrder({
        id: "rfq-7",
        po_number: "RFQ-000007",
        status: "RFQ",
        chain: [
          { id: "rfq-7", doc_number: "RFQ-000007", stage: "RFQ", status: "RFQ", record_type: "ORDER", total: 1000 },
          { id: "po-7", doc_number: "PO-000007", stage: "ORDERED", status: "CANCELLED", record_type: "ORDER", total: 1000 },
        ],
      })
    );
    expect(cancelledStage.stage).toBe("CANCELLED");

    const settledRfq = makeOrder({
      id: "rfq-8",
      po_number: "RFQ-000008",
      status: "RFQ",
      chain: [
        { id: "rfq-8", doc_number: "RFQ-000008", stage: "RFQ", status: "RFQ", record_type: "ORDER", total: 59000 },
        { id: "po-8", doc_number: "PO-000008", stage: "ORDERED", status: "ORDERED", record_type: "ORDER", total: 59000 },
        { id: "grn-8", doc_number: "GRN-000008", stage: "RECEIVED", status: "RECEIVED", record_type: "ORDER", total: 59000 },
        { id: "bill-88", doc_number: "PUR-000088", stage: "BILLED", status: "PAID", record_type: "BILL", total: 59000 },
        { id: "pay-88", doc_number: "PAY-000088", stage: "PAID", status: "COMPLETED", record_type: "PAYMENT", total: 59000 },
      ],
    });
    const settledStage = resolveThreadCurrentStage(settledRfq);
    expect(settledStage.stage).toBe("BILLED");
    expect(settledStage.billSubStatus).toBe("PAID");
    expect(settledStage.isPaid).toBe(true);
    expect(settledStage.latestDocNumber).toBe("PUR-000088");
    expect(settledStage.paymentDocNumber).toBe("PAY-000088");
    expect(settledStage.paymentDocId).toBe("pay-88");
    expect(settledStage.isBill).toBe(true);
    expect(filterPurchaseOrdersForTab([settledRfq], "ALL", "PAY-000088")).toHaveLength(1);
  });
});
