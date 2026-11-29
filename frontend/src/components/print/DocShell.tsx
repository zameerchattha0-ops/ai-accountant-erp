"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, Download, FileCode2, Printer } from "lucide-react";
import { createClient } from "@/lib/supabase/client";
import { ErrorState, TableSkeleton } from "@/components/shared/States";
import DocTemplate from "./DocTemplate";
import { downloadDocLatex, downloadDocPdf } from "./pdf-export";
import type { PrintDoc } from "./types";

type DocVariant = "latex" | "modern" | "professional" | "minimal";

/**
 * DocShell — shared printable & downloadable document frame.
 * Supports LaTeX Typeset, Modern, Professional, and Minimal layouts,
 * plus one-click A4 Vector PDF download, .tex LaTeX source export, and Print.
 */
export default function DocShell({
  backHref,
  backLabel,
  load,
}: {
  backHref: string;
  backLabel: string;
  load: (supabase: ReturnType<typeof createClient>) => Promise<PrintDoc | null>;
}) {
  const [doc, setDoc] = useState<PrintDoc | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [template, setTemplate] = useState<DocVariant>("latex");

  const run = useCallback(async () => {
    try {
      const d = await load(createClient());
      if (!d) setError("Document not found");
      else setDoc(d);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load document");
    }
  }, [load]);

  useEffect(() => {
    run();
  }, [run]);

  if (error) {
    return (
      <div className="max-w-4xl mx-auto space-y-4">
        <Link
          href={backHref}
          className="text-sm text-ai-600 hover:text-ai-700 inline-flex items-center gap-1.5"
        >
          <ArrowLeft className="w-4 h-4" /> {backLabel}
        </Link>
        <ErrorState message={error} />
      </div>
    );
  }
  if (!doc) {
    return (
      <div className="max-w-4xl mx-auto space-y-4">
        <TableSkeleton rows={8} cols={4} />
      </div>
    );
  }

  return (
    <div className="max-w-4xl mx-auto space-y-5 print:space-y-0">
      {/* Toolbar — screen only */}
      <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-3 print:hidden">
        <Link
          href={backHref}
          className="text-sm text-ai-600 hover:text-ai-700 flex items-center gap-1.5"
        >
          <ArrowLeft className="w-4 h-4" /> {backLabel}
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-text-muted">
            {doc.title} · {doc.docNumber}
          </span>
          <div className="flex items-center gap-1 bg-bg-surface border border-border-subtle rounded-xl p-1">
            {(
              [
                { id: "latex", label: "LaTeX" },
                { id: "modern", label: "Modern" },
                { id: "professional", label: "Professional" },
                { id: "minimal", label: "Minimal" },
              ] as const
            ).map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setTemplate(t.id)}
                className={`px-2.5 py-1 rounded-lg text-xs font-medium transition-colors ${
                  template === t.id
                    ? "bg-ai-500 text-white shadow-xs"
                    : "text-text-secondary hover:text-text-primary"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={() => downloadDocPdf(doc)}
            className="flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-ai-500 hover:bg-ai-600 text-white text-xs sm:text-sm font-medium transition-colors"
            title="Download vector A4 PDF"
          >
            <Download className="w-4 h-4" /> Download PDF
          </button>
          <button
            type="button"
            onClick={() => downloadDocLatex(doc)}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl bg-bg-surface border border-border-subtle text-xs sm:text-sm font-medium text-text-secondary hover:text-text-primary hover:border-ai-200 transition-colors"
            title="Download compilable LaTeX (.tex) source"
          >
            <FileCode2 className="w-4 h-4" /> .tex
          </button>
          <button
            type="button"
            onClick={() => window.print()}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl bg-bg-surface border border-border-subtle text-xs sm:text-sm font-medium text-text-secondary hover:text-text-primary hover:border-ai-200 transition-colors"
            title="Open browser print dialog"
          >
            <Printer className="w-4 h-4" /> Print
          </button>
        </div>
      </div>

      <DocTemplate doc={doc} variant={template} />
    </div>
  );
}
