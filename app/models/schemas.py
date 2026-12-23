"""
ERP AI Agent — Pydantic Schemas
=================================
Type-safe models for every data structure flowing through the agent.

Pydantic v2 is used throughout.  All UUIDs are ``uuid.UUID`` to prevent
invalid identifiers from propagating through the system.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field, field_validator, model_validator


_DASH_SPACED_RE = re.compile(r"\s+[—–]\s+")


def strip_em_dashes(value: Any) -> Any:
    """Recursively replace em-dashes and en-dashes with plain ASCII hyphens."""
    if isinstance(value, str):
        if "\u2014" not in value and "\u2013" not in value:
            return value
        return _DASH_SPACED_RE.sub(" - ", value).replace("\u2014", "-").replace("\u2013", "-")
    if isinstance(value, list):
        return [strip_em_dashes(item) for item in value]
    if isinstance(value, tuple):
        return tuple(strip_em_dashes(item) for item in value)
    if isinstance(value, dict):
        return {k: strip_em_dashes(v) for k, v in value.items()}
    return value


def _sanitize_questionnaire_dashes(payload: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return payload
    cleaned = dict(payload)
    if isinstance(cleaned.get("intro"), str):
        cleaned["intro"] = strip_em_dashes(cleaned["intro"])
    qs = cleaned.get("questions")
    if isinstance(qs, list):
        new_qs = []
        for q in qs:
            if not isinstance(q, dict):
                new_qs.append(q)
                continue
            nq = dict(q)
            for key in ("question", "answer_hint", "why"):
                if isinstance(nq.get(key), str):
                    nq[key] = strip_em_dashes(nq[key])
            if isinstance(nq.get("options"), list):
                new_opts = []
                for opt in nq["options"]:
                    if isinstance(opt, dict):
                        nopt = dict(opt)
                        if isinstance(nopt.get("label"), str):
                            nopt["label"] = strip_em_dashes(nopt["label"])
                        new_opts.append(nopt)
                    else:
                        new_opts.append(strip_em_dashes(opt))
                nq["options"] = new_opts
            new_qs.append(nq)
        cleaned["questions"] = new_qs
    return cleaned


# ===================================================================
# Enums
# ===================================================================


class ExecutionStatus(str, Enum):
    """Execution phase (mirrors ai.execution_phase_code).

    Note: this is the *phase* enum written to
    ``ai.execution_sessions.current_phase``; the coarse session lifecycle is
    :class:`SessionStatus` (``ai.session_status_code``).
    """

    RECEIVED = "RECEIVED"
    INTERPRETING = "INTERPRETING"
    PLANNING = "PLANNING"
    CONTEXT_LOADING = "CONTEXT_LOADING"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    VALIDATING = "VALIDATING"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class SessionStatus(str, Enum):
    """Session lifecycle (mirrors ai.session_status_code — 7 values)."""

    PENDING = "PENDING"
    PLANNING = "PLANNING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ToolType(str, Enum):
    QUERY = "QUERY"
    MUTATION = "MUTATION"
    REPORT = "REPORT"


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class JournalStatus(str, Enum):
    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    POSTED = "POSTED"
    REVERSED = "REVERSED"
    VOIDED = "VOIDED"


class DocumentStatus(str, Enum):
    DRAFT = "DRAFT"
    CONFIRMED = "CONFIRMED"
    POSTED = "POSTED"
    PAID = "PAID"
    PARTIAL = "PARTIAL"
    VOIDED = "VOIDED"
    OVERDUE = "OVERDUE"


class PaymentDirection(str, Enum):
    """Mirrors the DB enum ``payment_direction`` (migration 034).

    The database contract is authoritative: supplier payments are OUTFLOW,
    customer receipts are INFLOW. Never write INBOUND/OUTBOUND.
    """

    INFLOW = "INFLOW"
    OUTFLOW = "OUTFLOW"


class PaymentMethod(str, Enum):
    CASH = "CASH"
    BANK_TRANSFER = "BANK_TRANSFER"
    CHEQUE = "CHEQUE"
    ONLINE = "ONLINE"
    OTHER = "OTHER"


class AccountType(str, Enum):
    ASSET = "ASSET"
    LIABILITY = "LIABILITY"
    EQUITY = "EQUITY"
    REVENUE = "REVENUE"
    EXPENSE = "EXPENSE"


class NormalBalance(str, Enum):
    DEBIT = "DEBIT"
    CREDIT = "CREDIT"


# ===================================================================
# Request / Response
# ===================================================================


class UserRequest(BaseModel):
    """Incoming user message from the frontend."""

    message: str = Field(..., min_length=1, max_length=10000)
    conversation_id: Optional[str] = None
    session_id: Optional[uuid.UUID] = None
    attachments: Optional[List[AttachmentRef]] = None


class AttachmentRef(BaseModel):
    """An uploaded attachment carried inline (base64) for vision extraction.

    ``file_url`` remains accepted for backward compatibility (local blob
    preview URLs); actual document content arrives in ``data_base64``.
    """

    file_name: str = Field(..., max_length=255)
    file_url: Optional[str] = None
    mime_type: Optional[str] = None
    file_size: Optional[int] = None
    data_base64: Optional[str] = Field(
        default=None,
        description="Base64-encoded document content (inline upload)",
    )


class SessionCancelRequest(BaseModel):
    """POST /api/ai/sessions/cancel — identify the in-flight run to cancel.

    The frontend knows its run by the CLIENT-GENERATED ``conversation_id``
    from the moment it starts (the session UUID only arrives with the final
    response), so either identifier is accepted; at least one is required
    (enforced by the endpoint).  Ownership (org + user) is enforced there —
    this model only carries the identifiers.
    """

    conversation_id: Optional[str] = Field(default=None, max_length=128)
    session_id: Optional[str] = None


# ===================================================================
# Canonical contracts (shared with the frontend types in
# frontend/src/lib/types/api.ts — keep both in sync)
# ===================================================================


class AffectedEntity(BaseModel):
    """Canonical contract for one ERP entity affected by an execution.

    ``type`` is ALWAYS a non-empty, snake_case string (e.g. ``journal_entry``,
    ``supplier``, ``bill``).  The frontend renders this contract directly, so
    the backend guarantees the shape — missing/None/malformed values are
    coerced by the builder, never sent to the client.
    """

    type: str = Field(..., min_length=1, description="Canonical entity type, snake_case")
    action: Optional[str] = Field(
        default=None, description="created | fetched | prepared | validated | posted | reversed | updated"
    )
    id: Optional[str] = None
    name: Optional[str] = None
    number: Optional[str] = None
    total: Optional[float] = None


class AccountingImpactLine(BaseModel):
    """Canonical contract for one journal line shown to the user."""

    account: str = Field(..., min_length=1)
    debit: Optional[float] = None
    credit: Optional[float] = None
    description: Optional[str] = None


class QuestionOption(BaseModel):
    """one tap-to-answer option for a clarification
    question.  ``label`` is displayed; ``value`` is what gets sent back."""

    value: str
    label: str


class AgentResponse(BaseModel):
    """Structured response returned to the frontend."""

    status: ExecutionStatus
    execution_id: Optional[uuid.UUID] = None
    action: Optional[str] = None
    summary: Optional[str] = None
    affected_entities: Optional[List[AffectedEntity]] = None
    accounting_impact: Optional[List[AccountingImpactLine]] = None
    verification_status: Optional[str] = None
    requires_user_input: bool = False
    question: Optional[str] = None
    required_information: Optional[List[str]] = None
    # Quick-answer buttons for clarification rounds (e.g. suggested existing
    # accounts + "Create new account" when no matching account exists).
    options: Optional[List[str]] = None
    # structured per-question options (data-driven
    # tap-to-answer chips).  Each inner list is aligned with the
    # corresponding numbered sub-question; an inner ``None`` (or empty
    # list) means "free-text question — no chips".
    question_options: Optional[List[Optional[List[QuestionOption]]]] = None
    # FIXED-FORMAT QUESTIONNAIRE (app/questionnaire.py): the ONE machine
    # shape behind `question` — {version, intent, intro, questions:[{id,
    # field, kind, question, options, answer_hint, why, required}]}.  The
    # frontend renders each entry as a typed control (chips / date / money
    # / number / text) and submits answers back BY FIELD, so wording can
    # never break the answer routing.
    questionnaire: Optional[Dict[str, Any]] = None
    confirmation_required: bool = False
    risk_level: Optional[str] = None
    data: Optional[Dict[str, Any]] = None
    # LIVING DRAFT VOUCHER (Pillar 2 / Decision 2A): structured preview card
    # rendered in the frontend sidebar/preview pane while keeping foreground chat natural.
    living_draft: Optional[Dict[str, Any]] = None
    # FRONTIER ADVISORY & INTERACTIVE MODULES (DOC-CFO-2026-FRONTIER-V1):
    interactive_artifacts: Optional[List[Dict[str, Any]]] = None
    simulations: Optional[List[Dict[str, Any]]] = None
    next_best_actions: Optional[List[Dict[str, Any]]] = None
    vendor_insights: Optional[Dict[str, Any]] = None
    # LIVE INTENT PROGRESSION TRACKER:
    intent_progression: Optional[Dict[str, Any]] = None

    @field_validator("options", mode="before")
    @classmethod
    def _coerce_options_to_strings(cls, value):
        """Tolerate structured options instead of failing the whole request.

        This field is ``List[str]`` and the frontend renders each entry as a
        tappable chip (it calls ``opt.trim()``), but one producer shipped
        ``{"value": ..., "label": ...}`` dicts.  Pydantic rejected them with

            Input should be a valid string [type=string_type,
            input_value={'value': 'yes', 'label': ...}]

        which propagated out of ``execute()`` and ended the ENTIRE session as
        FAILED — a cosmetic payload mismatch destroying a user's run, and the
        user saw a raw Pydantic error.

        Structured options are therefore flattened to their LABEL, which is
        what the chip displays and what the answer-routing parsers expect
        (e.g. "Create 'X' under 'Y'" -> CREATE).  Anything that cannot be
        rendered as a string is dropped rather than crashing the response.

        The upstream producer was fixed to emit strings, so this is a
        backstop, not the primary contract.
        """
        if value is None:
            return None
        if isinstance(value, str):
            return value
        coerced: List[str] = []
        for item in value:
            if isinstance(item, str):
                coerced.append(item)
                continue
            if isinstance(item, dict):
                label = item.get("label") or item.get("value")
                if label is not None:
                    coerced.append(str(label))
                continue
            if item is not None:
                coerced.append(str(item))
        return coerced

    @model_validator(mode="after")
    def _strip_all_em_dashes(self) -> "AgentResponse":
        if self.summary is not None:
            self.summary = strip_em_dashes(self.summary)
        if self.question is not None:
            self.question = strip_em_dashes(self.question)
        if self.options is not None:
            self.options = strip_em_dashes(self.options)
        if self.question_options is not None:
            self.question_options = [
                [
                    QuestionOption(value=opt.value, label=strip_em_dashes(opt.label))
                    for opt in group
                ]
                if group is not None
                else None
                for group in self.question_options
            ]
        if self.questionnaire is not None:
            self.questionnaire = _sanitize_questionnaire_dashes(self.questionnaire)
        if self.living_draft is not None:
            self.living_draft = strip_em_dashes(self.living_draft)
        if self.interactive_artifacts is not None:
            self.interactive_artifacts = strip_em_dashes(self.interactive_artifacts)
        if self.simulations is not None:
            self.simulations = strip_em_dashes(self.simulations)
        if self.next_best_actions is not None:
            self.next_best_actions = strip_em_dashes(self.next_best_actions)
        if self.vendor_insights is not None:
            self.vendor_insights = strip_em_dashes(self.vendor_insights)
        if self.affected_entities is not None:
            self.affected_entities = [
                AffectedEntity(**{**e.model_dump(), "name": strip_em_dashes(e.name)})
                if e.name is not None else e
                for e in self.affected_entities
            ]
        if self.accounting_impact is not None:
            self.accounting_impact = [
                AccountingImpactLine(**{
                    **ln.model_dump(),
                    "account": strip_em_dashes(ln.account),
                    "description": strip_em_dashes(ln.description),
                })
                for ln in self.accounting_impact
            ]
        if isinstance(self.data, dict):
            cleaned_data = dict(self.data)
            for _dk in ("living_draft", "interactive_artifacts", "affected_entities", "accounting_impact"):
                if _dk in cleaned_data and cleaned_data[_dk] is not None:
                    cleaned_data[_dk] = strip_em_dashes(cleaned_data[_dk])
            self.data = cleaned_data
        return self


class ClarificationResponse(BaseModel):
    """Response when the agent needs more information."""

    status: ExecutionStatus = ExecutionStatus.AWAITING_CLARIFICATION
    execution_id: uuid.UUID
    question: str
    required_information: List[str] = Field(default_factory=list)
    living_draft: Optional[Dict[str, Any]] = None
    interactive_artifacts: Optional[List[Dict[str, Any]]] = None
    simulations: Optional[List[Dict[str, Any]]] = None
    next_best_actions: Optional[List[Dict[str, Any]]] = None
    vendor_insights: Optional[Dict[str, Any]] = None
    # LIVE INTENT PROGRESSION TRACKER:
    intent_progression: Optional[Dict[str, Any]] = None

    @model_validator(mode="after")
    def _strip_all_em_dashes(self) -> "ClarificationResponse":
        self.question = strip_em_dashes(self.question)
        if self.living_draft is not None:
            self.living_draft = strip_em_dashes(self.living_draft)
        if self.interactive_artifacts is not None:
            self.interactive_artifacts = strip_em_dashes(self.interactive_artifacts)
        if self.simulations is not None:
            self.simulations = strip_em_dashes(self.simulations)
        if self.next_best_actions is not None:
            self.next_best_actions = strip_em_dashes(self.next_best_actions)
        if self.vendor_insights is not None:
            self.vendor_insights = strip_em_dashes(self.vendor_insights)
        return self


class ConfirmationResponse(BaseModel):
    """Response when the agent needs user confirmation."""

    status: ExecutionStatus = ExecutionStatus.AWAITING_CONFIRMATION
    execution_id: uuid.UUID
    action: str
    risk_level: str = "MEDIUM"
    confirmation_required: bool = True
    data: Optional[Dict[str, Any]] = None
    # LIVING DRAFT VOUCHER (Pillar 2 / Decision 2A): structured preview card
    # rendered in the frontend sidebar/preview pane while keeping foreground chat natural.
    living_draft: Optional[Dict[str, Any]] = None
    # FRONTIER ADVISORY & INTERACTIVE MODULES (DOC-CFO-2026-FRONTIER-V1):
    interactive_artifacts: Optional[List[Dict[str, Any]]] = None
    simulations: Optional[List[Dict[str, Any]]] = None
    next_best_actions: Optional[List[Dict[str, Any]]] = None
    vendor_insights: Optional[Dict[str, Any]] = None
    # LIVE INTENT PROGRESSION TRACKER:
    intent_progression: Optional[Dict[str, Any]] = None


class ClarificationAnswer(BaseModel):
    """User's answer to a clarification."""

    session_id: uuid.UUID
    answer: str
    # Field-routed answers for the FIXED-FORMAT questionnaire:
    # [{"field": "useful_life_years", "answer": "5"}, …].  The planner
    # merges these by FIELD (never by question wording), so an LLM-authored
    # question can be reworded freely without breaking the routing.  The
    # free-text ``answer`` stays for questions without a field (and for
    # older clients).
    answers: Optional[List[Dict[str, str]]] = None


