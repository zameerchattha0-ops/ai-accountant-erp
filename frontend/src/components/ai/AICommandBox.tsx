"use client";

import React, { useState, useRef, useCallback, useEffect, useSyncExternalStore } from "react";
import Link from "next/link";
import {
  Send,
  Paperclip,
  X,
  Loader2,
  Sparkles,
  Zap,
  History,
  Plus,
  User,
  Bot,
  RotateCcw,
  ArrowRight,
  Check,
} from "lucide-react";
import { cn } from "@/lib/utils/cn";
import type {
  AgentResponse,
  AttachmentRef,
  QuestionOption,
  UserRequest,
} from "@/lib/types/api";
import {
  ALLOWED_UPLOAD_MIMES,
  MAX_UPLOAD_BYTES,
} from "@/lib/types/api";
import { ExecutionStatus } from "@/lib/types/enums";
import { legacyChipOptions } from "@/lib/ai/clarification";
import { mdToDisplayText } from "@/lib/ai/markdown";
import { formatCurrency } from "@/lib/utils/currency";
import {
  agentRunStore,
  USE_BACKGROUND_RUNS,
  type AgentRunState,
} from "@/lib/agent/agentRunStore";
import AIProgress from "./AIProgress";
import AIChatHistoryDrawer from "./AIChatHistoryDrawer";

const THINKING_STAGES = [
  "Understanding your message...",
  "Checking Chart of Accounts...",
  "Verifying tax & date rules...",
  "Preparing entry preview...",
];

