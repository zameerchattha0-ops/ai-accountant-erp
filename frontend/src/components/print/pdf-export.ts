import QRCode from "qrcode";
import type { PrintDoc } from "./types";
import { generateLatexSource } from "./latex";

/**
 * Pure TypeScript A4 PDF 1.4 generator with LaTeX-style classic serif
 * typography (Times-Roman / Times-Bold / Courier standard Type1 PDF fonts)
 * and crisp booktabs rules — zero external binaries or server dependency.
 */
const PAGE_W = 595.28; // A4 width in pt
const PAGE_H = 841.89; // A4 height in pt
const MARGIN_L = 48;
const MARGIN_R = 48;
const CONTENT_W = PAGE_W - MARGIN_L - MARGIN_R;

type FontKey = "F1" | "F2" | "F3" | "F4"; // F1=Times-Roman, F2=Times-Bold, F3=Times-Italic, F4=Courier

const sanitizeAscii = (input: string): string =>
  input
    .replace(/[\u2013\u2014\u2190\u2192]/g, (m) =>
      m === "\u2190" ? "<-" : m === "\u2192" ? "->" : "-"
    )
    .replace(/\u2022|\u00b7/g, "*")
    .replace(/[^\x20-\x7E]/g, " ");

const pdfStr = (input: string): string => {
  const safe = sanitizeAscii(input);
  return (
    "(" +
    safe
      .replace(/\\/g, "\\\\")
      .replace(/\(/g, "\\(")
      .replace(/\)/g, "\\)") +
    ")"
  );
};

const fmtNum = (n: number): string =>
  n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const estTextWidth = (text: string, size: number, bold = false): number => {
  const factor = bold ? 0.52 : 0.47;
  return sanitizeAscii(text).length * size * factor;
};

const wrapLines = (text: string, maxWidth: number, fontSize: number): string[] => {
  const clean = sanitizeAscii(text).trim();
  if (!clean) return ["-"];
  const words = clean.split(/\s+/);
  const out: string[] = [];
  let line = "";
  for (const w of words) {
    const cand = line ? `${line} ${w}` : w;
    if (estTextWidth(cand, fontSize) > maxWidth && line) {
      out.push(line);
      line = w;
    } else {
      line = cand;
    }
  }
  if (line) out.push(line);
  return out;
};

class PdfCanvas {
  private pages: string[][] = [[]];
  private y = PAGE_H - 54;

  private get cur(): string[] {
    return this.pages[this.pages.length - 1];
  }

  ensureSpace(needed: number, onNewPage?: () => void) {
    if (this.y - needed < 72) {
      this.pages.push([]);
      this.y = PAGE_H - 54;
      onNewPage?.();
    }
  }

  get cursorY() {
    return this.y;
  }

  set cursorY(val: number) {
    this.y = val;
  }

  rectFill(x: number, y: number, w: number, h: number, rgb: [number, number, number]) {
    this.cur.push(
      `q ${rgb[0]} ${rgb[1]} ${rgb[2]} rg ${x.toFixed(2)} ${y.toFixed(2)} ${w.toFixed(2)} ${h.toFixed(2)} re f Q`
    );
  }

  rule(x1: number, y: number, x2: number, lw = 0.75, rgb: [number, number, number] = [0.12, 0.16, 0.23]) {
    this.cur.push(
      `q ${rgb[0]} ${rgb[1]} ${rgb[2]} RG ${lw.toFixed(2)} w ${x1.toFixed(2)} ${y.toFixed(2)} m ${x2.toFixed(2)} ${y.toFixed(2)} l S Q`
    );
  }

  text(
    x: number,
    y: number,
    str: string,
    size = 10,
    font: FontKey = "F1",
    rgb: [number, number, number] = [0.06, 0.09, 0.16]
  ) {
    this.cur.push(
      `q BT /${font} ${size} Tf ${rgb[0]} ${rgb[1]} ${rgb[2]} rg 1 0 0 1 ${x.toFixed(2)} ${y.toFixed(2)} Tm ${pdfStr(str)} Tj ET Q`
    );
  }

