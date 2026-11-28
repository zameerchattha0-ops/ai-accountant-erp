import { cn } from "@/lib/utils/cn";

const STATUS_STYLES: Record<string, string> = {
  DRAFT: "bg-bg-muted text-text-secondary",
  ISSUED: "bg-info-50 text-info-700",
  CONFIRMED: "bg-info-50 text-info-700",
  POSTED: "bg-ai-50 text-ai-700",
  PAID: "bg-success-50 text-success-700",
  PARTIAL: "bg-warning-50 text-warning-700",
  PARTIALLY_PAID: "bg-warning-50 text-warning-700",
  OVERDUE: "bg-error-50 text-error-700",
  VOIDED: "bg-bg-muted text-text-muted line-through",
  CREDITED: "bg-ai-50 text-ai-700",
  OPEN: "bg-info-50 text-info-700",
  REVERSED: "bg-bg-muted text-text-muted",
  VALIDATED: "bg-info-50 text-info-700",
  COMPLETED: "bg-success-50 text-success-700",
  PENDING: "bg-warning-50 text-warning-700",
  CANCELLED: "bg-bg-muted text-text-muted line-through",
  SENT: "bg-info-50 text-info-700",
  ACCEPTED: "bg-success-50 text-success-700",
  REJECTED: "bg-error-50 text-error-700",
  EXPIRED: "bg-bg-muted text-text-muted",
  CONVERTED: "bg-ai-50 text-ai-700",
  CLOSED: "bg-bg-muted text-text-muted",
  LOCKED: "bg-bg-muted text-text-muted",
  // Fixed-asset register statuses (asset_status enum).
  FULLY_DEPRECIATED: "bg-info-50 text-info-700",
  SOLD: "bg-success-50 text-success-700",
  DISPOSED: "bg-bg-muted text-text-muted",
  WRITTEN_OFF: "bg-error-50 text-error-700",
  ACTIVE: "bg-success-50 text-success-700",
  // Project register statuses (project_status enum).
  PLANNING: "bg-info-50 text-info-700",
  ON_HOLD: "bg-warning-50 text-warning-700",
  RFQ: "bg-blue-50 text-blue-700",
  ORDERED: "bg-purple-50 text-purple-700",
  BILLED: "bg-emerald-50 text-emerald-700",
  // AI session statuses + execution phases (ai.session_status_code /
  // ai.execution_phase_code).  The WARNING shades are the ones that need a
  // human — hiding those behind the muted default would lose the only
  // signal that a run is stuck waiting on the user.
  RECEIVED: "bg-info-50 text-info-700",
  INTERPRETING: "bg-info-50 text-info-700",
  CONTEXT_LOADING: "bg-info-50 text-info-700",
  VALIDATING: "bg-info-50 text-info-700",
  VERIFYING: "bg-info-50 text-info-700",
  AWAITING_CLARIFICATION: "bg-warning-50 text-warning-700",
  AWAITING_CONFIRMATION: "bg-warning-50 text-warning-700",
  WAITING_FOR_USER: "bg-warning-50 text-warning-700",
  EXECUTING: "bg-ai-50 text-ai-700",
  FAILED: "bg-error-50 text-error-700",
  SUSPENDED: "bg-warning-50 text-warning-700",
  REMOVED: "bg-bg-muted text-text-muted",
  INVITED: "bg-warning-50 text-warning-700",
  ASSET: "bg-info-50 text-info-700",
  LIABILITY: "bg-warning-50 text-warning-700",
  EQUITY: "bg-ai-50 text-ai-700",
  REVENUE: "bg-success-50 text-success-700",
  EXPENSE: "bg-error-50 text-error-700",
};

const LABELS: Record<string, string> = {
  PARTIAL: "Partially Paid",
  PARTIALLY_PAID: "Partially Paid",
  CREDITED: "Credited",
  PLANNING: "Planning",
  ON_HOLD: "On Hold",
  RFQ: "RFQ",
  ORDERED: "Ordered",
  RECEIVED: "Received",
  BILLED: "Billed",
  INTERPRETING: "Interpreting",
  CONTEXT_LOADING: "Loading context",
  VALIDATING: "Validating",
  VERIFYING: "Verifying",
  AWAITING_CLARIFICATION: "Needs your answer",
  AWAITING_CONFIRMATION: "Needs approval",
  WAITING_FOR_USER: "Waiting for you",
  EXECUTING: "Executing",
  FAILED: "Failed",
};

export default function StatusBadge({ status }: { status: string }) {
  const style = STATUS_STYLES[status] ?? "bg-bg-muted text-text-secondary";
  return (
    <span
      className={cn(
        "inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium tracking-wide",
        style
      )}
    >
      {LABELS[status] ?? status}
    </span>
  );
}
