import { describe, expect, it } from "vitest";
import { generateLatexSource } from "./latex";
import { generateDocPdfBytes } from "./pdf-export";
import type { PrintDoc } from "./types";

const samplePO: PrintDoc = {
  title: "Purchase Order",
  docNumber: "PO-000013",
  status: "ORDERED",
  accent: "from-indigo-600 to-purple-700",
  accentSolid: "print:bg-indigo-700",
  currencyCode: "PKR",
  orgName: "Zameer Labs PVT Ltd",
  orgTaxNumber: "3430184859467",
  partyLabel: "Supplier",
  partyName: "Horizon Cables & Supplies",
  partyEmail: "orders@horizon.pk",
  metaRows: [
    { label: "Order date", value: "29 Nov 2026" },
    { label: "Expected delivery", value: "05 Dec 2026" },
    { label: "Procurement Chain", value: "RFQ-000001 -> PO-000013" },
  ],
  items: [
    {
      description: "1x Cat6 Server Rack 42U & Patch Panel",
      quantity: 2,
      unitPrice: 12500,
      tax: 0,
      lineTotal: 25000,
    },
  ],
  totals: { subtotal: 25000, tax: 0, total: 25000 },
  signatures: ["Prepared By", "Procurement Manager", "Supplier Acceptance"],
};

describe("LaTeX & PDF document generation", () => {
  it("generates compilable LaTeX (.tex) source with escaping and booktabs rules", () => {
    const tex = generateLatexSource(samplePO);
    expect(tex).toContain("\\documentclass[10pt,a4paper]{article}");
    expect(tex).toContain("\\usepackage{booktabs}");
    expect(tex).toContain("Horizon Cables \\& Supplies");
    expect(tex).toContain("PO-000013");
    expect(tex).toContain("25,000.00");
    expect(tex).toContain("Procurement Manager");
  });

  it("generates a valid A4 %PDF-1.4 binary stream containing doc metadata and totals", () => {
    const bytes = generateDocPdfBytes(samplePO);
    const ascii = new TextDecoder("latin1").decode(bytes);
    expect(ascii.startsWith("%PDF-1.4\n")).toBe(true);
    expect(ascii.trimEnd().endsWith("%%EOF")).toBe(true);
    expect(ascii).toContain("Zameer Labs PVT Ltd");
    expect(ascii).toContain("PO-000013");
    expect(ascii).toContain("25,000.00");
    expect(ascii).toContain("Page 1 of 1");
  });
});
