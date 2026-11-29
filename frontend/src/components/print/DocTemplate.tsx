import type { PrintDoc } from "./types";

/**
 * DocTemplate — PREMIUM printable document format.
 * One letterhead-quality template for every module (quotation, credit
 * note, debit note, bill…). A4-optimized: `@media print` (globals.css)
 * strips the app chrome, keeps colors via print-color-adjust, and the
 * status stamp / totals block survive every browser's print pipeline.
 *
 * Design language: deep gradient letterhead band, tabular numerals,
 * hairline rules, generous whitespace — "premium class" print output.
 */
export default function DocTemplate({
  doc,
  variant = "latex",
}: {
  doc: PrintDoc;
  variant?: "latex" | "modern" | "professional" | "minimal";
}) {
  const num = (n: number) =>
    n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const isDraft = doc.status?.toLowerCase() === "draft";
  const isNegative = doc.totals.paidTone === "credit";
  const curr = doc.currencyCode || "PKR";
  const signatures = doc.signatures?.length
    ? doc.signatures
    : ["Prepared By", "Authorized Signatory"];

  if (variant === "latex") {
    return (
      <div className="bg-white text-slate-900 border border-slate-200 print:border-0 print:shadow-none shadow-sm font-serif max-w-[210mm] mx-auto">
        {/* Enterprise Letterhead Band */}
        <div className="px-10 pt-10 pb-5 border-b-2 border-slate-900 flex flex-wrap justify-between items-start gap-6">
          <div className="flex items-start gap-4">
            {doc.orgLogoUrl && (
              // eslint-disable-next-line @next/next/no-img-element
              <img
                src={doc.orgLogoUrl}
                alt={doc.orgName}
                className="w-14 h-14 object-contain rounded-md border border-slate-200 p-1 bg-white shrink-0"
              />
            )}
            <div>
              <h1 className="text-2xl font-bold tracking-tight text-slate-950">{doc.orgName}</h1>
              {(doc.orgTaxNumber || doc.orgStrn) && (
                <p className="text-xs font-sans text-slate-600 mt-1 space-x-3">
                  {doc.orgTaxNumber && <span>NTN: {doc.orgTaxNumber}</span>}
                  {doc.orgStrn && <span>STRN: {doc.orgStrn}</span>}
                </p>
              )}
            </div>
          </div>

          <div className="text-right">
            <p className="text-lg font-bold uppercase tracking-[0.18em] text-slate-900">
              {doc.title}
            </p>
            <p className="text-base font-mono tabular-nums font-semibold text-slate-800 mt-0.5">
              {doc.docNumber}
            </p>
            <span className="inline-block mt-1.5 px-2.5 py-0.5 border border-slate-800 font-sans text-[10px] font-bold uppercase tracking-widest text-slate-800">
              {doc.status}
            </span>
          </div>
        </div>

        {/* Counterparty & Document Metadata Grid */}
        <div className="px-10 py-5 border-b border-slate-300 grid grid-cols-1 sm:grid-cols-2 gap-6">
          <div>
            <p className="font-sans text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-500 mb-1">
              {doc.partyLabel}
            </p>
            <p className="text-base font-bold text-slate-900">{doc.partyName || "-"}</p>
            {doc.partyEmail && <p className="text-xs font-sans text-slate-600 mt-0.5">{doc.partyEmail}</p>}
            {doc.partyTaxNumber && (
              <p className="text-xs font-sans text-slate-600">NTN: {doc.partyTaxNumber}</p>
            )}
          </div>
          <div className="sm:border-l sm:border-slate-200 sm:pl-6 space-y-1.5 text-xs">
            {doc.metaRows.map((m) => (
              <div key={m.label} className="flex justify-between gap-4">
                <span className="font-sans text-slate-500 uppercase tracking-wider text-[10px] pt-0.5">
                  {m.label}
                </span>
                <span className="font-semibold tabular-nums text-right text-slate-900">{m.value}</span>
              </div>
            ))}
          </div>
        </div>

        {/* Booktabs-Style Line Item Grid */}
        <div className="px-10 py-6">
          <table className="w-full text-sm border-collapse">
            <thead>
              <tr className="border-t-2 border-b border-slate-900 text-left font-sans text-[11px] uppercase tracking-wider text-slate-700">
                <th className="py-2.5 pr-3 w-10 font-bold">#</th>
                <th className="py-2.5 pr-4 font-bold">{doc.itemsTitle ?? "Item / Description"}</th>
                <th className="py-2.5 px-3 font-bold text-right w-24">
                  {doc.quantityTitle ?? "Qty"}
                </th>
                <th className="py-2.5 px-3 font-bold text-right w-32">
                  {doc.unitTitle ?? "Unit Price"} ({curr})
                </th>
                <th className="py-2.5 pl-3 font-bold text-right w-32">Amount ({curr})</th>
              </tr>
            </thead>
            <tbody>
              {doc.items.length === 0 ? (
                <tr className="border-b-2 border-slate-900">
                  <td colSpan={5} className="py-6 text-center text-xs italic text-slate-400">
                    No line items recorded
                  </td>
                </tr>
              ) : (
                doc.items.map((it, i) => (
                  <tr
                    key={i}
                    className={
                      i === doc.items.length - 1
                        ? "border-b-2 border-slate-900"
                        : "border-b border-slate-200"
                    }
                  >
                    <td className="py-2.5 pr-3 tabular-nums text-xs text-slate-500">{i + 1}</td>
                    <td className="py-2.5 pr-4 text-slate-900">
                      <span className="font-medium">{it.description}</span>
                      {it.discount != null && it.discount > 0 && (
                        <span className="block text-[11px] font-sans text-slate-500">
                          Discount: -{num(it.discount)}
                        </span>
                      )}
                      {it.tax != null && it.tax > 0 && (
                        <span className="block text-[11px] font-sans text-slate-500">
                          Tax: +{num(it.tax)}
                        </span>
                      )}
                    </td>
                    <td className="py-2.5 px-3 text-right tabular-nums font-mono text-xs">
                      {it.quantity}
                    </td>
                    <td className="py-2.5 px-3 text-right tabular-nums font-mono text-xs text-slate-700">
                      {num(it.unitPrice)}
                    </td>
                    <td className="py-2.5 pl-3 text-right tabular-nums font-mono text-xs font-bold text-slate-950">
                      {num(it.lineTotal)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>

          {/* Booktabs Summary Block */}
          <div className="mt-6 flex justify-end">
            <div className="w-72 space-y-1.5 text-sm">
              {doc.totals.subtotal != null && (
                <div className="flex justify-between text-slate-600">
                  <span className="font-sans text-xs">Subtotal ({curr})</span>
                  <span className="font-mono tabular-nums text-xs">{num(doc.totals.subtotal)}</span>
                </div>
              )}
              {doc.totals.discount != null && doc.totals.discount > 0 && (
                <div className="flex justify-between text-slate-600">
                  <span className="font-sans text-xs">Discount</span>
                  <span className="font-mono tabular-nums text-xs">- {num(doc.totals.discount)}</span>
                </div>
              )}
              {doc.totals.tax != null && doc.totals.tax > 0 && (
                <div className="flex justify-between text-slate-600">
                  <span className="font-sans text-xs">Tax ({curr})</span>
                  <span className="font-mono tabular-nums text-xs">{num(doc.totals.tax)}</span>
                </div>
              )}
              <div className="pt-2 pb-1 border-t border-b-2 border-slate-900 flex justify-between font-bold text-base">
                <span>Total ({curr})</span>
                <span className="font-mono tabular-nums">{num(doc.totals.total)}</span>
              </div>
              {doc.totals.paid != null && doc.totals.paid > 0 && (
                <>
                  <div className="flex justify-between text-slate-600 pt-1">
                    <span className="font-sans text-xs">{doc.totals.paidLabel ?? "Paid"}</span>
                    <span className="font-mono tabular-nums text-xs">- {num(doc.totals.paid)}</span>
                  </div>
                  {doc.totals.balance != null && (
                    <div className="flex justify-between font-bold text-slate-950 border-t border-slate-300 pt-1">
                      <span className="font-sans text-xs">
                        {doc.totals.balanceLabel ?? "Balance Due"}
                      </span>
                      <span className="font-mono tabular-nums text-sm">
                        {num(doc.totals.balance)}
                      </span>
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </div>

        {(doc.notes || doc.terms) && (
          <div className="px-10 pb-6 grid sm:grid-cols-2 gap-6 border-t border-slate-200 pt-4 text-xs">
            {doc.notes && (
              <div>
                <p className="font-sans text-[10px] font-bold uppercase tracking-widest text-slate-500 mb-1">
                  {doc.notesTitle ?? "Notes"}
                </p>
                <p className="text-slate-700 whitespace-pre-line">{doc.notes}</p>
              </div>
            )}
            {doc.terms && (
              <div>
                <p className="font-sans text-[10px] font-bold uppercase tracking-widest text-slate-500 mb-1">
                  {doc.termsTitle ?? "Terms & Conditions"}
                </p>
                <p className="text-slate-700 whitespace-pre-line">{doc.terms}</p>
              </div>
            )}
          </div>
        )}

        {/* Signature Blocks */}
        <div className="px-10 pt-10 pb-6 grid grid-cols-2 sm:grid-cols-3 gap-8">
          {signatures.map((sig) => (
            <div key={sig} className="pt-6 border-t border-slate-500 text-center">
              <p className="font-sans text-[11px] font-semibold text-slate-700 uppercase tracking-wider">
                {sig}
              </p>
            </div>
          ))}
        </div>

        <div className="bg-slate-50 px-10 py-3 text-[11px] font-sans text-slate-500 text-center border-t border-slate-300 print:bg-white">
          {doc.orgName} · {doc.title} {doc.docNumber} · LaTeX Typeset Enterprise Document
        </div>
      </div>
    );
  }

  if (variant === "professional") {
    return (
      <div className="bg-white text-slate-800 border-2 border-slate-800 print:border-0 print:shadow-none rounded-none shadow-sm">
        {/* Letterhead */}
        <div className="border-b-2 border-slate-800 px-10 pt-10 pb-6">
          <div className="flex justify-between items-end">
            <div>
              <p className="font-serif text-2xl font-bold tracking-tight">{doc.orgName}</p>
              {doc.orgTaxNumber && <p className="text-xs text-slate-500 mt-1">NTN: {doc.orgTaxNumber}</p>}
            </div>
            <div className="text-right">
              <p className="font-serif text-xl font-semibold uppercase tracking-[0.2em]">{doc.title}</p>
              <p className="text-sm tabular-nums font-mono mt-0.5">{doc.docNumber}</p>
              {!isDraft && (
                <span className="inline-block mt-2 px-3 py-0.5 border border-slate-800 text-[10px] font-bold uppercase tracking-widest">
                  {doc.status}
                </span>
              )}
            </div>
          </div>
        </div>
        {/* Meta grid */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-6 px-10 py-6 border-b border-slate-200">
          <div>
            <p className="text-[10px] uppercase tracking-widest text-slate-400 mb-1">{doc.partyLabel}</p>
            <p className="font-medium text-sm">{doc.partyName || "-"}</p>
            {doc.partyEmail && <p className="text-xs text-slate-500 break-words">{doc.partyEmail}</p>}
            {doc.partyTaxNumber && <p className="text-xs text-slate-500">NTN {doc.partyTaxNumber}</p>}
          </div>
          {doc.metaRows.map((m) => (
            <div key={m.label}>
              <p className="text-[10px] uppercase tracking-widest text-slate-400 mb-1">{m.label}</p>
              <p className="text-sm font-medium tabular-nums">{m.value}</p>
            </div>
          ))}
        </div>
        {/* Items */}
        <div className="px-10 py-6">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-widest text-slate-500 border-b-2 border-slate-800">
                <th className="py-2.5 font-semibold">{doc.itemsTitle ?? "Items"}</th>
                <th className="py-2.5 font-semibold text-right">{doc.quantityTitle ?? "Qty"}</th>
                <th className="py-2.5 font-semibold text-right">{doc.unitTitle ?? "Unit price"}</th>
                <th className="py-2.5 font-semibold text-right">Amount</th>
              </tr>
            </thead>
            <tbody>
              {doc.items.length === 0 ? (
                <tr><td colSpan={4} className="py-4 text-center text-xs text-slate-400">No line items</td></tr>
              ) : (
                doc.items.map((it, i) => (
                  <tr key={i} className="border-b border-slate-200">
                    <td className="py-2.5 pr-4">
                      {it.description}
                      {it.discount != null && it.discount > 0 && <span className="block text-[11px] text-slate-400">Discount - {num(it.discount)}</span>}
                      {it.tax != null && it.tax > 0 && <span className="block text-[11px] text-slate-400">Tax + {num(it.tax)}</span>}
                    </td>
                    <td className="py-2.5 text-right tabular-nums">{it.quantity}</td>
                    <td className="py-2.5 text-right tabular-nums text-slate-600">{num(it.unitPrice)}</td>
                    <td className="py-2.5 text-right tabular-nums font-medium">{num(it.lineTotal)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
          <div className="mt-6 flex justify-end">
            <div className="w-64 space-y-1.5 text-sm">
              {doc.totals.subtotal != null && <div className="flex justify-between text-slate-600"><span>Subtotal</span><span className="tabular-nums">{num(doc.totals.subtotal)}</span></div>}
              {doc.totals.tax != null && doc.totals.tax > 0 && <div className="flex justify-between text-slate-600"><span>Tax</span><span className="tabular-nums">{num(doc.totals.tax)}</span></div>}
              <div className="pt-2 border-t-2 border-slate-800 flex justify-between font-bold"><span>Total</span><span className="tabular-nums">{num(doc.totals.total)}</span></div>
              {doc.totals.paid != null && doc.totals.paid > 0 && (
                <>
                  <div className="flex justify-between text-slate-600"><span>{doc.totals.paidLabel ?? "Paid"}</span><span className="tabular-nums">- {num(doc.totals.paid)}</span></div>
                  {doc.totals.balance != null && <div className="flex justify-between font-bold text-slate-900"><span>Balance due</span><span className="tabular-nums">{num(doc.totals.balance)}</span></div>}
                </>
              )}
            </div>
          </div>
        </div>
        {(doc.notes || doc.terms) && (
          <div className="px-10 pb-6 grid sm:grid-cols-2 gap-6 border-t border-slate-200 pt-4">
            {doc.notes && <div><p className="text-[10px] uppercase tracking-widest text-slate-500 mb-1">Notes</p><p className="text-xs text-slate-600">{doc.notes}</p></div>}
            {doc.terms && <div><p className="text-[10px] uppercase tracking-widest text-slate-500 mb-1">Terms</p><p className="text-xs text-slate-600">{doc.terms}</p></div>}
          </div>
        )}
        <div className="bg-slate-100 px-10 py-3 text-[11px] text-slate-500 text-center border-t border-slate-300">
          {doc.orgName} · {doc.title} {doc.docNumber}
        </div>
      </div>
    );
  }

  if (variant === "minimal") {
    return (
      <div className="bg-white text-slate-900 rounded-none shadow-none print:shadow-none p-10 font-sans border border-slate-100">
        <div className="flex justify-between items-start pb-8 border-b border-slate-100">
          <div>
            <h1 className="text-xl font-light tracking-tight">{doc.orgName}</h1>
            {doc.orgTaxNumber && <p className="text-xs text-slate-400 mt-0.5">NTN {doc.orgTaxNumber}</p>}
          </div>
          <div className="text-right">
            <span className="text-xs font-mono uppercase text-slate-400">{doc.title}</span>
            <p className="text-base font-mono tabular-nums">{doc.docNumber}</p>
          </div>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-6 py-6 border-b border-slate-100 text-xs">
          <div><p className="text-slate-400 mb-0.5">{doc.partyLabel}</p><p className="font-medium">{doc.partyName || "-"}</p></div>
          {doc.metaRows.map((m) => (
            <div key={m.label}><p className="text-slate-400 mb-0.5">{m.label}</p><p className="font-medium tabular-nums">{m.value}</p></div>
          ))}
        </div>
        <div className="py-6">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-slate-400 border-b border-slate-100">
                <th className="py-2 font-normal">{doc.itemsTitle ?? "Items"}</th>
                <th className="py-2 font-normal text-right">{doc.quantityTitle ?? "Qty"}</th>
                <th className="py-2 font-normal text-right">{doc.unitTitle ?? "Unit price"}</th>
                <th className="py-2 font-normal text-right">Amount</th>
              </tr>
            </thead>
            <tbody>
              {doc.items.map((it, i) => (
                <tr key={i} className="border-b border-slate-50">
                  <td className="py-2 pr-4">{it.description}</td>
                  <td className="py-2 text-right tabular-nums">{it.quantity}</td>
                  <td className="py-2 text-right tabular-nums text-slate-500">{num(it.unitPrice)}</td>
                  <td className="py-2 text-right tabular-nums">{num(it.lineTotal)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="mt-4 flex justify-end">
            <div className="w-56 space-y-1 text-xs">
              <div className="flex justify-between py-1 border-t border-slate-900 font-semibold"><span>Total</span><span className="tabular-nums">{num(doc.totals.total)}</span></div>
              {doc.totals.paid != null && doc.totals.paid > 0 && (
                <>
                  <div className="flex justify-between text-slate-500"><span>Paid</span><span className="tabular-nums">- {num(doc.totals.paid)}</span></div>
                  {doc.totals.balance != null && <div className="flex justify-between font-semibold"><span>Balance</span><span className="tabular-nums">{num(doc.totals.balance)}</span></div>}
                </>
              )}
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="bg-white text-slate-800 rounded-2xl overflow-hidden shadow-sm print:shadow-none print:rounded-none border border-border-subtle">
      {/* ===== Letterhead band ===== */}
      <div className={`bg-gradient-to-r ${doc.accent} ${doc.accentSolid} px-8 py-7 text-white relative`}>
        <div className="flex items-start justify-between">
          <div>
            <p className="font-semibold text-xl leading-tight">{doc.orgName}</p>
            {doc.orgTaxNumber && <p className="text-xs text-white/70 mt-0.5">NTN {doc.orgTaxNumber}</p>}
          </div>
          <div className="text-right">
            <p className="text-[11px] uppercase tracking-[0.3em] text-white/70">{doc.title}</p>
            <p className="font-semibold text-lg tabular-nums mt-1">{doc.docNumber}</p>
            {!isDraft && (
              <span className="inline-block mt-2 px-3 py-0.5 rounded-full border border-white/50 text-[10px] font-bold uppercase tracking-widest">
                {doc.status}
              </span>
            )}
          </div>
        </div>
        <div className="mt-6 h-px bg-white/30" />
      </div>

      {/* ===== Meta grid ===== */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-6 px-8 py-6 border-b border-slate-100">
        <div>
          <p className="text-[10px] uppercase tracking-widest text-slate-400 mb-1">{doc.partyLabel}</p>
          <p className="font-medium text-sm">{doc.partyName || "-"}</p>
          {doc.partyEmail && <p className="text-xs text-slate-500 break-words">{doc.partyEmail}</p>}
          {doc.partyTaxNumber && <p className="text-xs text-slate-500">NTN {doc.partyTaxNumber}</p>}
        </div>
        {doc.metaRows.map((m) => (
          <div key={m.label}>
            <p className="text-[10px] uppercase tracking-widest text-slate-400 mb-1">{m.label}</p>
            <p className="text-sm font-medium tabular-nums">{m.value}</p>
          </div>
        ))}
      </div>

      {/* ===== Items ===== */}
      <div className="px-8 py-6">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-widest text-slate-400 border-b border-slate-200">
              <th className="py-2 font-medium">{doc.itemsTitle ?? "Items"}</th>
              <th className="py-2 font-medium text-right">{doc.quantityTitle ?? "Qty"}</th>
              <th className="py-2 font-medium text-right">{doc.unitTitle ?? "Unit price"}</th>
              <th className="py-2 font-medium text-right">Amount</th>
            </tr>
          </thead>
          <tbody>
            {doc.items.length === 0 ? (
              <tr>
                <td colSpan={4} className="py-4 text-center text-xs text-slate-400">No line items</td>
              </tr>
            ) : (
              doc.items.map((it, i) => (
                <tr key={i} className="border-b border-slate-50">
                  <td className="py-2.5 pr-4">
                    {it.description}
                    {it.discount != null && it.discount > 0 && (
                      <span className="block text-[11px] text-slate-400">Discount - {num(it.discount)}</span>
                    )}
                    {it.tax != null && it.tax > 0 && (
                      <span className="block text-[11px] text-slate-400">Tax + {num(it.tax)}</span>
                    )}
                  </td>
                  <td className="py-2.5 text-right tabular-nums">{it.quantity}</td>
                  <td className="py-2.5 text-right tabular-nums text-slate-500">{num(it.unitPrice)}</td>
                  <td className="py-2.5 text-right tabular-nums font-medium">{num(it.lineTotal)}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>

        {/* ===== Totals ===== */}
        <div className="mt-5 flex justify-end">
          <div className="w-64 space-y-1.5 text-sm">
            {doc.totals.subtotal != null && (
              <div className="flex justify-between text-slate-500">
                <span>Subtotal</span>
                <span className="tabular-nums">{num(doc.totals.subtotal)}</span>
              </div>
            )}
            {doc.totals.discount != null && doc.totals.discount > 0 && (
              <div className="flex justify-between text-slate-500">
                <span>Discount</span>
                <span className="tabular-nums">- {num(doc.totals.discount)}</span>
              </div>
            )}
            {doc.totals.tax != null && doc.totals.tax > 0 && (
              <div className="flex justify-between text-slate-500">
                <span>Tax</span>
                <span className="tabular-nums">{num(doc.totals.tax)}</span>
              </div>
            )}
            <div className="pt-2 border-t border-slate-200 flex justify-between">
              <span className="font-semibold">Total</span>
              <span className="font-semibold tabular-nums">{num(doc.totals.total)}</span>
            </div>
            {doc.totals.paid != null && doc.totals.paid > 0 && (
              <>
                <div className="flex justify-between text-slate-500">
                  <span>{doc.totals.paidLabel ?? (isNegative ? "Credited" : "Paid")}</span>
                  <span className="tabular-nums">- {num(doc.totals.paid)}</span>
                </div>
                {doc.totals.balance != null && (
                  <div className={`flex justify-between font-semibold ${isNegative ? "text-rose-700" : "text-slate-800"}`}>
                    <span>{doc.totals.balanceLabel ?? (isNegative ? "Balance credited" : "Balance due")}</span>
                    <span className="tabular-nums">{num(doc.totals.balance)}</span>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      {/* ===== Notes / Terms ===== */}
      {(doc.notes || doc.terms) && (
        <div className="px-8 pb-6 grid sm:grid-cols-2 gap-6">
          {doc.notes && (
            <div>
              <p className="text-[10px] uppercase tracking-widest text-slate-400 mb-1">{doc.notesTitle ?? "Notes"}</p>
              <p className="text-xs text-slate-500 whitespace-pre-line">{doc.notes}</p>
            </div>
          )}
          {doc.terms && (
            <div>
              <p className="text-[10px] uppercase tracking-widest text-slate-400 mb-1">{doc.termsTitle ?? "Terms"}</p>
              <p className="text-xs text-slate-500 whitespace-pre-line">{doc.terms}</p>
            </div>
          )}
        </div>
      )}

      {/* ===== Footer ===== */}
      <div className="bg-slate-50 px-8 py-4 text-[11px] text-slate-400 text-center print:bg-white border-t border-slate-100">
        {doc.footer ?? (
          <>
            {doc.orgName} · {doc.title} {doc.docNumber} · Generated by AI Accountant
          </>
        )}
      </div>
    </div>
  );
}