function renderInlineMarkdown(text: string): React.ReactNode[] {
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  return text.split(tokenRe).map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-text-primary">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code
          key={idx}
          className="px-1 py-0.5 rounded bg-bg-surface/80 border border-border-subtle font-mono text-[12px]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

const PLACEHOLDERS = [
  "Ask anything or record a transaction (e.g. 'Cash purchase of Rs. 25,000')...",
  "Check bank balance or ask 'What is the WHT on IT services?'...",
  "Tell me what happened or upload a receipt to book it...",
  "Show this month's profit or ask 'Is PRA 16% on services?'...",
];

const QUICK_CHIPS = [
  { label: "Cash Position", prompt: "What is our current cash and bank balance across all accounts?" },
  { label: "Net Profit", prompt: "Show me this month's revenue, expenses, and net profit." },
  { label: "WHT Sec 153", prompt: "What are the latest Section 153 withholding tax rates for goods vs IT services?" },
  { label: "Unpaid Bills", prompt: "Show me all outstanding supplier bills and upcoming due dates." },
];

function getClarificationSummary(rawQuestion?: string): string {
  if (!rawQuestion) return "Clarification needed";
  const clean = rawQuestion
    .replace(/\*\*(.+?)\*\*/g, "$1")
    .replace(/`/g, "")
    .trim();
  const firstLine = clean.split("\n")[0].trim();
  if (firstLine.toLowerCase().includes("clarif") && clean.includes("1.")) {
    const q1 = clean.match(/1[.)]\s*(.+?)(?:\n|$)/);
    if (q1 && q1[1]) return q1[1].trim();
  }
  return firstLine.length > 55 ? firstLine.slice(0, 52) + "..." : firstLine;
}

function collectSuggestionChips(
  options?: string[],
  questionOptions?: QuestionOption[][]
): Array<{ value: string; label: string }> {
  const list: Array<{ value: string; label: string }> = [];
  const seen = new Set<string>();

  if (questionOptions && questionOptions.length > 0) {
    for (const group of questionOptions) {
      if (!group) continue;
      for (const opt of group) {
        const val = opt.value || opt.label;
        const norm = val.trim().toLowerCase();
        if (val && !seen.has(norm)) {
          seen.add(norm);
          list.push(opt);
        }
      }
    }
  }

  if (options && options.length > 0) {
    for (const opt of legacyChipOptions(options, list)) {
      const norm = opt.trim().toLowerCase();
      if (opt && !seen.has(norm)) {
        seen.add(norm);
        list.push({ value: opt, label: opt });
      }
    }
  }

  return list;
}

function renderProseWithLinks(text: string) {
  const linkTokenRe = /(\[[^\]]+\]\(\/[a-zA-Z0-9/_-]+\))/g;
  const linkExtractRe = /^\[([^\]]+)\]\((\/[a-zA-Z0-9/_-]+)\)$/;

  return text
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line, lineIdx) => {
      const trimmed = line.trim();
      if (!trimmed) return <div key={lineIdx} className="h-1.5" />;
      const parts = trimmed.split(linkTokenRe);
      const hasLinks = parts.some((p) => linkExtractRe.test(p));
      if (!hasLinks) {
        const headingMatch = trimmed.match(/^#{1,6}\s+(.+)$/);
        if (headingMatch) {
          return (
            <h4 key={lineIdx} className="font-semibold text-text-primary">
              {renderInlineMarkdown(headingMatch[1])}
            </h4>
          );
        }
        const bulletMatch = trimmed.match(/^[-*]\s+(.+)$/);
        if (bulletMatch) {
          return (
            <div key={lineIdx} className="flex items-start gap-1.5 pl-1">
              <span className="text-text-muted leading-5">•</span>
              <span className="flex-1">{renderInlineMarkdown(bulletMatch[1])}</span>
            </div>
          );
        }
        const cleaned = mdToDisplayText(trimmed);
        return cleaned ? (
          <p key={lineIdx} className="whitespace-pre-line">
            {renderInlineMarkdown(trimmed)}
          </p>
        ) : null;
      }
      return (
        <div key={lineIdx} className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          {parts.map((part, partIdx) => {
            const m = part.match(linkExtractRe);
            if (m) {
              return (
                <Link
                  key={partIdx}
                  href={m[2]}
                  className="inline-flex items-center gap-1 text-ai-600 hover:underline font-medium"
                >
                  {m[1]}
                </Link>
              );
            }
            const cleanedText = part.replace(/^\s*\|\s*|\s*\|\s*$/g, "").trim();
            return cleanedText ? (
              <span key={partIdx}>{renderInlineMarkdown(cleanedText)}</span>
            ) : null;
          })}
        </div>
      );
    })
    .filter(Boolean);
}

function resolveEntityRoute(msgResponse: AgentResponse | null): string | null {
  if (!msgResponse) return null;
  for (const e of msgResponse.affected_entities ?? []) {
    if (e?.type === "invoice" && e?.id) return `/sales/invoices/${e.id}`;
    if (e?.type === "quotation" && e?.id) return `/sales/quotations/${e.id}`;
    if (e?.type === "purchase_bill" && e?.id) return `/purchases/bills/${e.id}`;
    if (e?.type === "purchase_order" && e?.id) return `/purchases/orders/${e.id}`;
  }
  return null;
}

export default function AICommandBox() {
  const [hasMounted, setHasMounted] = useState(false);
  const [placeholderIdx, setPlaceholderIdx] = useState(0);
  useEffect(() => {
    setHasMounted(true);
    setPlaceholderIdx(Math.floor(Math.random() * PLACEHOLDERS.length));
  }, []);

  const [message, setMessage] = useState("");
  const [lastSubmittedText, setLastSubmittedText] = useState("");
  const [attachments, setAttachments] = useState<AttachmentRef[]>([]);
  const [isHistoryOpen, setIsHistoryOpen] = useState(false);
  const [thinkingStageIdx, setThinkingStageIdx] = useState(0);
  const [editingDateForId, setEditingDateForId] = useState<string | null>(null);
  const [customDateVal, setCustomDateVal] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const chatContainerRef = useRef<HTMLDivElement>(null);

  const run: AgentRunState = useSyncExternalStore(
    agentRunStore.subscribe,
    agentRunStore.getSnapshot,
    agentRunStore.getSnapshot
  );
  const {
    loading,
    response,
    error,
    notice,
    liveSteps,
    activeRequestId,
    reattached,
    stalledJobId,
    messages,
    conversationId,
    conversationTitle,
  } = run;

  useEffect(() => {
    agentRunStore.ensureReattach();
  }, []);

  useEffect(() => {
    const container = chatContainerRef.current;
    if (container && messages.length > 0) {
      container.scrollTo({
        top: container.scrollHeight,
        behavior: "smooth",
      });
    }
  }, [messages.length, run.streamingText, response]);

  useEffect(() => {
    if (!loading) {
      setThinkingStageIdx(0);
      return;
    }
    const timer = window.setInterval(() => {
      setThinkingStageIdx((prev) =>
        prev < THINKING_STAGES.length - 1 ? prev + 1 : prev
      );
    }, 2800);
    return () => window.clearInterval(timer);
  }, [loading]);

  useEffect(() => {
    const onWindowKeyDown = (e: KeyboardEvent) => {
      if (loading) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      const isTyping =
        tag === "input" ||
        tag === "textarea" ||
        tag === "select" ||
        Boolean(target?.isContentEditable);
      if (isTyping || e.metaKey || e.ctrlKey || e.altKey) return;

      if (
        e.key === "Escape" &&
        response?.status === ExecutionStatus.AWAITING_CONFIRMATION &&
        response?.execution_id
      ) {
        e.preventDefault();
        agentRunStore.confirm(false);
        return;
      }

      if (
        /^[1-9]$/.test(e.key) &&
        response?.status === ExecutionStatus.AWAITING_CLARIFICATION &&
        response?.execution_id
      ) {
        const activeChips = collectSuggestionChips(
          response?.options,
          response?.question_options
        );
        const idx = Number(e.key) - 1;
        if (activeChips[idx]) {
          e.preventDefault();
          agentRunStore.clarify(activeChips[idx].value || activeChips[idx].label);
        }
      }
    };
    window.addEventListener("keydown", onWindowKeyDown);
    return () => window.removeEventListener("keydown", onWindowKeyDown);
  }, [loading, response]);

  const isAwaitingClarification =
    response?.status === ExecutionStatus.AWAITING_CLARIFICATION &&
    Boolean(response?.execution_id);
  const clarificationSummary = isAwaitingClarification
    ? getClarificationSummary(response?.question)
    : "";

  const autoGrow = useCallback(() => {
    const el = textareaRef.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 140)}px`;
    }
  }, []);

  const buildRequest = useCallback(
    (customText?: string): UserRequest => ({
      message: (customText ?? message).trim(),
      attachments: attachments.length > 0 ? attachments : undefined,
    }),
    [message, attachments]
  );

  const handleSend = async (customText?: string) => {
    if (loading) return;
    const textToSend = (customText ?? message).trim();
    if (!textToSend && attachments.length === 0) return;
    setLastSubmittedText(textToSend);

    if (
      response?.status === ExecutionStatus.AWAITING_CLARIFICATION &&
      response?.execution_id &&
      attachments.length === 0
    ) {
      setMessage("");
      if (textareaRef.current) {
        textareaRef.current.style.height = "auto";
      }
      await handleClarify(textToSend);
      return;
    }

    const req = buildRequest(textToSend);
    setMessage("");
    setAttachments([]);
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
    await agentRunStore.startRun(req);
  };

  const handleClarify = async (answer: string) => {
    await agentRunStore.clarify(answer);
  };

  const handleConfirm = async (approved: boolean, notes?: string) => {
    await agentRunStore.confirm(approved, notes);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (loading) return;
      handleSend();
    }
  };

  const handleDismissResult = () => {
    agentRunStore.clearResponse();
  };

  const handleNewChat = () => {
    agentRunStore.newChat();
    setMessage("");
    setAttachments([]);
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
      textareaRef.current.focus();
    }
  };

  const hasMessages = messages.length > 0;

  return (
    <div className="w-full max-w-4xl mx-auto space-y-3">
      {/* Top Header / Thread Bar */}
      <div className="flex items-center justify-between px-2 py-1 text-xs">
        <div className="flex items-center gap-2 min-w-0">
          <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-ai-50 border border-ai-200 text-ai-800 font-medium">
            <Sparkles className="w-3.5 h-3.5 text-ai-600" />
            <span className="truncate max-w-[220px] sm:max-w-xs font-semibold">
              {conversationTitle || "AI Accountant Partner"}
            </span>
          </div>
          {conversationId && (
            <span className="hidden sm:inline-block text-[10px] text-text-muted font-mono bg-bg-muted px-2 py-0.5 rounded-md">
              Thread Active
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setIsHistoryOpen(true)}
            className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-text-secondary hover:text-text-primary hover:bg-bg-muted border border-border-subtle transition-colors text-xs"
            title="Open conversation sessions history"
          >
            <History className="w-3.5 h-3.5 text-ai-600" />
            <span className="hidden sm:inline">Sessions</span>
          </button>

          <button
            type="button"
            onClick={handleNewChat}
            className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-bg-surface hover:bg-bg-muted text-text-secondary hover:text-text-primary border border-border-subtle shadow-3xs transition-colors text-xs"
            title="Start fresh conversation"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>New Chat</span>
          </button>
        </div>
      </div>

      {/* Pure Conversational Stream (LLM & Person only, zero embedded cards) */}
      {hasMessages && (
        <div
          ref={chatContainerRef}
          role="log"
          aria-live="polite"
          aria-label="AI Accountant conversation"
          className="rounded-2xl border border-border-default bg-bg-surface/80 backdrop-blur-xs shadow-md p-4 max-h-[65vh] md:max-h-[70vh] overflow-y-auto space-y-5 animate-in fade-in duration-200"
        >
          {messages.map((msg, index) => {
            const isUser = msg.role === "user";
            const isLatestAssistant = !isUser && index === messages.length - 1;
            const msgResponse =
              msg.response || (isLatestAssistant && !msg.streaming ? response : null);

            const status = msgResponse?.status;
            const isClarifying = status === ExecutionStatus.AWAITING_CLARIFICATION;
            const isConfirming = status === ExecutionStatus.AWAITING_CONFIRMATION;
            const isCompleted = status === ExecutionStatus.COMPLETED;
            const isRejected = status === ExecutionStatus.REJECTED;
            const isFailed = status === ExecutionStatus.FAILED;

            const isActivePrompt =
              isLatestAssistant &&
              (isClarifying || isConfirming) &&
              response?.execution_id === msgResponse?.execution_id;

            const assistantText = isClarifying
              ? msgResponse?.question || msg.content || "I need a bit more detail to proceed."
              : msgResponse?.summary ||
              msg.content ||
              (isRejected
                ? "Cancelled — nothing was posted."
                : isFailed
                  ? "Could not complete that request. Please try again."
                  : "");

            const chips = isClarifying
              ? collectSuggestionChips(msgResponse?.options, msgResponse?.question_options)
              : [];
            const detailRoute = isCompleted ? resolveEntityRoute(msgResponse) : null;
            const livingDraft = msgResponse?.living_draft ?? null;
            const draftDocType =
              livingDraft && typeof livingDraft.document_type === "string"
                ? livingDraft.document_type
                : null;
            const draftDate =
              livingDraft && typeof livingDraft.transaction_date === "string"
                ? livingDraft.transaction_date
                : null;
            const impactEntries =
              msgResponse?.accounting_impact && msgResponse.accounting_impact.length > 0
                ? msgResponse.accounting_impact
                : Array.isArray(livingDraft?.voucher_preview)
                  ? livingDraft.voucher_preview.map((vp) => ({
                      account: vp.account_name,
                      debit: vp.debit > 0 ? vp.debit : undefined,
                      credit: vp.credit > 0 ? vp.credit : undefined,
                      description: vp.description,
                    }))
                  : [];
            const isEditingThisDate =
              Boolean(msgResponse?.execution_id) &&
              editingDateForId === msgResponse?.execution_id;
            const hasReverseLink =
              isCompleted &&
              /reverse\s+entry/i.test(assistantText);
            const isJournalPosted =
              isCompleted &&
              /\/accounting\/journal/.test(assistantText) &&
              !hasReverseLink;

            return (
              <div
                key={msg.id || index}
                className={cn(
                  "flex gap-3 text-sm animate-in fade-in slide-in-from-bottom-1 duration-150",
                  isUser ? "justify-end" : "justify-start"
                )}
              >
                {!isUser && (
                  <div className="w-7 h-7 rounded-full bg-ai-600 text-white flex items-center justify-center shrink-0 shadow-3xs mt-0.5">
                    <Bot className="w-4 h-4" />
                  </div>
                )}

                <div
                  className={cn(
                    "space-y-2 max-w-[90%] md:max-w-[85%]",
                    isUser ? "flex flex-col items-end" : "flex-1"
                  )}
                >
                  {/* Conversational Message Bubble */}
                  <div
                    className={cn(
                      "px-4 py-2.5 rounded-2xl shadow-3xs leading-relaxed space-y-2",
                      isUser
                        ? "bg-ai-600 text-white rounded-tr-xs"
                        : "bg-bg-muted/70 text-text-primary border border-border-subtle rounded-tl-xs"
                    )}
                  >
                    {isUser ? (
                      <div className="whitespace-pre-wrap">{msg.content}</div>
                    ) : assistantText ? (
                      <>
                        {isConfirming && draftDocType && (
                          <div className="flex items-center justify-between gap-2 flex-wrap pb-1">
                            <span className="text-[11px] font-semibold uppercase tracking-wide text-ai-700 bg-ai-50 border border-ai-200 px-2 py-0.5 rounded-full">
                              {draftDocType}
                            </span>
                            {draftDate && (
                              <div className="flex items-center gap-1.5 text-[11px] text-text-secondary">
                                <span className="font-mono tabular-nums">Dated: {draftDate}</span>
                                {isActivePrompt && (
                                  <button
                                    type="button"
                                    disabled={loading}
                                    onClick={() => {
                                      setEditingDateForId(
                                        isEditingThisDate ? null : (msgResponse?.execution_id ?? null)
                                      );
                                      setCustomDateVal(draftDate);
                                    }}
                                    className="text-ai-600 hover:underline font-medium"
                                  >
                                    {isEditingThisDate ? "Close" : "Change"}
                                  </button>
                                )}
                              </div>
                            )}
                          </div>
                        )}

                        {isConfirming && isActivePrompt && isEditingThisDate && (
                          <div className="flex flex-wrap items-center gap-1.5 pb-1.5 border-b border-border-subtle/70">
                            <button
                              type="button"
                              disabled={loading}
                              onClick={() => {
                                setEditingDateForId(null);
                                handleSend("Change date to today");
                              }}
                              className="px-2 py-0.5 rounded-md text-[11px] bg-bg-surface border border-border-default hover:border-ai-300"
                            >
                              Today
                            </button>
                            <button
                              type="button"
                              disabled={loading}
                              onClick={() => {
                                setEditingDateForId(null);
                                handleSend("Change date to yesterday");
                              }}
                              className="px-2 py-0.5 rounded-md text-[11px] bg-bg-surface border border-border-default hover:border-ai-300"
                            >
                              Yesterday
                            </button>
                            <input
                              type="date"
                              value={customDateVal}
                              onChange={(e) => setCustomDateVal(e.target.value)}
                              aria-label="Choose posting date"
                              className="px-2 py-0.5 rounded-md text-[11px] bg-bg-surface border border-border-default"
                            />
                            <button
                              type="button"
                              disabled={loading || !customDateVal}
                              onClick={() => {
                                const nextDate = customDateVal;
                                setEditingDateForId(null);
                                handleSend(`Change date to ${nextDate}`);
                              }}
                              className="px-2 py-0.5 rounded-md text-[11px] font-medium bg-ai-600 text-white hover:bg-ai-700 disabled:opacity-50"
                            >
                              Apply
                            </button>
                          </div>
                        )}

                        <div className="space-y-1">{renderProseWithLinks(assistantText)}</div>

                        {/* Compact inline ledger lines during confirmation only when helpful */}
                        {isConfirming && impactEntries.length > 0 && (
                          <div className="pt-1.5 border-t border-border-subtle/70 text-xs text-text-secondary space-y-0.5 font-mono">
                            {impactEntries.map((entry, idx) => (
                              <div key={idx} className="flex justify-between gap-4">
                                <span className="truncate">{entry.account}</span>
                                <span className="tabular-nums shrink-0">
                                  {entry.debit != null
                                    ? `Dr ${formatCurrency(entry.debit)}`
                                    : entry.credit != null
                                      ? `Cr ${formatCurrency(entry.credit)}`
                                      : ""}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}

                        {(detailRoute || isJournalPosted) && (
                          <div className="pt-0.5 flex flex-wrap items-center gap-3 text-xs">
                            {detailRoute && (
                              <Link
                                href={detailRoute}
                                className="inline-flex items-center gap-1 text-ai-600 hover:underline font-medium"
                              >
                                <span>Open document</span>
                                <ArrowRight className="w-3 h-3" />
                              </Link>
                            )}
                            {isJournalPosted && (
                              <Link
                                href="/accounting/journal"
                                className="inline-flex items-center gap-1 text-text-muted hover:text-text-primary hover:underline"
                              >
                                <RotateCcw className="w-3 h-3" />
                                <span>Mistake? Reverse entry</span>
                              </Link>
                            )}
                          </div>
                        )}
                      </>
                    ) : msg.streaming && loading ? (
                      <div className="flex items-center gap-2 text-text-muted py-0.5">
                        <Loader2 className="w-3.5 h-3.5 animate-spin text-ai-600" />
                        <span className="text-xs">{THINKING_STAGES[thinkingStageIdx]}</span>
                      </div>
                    ) : null}
                  </div>

                  {/* Lightweight inline quick-reply suggestion chips */}
                  {!isUser && isActivePrompt && chips.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 pl-1">
                      {chips.map((chip, cIdx) => (
                        <button
                          key={`${chip.value}-${cIdx}`}
                          type="button"
                          disabled={loading}
                          onClick={() => handleClarify(chip.value || chip.label)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium bg-bg-surface hover:bg-ai-50 text-ai-700 border border-border-default hover:border-ai-300 transition-colors disabled:opacity-50"
                        >
                          {cIdx < 9 && (
                            <span className="text-[10px] font-mono text-text-muted">
                              {cIdx + 1}
                            </span>
                          )}
                          <span>{chip.label}</span>
                          <ArrowRight className="w-3 h-3 opacity-70" />
                        </button>
                      ))}
                    </div>
                  )}

                  {/* Lightweight inline Confirm / Cancel buttons */}
                  {!isUser && isActivePrompt && isConfirming && (
                    <div className="flex items-center gap-2 pl-1">
                      <button
                        type="button"
                        disabled={loading}
                        onClick={() => handleConfirm(true)}
                        className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-full text-xs font-semibold bg-ai-600 hover:bg-ai-700 text-white transition-colors disabled:opacity-50"
                      >
                        <Check className="w-3.5 h-3.5" />
                        <span>Confirm</span>
                      </button>
                      <button
                        type="button"
                        disabled={loading}
                        onClick={() => handleConfirm(false)}
                        className="px-3.5 py-1.5 rounded-full text-xs font-medium bg-bg-surface hover:bg-bg-muted text-text-secondary border border-border-default transition-colors disabled:opacity-50"
                      >
                        Cancel <span className="hidden sm:inline text-[10px] text-text-muted ml-1">Esc</span>
                      </button>
                    </div>
                  )}

                  {/* Inline Retry action for failed turns */}
                  {!isUser && isFailed && isLatestAssistant && Boolean(lastSubmittedText) && (
                    <div className="pl-1">
                      <button
                        type="button"
                        onClick={() => handleSend(lastSubmittedText)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-bg-surface hover:bg-bg-muted text-text-secondary border border-border-default rounded-full transition-colors"
                      >
                        <RotateCcw className="w-3 h-3" />
                        <span>Retry</span>
                      </button>
                    </div>
                  )}

                  <div className="text-[10px] text-text-muted font-mono px-1">
                    {hasMounted && msg.createdAt
                      ? new Date(msg.createdAt).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                      })
                      : ""}
                  </div>
                </div>

                {isUser && (
                  <div className="w-7 h-7 rounded-full bg-bg-muted border border-border-default text-text-secondary flex items-center justify-center shrink-0 shadow-3xs mt-0.5">
                    <User className="w-4 h-4" />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Command Input Box */}
      <div
        className={cn(
          "glass rounded-2xl p-1.5 shadow-md border transition-all bg-bg-surface",
          isAwaitingClarification
            ? "border-ai-300 ring-2 ring-ai-100"
            : "border-border-default hover:border-ai-300 focus-within:border-ai-400 focus-within:ring-2 focus-within:ring-ai-100"
        )}
      >
        {isAwaitingClarification && (
          <div className="flex items-center justify-between gap-2 px-3 py-1 text-xs text-ai-700">
            <span className="truncate">
              Replying to: <span className="font-medium">{clarificationSummary}</span>
            </span>
            <button
              type="button"
              onClick={handleDismissResult}
              title="Dismiss clarification and start new message"
              className="text-ai-400 hover:text-ai-700 p-0.5 rounded-md transition-colors shrink-0"
            >
              <X className="w-3 h-3" />
            </button>
          </div>
        )}

        <div className="flex items-start gap-2.5 px-3 py-1.5">
          <div className="p-1.5 text-ai-500 shrink-0 mt-0.5">
            <Sparkles className="w-4 h-4" />
          </div>

          <textarea
            id="ai-command-input"
            name="ai-command-input"
            aria-label="AI accountant command prompt"
            ref={textareaRef}
            value={message}
            onChange={(e) => {
              setMessage(e.target.value);
              autoGrow();
            }}
            onKeyDown={handleKeyDown}
            placeholder={
              isAwaitingClarification
                ? `Answer "${clarificationSummary}" or pick a suggestion above...`
                : hasMessages
                  ? "Ask a follow-up or give instruction (e.g. 'Use Meezan Bank', 'Simulate lease vs buy')..."
                  : PLACEHOLDERS[placeholderIdx]
            }
            rows={1}
            className="flex-1 bg-transparent text-sm text-text-primary placeholder:text-text-muted resize-none focus:outline-none py-1 min-h-[38px] max-h-[140px] leading-relaxed"
          />

          <div className="flex items-center gap-1.5 shrink-0 self-center">
            <label
              htmlFor="ai-command-file"
              className="p-2 rounded-xl text-text-muted hover:text-text-secondary hover:bg-bg-muted cursor-pointer transition-colors"
              title="Attach invoice image or receipt"
            >
              <Paperclip className="w-4 h-4" />
              <input
                id="ai-command-file"
                name="ai-command-file"
                aria-label="Attach invoice image or receipt"
                type="file"
                className="hidden"
                multiple
                accept="image/png,image/jpeg,image/webp"
                onChange={(e) => {
                  const files = Array.from(e.target.files || []);
                  e.target.value = "";
                  const valid = files.filter((f) => {
                    if (!ALLOWED_UPLOAD_MIMES.has(f.type)) {
                      agentRunStore.setError(
                        `${f.name}: only PNG, JPEG or WEBP images are supported.`
                      );
                      return false;
                    }
                    if (f.size > MAX_UPLOAD_BYTES) {
                      agentRunStore.setError(`${f.name}: file is larger than 8 MB.`);
                      return false;
                    }
                    return true;
                  });

                  valid.forEach((f) => {
                    const reader = new FileReader();
                    reader.onload = () => {
                      const dataUrl = String(reader.result || "");
                      const base64 = dataUrl.split(",")[1] || "";
                      setAttachments((prev) => [
                        ...prev,
                        {
                          file_name: f.name,
                          file_url: URL.createObjectURL(f),
                          mime_type: f.type,
                          file_size: f.size,
                          data_base64: base64,
                        },
                      ]);
                    };
                    reader.readAsDataURL(f);
                  });
                }}
              />
            </label>

            <button
              type="button"
              onClick={() => handleSend()}
              disabled={loading || (!message.trim() && attachments.length === 0)}
              className={cn(
                "btn-3d flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-xs font-semibold transition-all",
                loading
                  ? "bg-ai-100 text-ai-500 cursor-wait"
                  : isAwaitingClarification && message.trim()
                    ? "bg-ai-600 hover:bg-ai-700 text-white shadow-2xs"
                    : "bg-ai-500 hover:bg-ai-600 text-white shadow-2xs"
              )}
            >
              {loading ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Thinking</span>
                </>
              ) : isAwaitingClarification ? (
                <>
                  <Send className="w-3.5 h-3.5" />
                  <span>Reply</span>
                </>
              ) : (
                <>
                  <Send className="w-3.5 h-3.5" />
                  <span>Send</span>
                </>
              )}
            </button>
          </div>
        </div>

        {/* Attachment Previews */}
        {attachments.length > 0 && (
          <div className="flex gap-2 px-3 pb-2 flex-wrap">
            {attachments.map((att, i) => (
              <div
                key={i}
                className="flex items-center gap-1.5 px-2.5 py-1 bg-bg-muted rounded-lg text-xs text-text-secondary"
              >
                <Paperclip className="w-3 h-3 text-ai-500" />
                <span className="max-w-28 truncate font-mono text-[11px]">{att.file_name}</span>
                <button
                  type="button"
                  onClick={() => setAttachments((a) => a.filter((_, j) => j !== i))}
                  className="text-text-muted hover:text-text-primary"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Quick Prompts Bar */}
      <div className="flex items-center justify-between gap-2 px-1 flex-wrap">
        <div className="flex items-center gap-1.5 flex-wrap">
          {QUICK_CHIPS.map((chip, idx) => (
            <button
              key={idx}
              type="button"
              onClick={() => handleSend(chip.prompt)}
              className="px-2.5 py-1 rounded-full text-[11px] font-medium bg-bg-surface hover:bg-bg-muted border border-border-subtle hover:border-ai-200 text-text-secondary hover:text-text-primary transition-all shadow-3xs"
            >
              {chip.label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-1 text-[10px] text-text-muted font-mono">
          <Zap className="w-3 h-3 text-emerald-500 fill-emerald-500" />
          <span>Gemini 3.8 Flash</span>
        </div>
      </div>

      {/* Error Banner */}
      {error && (
        <div className="p-3 rounded-2xl bg-error-50 border border-error-200 text-xs text-error-700 flex items-center justify-between">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => agentRunStore.clearError()}
            className="text-error-400 hover:text-error-700"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Notice Banner */}
      {notice && !loading && (
        <div className="p-3 rounded-2xl bg-warning-50 border border-warning-200 text-xs text-warning-800 flex items-center justify-between">
          <span>{notice}</span>
          <button
            type="button"
            onClick={() => agentRunStore.dismissNotice()}
            className="text-warning-400 hover:text-warning-700"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Loading Progress (only before first message) */}
      {loading && !hasMessages && (
        <div className="space-y-2">
          {reattached && (
            <p className="text-xs text-text-muted">
              Reattached to active run. Real-time updates streaming below:
            </p>
          )}
          <AIProgress
            conversationId={activeRequestId}
            liveSteps={!reattached && !USE_BACKGROUND_RUNS ? liveSteps : undefined}
          />
        </div>
      )}

      {/* Stalled Worker fallback */}
      {stalledJobId && !loading && (
        <div className="p-3 rounded-2xl bg-warning-50 border border-warning-200 text-xs text-warning-800 flex items-center justify-between gap-3">
          <span>Background job queued. You can execute directly in foreground.</span>
          <button
            onClick={() => agentRunStore.runStalledInForeground(buildRequest())}
            className="px-3 py-1 rounded-xl bg-warning-600 text-white font-medium text-[11px] shadow-2xs hover:bg-warning-700 transition-colors"
          >
            Run in foreground
          </button>
        </div>
      )}

      {/* Sessions History Drawer */}
      <AIChatHistoryDrawer
        isOpen={isHistoryOpen}
        onClose={() => setIsHistoryOpen(false)}
        run={run}
      />
    </div>
  );
}
