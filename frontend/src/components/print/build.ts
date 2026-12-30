import type { PurchaseOrder } from "@/lib/api/client";
import type { PrintDoc, PrintDocItem } from "./types";
import { ACCENTS, fmtDate } from "./types";

/* ---- Builders: module records → normalized PrintDoc ---------------
   Each builder maps a module's DB record + line items + party into the
   premium template's shape, keeping column naming module-accurate
   ("Valid until" on quotations, "Reason" on credit/debit notes, …). */

const fmtNum = (n: number | null | undefined) =>
  Number(n ?? 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const partyName = (p: unknown): string => {
  if (!p) return "-";
  const row = Array.isArray(p) ? p[0] : p;
  return (row as { name?: string } | null)?.name ?? "-";
};

interface CommonMeta {
  orgName: string;
  orgLogoUrl?: string | null;
  orgTaxNumber?: string | null;
  orgStrn?: string | null;
  currencyCode?: string;
  partyLabel: string;
  party: unknown;
  partyEmail?: string | null;
  partyTaxNumber?: string | null;
}

const metaDoc = (
  m: CommonMeta
): Pick<
  PrintDoc,
  | "orgName"
  | "orgLogoUrl"
  | "orgTaxNumber"
  | "orgStrn"
  | "currencyCode"
  | "partyLabel"
  | "partyName"
  | "partyEmail"
  | "partyTaxNumber"
> => ({
  orgName: m.orgName,
  orgLogoUrl: m.orgLogoUrl ?? null,
  orgTaxNumber: m.orgTaxNumber,
  orgStrn: m.orgStrn ?? null,
  currencyCode: m.currencyCode ?? "PKR",
  partyLabel: m.partyLabel,
  partyName: partyName(m.party),
  partyEmail: m.partyEmail ?? null,
  partyTaxNumber: m.partyTaxNumber ?? null,
});

/* Quotation → premium printable quotation */
export function buildQuotationDoc(q: Record<string, unknown>, items: Record<string, unknown>[], m: CommonMeta): PrintDoc {
  const accent = ACCENTS.quotation;
  const lines: PrintDocItem[] = items.map((it) => ({
    description: String(it.description ?? "-"),
    quantity: Number(it.quantity ?? 0),
    unitPrice: Number(it.unit_price ?? 0),
    discount: Number(it.discount_amount ?? 0),
    tax: Number(it.tax_amount ?? 0),
    lineTotal: Number(it.line_total ?? 0),
  }));
  return {
    title: "Quotation",
    docNumber: `${String(q.quotation_number ?? "-")}${Number(q.revision ?? 1) > 1 ? ` rev ${Number(q.revision)}` : ""}`,
    status: String(q.status ?? "DRAFT"),
    accent: accent.gradient,
    accentSolid: accent.solid,
    ...metaDoc(m),
    metaRows: [
      { label: "Quotation date", value: fmtDate((q.quotation_date as string) ?? null) },
      { label: "Valid until", value: fmtDate((q.valid_until as string) ?? null) },
      { label: "Total", value: fmtNum(Number(q.total ?? 0)) },
    ],
    items: lines,
    totals: {
      subtotal: Number(q.subtotal ?? 0),
      discount: Number(q.discount_total ?? 0),
      tax: Number(q.tax_total ?? 0),
      total: Number(q.total ?? 0),
    },
    notes: (q.notes as string) ?? null,
    terms: (q.terms as string) ?? null,
  };
}

/* Credit note → premium printable credit note */
export function buildCreditNoteDoc(cn: Record<string, unknown>, items: Record<string, unknown>[], m: CommonMeta): PrintDoc {
  const accent = ACCENTS.creditNote;
  const lines: PrintDocItem[] = items.map((it) => ({
    description: String(it.description ?? "-"),
    quantity: Number(it.quantity ?? 0),
    unitPrice: Number(it.unit_price ?? 0),
    discount: Number(it.discount_amount ?? 0),
    tax: Number(it.tax_amount ?? 0),
    lineTotal: Number(it.line_total ?? 0),
  }));
  return {
    title: "Credit Note",
    docNumber: String(cn.credit_note_number ?? "-"),
    status: String(cn.status ?? "DRAFT"),
    accent: accent.gradient,
    accentSolid: accent.solid,
    ...metaDoc({ ...m, partyLabel: "Credited to" }),
    metaRows: [
      { label: "Credit note date", value: fmtDate((cn.credit_note_date as string) ?? null) },
      { label: "Reason", value: String(cn.reason ?? "-") },
      { label: "Total credited", value: fmtNum(Number(cn.total ?? 0)) },
    ],
    items: lines,
    itemsTitle: "Credited items",
    totals: {
      subtotal: Number(cn.subtotal ?? 0),
      discount: Number(cn.discount_total ?? 0),
      tax: Number(cn.tax_total ?? 0),
      total: Number(cn.total ?? 0),
      paidTone: "credit",
    },
    notes: (cn.reason as string) ?? null,
    notesTitle: "Reason",
  };
}

/* Purchase return → premium printable DEBIT NOTE */
export function buildDebitNoteDoc(r: Record<string, unknown>, items: Record<string, unknown>[], m: CommonMeta): PrintDoc {
  const accent = ACCENTS.debitNote;
  const lines: PrintDocItem[] = items.map((it) => ({
    description: String(it.description ?? "-"),
    quantity: Number(it.quantity ?? 0),
    unitPrice: Number(it.unit_price ?? 0),
    tax: Number(it.tax_amount ?? 0),
    lineTotal: Number(it.line_total ?? 0),
  }));
  return {
    title: "Debit Note",
    docNumber: String(r.return_number ?? "-"),
    status: String(r.status ?? "DRAFT"),
    accent: accent.gradient,
    accentSolid: accent.solid,
    ...metaDoc({ ...m, partyLabel: "Debited to (supplier)" }),
    metaRows: [
      { label: "Return date", value: fmtDate((r.return_date as string) ?? null) },
      { label: "Reason", value: String(r.reason ?? "-") },
      { label: "Total debited", value: fmtNum(Number(r.total ?? 0)) },
    ],
    items: lines,
    itemsTitle: "Returned items",
    totals: {
      subtotal: Number(r.subtotal ?? 0),
      tax: Number(r.tax_total ?? 0),
      total: Number(r.total ?? 0),
      paidTone: "credit",
    },
    notes: (r.reason as string) ?? null,
    notesTitle: "Reason",
  };
}

/* Purchase bill → premium printable vendor bill */
export function buildBillDoc(b: Record<string, unknown>, items: Record<string, unknown>[], m: CommonMeta): PrintDoc {
  const accent = ACCENTS.bill;
  const lines: PrintDocItem[] = items.map((it) => ({
    description: String(it.description ?? "-"),
    quantity: Number(it.quantity ?? 0),
    unitPrice: Number(it.unit_price ?? 0),
    discount: Number(it.discount_amount ?? 0),
    tax: Number(it.tax_amount ?? 0),
    lineTotal: Number(it.line_total ?? 0),
  }));
  const paid = Number(b.amount_paid ?? 0);
  const chainParts = [
    b.source_grn_number,
    b.source_po_number,
    b.source_rfq_number,
  ].filter(Boolean) as string[];
  return {
    title: "Purchase Bill",
    docNumber: String(b.bill_number ?? "-"),
    status: String(b.status ?? "DRAFT"),
    accent: accent.gradient,
    accentSolid: accent.solid,
    ...metaDoc({ ...m, partyLabel: "Supplier" }),
    metaRows: [
      { label: "Bill date", value: fmtDate((b.bill_date as string) ?? null) },
      { label: "Due date", value: fmtDate((b.due_date as string) ?? null) },
      { label: "Amount due", value: fmtNum(Math.max(0, Number(b.total ?? 0) - paid)) },
      ...(chainParts.length > 0
        ? [{ label: "Procurement Chain", value: chainParts.join(" ← ") }]
        : []),
    ],
    items: lines,
    itemsTitle: "Purchased items",
    totals: {
      subtotal: Number(b.subtotal ?? 0),
      discount: Number(b.discount_total ?? 0),
      tax: Number(b.tax_total ?? 0),
      total: Number(b.total ?? 0),
      paid,
      balance: Math.max(0, Number(b.total ?? 0) - paid),
      paidTone: "debit",
    },
    notes: (b.notes as string) ?? null,
    signatures: ["Prepared By", "Accounts Approval", "Authorized Signatory"],
  };
}

/* Procurement documents (RFQ, Purchase Order, Goods Received Note) → PrintDoc */
export function buildPurchaseOrderDoc(
  order: PurchaseOrder,
  orgMeta: {
    orgName: string;
    orgLogoUrl?: string | null;
    orgTaxNumber?: string | null;
    orgStrn?: string | null;
    currencyCode?: string;
  }
): PrintDoc {
  const numUpper = String(order.po_number || "").toUpperCase();
  const isRfq = numUpper.startsWith("RFQ") || order.status === "RFQ";
  const isGrn = numUpper.startsWith("GRN") || order.status === "RECEIVED";

  const docKind = isGrn
    ? {
        title: "Goods Received Note",
        accent: ACCENTS.grn,
        dateLabel: "Receipt Date",
        itemsTitle: "Received & Inspected Items",
        quantityTitle: "Qty Received",
        signatures: [
          "Received & Counted By",
          "Quality / Inspection Officer",
          "Warehouse Storekeeper",
        ],
      }
    : isRfq
    ? {
        title: "Request for Quotation",
        accent: ACCENTS.rfq,
        dateLabel: "RFQ Issue Date",
        itemsTitle: "Requested Goods / Services",
        quantityTitle: "Requested Qty",
        signatures: [
          "Prepared By (Procurement)",
          "Department Review",
          "Vendor Quote Confirmation",
        ],
      }
    : {
        title: "Purchase Order",
        accent: ACCENTS.po,
        dateLabel: "Order Date",
        itemsTitle: "Ordered Line Items",
        quantityTitle: "Order Qty",
        signatures: [
          "Prepared By",
          "Procurement Manager",
          "Supplier Acceptance",
        ],
      };

  const items: PrintDocItem[] = (order.items ?? []).map((it) => ({
    description: String(it.description || "-"),
    quantity: Number(it.quantity ?? 0),
    unitPrice: Number(it.unit_price ?? 0),
    tax: Number(it.tax_amount ?? 0),
    lineTotal: Number(it.line_total ?? Number(it.quantity ?? 0) * Number(it.unit_price ?? 0)),
  }));

  const chainTrail =
    order.chain && order.chain.length > 0
      ? order.chain.map((n) => n.doc_number).join(" -> ")
      : [
          order.source_rfq_number,
          order.source_po_number,
          order.source_grn_number,
          order.accrual_bill_number,
          order.payment_number,
        ]
          .filter(Boolean)
          .join(" -> ");

  const metaRows: { label: string; value: string }[] = [
    { label: docKind.dateLabel, value: fmtDate(order.order_date ?? null) },
    {
      label: isGrn ? "Reference Delivery" : "Expected Delivery",
      value: fmtDate(order.expected_delivery_date ?? null),
    },
    {
      label: "Currency",
      value: order.currency_code || orgMeta.currencyCode || "PKR",
    },
  ];
  if (chainTrail) {
    metaRows.push({ label: "Traceability", value: chainTrail });
  }
  if (order.accrual_bill_number) {
    metaRows.push({
      label: "Accrual Bill",
      value: `${order.accrual_bill_number} (${order.accrual_bill_status || "OPEN"})`,
    });
  }

  return {
    title: docKind.title,
    docNumber: String(order.po_number || "-"),
    status: String(order.status || "ORDERED"),
    accent: docKind.accent.gradient,
    accentSolid: docKind.accent.solid,
    currencyCode: order.currency_code || orgMeta.currencyCode || "PKR",
    orgName: orgMeta.orgName,
    orgLogoUrl: orgMeta.orgLogoUrl ?? null,
    orgTaxNumber: orgMeta.orgTaxNumber ?? null,
    orgStrn: orgMeta.orgStrn ?? null,
    partyLabel: isRfq ? "Supplier (Vendor)" : isGrn ? "Received From (Supplier)" : "Vendor / Supplier",
    partyName: order.supplier_name || "-",
    partyEmail: order.supplier_email ?? null,
    metaRows,
    items,
    itemsTitle: docKind.itemsTitle,
    quantityTitle: docKind.quantityTitle,
    totals: {
      subtotal: Number(order.subtotal ?? 0),
      tax: Number(order.tax_total ?? 0),
      total: Number(order.total ?? 0),
    },
    notes: order.notes ?? null,
    terms: order.terms ?? null,
    signatures: docKind.signatures,
  };
}

/* Sales invoice → normalized PrintDoc (for vector PDF & .tex export) */
export function buildInvoicePrintDoc(
  inv: Record<string, unknown>,
  items: Record<string, unknown>[],
  m: CommonMeta
): PrintDoc {
  const accent = ACCENTS.invoice;
  const lines: PrintDocItem[] = items.map((it) => ({
    description: String(it.description ?? "-"),
    quantity: Number(it.quantity ?? 0),
    unitPrice: Number(it.unit_price ?? 0),
    discount: Number(it.discount_amount ?? 0),
    tax: Number(it.tax_amount ?? 0),
    lineTotal: Number(it.line_total ?? 0),
  }));
  const paid = Number(inv.amount_paid ?? 0);
  const total = Number(inv.total ?? 0);
  return {
    title: "Sales Invoice",
    docNumber: String(inv.invoice_number ?? "-"),
    status: String(inv.status ?? "DRAFT"),
    accent: accent.gradient,
    accentSolid: accent.solid,
    ...metaDoc({
      ...m,
      currencyCode: String(inv.currency_code ?? m.currencyCode ?? "PKR"),
    }),
    metaRows: [
      { label: "Invoice Date", value: fmtDate((inv.invoice_date as string) ?? null) },
      { label: "Due Date", value: fmtDate((inv.due_date as string) ?? null) },
      { label: "Currency", value: String(inv.currency_code ?? m.currencyCode ?? "PKR") },
      ...(inv.fbr_invoice_number
        ? [{ label: "FBR Invoice No", value: String(inv.fbr_invoice_number) }]
        : []),
    ],
    items: lines,
    itemsTitle: "Invoiced Items",
    totals: {
      subtotal: Number(inv.subtotal ?? 0),
      discount: Number(inv.discount_total ?? 0),
      tax: Number(inv.tax_total ?? 0),
      total,
      paid,
      balance: Math.max(0, total - paid),
      paidTone: "debit",
    },
    notes: (inv.notes as string) ?? null,
    terms: (inv.terms as string) ?? null,
    fbrInvoiceNumber: (inv.fbr_invoice_number as string) ?? null,
    qrPayload: (inv.fbr_qr_payload as string) ?? (inv.fbr_invoice_number as string) ?? null,
    signatures: ["Prepared By", "Authorized Signatory", "Customer Acknowledgement"],
  };
}