class ConfirmationDecision(BaseModel):
    """User's decision on a confirmation request."""

    session_id: uuid.UUID
    approved: bool
    notes: Optional[str] = None


# ===================================================================
# Agent Context
# ===================================================================


class AgentContext(BaseModel):
    """Runtime context passed to Gemini — deliberately minimal."""

    organization: Dict[str, Any]
    user: Dict[str, Any]
    permissions: List[str] = Field(default_factory=list)
    financial_year: Optional[Dict[str, Any]] = None
    accounting_period: Optional[Dict[str, Any]] = None
    relevant_customers: List[Dict[str, Any]] = Field(default_factory=list)
    relevant_suppliers: List[Dict[str, Any]] = Field(default_factory=list)
    relevant_accounts: List[Dict[str, Any]] = Field(default_factory=list)
    relevant_documents: List[Dict[str, Any]] = Field(default_factory=list)
    relevant_projects: List[Dict[str, Any]] = Field(default_factory=list)
    relevant_reports: List[Dict[str, Any]] = Field(default_factory=list)
    relevant_bank_accounts: List[Dict[str, Any]] = Field(default_factory=list)
    # Entities parsed from the user's request (ground truth for Gemini)
    extracted_entities: Dict[str, Any] = Field(default_factory=dict)
    # Prior clarification Q&A (already answered — never re-ask).  Values are
    # NOT all strings: ``required_information`` (the fields a round asked, in
    # rendered order) rides along as a LIST so a typed numbered answer can be
    # field-tagged positionally (see get_clarification_history).  Typed as
    # Dict[str, Any] — a Dict[str, str] here raised a ValidationError on every
    # resumed questionnaire turn (live defect: "An unexpected error occurred"
    # on register_fixed_asset after the depreciation questions were answered).
    clarification_history: List[Dict[str, Any]] = Field(default_factory=list)
    # learned organization-level defaults.  Rendered into the
    # model prompt as authoritative defaults the user set previously; the
    # planner already treats them as answered-for entities.
    org_preferences: Dict[str, str] = Field(default_factory=dict)
    # Deterministic transaction classification (360° analysis) — see
    # TransactionClassification.  Rendered into the model prompt as
    # authoritative accounting context.
    classification: Optional[Any] = None
    # ECONOMIC EVENT CLASSIFICATION — the underlying real-world business
    # event, its 360° impact map, and prohibited mutations.  Rendered into
    # the model prompt so the LLM plans tools from economic meaning, never
    # from CRUD keyword matching.
    economic_event: Optional[str] = None
    impact_map: Dict[str, Any] = Field(default_factory=dict)
    prohibited_actions: List[Dict[str, str]] = Field(default_factory=list)
    # LLM-PRIMARY ACCOUNTING REASONING.
    # ``preliminary_extraction`` is the deterministic LITERAL-only extraction,
    # explicitly labelled as provisional in the prompt.  ``live_evidence``
    # carries the LIVE BOOKS EVIDENCE blocks the reasoning layer retrieved
    # (rendered under their own label).  ``accounting_reasoning`` carries the
    # model's own interpretation/proposal so later stages reassess against it
    # rather than overwriting it with a keyword route.
    preliminary_extraction: Dict[str, Any] = Field(default_factory=dict)
    # PER-BUSINESS CONTEXT carrier (2026-10-19): the turn's live profile
    # block rides the context into the lookup-continuation directive.
    org_profile_text: str = ""
    live_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    # READ-ONLY LOOKUPS THAT ALREADY RAN for this request (the Phase-5
    # lookup-continuation gate executes a lookup-only plan before the model
    # gets its bounded finishing round).  Rendered under its own label with an
    # explicit "do NOT repeat these — emit the write now" instruction:
    # production 2026-10-02, the model re-planned the SAME read-only calls in
    # the continuation round (search_account x3 + get_chart_of_accounts for a
    # fully-specified plant purchase) and the run parked on a question even
    # though nothing was missing.
    pre_executed_lookups: List[Dict[str, Any]] = Field(default_factory=list)
    accounting_reasoning: Optional[Dict[str, Any]] = None