  textRight(
    rightX: number,
    y: number,
    str: string,
    size = 10,
    font: FontKey = "F1",
    rgb: [number, number, number] = [0.06, 0.09, 0.16]
  ) {
    const w = estTextWidth(str, size, font === "F2" || font === "F4");
    this.text(Math.max(MARGIN_L, rightX - w), y, str, size, font, rgb);
  }

  buildBytes(footerPrefix: string): Uint8Array {
    // Stamp page footers onto all pages
    const totalPages = this.pages.length;
    this.pages.forEach((cmds, idx) => {
      const footer = `${footerPrefix}   |   Page ${idx + 1} of ${totalPages}`;
      cmds.push(
        `q 0.88 0.90 0.93 RG 0.5 w ${MARGIN_L} 44 m ${PAGE_W - MARGIN_R} 44 l S Q`,
        `q BT /F1 8 Tf 0.39 0.45 0.55 rg 1 0 0 1 ${MARGIN_L} 30 Tm ${pdfStr(footer)} Tj ET Q`
      );
    });

    const objs: string[] = [];
    const addObj = (body: string) => {
      objs.push(body);
      return objs.length;
    };

    const f1 = addObj("<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>");
    const f2 = addObj("<< /Type /Font /Subtype /Type1 /BaseFont /Times-Bold >>");
    const f3 = addObj("<< /Type /Font /Subtype /Type1 /BaseFont /Times-Italic >>");
    const f4 = addObj("<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>");
    const resources = `<< /Font << /F1 ${f1} 0 R /F2 ${f2} 0 R /F3 ${f3} 0 R /F4 ${f4} 0 R >> >>`;

    const pagesPlaceholderIdx = addObj("<<>>");
    const pageIds: number[] = [];

    for (const cmds of this.pages) {
      const streamData = cmds.join("\n");
      const contentId = addObj(
        `<< /Length ${streamData.length} >>\nstream\n${streamData}\nendstream`
      );
      const pageId = addObj(
        `<< /Type /Page /Parent ${pagesPlaceholderIdx} 0 R /MediaBox [0 0 ${PAGE_W} ${PAGE_H}] /Resources ${resources} /Contents ${contentId} 0 R >>`
      );
      pageIds.push(pageId);
    }

    objs[pagesPlaceholderIdx - 1] = `<< /Type /Pages /Count ${pageIds.length} /Kids [${pageIds
      .map((id) => `${id} 0 R`)
      .join(" ")}] >>`;
    const catalogId = addObj(`<< /Type /Catalog /Pages ${pagesPlaceholderIdx} 0 R >>`);

    const chunks: string[] = ["%PDF-1.4\n"];
    const offsets: number[] = [0];
    let pos = chunks[0].length;
    for (let i = 0; i < objs.length; i++) {
      offsets.push(pos);
      const entry = `${i + 1} 0 obj\n${objs[i]}\nendobj\n`;
      chunks.push(entry);
      pos += entry.length;
    }
    const xrefPos = pos;
    chunks.push(`xref\n0 ${objs.length + 1}\n`);
    chunks.push("0000000000 65535 f \n");
    for (let i = 1; i <= objs.length; i++) {
      chunks.push(`${String(offsets[i]).padStart(10, "0")} 00000 n \n`);
    }
    chunks.push(
      `trailer\n<< /Size ${objs.length + 1} /Root ${catalogId} 0 R >>\nstartxref\n${xrefPos}\n%%EOF\n`
    );

    const joined = chunks.join("");
    const bytes = new Uint8Array(joined.length);
    for (let i = 0; i < joined.length; i++) {
      bytes[i] = joined.charCodeAt(i) & 0xff;
    }
    return bytes;
  }
}

