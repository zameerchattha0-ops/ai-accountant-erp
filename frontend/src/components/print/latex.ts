import type { PrintDoc } from "./types";

const escTex = (v: unknown): string => {
  const s = String(v ?? "");
  return s
    .replace(/\\/g, "\\textbackslash{}")
    .replace(/&/g, "\\&")
    .replace(/%/g, "\\%")
    .replace(/\$/g, "\\$")
    .replace(/#/g, "\\#")
    .replace(/_/g, "\\_")
    .replace(/\{/g, "\\{")
    .replace(/\}/g, "\\}")
    .replace(/~/g, "\\textasciitilde{}")
    .replace(/\^/g, "\\textasciicircum{}");
};

const fmtNum = (n: number): string =>
  n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/**
 * Generate a clean, compilable A4 LaTeX (.tex) document using booktabs,
 * tabularx, and classic institutional header/totals/signature blocks.
 */
export function generateLatexSource(doc: PrintDoc): string {
  const curr = doc.currencyCode || "PKR";
  const itemRows =
    doc.items.length === 0
      ? `    \\multicolumn{5}{c}{\\textit{No line items recorded}} \\\\`
      : doc.items
          .map(
            (it, idx) =>
              `    ${idx + 1} & ${escTex(it.description)} & ${it.quantity} & ${fmtNum(
                it.unitPrice
              )} & ${fmtNum(it.lineTotal)} \\\\`
          )
          .join("\n");

  const metaLines = doc.metaRows
    .map((m) => `\\textbf{${escTex(m.label)}:} & ${escTex(m.value)} \\\\`)
    .join("\n    ");

  const sigList = doc.signatures?.length
    ? doc.signatures
    : ["Prepared By", "Authorized Signatory"];
  const sigColWidth = (0.9 / sigList.length).toFixed(2);
  const sigBlocks = sigList
    .map(
      (label) => `\\begin{minipage}[t]{${sigColWidth}\\textwidth}
  \\centering
  \\vspace{14mm}
  \\rule{0.85\\linewidth}{0.5pt}\\\\[3pt]
  \\small\\textbf{${escTex(label)}}
\\end{minipage}`
    )
    .join("\\hfill\n");

  const taxMeta = [
    doc.orgTaxNumber ? `NTN: ${escTex(doc.orgTaxNumber)}` : "",
    doc.orgStrn ? `STRN: ${escTex(doc.orgStrn)}` : "",
  ]
    .filter(Boolean)
    .join(" $\\cdot$ ");

  return `\\documentclass[10pt,a4paper]{article}
\\usepackage[T1]{fontenc}
\\usepackage[utf8]{inputenc}
\\usepackage[a4paper,margin=18mm]{geometry}
\\usepackage{booktabs}
\\usepackage{tabularx}
\\usepackage{array}
\\usepackage{xcolor}
\\usepackage{fancyhdr}

\\definecolor{PrimaryInk}{HTML}{0F172A}
\\definecolor{MutedInk}{HTML}{475569}
\\definecolor{AccentRule}{HTML}{1E293B}

\\pagestyle{fancy}
\\fancyhf{}
\\renewcommand{\\headrulewidth}{0pt}
\\fancyfoot[C]{\\footnotesize\\color{MutedInk}${escTex(doc.orgName)} --- ${escTex(
    doc.title
  )} ${escTex(doc.docNumber)} --- Page \\thepage}

\\begin{document}
\\color{PrimaryInk}

% ===== Enterprise Letterhead =====
\\noindent
\\begin{minipage}[t]{0.58\\textwidth}
  {\\LARGE\\bfseries ${escTex(doc.orgName)}}\\\\[3pt]
  ${taxMeta ? `{\\small\\color{MutedInk}${taxMeta}}` : ""}
\\end{minipage}%
\\begin{minipage}[t]{0.42\\textwidth}
  \\raggedleft
  {\\Large\\bfseries\\MakeUppercase{${escTex(doc.title)}}}\\\\[3pt]
  {\\large\\texttt{${escTex(doc.docNumber)}}}\\\\[2pt]
  {\\small\\textbf{Status:} ${escTex(doc.status || "DRAFT")}}
\\end{minipage}

\\vspace{4mm}
{\\color{AccentRule}\\hrule height 1.2pt}
\\vspace{5mm}

% ===== Counterparty & Document Metadata =====
\\noindent
\\begin{minipage}[t]{0.48\\textwidth}
  \\textbf{\\small\\MakeUppercase{${escTex(doc.partyLabel)}}}\\\\[4pt]
  {\\normalsize\\bfseries ${escTex(doc.partyName || "-")}}\\\\
  ${doc.partyEmail ? `{\\small\\color{MutedInk}${escTex(doc.partyEmail)}}\\\\` : ""}
  ${doc.partyTaxNumber ? `{\\small\\color{MutedInk}NTN: ${escTex(doc.partyTaxNumber)}}` : ""}
\\end{minipage}%
\\hfill
\\begin{minipage}[t]{0.48\\textwidth}
  \\begin{tabular}{@{}l r@{}}
    ${metaLines}
  \\end{tabular}
\\end{minipage}

\\vspace{6mm}

% ===== Line Items Table (booktabs) =====
\\noindent
\\begin{tabularx}{\\textwidth}{@{}r X r r r@{}}
  \\toprule
  \\textbf{\\#} & \\textbf{${escTex(doc.itemsTitle ?? "Item / Description")}} & \\textbf{${escTex(
    doc.quantityTitle ?? "Qty"
  )}} & \\textbf{${escTex(doc.unitTitle ?? "Unit Price")} (${escTex(curr)})} & \\textbf{Amount (${escTex(
    curr
  )})} \\\\
  \\midrule
${itemRows}
  \\bottomrule
\\end{tabularx}

\\vspace{5mm}

% ===== Financial Summary =====
\\noindent
\\hfill
\\begin{minipage}{0.42\\textwidth}
  \\begin{tabular}{@{}l r@{}}
    ${
      doc.totals.subtotal != null
        ? `Subtotal (${escTex(curr)}) & ${fmtNum(doc.totals.subtotal)} \\\\`
        : ""
    }
    ${
      doc.totals.discount != null && doc.totals.discount > 0
        ? `Discount & -${fmtNum(doc.totals.discount)} \\\\`
        : ""
    }
    ${
      doc.totals.tax != null && doc.totals.tax > 0
        ? `Tax (${escTex(curr)}) & ${fmtNum(doc.totals.tax)} \\\\`
        : ""
    }
    \\midrule
    \\textbf{Total (${escTex(curr)})} & \\textbf{${fmtNum(doc.totals.total)}} \\\\
    ${
      doc.totals.paid != null && doc.totals.paid > 0
        ? `${escTex(doc.totals.paidLabel ?? "Paid")} & -${fmtNum(doc.totals.paid)} \\\\`
        : ""
    }
    ${
      doc.totals.balance != null && (doc.totals.paid ?? 0) > 0
        ? `\\textbf{${escTex(doc.totals.balanceLabel ?? "Balance Due")}} & \\textbf{${fmtNum(
            doc.totals.balance
          )}} \\\\`
        : ""
    }
    \\bottomrule
  \\end{tabular}
\\end{minipage}

${
  doc.notes || doc.terms
    ? `\\vspace{6mm}
${doc.notes ? `\\noindent\\textbf{${escTex(doc.notesTitle ?? "Notes")}:} ${escTex(doc.notes)}\\\\[3pt]` : ""}
${doc.terms ? `\\noindent\\textbf{${escTex(doc.termsTitle ?? "Terms")}:} ${escTex(doc.terms)}` : ""}`
    : ""
}

\\vfill

% ===== Authorization & Sign-Off =====
\\noindent
${sigBlocks}

\\end{document}
`;
}