# ===================================================================
# Execution Plan
# ===================================================================


class ExecutionPlan(BaseModel):
    """Output of the Planner — describes what the agent intends to do."""

    intent: str
    entity_type: Optional[str] = None
    entity_name: Optional[str] = None
    transaction_type: Optional[str] = None
    required_context: List[str] = Field(default_factory=list)
    potential_tools: List[str] = Field(default_factory=list)
    requires_validation: bool = False
    requires_accounting_engine: bool = False
    requires_confirmation: bool = False
    requires_clarification: bool = False
    clarification_questions: List[str] = Field(default_factory=list)
    # Field names that are genuinely missing (e.g. ["amount"]) — used for
    # audit/UI display; the questions above are the human-readable asks.
    missing_fields: List[str] = Field(default_factory=list)
    # Intelligent transaction classification (360° analysis) — determined
    # AFTER planning by the deterministic classifier using ERP configuration
    # first, then rules, then confident inference (never a guess).
    classification: Optional["TransactionClassification"] = None
    expected_outcome: Optional[str] = None
    # All entities parsed from the request (+ prior clarification answers)
    extracted_entities: Dict[str, Any] = Field(default_factory=dict)
    # ECONOMIC EVENT CLASSIFICATION (first-class stage, determined BEFORE
    # tool selection): what real-world event this request represents, its
    # 360° impact map, and the explicitly PROHIBITED mutations (negative
    # reasoning).  Refined by the classifier once the nature is known.
    economic_event: Optional[str] = None
    impact_map: Dict[str, bool] = Field(default_factory=dict)
    prohibited_actions: List[Dict[str, str]] = Field(default_factory=list)
    # when the request enumerates
    # multiple transactions ("record these 3 expenses: 1) ... 2) ..."),
    # the planner produces one sub-intent per document and merges them
    # into THIS plan. Each entry: {position, segment, intent,
    # missing_fields, requires_confirmation, requires_clarification}.
    # Execution stays SEQUENTIAL (accounting order matters) and each
    # sub-document is independent: one failing document never rolls back
    # its successful siblings.
    batch_items: Optional[List[Dict[str, Any]]] = None
    # the RESOLVED transaction nature + WHY it was chosen
    # (audit trail / explainability): USER_ANSWER (explicit clarification
    # answer), PREFERENCE (learned org default) or DETERMINISTIC_RULE
    # (intent-inherent, e.g. asset lifecycle).  Never an LLM guess.
    transaction_nature: Optional[str] = None
    transaction_nature_source: Optional[str] = None


