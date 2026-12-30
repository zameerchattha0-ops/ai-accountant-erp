import type { ReactNode } from "react";

/* ---- Normalized printable document -------------------------------
   One shape feeds the enterprise DocTemplate, LaTeX (.tex) generator,
   and vector PDF exporter across every ERP module:
   quotations, invoices, credit notes, debit notes, purchase bills,
   RFQs, purchase orders (PO), and goods received notes (GRN). */
export interface PrintDocTotals {
  subtotal?: number;
  discount?: number;
  tax?: number;
  total: number;
  paid?: number;
  balance?: number;
  paidLabel?: string;
  balanceLabel?: string;
  paidTone?: "credit" | "debit";
}

export interface PrintDocItem {
  description: string;
  quantity: number;
  unitPrice: number;
  discount?: number;
  tax?: number;
  lineTotal: number;
}

export interface PrintDoc {
  /* Letterhead band */
  title: string;             // e.g. "Purchase Order", "Goods Received Note"
  docSubtitle?: string;      // optional formal header subtitle
  docNumber: string;         // e.g. "PO-000013"
  status: string;            // e.g. "ORDERED", "RECEIVED", "POSTED"
  accent: string;            // tailwind gradient classes
  accentSolid: string;       // print-safe solid class
  currencyCode?: string;     // e.g. "PKR"

  orgName: string;
  orgLogoUrl?: string | null;
  orgTaxNumber?: string | null;
  orgStrn?: string | null;

  /* Meta grid */
  partyLabel: string;        // "Supplier" / "Billed to" / "Prepared for"
  partyName: string;
  partyEmail?: string | null;
  partyTaxNumber?: string | null;
  metaRows: { label: string; value: string }[];

  /* Body */
  items: PrintDocItem[];
  itemsTitle?: string;
  quantityTitle?: string;
  unitTitle?: string;

  totals: PrintDocTotals;

  notes?: string | null;
  notesTitle?: string;
  terms?: string | null;
  termsTitle?: string;
  fbrInvoiceNumber?: string | null;
  qrPayload?: string | null;
  signatures?: string[];
  footer?: ReactNode;
}

export const fmtDate = (d: string | null) =>
  d
    ? new Date(d).toLocaleDateString("en-GB", {
        day: "2-digit",
        month: "short",
        year: "numeric",
      })
    : "-";

export const ACCENTS = {
  quotation: { gradient: "from-teal-600 to-emerald-600", solid: "print:bg-teal-600" },
  invoice: { gradient: "from-violet-600 to-indigo-600", solid: "print:bg-violet-600" },
  creditNote: { gradient: "from-rose-600 to-pink-600", solid: "print:bg-rose-600" },
  debitNote: { gradient: "from-amber-600 to-orange-600", solid: "print:bg-amber-600" },
  bill: { gradient: "from-sky-600 to-cyan-600", solid: "print:bg-sky-600" },
  rfq: { gradient: "from-slate-700 to-indigo-700", solid: "print:bg-slate-700" },
  po: { gradient: "from-indigo-600 to-purple-700", solid: "print:bg-indigo-700" },
  grn: { gradient: "from-emerald-600 to-teal-700", solid: "print:bg-emerald-700" },
} as const;