export function generateDocPdfBytes(doc: PrintDoc): Uint8Array {
  const c = new PdfCanvas();
  const curr = doc.currencyCode || "PKR";

  // Top accent ribbon + Org/Title header
  c.rectFill(0, PAGE_H - 12, PAGE_W, 12, [0.12, 0.16, 0.23]);
  const topY = PAGE_H - 46;
  c.text(MARGIN_L, topY, doc.orgName, 17, "F2", [0.06, 0.09, 0.16]);
  const taxBadges = [
    doc.orgTaxNumber ? `NTN: ${doc.orgTaxNumber}` : "",
    doc.orgStrn ? `STRN: ${doc.orgStrn}` : "",
  ]
    .filter(Boolean)
    .join("   |   ");
  if (taxBadges) {
    c.text(MARGIN_L, topY - 16, taxBadges, 9, "F1", [0.35, 0.42, 0.52]);
  }

  c.textRight(PAGE_W - MARGIN_R, topY, doc.title.toUpperCase(), 14, "F2", [0.12, 0.16, 0.23]);
  c.textRight(PAGE_W - MARGIN_R, topY - 16, doc.docNumber, 11, "F4", [0.2, 0.25, 0.33]);
  c.textRight(PAGE_W - MARGIN_R, topY - 30, `STATUS: ${(doc.status || "DRAFT").toUpperCase()}`, 8.5, "F2", [0.27, 0.33, 0.43]);

  c.cursorY = topY - 46;
  c.rule(MARGIN_L, c.cursorY, PAGE_W - MARGIN_R, 1.4, [0.12, 0.16, 0.23]);
  c.cursorY -= 20;

  // Counterparty & Meta Grid
  const blockStartY = c.cursorY;
  c.text(MARGIN_L, blockStartY, doc.partyLabel.toUpperCase(), 8, "F2", [0.42, 0.48, 0.56]);
  c.text(MARGIN_L, blockStartY - 14, doc.partyName || "-", 11, "F2");
  let leftY = blockStartY - 28;
  if (doc.partyEmail) {
    c.text(MARGIN_L, leftY, doc.partyEmail, 9, "F1", [0.35, 0.42, 0.52]);
    leftY -= 13;
  }
  if (doc.partyTaxNumber) {
    c.text(MARGIN_L, leftY, `NTN: ${doc.partyTaxNumber}`, 9, "F1", [0.35, 0.42, 0.52]);
    leftY -= 13;
  }

  let rightY = blockStartY;
  for (const m of doc.metaRows) {
    c.text(PAGE_W - MARGIN_R - 235, rightY, `${m.label}:`, 8.5, "F1", [0.42, 0.48, 0.56]);
    c.textRight(PAGE_W - MARGIN_R, rightY, m.value, 9, "F2");
    rightY -= 14;
  }

  c.cursorY = Math.min(leftY, rightY) - 16;

  // Table column X bounds
  const colIdx = MARGIN_L;
  const colDesc = MARGIN_L + 26;
  const colQtyR = MARGIN_L + 318;
  const colPriceR = MARGIN_L + 408;
  const colTotR = PAGE_W - MARGIN_R;

  const drawTableHeader = () => {
    c.rule(MARGIN_L, c.cursorY, PAGE_W - MARGIN_R, 1.2, [0.12, 0.16, 0.23]);
    c.cursorY -= 14;
    c.text(colIdx, c.cursorY, "#", 8.5, "F2");
    c.text(colDesc, c.cursorY, doc.itemsTitle ?? "Item / Description", 8.5, "F2");
    c.textRight(colQtyR, c.cursorY, doc.quantityTitle ?? "Qty", 8.5, "F2");
    c.textRight(colPriceR, c.cursorY, `${doc.unitTitle ?? "Unit Price"} (${curr})`, 8.5, "F2");
    c.textRight(colTotR, c.cursorY, `Amount (${curr})`, 8.5, "F2");
    c.cursorY -= 7;
    c.rule(MARGIN_L, c.cursorY, PAGE_W - MARGIN_R, 0.75, [0.35, 0.42, 0.52]);
    c.cursorY -= 14;
  };

  drawTableHeader();

  if (doc.items.length === 0) {
    c.text(colDesc, c.cursorY, "No line items recorded.", 9.5, "F3", [0.45, 0.52, 0.6]);
    c.cursorY -= 18;
  } else {
    doc.items.forEach((it, i) => {
      const descLines = wrapLines(it.description, 235, 9.5);
      const rowH = Math.max(18, descLines.length * 12 + 6);
      c.ensureSpace(rowH + 16, drawTableHeader);
      if (i % 2 === 1) {
        c.rectFill(MARGIN_L, c.cursorY - (rowH - 12), CONTENT_W, rowH, [0.97, 0.98, 0.99]);
      }
      c.text(colIdx, c.cursorY, String(i + 1), 9, "F1", [0.42, 0.48, 0.56]);
      descLines.forEach((dl, li) => {
        c.text(colDesc, c.cursorY - li * 12, dl, 9.5, li === 0 ? "F1" : "F1");
      });
      c.textRight(colQtyR, c.cursorY, String(it.quantity), 9.5, "F4");
      c.textRight(colPriceR, c.cursorY, fmtNum(it.unitPrice), 9.5, "F4");
      c.textRight(colTotR, c.cursorY, fmtNum(it.lineTotal), 9.5, "F2");
      c.cursorY -= rowH;
    });
  }

  c.rule(MARGIN_L, c.cursorY + 2, PAGE_W - MARGIN_R, 1.2, [0.12, 0.16, 0.23]);
  c.cursorY -= 20;

  // Totals Box
  c.ensureSpace(120);
  const totX = PAGE_W - MARGIN_R - 210;
  if (doc.totals.subtotal != null) {
    c.text(totX, c.cursorY, `Subtotal (${curr})`, 9.5, "F1", [0.35, 0.42, 0.52]);
    c.textRight(colTotR, c.cursorY, fmtNum(doc.totals.subtotal), 9.5, "F4");
    c.cursorY -= 14;
  }
  if (doc.totals.discount != null && doc.totals.discount > 0) {
    c.text(totX, c.cursorY, "Discount", 9.5, "F1", [0.35, 0.42, 0.52]);
    c.textRight(colTotR, c.cursorY, `-${fmtNum(doc.totals.discount)}`, 9.5, "F4");
    c.cursorY -= 14;
  }
  if (doc.totals.tax != null && doc.totals.tax > 0) {
    c.text(totX, c.cursorY, `Tax (${curr})`, 9.5, "F1", [0.35, 0.42, 0.52]);
    c.textRight(colTotR, c.cursorY, fmtNum(doc.totals.tax), 9.5, "F4");
    c.cursorY -= 14;
  }
  c.rule(totX, c.cursorY + 6, colTotR, 0.8, [0.12, 0.16, 0.23]);
  c.cursorY -= 6;
  c.text(totX, c.cursorY, `Total (${curr})`, 11, "F2");
  c.textRight(colTotR, c.cursorY, fmtNum(doc.totals.total), 11, "F2");
  c.cursorY -= 16;

  if (doc.totals.paid != null && doc.totals.paid > 0) {
    c.text(totX, c.cursorY, doc.totals.paidLabel ?? "Paid", 9.5, "F1", [0.35, 0.42, 0.52]);
    c.textRight(colTotR, c.cursorY, `-${fmtNum(doc.totals.paid)}`, 9.5, "F4");
    c.cursorY -= 14;
    if (doc.totals.balance != null) {
      c.text(totX, c.cursorY, doc.totals.balanceLabel ?? "Balance Due", 10, "F2");
      c.textRight(colTotR, c.cursorY, fmtNum(doc.totals.balance), 10, "F2");
      c.cursorY -= 16;
    }
  }
  c.rule(totX, c.cursorY + 6, colTotR, 1.2, [0.12, 0.16, 0.23]);
  c.cursorY -= 18;

  // Notes & Terms
  if (doc.notes) {
    c.ensureSpace(42);
    c.text(MARGIN_L, c.cursorY, (doc.notesTitle ?? "Notes").toUpperCase(), 8, "F2", [0.42, 0.48, 0.56]);
    c.cursorY -= 12;
    for (const ln of wrapLines(doc.notes, CONTENT_W, 9)) {
      c.text(MARGIN_L, c.cursorY, ln, 9, "F1", [0.27, 0.33, 0.43]);
      c.cursorY -= 12;
    }
    c.cursorY -= 6;
  }
  if (doc.terms) {
    c.ensureSpace(42);
    c.text(MARGIN_L, c.cursorY, (doc.termsTitle ?? "Terms & Conditions").toUpperCase(), 8, "F2", [0.42, 0.48, 0.56]);
    c.cursorY -= 12;
    for (const ln of wrapLines(doc.terms, CONTENT_W, 9)) {
      c.text(MARGIN_L, c.cursorY, ln, 9, "F1", [0.27, 0.33, 0.43]);
      c.cursorY -= 12;
    }
  }

  // Signature Blocks
  const sigs = doc.signatures?.length ? doc.signatures : ["Prepared By", "Authorized Signatory"];
  c.ensureSpace(70);
  const sigY = Math.min(c.cursorY - 36, 108);
  const colW = CONTENT_W / sigs.length;
  sigs.forEach((label, idx) => {
    const sx = MARGIN_L + idx * colW;
    c.rule(sx + 8, sigY, sx + colW - 14, 0.6, [0.45, 0.52, 0.6]);
    c.text(sx + 8, sigY - 12, label, 8.5, "F2", [0.27, 0.33, 0.43]);
  });

  // Vector FBR Digital Invoicing QR Block (when FBR verified)
  const qrText = (doc.qrPayload || doc.fbrInvoiceNumber || "").trim();
  if (qrText) {
    try {
      const qr = QRCode.create(qrText, { errorCorrectionLevel: "M" });
      const size = qr.modules.size;
      const qrBox = 64;
      const cell = qrBox / size;
      const qx = PAGE_W - MARGIN_R - qrBox;
      const qy = sigY + qrBox + 22;
      c.text(qx - 140, qy - 12, "FBR DIGITAL INVOICING", 8, "F2", [0.12, 0.16, 0.23]);
      if (doc.fbrInvoiceNumber) {
        c.text(qx - 140, qy - 24, `FBR No: ${doc.fbrInvoiceNumber}`, 8, "F4", [0.27, 0.33, 0.43]);
      }
      c.text(qx - 140, qy - 36, "Scan QR to verify", 7.5, "F1", [0.42, 0.48, 0.56]);
      for (let r = 0; r < size; r += 1) {
        for (let col = 0; col < size; col += 1) {
          if (qr.modules.get(r, col)) {
            c.rectFill(
              qx + col * cell,
              qy - (r + 1) * cell,
              cell,
              cell,
              [0.06, 0.09, 0.16]
            );
          }
        }
      }
    } catch {
      // Non-fatal if QR encoding fails for malformed payload
    }
  }

  return c.buildBytes(`${doc.orgName} * ${doc.title} ${doc.docNumber}`);
}

const triggerDownload = (blob: Blob, filename: string) => {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

export function downloadDocPdf(doc: PrintDoc) {
  const bytes = generateDocPdfBytes(doc);
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const safeName = `${doc.docNumber || doc.title}`.replace(/[^a-zA-Z0-9._-]+/g, "_");
  triggerDownload(new Blob([copy.buffer], { type: "application/pdf" }), `${safeName}.pdf`);
}

export function downloadDocLatex(doc: PrintDoc) {
  const tex = generateLatexSource(doc);
  const safeName = `${doc.docNumber || doc.title}`.replace(/[^a-zA-Z0-9._-]+/g, "_");
  triggerDownload(
    new Blob([tex], { type: "application/x-tex;charset=utf-8" }),
    `${safeName}.tex`
  );
}