# ===================================================================
# Tool Models
# ===================================================================


class ToolCall(BaseModel):
    """A tool call requested by Gemini."""

    tool_name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    """Result returned by a tool execution."""

    tool_name: str
    success: bool
    data: Optional[Any] = None
    error: Optional[str] = None
    # Semantic error normalisation (app/error_normalizer.py) — generic
    # categories like MISSING_REQUIRED_VALUE / DUPLICATE_RECORD /
    # INVALID_REFERENCE / VALIDATION_ERROR / INFRASTRUCTURE_ERROR, plus
    # structured details (entity/field) so the agent can decide between
    # a targeted clarification and a genuine failure.
    error_category: Optional[str] = None
    error_details: Optional[Dict[str, Any]] = None


# ===================================================================
# Intelligent Transaction Classification
# ===================================================================


class TransactionClassification(BaseModel):
    """Deterministic classification of a transaction's economic nature.

    Produced by app/classifier.py using the authority hierarchy:
      ERP_CONFIGURATION / ITEM_MAPPING  →  DETERMINISTIC_RULE  →  INFERENCE.
    An explicit user answer (from a classification clarification) is
    USER_ANSWER and always wins.  The LLM receives this as authoritative
    context; the Accounting Engine + Validator remain the execution
    authority.
    """

    transaction_nature: Optional[str] = None  # INVENTORY, FIXED_ASSET, OPERATING_EXPENSE, SERVICE, CONSUMABLE, PREPAYMENT, DEPOSIT_ADVANCE, INTANGIBLE_ASSET, OTHER
    # Suggested existing accounts shown to the user when no dedicated
    # account matches (e.g. 'bonus' → Salaries / Wages / create new).
    candidate_accounts: Optional[List[str]] = None
    # CATALOGUE HINT (2026-10-18): when the item matches an existing
    # product, the match rides along so EVERY question composer can shape
    # the nature question around it ("your catalogue tracks 'chairs' as
    # stock - inventory, or a fixed asset this time?"). A hint only SHAPES
    # the question; the nature is still the user's per-transaction answer.
    catalogue_hint: Optional[Dict[str, Any]] = None
    confidence: Union[str, float] = "LOW"  # HIGH | MEDIUM | LOW
    source: str = "INFERENCE"  # USER_ANSWER | ERP_CONFIGURATION | ITEM_MAPPING | DETERMINISTIC_RULE | INFERENCE
    # Phase 1 telemetry contract: provenance of the ACCOUNT decision.
    # "LLM_DECISION" when the model's validated account pick was actually
    # USED, regardless of where the NATURE came from.  On explicit-nature
    # turns `source` keeps the nature's honest provenance (USER_ANSWER /
    # PREFERENCE / …), so `source` alone can never answer "did the LLM
    # decide?" — experiment criteria read this field instead.  None =
    # deterministic fallback (layer off / unreachable / reply rejected).
    account_source: Optional[str] = None  # LLM_DECISION | None
    entity: Optional[str] = None  # the item/subject being classified (e.g. "laptop")
    account_hint_id: Optional[str] = None  # COA account resolved for the nature (validated by the engine)
    account_hint_code: Optional[str] = None
    account_hint_name: Optional[str] = None
    # Account-creation PROPOSAL (never silent): when the category's ledger
    # is missing, the classifier proposes the canonical account and the
    # user confirms creation (or names an existing account) in the
    # clarification round.  Never auto-created without that confirmation.
    proposed_account_name: Optional[str] = None
    proposed_account_code: Optional[str] = None
    # Parent HEADING the proposed account is created UNDER (validated against
    # the live chart's grouping accounts at proposal time; re-resolved from
    # the confirmation question's "under '<head>'" clause on the confirm
    # turn). Segregation: the new ledger lands under the right statement
    # section (PPE / Operating Expenses / ...) instead of top-level.
    proposed_parent_id: Optional[str] = None
    proposed_parent_name: Optional[str] = None
    # True when the user ALREADY confirmed creating the proposed account in
    # a prior clarification round — execution must run create_account
    # BEFORE the recording mutation (tool-order guard enforces this).
    create_account_confirmed: bool = False
    requires_clarification: bool = False
    clarification_reason: Optional[str] = None

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_confidence_str(cls, value: Any) -> str:
        """Tolerate float or int confidence scores (e.g. 1.0, 0.95) from models or routing."""
        if isinstance(value, (int, float)):
            if value >= 0.8:
                return "HIGH"
            elif value >= 0.5:
                return "MEDIUM"
            return "LOW"
        if not value:
            return "LOW"
        s = str(value).strip().upper()
        if s in ("HIGH", "MEDIUM", "LOW"):
            return s
        return str(value)


