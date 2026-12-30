"use client";

import { QRCodeSVG } from "qrcode.react";
import { AlertCircle, CheckCircle2, Clock, ShieldCheck } from "lucide-react";
import type { Invoice } from "@/lib/types/entities";
import { cn } from "@/lib/utils/cn";

export function FbrStatusBadge({ status }: { status?: Invoice["fbr_status"] }) {
  const s = status ?? "NOT_SUBMITTED";
  const cfg =
    s === "SUBMITTED"
      ? {
          label: "FBR Verified",
          cls: "bg-success-50 text-success-700 border-success-200",
          Icon: CheckCircle2,
        }
      : s === "FAILED"
      ? {
          label: "FBR Failed",
          cls: "bg-error-50 text-error-700 border-error-200",
          Icon: AlertCircle,
        }
      : s === "PENDING"
      ? {
          label: "FBR Pending",
          cls: "bg-warning-50 text-warning-700 border-warning-200",
          Icon: Clock,
        }
      : s === "EXEMPT"
      ? {
          label: "FBR Exempt",
          cls: "bg-bg-primary text-text-secondary border-border-default",
          Icon: ShieldCheck,
        }
      : {
          label: "Not Submitted to FBR",
          cls: "bg-bg-primary text-text-secondary border-border-default",
          Icon: ShieldCheck,
        };
  const { Icon } = cfg;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full border text-[11px] font-medium",
        cfg.cls
      )}
    >
      <Icon className="w-3 h-3" />
      {cfg.label}
    </span>
  );
}

export default function FbrQrBlock({ invoice }: { invoice: Invoice }) {
  const fbrNo = invoice.fbr_invoice_number ?? null;
  const qrValue = (invoice.fbr_qr_payload || fbrNo || "").trim();
  const status = invoice.fbr_status ?? "NOT_SUBMITTED";

  if (!qrValue && status !== "FAILED" && status !== "PENDING") {
    return null;
  }

  return (
    <div className="bg-white border border-slate-200 rounded-xl p-4 sm:p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4 print:border-slate-300 print:rounded-none print:mt-4 print:break-inside-avoid">
      <div className="space-y-1.5 min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-700">
            FBR Digital Invoicing Verification
          </span>
          <FbrStatusBadge status={status} />
        </div>
        {fbrNo && (
          <p className="text-xs text-slate-700">
            <span className="font-medium text-slate-500">FBR Invoice No:</span>{" "}
            <span className="font-mono font-semibold text-slate-900 break-all">{fbrNo}</span>
          </p>
        )}
        {invoice.fbr_submitted_at && (
          <p className="text-[11px] text-slate-500">
            Submitted: {new Date(invoice.fbr_submitted_at).toLocaleString()}
          </p>
        )}
        {status === "FAILED" && invoice.fbr_last_error && (
          <p className="text-xs text-error-600">{invoice.fbr_last_error}</p>
        )}
        {qrValue && (
          <p className="text-[11px] text-slate-500">
            Scan QR code to verify this invoice reference with FBR / PRAL.
          </p>
        )}
      </div>

      {qrValue && (
        <div className="shrink-0 bg-white p-2 rounded-lg border border-slate-200 self-start sm:self-center">
          <QRCodeSVG
            value={qrValue}
            size={92}
            level="M"
            marginSize={1}
            title={fbrNo ? `FBR Invoice ${fbrNo}` : "FBR Verification QR Code"}
          />
        </div>
      )}
    </div>
  );
}