# ===================================================================
# Validation
# ===================================================================


class ValidationResult(BaseModel):
    """Result of the validator pre-flight check."""

    valid: bool
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


# ===================================================================
# Accounting
# ===================================================================


class JournalLineInput(BaseModel):
    """Input for a single journal line."""

    account_id: uuid.UUID
    description: str
    debit: float = 0.0
    credit: float = 0.0
    customer_id: Optional[uuid.UUID] = None
    supplier_id: Optional[uuid.UUID] = None
    project_id: Optional[uuid.UUID] = None
    tax_rate_id: Optional[uuid.UUID] = None


class JournalEntryInput(BaseModel):
    """Input for creating a journal entry."""

    organization_id: uuid.UUID
    transaction_date: date
    description: str
    source_type: Optional[str] = None
    source_id: Optional[uuid.UUID] = None
    currency_code: str = "PKR"
    lines: List[JournalLineInput] = Field(..., min_length=2)


class AccountingEntry(BaseModel):
    """Result of the accounting engine processing."""

    journal_entry_id: Optional[uuid.UUID] = None
    journal_number: Optional[str] = None
    status: JournalStatus = JournalStatus.DRAFT
    total_debit: float = 0.0
    total_credit: float = 0.0
    lines: List[Dict[str, Any]] = Field(default_factory=list)


# ===================================================================
# Report Request
# ===================================================================


class ReportRequest(BaseModel):
    """Request for a financial report."""

    report_type: str
    organization_id: uuid.UUID
    from_date: Optional[date] = None
    to_date: Optional[date] = None
    period_id: Optional[uuid.UUID] = None
    customer_id: Optional[uuid.UUID] = None
    supplier_id: Optional[uuid.UUID] = None
    project_id: Optional[uuid.UUID] = None
    format: str = "json"  # json | pdf | xlsx


# ===================================================================
# Invoice Data (for frontend rendering)
# ===================================================================


class InvoiceLineItem(BaseModel):
    description: str
    quantity: float = 1.0
    unit_price: float
    tax_rate: float = 0.0
    discount: float = 0.0
    amount: float


class InvoiceData(BaseModel):
    """Structured invoice data passed to frontend template."""

    customer_name: str
    invoice_number: Optional[str] = None
    invoice_date: date
    due_date: Optional[date] = None
    currency_code: str = "PKR"
    items: List[InvoiceLineItem] = Field(default_factory=list)
    subtotal: float = 0.0
    tax_total: float = 0.0
    discount_total: float = 0.0
    total: float = 0.0
    notes: Optional[str] = None
    terms: Optional[str] = None
