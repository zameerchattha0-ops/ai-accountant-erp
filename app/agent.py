"""

ERP AI Agent — Central Orchestrator

=====================================

Owns the complete lifecycle of an AI request.



10-phase reasoning protocol (from Constitution v1.2.0):

  Understand → Determine Requirements → Acquire Context →

  Re-evaluate → Plan → Validate → Confirm → Execute → Verify → Respond



13-state execution state machine:

  RECEIVED → INTERPRETING → PLANNING → CONTEXT_LOADING →

  AWAITING_CLARIFICATION → VALIDATING → AWAITING_CONFIRMATION →

  EXECUTING → VERIFYING → COMPLETED (+FAILED/CANCELLED/REJECTED)

"""



from __future__ import annotations



import asyncio

import json

import re

import uuid

from collections import deque

from datetime import date

from typing import Any, Dict, List, Optional, Sequence, Tuple



import structlog

import time



from app.auth import AuthContext

from app.context_manager import build_context

from app.books_evidence import render_evidence_compact

from app.idempotency import FINANCIAL_WRITE_TOOLS

from app.database import (

    REQUEST_TIMINGS,

    create_clarification,

    get_session_status,

    create_confirmation,

    create_execution_result,

    create_execution_session,

    create_execution_step,

    create_tool_call as log_tool_call,

    fetch_many,

    fetch_one,

    get_clarification_history,

    resolve_clarification,

    resolve_confirmation,

    seed_clarification_history,

    set_session_phase,

    update_one,

)

from app.config import get_settings, settings
from app.ai_orchestrator import get_client

from app.error_normalizer import build_missing_field_question

from app.reasoning import options_for_question, purpose_label, purpose_option, strip_markdown
from app.erp_endpoints import format_operational_summary, is_operational_task
import app.gemini_client as _gemini_client_mod
import app.extraction as _extraction_mod
from app.extraction import draft_to_prefill_entities, extract_structured

_ORIG_EXTRACT_STRUCTURED = extract_structured
_ORIG_GEMINI_GET_CLIENT = _gemini_client_mod.get_client
_ORIG_EXTRACTION_GET_CLIENT = _extraction_mod.get_client





# ---------------------------------------------------------------------------

# DETERMINISTIC MUTATION FAST PATH (instant mode)

# ---------------------------------------------------------------------------

# Provider evidence (live): ONE Qwen tool-planning round-trip costs 30-85s.

# When the planner + classifier have already resolved EVERYTHING (intent,

# nature, account hint, party, amount, date), re-deriving those parameters

# through the LLM adds pure latency.  For whitelisted intents the tool call

# is built DETERMINISTICALLY here and the LLM is bypassed entirely.  The

# confirmation gate (Phase 5), the tool router/validator and the date

# protocol are unchanged - this only removes the model round-trip.



# the DETERMINISTIC fast path family — when the

# reasoning ladder has fully resolved a transaction (nature/purpose,

# settlement channel, party, amount, date), the tool call is built here

# and the LLM is bypassed entirely.  Ambiguous or unconfirmed plans are

# NEVER fast-pathed — they complete the question ladder first.

_FAST_PATH_INTENTS = {

    "record_credit_purchase",   # R2: credit purchase bill path

    "record_cash_purchase",     # Direct cash purchase settlement

    "record_expense",           # R3.5: generic expense (unambiguous)

    "record_receipt",           # R4.5: customer receipt

    "record_payment",           # R4.5: supplier payment

    "record_cash_sale",         # R4.5: cash sale (goods/service)

    "record_bank_transfer",     # R4.5: named bank-to-bank transfer

    "create_invoice",           # R4.7: resolved single-line invoice

    "record_credit_sale",       # R4.7: resolved credit sale -> invoice

    "register_fixed_asset",     # R5: resolved fixed-asset acquisition
    "dispose_fixed_asset",      # resolved fixed-asset disposal
    "record_asset_depreciation",# resolved fixed-asset depreciation
    "record_loan",              # resolved loan registration

    "create_compound_journal",  # Phase 4A: multi-item compound journal fast path

    "reverse_journal",          # Phase 4B: one-click journal reversal

    # 2026-10-19 (stage-0 return lanes): the return documents get the same

    # deterministic treatment — the LLM continuation round had rebuilt

    # their calls with the invoice/bill reference and line prices DROPPED.

    "create_credit_note",       # resolved customer return -> credit note

    "create_purchase_return",   # resolved supplier return -> debit note

    "create_purchase_order",    # resolved purchase order / RFQ fast path

    # Master data / Setup and Operational intents across all ERP modules
    "create_account",
    "get_chart_of_accounts",
    "create_customer",
    "create_supplier",
    "create_product",
    "create_service",
    "create_bank_account",
    "create_employee",
    "create_project",
    "supplier_balance",
    "generate_supplier_ledger",
    "customer_balance",
    "generate_customer_ledger",
    "get_inventory_status",
    "update_document_status",
    "update_purchase_order_status",
}

_READ_ONLY_LOOKUPS_GATE = frozenset({
    "supplier_balance", "customer_balance",
    "generate_supplier_ledger", "generate_customer_ledger",
    "generate_general_ledger", "generate_trial_balance",
    "generate_balance_sheet", "generate_profit_loss",
    "generate_cash_flow", "project_profitability",
    "list_expenses", "list_bank_accounts", "list_customers",
    "list_suppliers", "list_employees", "get_chart_of_accounts",
    "get_inventory_status", "get_open_payables", "get_open_receivables",
    # Advisory & Strategic Financial Analysis (Recommendation 1)
    "financial_advisory", "financial_analysis", "health_check",
    "cash_flow_analysis", "expense_analysis", "tax_advisory",
})


def _is_read_only_inquiry(message: str, intent: Optional[str] = None) -> bool:
    """True if message or intent represents an informational query / lookup rather than a transaction to book."""
    from app.planner import ADVISORY_INTENTS
    if intent and (intent in _READ_ONLY_LOOKUPS_GATE or intent in ADVISORY_INTENTS):
        return True
    msg = (message or "").strip().lower()
    if not msg:
        return False
    inquiry_starters = (
        "how many", "what is", "what are", "check ", "show ", "list ", "view ", "tell me",
        "do we have", "is there", "are there", "units of", "quantity of", "stock of",
        "balance of", "status of", "how much stock", "how much balance", "can i see",
        "analyze", "how is our", "give me a financial", "give us a financial",
    )
    if any(msg.startswith(s) or f" {s}" in msg for s in inquiry_starters):
        return True
    if msg.endswith("?") and not any(k in msg for k in ("bought", "purchased", "sold", "paid", "received rs", "recorded")):
        return True
    return False


def _is_advisory_inquiry(message: str, intent: Optional[str] = None) -> bool:
    """True if message or intent represents an advisory or strategic financial inquiry."""
    from app.planner import ADVISORY_INTENTS, intent_for_message
    if intent and intent in ADVISORY_INTENTS:
        return True
    detected = intent_for_message(message)
    if detected in ADVISORY_INTENTS:
        return True
    msg = (message or "").strip().lower()
    if not msg:
        return False
    advisory_keywords = (
        "health check", "financial health", "working capital",
        "cfo advisory", "virtual cfo", "cfo report", "strategic advice",
        "dupont", "cash runway", "burn rate", "tax advisory", "financial advice",
    )
    if any(k in msg for k in advisory_keywords):
        return True
    if ("cash flow" in msg or "expense" in msg or "revenue" in msg) and any(
        w in msg for w in ("trend", "analyze", "analysis", "diagnostic")
    ):
        return True
    return False







# R4.8: sale-side intents whose deterministic fast path gates on a CUSTOMER

# ledger.  R4.12 extends it to the money-IN settlement intents: a receipt /

# cash sale settles a CUSTOMER's obligation, so its party gate must search

# the CUSTOMER registry (every other intent keeps the supplier gate).

# Production (session 3ea794a0): "I received 60000 from FDS Labs Pvt" hit

# the supplier gate while FDS Labs was a customer with open Invoice 5.

_CUSTOMER_PARTY_INTENTS = {

    "create_invoice",

    "record_credit_sale",

    "create_quotation",

    "record_receipt",

    "record_cash_sale",

    "create_credit_note",   # a customer return gates on the CUSTOMER

    "customer_balance",

    "generate_customer_ledger",

}





# R4.11: the party gate ONLY fires inside a transaction-recording intent.

# The keyword fallback's "unknown" and read-only report intents must never

# ask party questions — there is no recording workflow behind them to

# resolve a ledger for.  This is exactly how the degraded run of

# "I received 60000 from FDS Labs Pvt" (intent=unknown after the LLM

# proposal was contract-rejected) produced "create a new supplier ledger?"

# instead of falling through to the model path that had already read the

# party's receivables.

_PARTY_GATE_INTENTS = _FAST_PATH_INTENTS | {

    "create_quotation",

    "convert_quotation",

    "create_credit_note",

    "create_purchase_return",

    "record_expense_payment",

    "record_cash_purchase",

    "record_purchase",

    "record_sale",

    "register_fixed_asset",

    "dispose_fixed_asset",

    "record_asset_depreciation",

}





# ---------------------------------------------------------------------------

# SERVERLESS PROVIDER BUDGET (host FUNCTION_INVOCATION_TIMEOUT limit)

# ---------------------------------------------------------------------------

# A provider round-trip retries internally (Qwen: 3 attempts, each bounded by

# qwen_timeout_seconds) and then falls back to the next model / Gemini.  With

# the original 120s timeout and a 4-model chain a single stalled

# planning/execution call could therefore consume 300s+ — past the host's

# function limit.  The platform then killed the function mid-run: the session

# stayed EXECUTING forever, no tool call was ever recorded, and the user saw a

# bare timeout error with no way forward.  Every provider round-trip is now

# bounded by an explicit wall-clock budget, so on expiry the run degrades to

# an honest, resumable response instead of being killed.

_LLM_PLANNING_BUDGET_SECONDS = 75.0

_LLM_EXECUTION_BUDGET_SECONDS = 120.0





async def _bounded_provider_call(coro, *, budget: float, stage: str):

    """Await a provider call under a hard wall-clock budget.



    Returns ``(result, None)`` on success or ``(None, reason)`` when the

    budget expired OR the provider failed outright.  From the caller's point of

    view both are the same situation — the model is unavailable — so the run

    degrades to an honest, resumable response and NOTHING is written.  The

    failure is logged with its detail so a real wiring bug stays visible.

    """

    try:

        return await asyncio.wait_for(coro, timeout=budget), None

    except asyncio.TimeoutError:

        return None, (

            f"The AI provider stopped responding ({stage} took longer than "

            f"{int(budget)}s)."

        )

    except Exception as exc:  # noqa: BLE001 — a provider error is data here

        if _is_rate_limited_error(exc):

            # BUSY, not broken — keep the cause so the run can report it

            # honestly instead of blaming a timeout (see

            # _provider_down_summary).

            log.warning(

                "agent.provider_rate_limited", stage=stage, detail=str(exc)[:300]

            )

            return None, "rate_limited"

        log.warning(

            "agent.provider_failed", stage=stage, detail=str(exc)[:300]

        )

        return None, f"The AI provider could not be reached ({stage})."





def _is_rate_limited_error(exc: Exception) -> bool:

    """True when a provider exception means RATE LIMITED (throttled).



    Thin wrapper over the orchestrator's classifier so the agent, the

    orchestrator and the transports all agree on what "too many requests"

    looks like (HTTP 429, quota bodies, ``ProviderRateLimited``).

    """

    from app.ai_orchestrator import _is_rate_limited



    return _is_rate_limited(exc)





async def _party_resolution_question(

    *,

    organization_id: uuid.UUID,

    execution_plan,

) -> Optional[Dict[str, Any]]:

    """Party resolution for the deterministic fast path.



    * EXACT party match            -> None (proceed to the tool call).

    * SIMILAR matches (no exact)   -> a "Party check" question listing the

      candidates (pick one, or create a new party ledger).

    * NOTHING found                -> a confirmation question before a new

      party ledger is created (never silently invented).

    A confirmed creation is marked via the ``supplier_create_confirmed`` /

    ``customer_create_confirmed`` entity and never asked twice.



    R4.8: the gate is INTENT-aware — sale-side intents (create_invoice,

    record_credit_sale, create_quotation) gate on the CUSTOMER, everything

    else keeps the original supplier gate.  This keeps the answered-invoice

    flow on the deterministic fast path when the named customer does not

    exist yet, instead of falling to a 70-80s LLM planning round.

    """

    entities = execution_plan.extracted_entities or {}

    _READ_ONLY_LOOKUPS_GATE = {
        "supplier_balance", "customer_balance",
        "generate_supplier_ledger", "generate_customer_ledger",
        "generate_general_ledger", "generate_trial_balance",
        "generate_balance_sheet", "generate_profit_loss",
        "generate_cash_flow", "project_profitability",
        "list_expenses", "list_bank_accounts", "list_customers",
        "list_suppliers", "list_employees", "get_chart_of_accounts",
        "get_inventory_status",
        # Advisory & Strategic Financial Analysis (Recommendation 1)
        "financial_advisory", "financial_analysis", "health_check",
        "cash_flow_analysis", "expense_analysis", "tax_advisory",
    }
    _CREDIT_OR_PARTY_REQUIRED_INTENTS = {
        "record_credit_sale", "record_credit_purchase",
        "record_invoice", "create_invoice", "record_bill", "create_bill",
        "record_customer_receipt", "record_supplier_payment",
        "pay_supplier", "receive_customer_payment",
        "create_quotation", "record_quotation",
        "record_sales_return", "record_purchase_return",
        "create_purchase_order", "create_sales_order",
    }
    _impact_map = getattr(execution_plan, "impact_map", None) or {}
    _pm_raw = str(
        entities.get("payment_method")
        or entities.get("payment_type")
        or entities.get("settlement_position")
        or ""
    ).strip().upper()
    _intent_str = str(execution_plan.intent or "")
    _is_cash_no_party_ledger = (
        _intent_str in ("record_cash_purchase", "record_cash_sale")
        or _impact_map.get("party_ledger") is False
        or (
            _pm_raw == "CASH"
            and _intent_str not in _CREDIT_OR_PARTY_REQUIRED_INTENTS
            and "ledger" not in _intent_str
            and "credit" not in _intent_str
            and "payment" not in _intent_str
            and "receipt" not in _intent_str
            and "quotation" not in _intent_str
            and "return" not in _intent_str
        )
    )
    if (
        execution_plan.intent not in _PARTY_GATE_INTENTS
        or execution_plan.intent in ("record_expense", "record_bank_transfer")
        or execution_plan.intent in _READ_ONLY_LOOKUPS_GATE
        or _is_cash_no_party_ledger
    ):

        # No recording workflow (unknown/report intent), or cash-settled transaction without a party ledger:

        # do not ask to create a supplier/customer party ledger.

        return None

    kind = (

        "customer"

        if execution_plan.intent in _CUSTOMER_PARTY_INTENTS

        else "supplier"

    )

    name = (entities.get(f"{kind}_name") or "").strip()

    if not name:

        return None  # the planner asks for the party in its own round

    if entities.get(f"{kind}_create_confirmed"):

        return None  # user already approved creating this party



    from app.services import customer_service, supplier_service



    service = customer_service if kind == "customer" else supplier_service

    rows = await service.search(

        organization_id, query=name, limit=10

    ) or []

    exact = next(

        (

            r for r in rows

            if (r.get("name") or "").strip().lower() == name.lower()

        ),

        None,

    )

    if exact:

        return None  # exact party exists - proceed

    if getattr(settings, "llm_party_disambiguation_enabled", False):
        try:
            from app.party_disambiguation import disambiguate_party_role
            _dir = "OUT" if kind == "supplier" else "IN"
            _role_res = await disambiguate_party_role(
                party_name=name,
                money_direction=_dir,
                open_receivables=rows if kind == "customer" else [],
                open_payables=rows if kind == "supplier" else [],
                employees=[],
                org_officers=[],
                timeout=getattr(settings, "llm_party_disambiguation_timeout", 8.0),
            )
            if _role_res.matched_party_id or (
                _role_res.confidence >= 0.70
                and not _role_res.is_ambiguous
                and not _role_res.requires_clarification
            ):
                return None
            if _role_res.requires_clarification and _role_res.clarification_question:
                return {
                    "question": _role_res.clarification_question,
                    "options": _role_res.suggested_options or [f"Create new party '{name}'"],
                    "required_fields": [f"{kind}_name"],
                }
        except Exception as _exc:  # noqa: BLE001
            log.warning("agent.party_disambiguation_failed", error=str(_exc)[:200])

    similar = [

        (r.get("name") or "").strip()

        for r in rows

        if (r.get("name") or "").strip()

    ]

    role_title = "Customer" if kind == "customer" else "Supplier"
    control_head = "Receivable sub-ledger under Accounts Receivable" if kind == "customer" else "Payable sub-ledger under Accounts Payable"

    if similar:

        return {

            "question": (

                f"Party check: I found similar {kind}s for '{name}'. "

                "Which one is the real party for this transaction? "

                f"(Or create '{name}' as a new {role_title} with its own {control_head}.)"

            ),

            "options": [*similar[:4], f"Create new party '{name}'"],

            "required_fields": [f"{kind}_name"],

        }

    return {

        "question": (

            f"Party check: no {kind} named '{name}' exists yet in {role_title}s. "

            f"Create '{name}' as a new {role_title} (with a dedicated {control_head})?"

        ),

        "options": [f"Yes - create '{name}'"],

        "required_fields": [f"{kind}_create_confirmed"],

    }


def _should_suppress_model_question(
    user_message: str,
    execution_plan: Any,
    llm_text: str,
    tool_results: Sequence[Any],
) -> bool:
    """Suppress polite trailing follow-up questions ONLY for completed informational/analytical answers.

    Write/transactional intents (record_cash_purchase, create_*, etc.) that executed 0 mutations
    and asked a clarifying question must keep ``model_question`` so the clarification UI renders.
    """
    _intent_str = str(getattr(execution_plan, "intent", "") or "")
    _is_write_intent = _intent_str.startswith((
        "record_", "create_", "register_", "post_", "pay_", "receive_", "issue_",
        "add_", "update_", "delete_", "void_", "reverse_",
    ))
    _is_analytical = (
        not _is_write_intent
        and (
            _intent_str in (
                "generate_general_ledger", "get_general_ledger", "get_trial_balance",
                "get_profit_loss", "get_balance_sheet", "get_cash_flow", "generate_report",
                "get_customer_ledger", "get_supplier_ledger", "get_health", "calculate_health",
                "list_loans", "get_loan_schedule", "get_inventory_status",
                "get_account_balances", "list_accounts", "get_bank_accounts", "get_cash_accounts",
            )
            or "ledger" in _intent_str
            or "entries" in _intent_str
            or "balance" in _intent_str
            or "bank" in _intent_str
            or "report" in _intent_str
        )
    )
    _is_info_query = _is_read_only_inquiry(user_message, _intent_str)
    _has_informational_body = _is_info_query and (
        len(llm_text or "") > 150
        or "|" in (llm_text or "")
        or any(getattr(tr, "success", False) for tr in tool_results)
    )
    return bool(
        (_is_analytical or _has_informational_body)
        and (
            any(getattr(tr, "success", False) for tr in tool_results)
            or not getattr(execution_plan, "missing_fields", None)
        )
    )


def _provider_stall_summary(reason: Optional[str]) -> str:

    """User-facing wording for a bounded provider stall (a call that returned

    nothing).  A RATE LIMIT is reported as such — the generic timeout wording

    would send the user hunting for a problem that does not exist.

    """

    if (reason or "").strip().lower() == "rate_limited":

        return _provider_down_summary("rate_limited")

    return (

        f"{reason} Nothing was recorded yet. Please send your request again — "

        "everything you have already told me is kept in this conversation."

    )





def _transport_failure_summary() -> str:

    """Honest wording for a run killed by a DROPPED CONNECTION.



    Production 2026-10-14 (session 7fdd9860): postgrest 2.x pools one HTTP/2

    connection process-wide; Supabase's gateway killed stream 17 mid-request

    and the raw ``httpx.RemoteProtocolError`` escaped to the catch-all as the

    generic "Something went wrong" card.  A dropped connection is an

    infrastructure event, not an application bug — say exactly that, and

    (like every other closed-without-recording branch) tell the user their

    conversation answers are kept.

    """

    return (

        "The connection to the service was interrupted mid-request, so "

        "nothing was recorded. Please send your request again — everything "

        "you have already told me is kept in this conversation."

    )





def _provider_down_summary(failure_reason: Optional[str]) -> str:

    """Honest wording for a run closed WITHOUT recording anything.



    Two different failures reach this card and must not be conflated:



    * ``empty_answer`` — the provider DID answer, but its hidden reasoning

      consumed the whole output cap and no usable content arrived

      (``finish_reason=length``, 0 content chars; see

      docs/EMPTY_ANSWER_ROOT_CAUSE.md).  Saying "did not answer in time"

      there is factually wrong and misdirected the user (production

      2026-09-30);

    * anything else (timeout, provider outage, budget) — the classic

      "did not answer in time" wording stays correct.

    """

    reason = (failure_reason or "").strip().lower()

    if reason == "empty_answer":

        return (

            "The AI produced no usable answer for this request (an empty "

            "response, not a slow one), so nothing was recorded. Please "

            "send your request again — everything you have already told "

            "me is kept in this conversation."

        )

    if reason == "rate_limited":

        # BUSY, not broken: every provider that answered said "too many

        # requests".  The timeout wording would send the user hunting for a

        # problem that does not exist, and inviting them to resend only works

        # once the cap clears — say that explicitly.

        return (

            "The AI provider is rate limited right now (too many requests), "

            "so nothing was recorded. Please wait a moment and send your "

            "request again — everything you have already told me is kept in "

            "this conversation."

        )

    return (

        "The AI provider did not answer in time. Nothing was recorded "

        "yet. Please send your request again — everything you have "

        "already told me is kept in this conversation."

    )





async def _confirmed_create_args(

    classification: Any,

    organization_id: uuid.UUID,

    *,

    entities: Optional[Dict[str, Any]] = None,

    name: Optional[str] = None,

) -> Dict[str, Any]:

    """Arguments for the user-confirmed create_account round.



    Parent resolution order (segregation of statement heads):

      1. the classification's validated proposal parent (the LLM decision

         layer picked it from the chart's HEADINGS at proposal time);

      2. ``entities["create_parent_name"]`` - extracted from the

         confirmation question's "under '<head>'" clause by the planner

         merge (type-checked against the nature's shape);

      3. the chart's PPE heading for ASSET creations (legacy fallback).

    A parent is never invented: step 3 only fires for ASSET with a real

    heading; otherwise the account is created top-level.

    """

    from app.account_resolution import (

        account_exists,

        account_shape,

        heading_account_id,

        is_category_parent,

    )



    ents = entities or {}

    nature = getattr(classification, "transaction_nature", None) or "OPERATING_EXPENSE"

    shape = account_shape(nature)

    args: Dict[str, Any] = {

        "name": str(

            name

            or ents.get("create_account")

            or getattr(classification, "proposed_account_name", None)

            or ""

        ).strip(),

        "code": getattr(classification, "proposed_account_code", None) or shape[2],

        "account_type": shape[0],

        "normal_balance": shape[1],

        "description": "Created via the account-creation confirmation loop.",

    }

    parent_id = getattr(classification, "proposed_parent_id", None)

    if not parent_id:

        parent_name = str(

            getattr(classification, "proposed_parent_name", None)

            or ents.get("create_parent_name")

            or ""

        ).strip()

        if parent_name:

            try:

                prow = await account_exists(organization_id, parent_name)

            except Exception:  # noqa: BLE001 - parent lookup is best-effort

                prow = None

            # SECTION invariant (not just the type): "Accounts Receivable" is

            # an ASSET, so a type-only check parented a new "Vehicles" ledger

            # under it — a category ledger never hangs in a receivable,

            # current-asset, tax or contra section.

            if is_category_parent(prow, nature=nature):

                parent_id = str((prow or {}).get("id") or "") or None

    if parent_id:

        args["parent_account_id"] = parent_id

    elif shape[0] == "ASSET":

        # Category-level granularity (legacy): an ASSET category hangs under

        # the chart's PPE heading when one exists - "Furniture & Fixtures"

        # appears UNDER Property, Plant & Equipment on the balance sheet

        # (never an invented parent: None stays top-level).

        try:

            heading = await heading_account_id(organization_id, nature=shape[0])

        except Exception:  # noqa: BLE001

            heading = None

        if heading:

            args["parent_account_id"] = heading

    return args





def _expense_fast_path_call(

    entities: Dict[str, Any],

    classification,

) -> Optional[List[ToolCall]]:

    """R3.5 generic-expense fast path — build the ``create_expense`` call

    WITHOUT any LLM round-trip, or None whenever anything is unresolved

    (the model path then handles it exactly as before).



    Refusal rules (never guess):

    * the purpose must be KNOWN and UNAMBIGUOUSLY an ordinary expense —

      repairs/software/durable answers (capitalization ladder), equipment

      purchases and resale-goods intents are never fast-pathed;

    * the settlement must be confirmed (paid cash / bank) — credit and

      prepaid go through their own paths;

    * amount + underlying event date must both be present.

    """

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    purpose = entities.get("transaction_purpose")

    if amount is None or not txn_date or not purpose:

        return None

    opt = purpose_option(str(purpose))

    if opt is None or opt.capital_class != "EXPENSE":

        # Ambiguous / capitalization / inventory purposes complete the

        # question ladder first — never executed here.

        return None

    if entities.get("transaction_nature") not in (None, "OPERATING_EXPENSE"):

        return None

    payment = str(entities.get("payment_method") or "").upper()

    if payment not in ("CASH", "BANK_TRANSFER"):

        return None

    if str(entities.get("settlement_position") or "").upper() == "SETTLE_EXISTING_PAYABLE":

        # CA treatment 3 — the settlement of an expense ALREADY recorded

        # as payable is NOT a new expense: never fast-path create_expense

        # for it.  The reasoning path locates the outstanding payable

        # (same category), confirms it with the user, then settles it

        # (Dr trade payables / Cr cash-bank).

        return None

    payee = str(entities.get("payee_name") or entities.get("supplier_name") or entities.get("party") or "").strip()

    params: Dict[str, Any] = {

        "expense_date": str(txn_date),

        "payee_name": payee,

        "description": str(

            entities.get("description") or purpose_label(str(purpose))

        ),

        "subtotal": float(amount),

        "total": float(amount),

        "payment_mode": payment,

    }

    account_id = entities.get("account_id")

    if not account_id:

        account_hint = (

            getattr(classification, "account_hint_id", None)

            if classification is not None

            else None

        )

        account_id = account_hint

    if account_id:

        # The journal debits THIS expense account (Dr expense, Cr cash/bank).

        params["account_id"] = str(account_id)

    return [ToolCall(tool_name="create_expense", arguments=params)]





def _settlement_fast_gate(

    entities: Dict[str, Any],

) -> Optional[tuple]:

    """Shared R4.5 gate for receipt/payment fast paths: amount + date +

    an EXPLICIT settlement channel (cash/bank — the ledger depends on it)

    + a resolved business operation.  Anything unresolved => None (the

    ladder/model path asks instead of guessing)."""

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    if amount is None or not txn_date:

        return None

    payment = str(entities.get("payment_method") or "").upper()

    if payment not in ("CASH", "BANK_TRANSFER"):

        return None

    nature = str(entities.get("transaction_nature") or "").upper()

    if nature not in ("ALLOCATION", "ADVANCE", "LOAN_OR_SETTLEMENT"):

        return None

    return amount, txn_date, payment, nature





async def _settlement_party(

    organization_id: uuid.UUID,

    *,

    kind: str,

    name: str,

    confirmed: bool,

):

    """R4.5 party gate for the settlement fast paths — EXACT match wins;

    a new party ledger is created ONLY on explicit confirmation (never

    silently invented).  Returns (party_row | None)."""

    from app.services import customer_service, supplier_service



    service = customer_service if kind == "customer" else supplier_service

    rows = await service.search(organization_id, query=str(name), limit=5) or []

    party = next(

        (

            r for r in rows

            if (r.get("name") or "").strip().lower() == str(name).strip().lower()

        ),

        None,

    )

    if party is not None:

        return party

    if not confirmed:

        return None

    if kind == "customer":

        return await customer_service.create(organization_id, name=str(name))

    return await supplier_service.create(organization_id, name=str(name))





async def _receipt_fast_path_call(

    organization_id: uuid.UUID,

    entities: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """R4.5 receipt fast path — build ``record_customer_receipt`` WITHOUT

    an LLM round-trip once the ladder is fully answered."""

    gate = _settlement_fast_gate(entities)

    if not gate:

        return None

    amount, txn_date, payment, nature = gate

    customer_name = (entities.get("customer_name") or "").strip()

    if not customer_name:

        return None

    customer = await _settlement_party(

        organization_id,

        kind="customer",

        name=customer_name,

        confirmed=bool(entities.get("customer_create_confirmed")),

    )

    if customer is None:

        return None  # the party gate question handles this

    params: Dict[str, Any] = {

        "customer_id": str(customer["id"]),

        "amount": float(amount),

        "receipt_date": str(txn_date),

        "payment_method": payment,

        "transaction_nature": nature,

    }

    if entities.get("invoice_id"):
        params["invoice_id"] = str(entities["invoice_id"])

    reference = entities.get("item_description") or entities.get("description")

    if reference:

        params["reference"] = str(reference)

    return [ToolCall(tool_name="record_customer_receipt", arguments=params)]





async def _payment_fast_path_call(

    organization_id: uuid.UUID,

    entities: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """R4.5 supplier-payment fast path — mirrors the receipt path."""

    gate = _settlement_fast_gate(entities)

    if not gate:

        return None

    amount, txn_date, payment, nature = gate

    supplier_name = (entities.get("supplier_name") or "").strip()

    if not supplier_name:

        return None

    supplier = await _settlement_party(

        organization_id,

        kind="supplier",

        name=supplier_name,

        confirmed=bool(entities.get("supplier_create_confirmed")),

    )

    if supplier is None:

        return None

    params: Dict[str, Any] = {

        "supplier_id": str(supplier["id"]),

        "amount": float(amount),

        "payment_date": str(txn_date),

        "payment_method": payment,

        "transaction_nature": nature,

    }

    if entities.get("bill_id"):
        params["bill_id"] = str(entities["bill_id"])

    reference = entities.get("item_description") or entities.get("description")

    if reference:

        params["reference"] = str(reference)

    return [ToolCall(tool_name="record_supplier_payment", arguments=params)]





# -----------------------------------------------------------------------

# CA TREATMENT 3 — SETTLEMENT of an expense already recorded as payable.

# Deterministic checklist (no LLM): find the unpaid payable, confirm it

# with the user, allocate the payment to THAT bill (Dr trade payables /

# Cr cash-bank).  Never a second expense.

# -----------------------------------------------------------------------



async def _unpaid_payables(

    organization_id: uuid.UUID, keyword: str

) -> List[Dict[str, Any]]:

    """Every purchase bill with a remaining outstanding balance; keyword

    matches (category vocabulary) rank first, then any unpaid bill."""

    rows = await fetch_many(

        "purchase_bills",

        filters={"organization_id": str(organization_id)},

        select="id,bill_number,supplier_id,bill_date,due_date,total,amount_paid,status,notes",

        limit=50,

    )

    open_rows = [

        r for r in (rows or [])

        if str(r.get("status") or "").upper() not in ("PAID", "CANCELLED", "VOIDED")

        and float(r.get("total") or 0) - float(r.get("amount_paid") or 0) > 0.005

    ]

    if keyword:

        kw = str(keyword).lower()

        matched = [

            r for r in open_rows

            if kw in " ".join(

                str(r.get(k) or "")

                for k in ("notes", "bill_number", "supplier_invoice_ref")

            ).lower()

        ]

        return matched or open_rows

    return open_rows





def _payable_label(bill: Dict[str, Any]) -> str:

    outstanding = float(bill.get("total") or 0) - float(bill.get("amount_paid") or 0)

    return (

        f"{bill.get('bill_number') or 'bill'} — "

        f"{bill.get('notes') or 'unpaid payable'} "

        f"outstanding {outstanding:,.0f} "

        f"(due {bill.get('due_date') or bill.get('bill_date')})"

    )





async def _settlement_check_question(

    organization_id: uuid.UUID, execution_plan

) -> Optional[Dict[str, Any]]:

    """The 'Settlement check' gate: before ANY settlement payment is

    recorded, the located payable is CONFIRMED with the user (never

    silently settled) — or the request falls back to a new expense when

    the books hold no unpaid payable at all."""

    entities = execution_plan.extracted_entities or {}

    if execution_plan.intent != "record_expense":

        return None

    if str(entities.get("settlement_position") or "").upper() != "SETTLE_EXISTING_PAYABLE":

        return None

    if entities.get("settle_confirmed"):

        return None

    if entities.get("amount") is None or not entities.get("transaction_date"):

        return None  # amount/date round lands first

    purpose = str(entities.get("transaction_purpose") or "")

    label = purpose_label(purpose) if purpose else ""

    bills = await _unpaid_payables(organization_id, label)

    if not bills:

        return {

            "question": (

                "Settlement fallback: I could not find any unpaid payable in "

                f"your books, so this {float(entities.get('amount')):,.0f} "

                "cannot be a settlement. Record it as a new expense instead — how?"

            ),

            "options": [

                "Paid now — cash (new expense)",

                "Paid now — bank (new expense)",

                "Record as a new payable — pay later",

            ],

            "required_fields": ["settlement_fallback"],

        }

    if len(bills) == 1:

        return {

            "question": (

                "Settlement check: I found 1 unpaid payable — "

                f"{_payable_label(bills[0])}. Settle this one instead of "

                "recording a new expense?"

            ),

            "options": [

                "Yes — settle it",

                "No — record it as a new expense instead",

            ],

            "required_fields": ["settlement_check"],

        }

    opts = [_payable_label(b) for b in bills[:4]]

    opts.append("None of these — record as a new expense instead")

    return {

        "question": (

            f"Settlement check: I found {len(bills)} unpaid payables. "

            "Which one does this payment settle?"

        ),

        "options": opts,

        "required_fields": ["settlement_check"],

    }





async def _settlement_payment_call(

    organization_id: uuid.UUID, entities: Dict[str, Any]

) -> Optional[List[ToolCall]]:

    """Build the SETTLEMENT payment: allocate to the confirmed payable

    (Dr trade payables / Cr cash-bank) — never a new expense."""

    if str(entities.get("settlement_position") or "").upper() != "SETTLE_EXISTING_PAYABLE":

        return None

    if not entities.get("settle_confirmed"):

        return None

    payment = str(entities.get("payment_method") or "").upper()

    if payment not in ("CASH", "BANK_TRANSFER"):

        return None

    txn_date = entities.get("transaction_date")

    if not txn_date:

        return None

    purpose = str(entities.get("transaction_purpose") or "")

    bills = await _unpaid_payables(

        organization_id, purpose_label(purpose) if purpose else ""

    )

    if not bills:

        return None

    pick = (entities.get("settle_pick") or "").strip().lower()

    target = None

    if pick:

        for bill in bills:

            if pick in _payable_label(bill).lower():

                target = bill

                break

    elif len(bills) == 1:

        target = bills[0]

    if target is None or not target.get("supplier_id"):

        return None

    outstanding = float(target.get("total") or 0) - float(target.get("amount_paid") or 0)

    return [ToolCall(

        tool_name="record_expense_payment",

        arguments={

            "supplier_id": str(target["supplier_id"]),

            "amount": outstanding,

            "payment_date": str(txn_date),

            "payment_method": payment,

            "transaction_nature": "ALLOCATION",

            "bill_id": str(target["id"]),

            "reference": f"Settlement of {target.get('bill_number') or 'payable'}",

        },

    )]





def _cash_sale_fast_path_call(

    entities: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """R4.5 cash-sale fast path — the trusted ``record_cash_sale`` tool

    resolves the Cash and Revenue accounts itself; the ladder must have

    resolved amount + date + a goods/service nature (other income needs

    a revenue-account decision, so it stays on the model path)."""

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date") or date.today().isoformat()

    if amount is None:

        return None

    nature = str(entities.get("transaction_nature") or "").upper()

    if nature not in ("GOODS", "SERVICE", "INVENTORY") and not (
        nature == "OTHER_INCOME" and entities.get("revenue_account_id")
    ):

        return None

    params: Dict[str, Any] = {

        "amount": float(amount),

        "transaction_date": str(txn_date),

        "description": str(

            entities.get("item_description") or entities.get("description")

            or "Cash sale"

        ),

    }

    # A revenue account the user has REVIEWED and approved (dedicated stream

    # ledger, or an existing account they named).  Passed straight through so the

    # tool credits exactly that ledger instead of choosing one.

    reviewed_account = entities.get("revenue_account_id")

    if reviewed_account:

        params["revenue_account_id"] = str(reviewed_account)

    # PERPETUAL INVENTORY (audit fix): the fast path historically passed NO

    # items, so a GOODS cash sale posted revenue with the Cost-of-Sales

    # trigger unreachable (prepare_cogs only values lines).  Build the line

    # from the SAME entities the invoice fast path uses — parsed lines when

    # they reconcile with the stated total, else the single-line form

    # (quantity × derived unit price = the amount the user actually said).

    parsed_lines = entities.get("line_items")

    items = None

    if parsed_lines:

        try:

            built = [

                {

                    "description": str(l.get("description") or "").strip(),

                    "quantity": float(l.get("quantity")),

                    "unit_price": float(l.get("unit_price")),

                }

                for l in parsed_lines

            ]

            derived = round(sum(i["quantity"] * i["unit_price"] for i in built), 2)

            if built and abs(derived - float(amount)) <= 0.01:

                items = built

        except (TypeError, ValueError):

            items = None

    if items is None:

        raw_qty = entities.get("quantity")

        try:

            quantity = float(raw_qty) if raw_qty is not None else 1.0

        except (TypeError, ValueError):

            quantity = 1.0

        if quantity <= 0:

            quantity = 1.0

        items = [{

            "description": str(

                entities.get("item_description")

                or entities.get("description")

                or ("Goods" if nature in ("GOODS", "INVENTORY") else "Service")

            ),

            "quantity": quantity,

            "unit_price": round(float(amount) / quantity, 2),

        }]

    params["items"] = items

    return [ToolCall(tool_name="record_cash_sale", arguments=params)]





def _cash_purchase_fast_path_call(

    entities: Dict[str, Any],

    classification: Optional[Any] = None,

) -> Optional[List[ToolCall]]:

    """Cash purchase fast path — direct cash settlement journal.

    Builds the record_cash_purchase tool call when amount is resolved.

    """

    amount = entities.get("amount")

    if amount is None or float(amount or 0) <= 0:

        return None

    txn_date = entities.get("transaction_date") or date.today().isoformat()

    nature = (

        str(entities.get("transaction_nature") or (getattr(classification, "transaction_nature", None) if classification else "") or "").upper()

        or "INVENTORY"

    )



    item_desc = (

        entities.get("item_description")

        or entities.get("description")

        or "Cash purchase"

    )

    supplier = (

        entities.get("supplier_name")

        or entities.get("payee_name")

        or entities.get("party")

    )

    _pm_val = str(entities.get("payment_method") or "CASH").strip().upper()
    _label_prefix = "Bank purchase" if _pm_val in ("BANK", "BANK_TRANSFER", "CHEQUE", "CARD") else "Cash purchase"
    desc = f"{_label_prefix}: {item_desc}" if item_desc else _label_prefix

    if supplier:

        desc = f"{desc} from {supplier}"



    params: Dict[str, Any] = {

        "amount": float(amount),

        "transaction_date": str(txn_date),

        "description": desc,

        "transaction_nature": nature,

        "payment_method": _pm_val,

    }

    if entities.get("bank_name"):

        params["bank_name"] = str(entities["bank_name"]).strip()

    if entities.get("bank_account_id"):

        params["bank_account_id"] = str(entities["bank_account_id"])

    if entities.get("wht_rate_percent") is not None:

        params["wht_rate_percent"] = float(entities["wht_rate_percent"])

    if entities.get("wht_amount") is not None:

        params["wht_amount"] = float(entities["wht_amount"])

    if supplier:

        params["supplier_name"] = str(supplier).strip()

    if entities.get("item_description"):

        params["item_description"] = str(entities["item_description"]).strip()



    raw_qty = entities.get("quantity") or entities.get("item_quantity")

    if raw_qty is not None:

        try:

            qty = float(raw_qty)

            if qty > 0:

                params["quantity"] = qty

        except (TypeError, ValueError):

            pass



    if entities.get("account_id"):

        params["account_id"] = str(entities["account_id"])

    if entities.get("cash_account_id"):

        params["cash_account_id"] = str(entities["cash_account_id"])



    return [ToolCall(tool_name="record_cash_purchase", arguments=params)]





def _fixed_asset_fast_path_call(

    entities: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """R5 fixed-asset acquisition fast path — build ``register_fixed_asset``

    WITHOUT any LLM round-trip, or None when anything is unresolved (the model

    path then handles it exactly as before).



    ``fixed_asset_service.register_asset`` resolves the asset account, the

    depreciation accounts and the cash/bank account itself, so the only values

    Python must hold are the ones ONLY the user can supply: the asset name, its

    cost, the transaction date and the payment treatment.  Never guessed:



    * the nature must be a CONFIRMED ``FIXED_ASSET`` — an inferred one completes

      the question ladder first (capitalising is the user's decision);

    * the payment treatment must be STATED — cash/bank settles immediately,

      CREDIT posts a payable and REQUIRES the named supplier (the service

      refuses without one), so a missing treatment is never defaulted to cash;

    * name + cost + date must all be present.



    Production 2026-10-02 (sessions 5939bf30 / f3609d50 / 0debc91f): "We Buy a

    Plant for 6,700,000 on cash, yesterday" carried EVERYTHING the tool needs,

    yet the model planned ``search_account, search_account, search_account,

    get_chart_of_accounts`` in both the plan round and the lookup-continuation

    round — no mutation was ever proposed, so the completeness gate parked the

    run on "Please answer: the remaining details" when NOTHING was missing.

    """

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    name = str(

        entities.get("asset_name") or entities.get("item_description") or ""

    ).strip()

    if amount is None or not txn_date or not name:

        return None

    if str(entities.get("transaction_nature") or "").upper() != "FIXED_ASSET":

        return None



    treatment = str(entities.get("payment_method") or "").upper()

    if treatment in ("CREDIT", "ON_CREDIT", "CREDIT_PURCHASE"):

        supplier_name = str(entities.get("supplier_name") or "").strip()

        if not supplier_name:

            # A credit acquisition needs the party — the model path asks.

            return None

        payment_out = "CREDIT"

    elif treatment in ("CASH", "BANK", "BANK_TRANSFER"):

        payment_out = "CASH" if treatment == "CASH" else "BANK"

    else:

        return None



    params: Dict[str, Any] = {

        "name": name,

        "purchase_cost": float(amount),

        "transaction_date": str(txn_date),

        "payment_method": payment_out,

    }

    # The depreciation answers the user already gave ride along; their absence

    # never blocks the acquisition (register_asset defaults them).

    for key, cast in (

        ("useful_life_years", int),

        ("salvage_value", float),

    ):

        value = entities.get(key)

        if value in (None, "", [], {}):

            continue

        try:

            params[key] = cast(float(value))

        except (TypeError, ValueError):

            continue

    method = str(entities.get("depreciation_method") or "").strip()

    if method:

        params["depreciation_method"] = method

    description = str(entities.get("description") or "").strip()

    if description:

        params["description"] = description

    if payment_out == "CREDIT":

        params["supplier_name"] = str(entities.get("supplier_name") or "").strip()

    return [ToolCall(tool_name="register_fixed_asset", arguments=params)]





def _transfer_fast_path_call(

    entities: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """R4.5 bank-transfer fast path — both bank NAMES must be resolved

    (the trusted tool resolves names to ids and refuses unknown banks;

    accounts are never invented)."""

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    source = (entities.get("source_bank_name") or "").strip()

    destination = (entities.get("destination_bank_name") or "").strip()

    if amount is None or not txn_date or not source or not destination:

        return None

    params: Dict[str, Any] = {

        "source_bank_account_id": source,

        "destination_bank_account_id": destination,

        "amount": float(amount),

        "transfer_date": str(txn_date),

    }

    return [ToolCall(tool_name="record_bank_transfer", arguments=params)]





def _loan_tool_call_from_entities(entities: Dict[str, Any]) -> Optional[ToolCall]:
    """Build ``record_loan`` deterministically once required contract fields are resolved."""
    direction = str(
        entities.get("loan_direction") or entities.get("direction") or ""
    ).strip().upper()
    if direction not in ("BORROWED", "GIVEN"):
        return None
    counterparty = str(
        entities.get("counterparty")
        or entities.get("supplier_name")
        or entities.get("customer_name")
        or ""
    ).strip()
    if not counterparty:
        return None
    try:
        principal = float(
            entities.get("principal")
            or entities.get("amount")
            or entities.get("total")
            or 0.0
        )
    except (TypeError, ValueError):
        principal = 0.0
    if principal <= 0:
        return None
    first_pmt = str(entities.get("first_payment_date") or "").strip()
    if not first_pmt:
        return None
    try:
        tenure = int(float(str(entities.get("tenure_months") or 0)))
    except (TypeError, ValueError):
        tenure = 0
    if tenure < 1:
        return None
    loan_date = str(
        entities.get("loan_date")
        or entities.get("transaction_date")
        or entities.get("date")
        or date.today().isoformat()
    )[:10]
    freq = str(entities.get("frequency") or "MONTHLY").strip().upper()
    purpose = str(entities.get("purpose") or "").strip()
    narration = str(entities.get("narration") or "").strip()
    if not narration:
        dir_lbl = "From" if direction == "BORROWED" else "To"
        narration = (
            f"Loan {dir_lbl} {counterparty} - {purpose} ({loan_date[:7]})"
            if purpose
            else f"Loan - {counterparty} ({loan_date})"
        )
    loan_args: Dict[str, Any] = {
        "direction": direction,
        "narration": narration,
        "counterparty": counterparty,
        "principal": principal,
        "loan_date": loan_date,
        "first_payment_date": first_pmt,
        "tenure_months": tenure,
        "frequency": freq,
        "interest_rate": float(entities.get("interest_rate") or 0.0),
        "interest_method": str(entities.get("interest_method") or "REDUCING").strip().upper(),
    }
    if purpose:
        loan_args["purpose"] = purpose
    if entities.get("grace_months"):
        loan_args["grace_months"] = int(entities["grace_months"])
    if entities.get("balloon_amount"):
        loan_args["balloon_amount"] = float(entities["balloon_amount"])
    return ToolCall(tool_name="record_loan", arguments=loan_args)


def _format_fixed_asset_registered_summary(
    data: Any,
    entities: Dict[str, Any],
) -> str:
    row = data if isinstance(data, dict) else {}
    asset = row.get("asset") if isinstance(row.get("asset"), dict) else row
    aname = (
        asset.get("name")
        or entities.get("asset_name")
        or entities.get("item_description")
        or "Fixed Asset"
    )
    acode = str(asset.get("asset_code") or "").strip()
    acost = float(
        asset.get("purchase_cost")
        or entities.get("purchase_cost")
        or entities.get("cost")
        or entities.get("amount")
        or 0.0
    )
    life = asset.get("useful_life_years") or entities.get("useful_life_years") or 3
    method = str(
        asset.get("depreciation_method")
        or entities.get("depreciation_method")
        or "STRAIGHT_LINE"
    ).replace("_", " ").title()
    code_badge = f" (`{acode}`)" if acode else ""
    return (
        f"### 🏢 Fixed Asset Registered & Capitalized: **{aname}**{code_badge}\n\n"
        f"* **Capitalized Cost (IAS 16):** **Rs. {acost:,.2f}**\n"
        f"* **Depreciation Profile:** **{life} years** ({method})\n"
        f"* **Status:** Capitalized & posted to General Ledger\n\n"
        f"[View Fixed Assets Register →](/accounting/fixed-assets) | [View Journal →](/accounting/journal)"
    )


def _format_tool_verified_summary(
    successful_results: Sequence[ToolResult],
    entities: Dict[str, Any],
) -> Optional[str]:
    for tr in reversed(successful_results or ()):
        tname = getattr(tr, "tool_name", "")
        data = tr.data if isinstance(getattr(tr, "data", None), dict) else {}
        if tname == "register_fixed_asset":
            return _format_fixed_asset_registered_summary(data, entities)
        if tname == "record_asset_depreciation":
            amt = float(data.get("depreciation_amount") or entities.get("amount") or 0.0)
            aname = entities.get("asset_name") or entities.get("item_description") or "Fixed Asset"
            bv = data.get("closing_book_value")
            bv_line = f"\n* **Remaining Book Value:** **Rs. {float(bv):,.2f}**" if bv is not None else ""
            return (
                f"### 📉 Fixed Asset Depreciation Recorded: **{aname}**\n\n"
                f"* **Depreciation Posted:** **Rs. {amt:,.2f}**{bv_line}\n"
                f"* **Accounting Entry:** Dr Depreciation Expense / Cr Accumulated Depreciation\n\n"
                f"[View Fixed Assets Register →](/accounting/fixed-assets) | [View Journal →](/accounting/journal)"
            )
        if tname == "dispose_fixed_asset":
            asset = data.get("asset") if isinstance(data.get("asset"), dict) else data
            aname = asset.get("name") or entities.get("asset_name") or entities.get("item_description") or "Fixed Asset"
            status_val = asset.get("status") or data.get("status") or "DISPOSED"
            proceeds = float(data.get("proceeds") or entities.get("disposal_amount") or entities.get("amount") or 0.0)
            return (
                f"### 🏷️ Fixed Asset Disposed: **{aname}**\n\n"
                f"* **Status:** `{status_val}`\n"
                f"* **Disposal Proceeds:** **Rs. {proceeds:,.2f}**\n"
                f"* **Accounting Entry:** Derecognized cost & accumulated depreciation with gain/loss posted to GL\n\n"
                f"[View Fixed Assets Register →](/accounting/fixed-assets) | [View Journal →](/accounting/journal)"
            )
        if tname == "record_loan":
            loan = data.get("loan") if isinstance(data.get("loan"), dict) else data
            lnum = loan.get("loan_number") or ""
            l_narr = loan.get("narration") or entities.get("narration") or "Loan Facility"
            prin = float(loan.get("principal") or entities.get("principal") or entities.get("amount") or 0.0)
            code_badge = f" (`{lnum}`)" if lnum else ""
            return (
                f"### 🏦 Loan Facility Recorded: **{l_narr}**{code_badge}\n\n"
                f"* **Principal:** **Rs. {prin:,.2f}**\n"
                f"* **Schedule & GL:** Amortization schedule built & opening journal auto-posted\n\n"
                f"[View Loans & Financing →](/accounting/loans) | [View Journal →](/accounting/journal)"
            )
    return None


def _invoice_fast_path_call(

    entities: Dict[str, Any],

) -> Optional[Dict[str, Any]]:

    """R4.7 invoice fast path — build the ``create_invoice`` call WITHOUT

    an LLM round-trip once the ladder is fully answered (nature =

    goods/service, customer, amount, date).  Other-income and asset-

    disposal natures need account decisions the model must make."""

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    if amount is None or not txn_date:

        return None

    nature = str(entities.get("transaction_nature") or "").upper()

    if nature not in ("GOODS", "SERVICE", "INVENTORY") and not (
        nature == "OTHER_INCOME" and entities.get("revenue_account_id")
    ):

        return None

    customer_name = (entities.get("customer_name") or "").strip()

    if not customer_name:

        return None  # the party gate question handles this

    # when DISTINCT lines were

    # parsed (or multi-item answer given) each becomes its own invoice

    # line.  The stated amount MUST equal Σ(qty × price) — any mismatch

    # is never guessed away; the plan falls back to clarification/model.

    parsed_lines = entities.get("line_items")

    if parsed_lines:

        try:

            items = [

                {

                    "description": str(l.get("description") or "").strip(),

                    "quantity": float(l.get("quantity")),

                    "unit_price": float(l.get("unit_price")),

                }

                for l in parsed_lines

            ]

        except (TypeError, ValueError):

            return None

        if not items or any(

            not i["description"] or i["quantity"] <= 0 or i["unit_price"] < 0

            for i in items

        ):

            return None

        derived = round(

            sum(i["quantity"] * i["unit_price"] for i in items), 2

        )

        if abs(derived - float(amount)) > 0.01:

            return None  # stated total ≠ Σ lines — never reconcile by guess

        return {"invoice_date": str(txn_date), "items": items}

    # the ladder now ASKS for the line description and

    # quantity (parity with the manual form's mandatory line item).  The

    # header total is divided across the units so the derived unit price

    # reconciles with the amount the user actually stated.

    raw_quantity = entities.get("quantity")

    try:

        quantity = float(raw_quantity) if raw_quantity is not None else 1.0

    except (TypeError, ValueError):

        quantity = 1.0

    if quantity <= 0:

        quantity = 1.0

    params: Dict[str, Any] = {

        "invoice_date": str(txn_date),

        "items": [{

            "description": str(

                entities.get("item_description")

                or entities.get("description")

                or ("Service" if nature == "SERVICE" else "Goods")

            ),

            "quantity": quantity,

            "unit_price": round(float(amount) / quantity, 2),

        }],

    }

    for _tk in ("tax_amount", "tax_rate_percent", "tax_pricing_mode", "revenue_account_id"):
        if entities.get(_tk) is not None:
            params[_tk] = entities[_tk]

    return params





async def _invoice_fast_path_party(

    organization_id: uuid.UUID,

    entities: Dict[str, Any],

    params: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """Customer gate for the invoice fast path (EXACT match or an

    explicitly confirmed new customer ledger — never invented)."""

    customer_name = (entities.get("customer_name") or "").strip()

    customer = await _settlement_party(

        organization_id,

        kind="customer",

        name=customer_name,

        confirmed=bool(entities.get("customer_create_confirmed")),

    )

    if customer is None:

        return None

    params["customer_id"] = str(customer["id"])

    # R4.10 — resolve line items against the product/service catalog:

    # EXACT matches are linked; unresolved ones are created ONLY when the

    # user answered the "Catalog check" round with YES (never invented).

    await _link_or_create_catalog_items(organization_id, entities, params)

    return [ToolCall(tool_name="create_invoice", arguments=params)]





def _invoice_line_names(params: Dict[str, Any]) -> List[Dict[str, Any]]:

    """Return the invoice items (description + unit_price) for catalog work."""

    items = params.get("items") or []

    return [

        {"description": str(i.get("description") or "").strip(),

         "unit_price": float(i.get("unit_price") or 0)}

        for i in items if str(i.get("description") or "").strip()

    ]





async def _catalog_unmatched_names(

    organization_id: uuid.UUID,

    nature: str,

    items: List[Dict[str, Any]],

) -> List[str]:

    """Return the line descriptions with NO EXACT catalog entry.



    ``nature`` GOODS  → the PRODUCT catalog is searched.

    ``nature`` SERVICE → the SERVICE catalog is searched.

    Matching is exact-name (case/space-insensitive) — deterministic,

    never guessed from a fuzzy similarity.

    """

    from app.services import product_service, service_service
    from app.services import purchase_order_service

    cached_org_products: Optional[List[Dict[str, Any]]] = None

    unmatched: List[str] = []

    for line in items:

        name = line["description"]

        if nature == "SERVICE":

            rows = await service_service.search(organization_id, query=name, limit=5)

        else:

            rows = await product_service.search(organization_id, query=name, limit=5)

        is_matched = any(
            str(r.get("name", "")).strip().lower() == name.lower()
            for r in rows
        )
        if not is_matched and nature != "SERVICE":
            if purchase_order_service._match_catalogue_product_for_line({"description": name}, rows):
                is_matched = True
            else:
                if cached_org_products is None:
                    cached_org_products = await purchase_order_service._load_org_products_safe(organization_id)
                if purchase_order_service._match_catalogue_product_for_line(
                    {"description": name},
                    [p for p in cached_org_products if p.get("is_active", True) is not False],
                ):
                    is_matched = True
        if not is_matched and getattr(settings, "semantic_catalog_reconciler_enabled", False):
            try:
                from app.catalog_reconciler import reconcile_catalog_item
                _cat_res = await reconcile_catalog_item(
                    item_description=name,
                    is_inventory=(nature != "SERVICE"),
                    catalog_products=rows if nature != "SERVICE" else [],
                    catalog_services=rows if nature == "SERVICE" else [],
                    timeout=getattr(settings, "semantic_catalog_reconciler_timeout", 8.0),
                )
                if _cat_res.action in ("match_product", "expense_only"):
                    is_matched = True
            except Exception as _exc:  # noqa: BLE001
                log.warning("agent.catalog_reconciler_failed", error=str(_exc)[:200])

        if not is_matched:
            if name.lower() not in (n.lower() for n in unmatched):
                unmatched.append(name)

    return unmatched





async def _catalog_check_question(

    organization_id: uuid.UUID,

    execution_plan,

) -> Optional[Dict[str, Any]]:

    """R4.10 "Catalog check" — invoice lines naming items that are NOT in

    the product/service catalog.  Asks ONCE, in the user's own words:



      YES  → the missing entries are created in the catalog (with the

              unit prices from this invoice) and linked to the lines.

      NO   → the lines stay one-off free-text lines (catalog untouched).



    The invoice itself is NEVER blocked by this gate — it only decides

    whether the catalog grows.  Returns None when there is nothing to

    ask (no buildable invoice, everything matched, or already answered).

    """

    entities = execution_plan.extracted_entities or {}

    if execution_plan.intent not in ("create_invoice", "record_credit_sale"):

        return None

    if entities.get("catalog_create_confirmed") or entities.get("catalog_skip"):

        return None  # answered in an earlier round — never re-asked

    params = _invoice_fast_path_call(entities)

    if not params:

        return None  # ladder incomplete — other gates ask first

    nature = str(entities.get("transaction_nature") or "").upper()

    if nature not in ("GOODS", "SERVICE", "INVENTORY") and not (
        nature == "OTHER_INCOME" and entities.get("revenue_account_id")
    ):

        return None

    unmatched = await _catalog_unmatched_names(

        organization_id, nature, _invoice_line_names(params)

    )

    if not unmatched:

        return None

    names = ", ".join(f"'{n}'" for n in unmatched)

    catalog = "service" if nature == "SERVICE" else "product"

    return {

        "question": (

            f"Catalog check: {names} {'are' if len(unmatched) > 1 else 'is'} "

            f"not in your {catalog} catalog yet. Add "

            f"{'them' if len(unmatched) > 1 else 'it'} to the catalog (with "

            "the unit prices from this invoice)? Reply YES to add, or NO "

            "to invoice as one-off free-text lines."

        ),

        "options": [

            "Yes - add to catalog",

            "No - one-off lines only",

        ],

    }





async def _link_or_create_catalog_items(

    organization_id: uuid.UUID,

    entities: Dict[str, Any],

    params: Dict[str, Any],

) -> None:

    """Link each invoice line to its EXACT catalog entry; create missing

    entries when (and only when) the user confirmed the catalog check."""

    from app.services import product_service, service_service
    from app.services import purchase_order_service

    cached_org_products: Optional[List[Dict[str, Any]]] = None

    nature = str(entities.get("transaction_nature") or "").upper()

    confirmed = bool(entities.get("catalog_create_confirmed"))

    for item in params.get("items") or []:

        name = str(item.get("description") or "").strip()

        if not name:

            continue

        if nature == "SERVICE":

            rows = await service_service.search(organization_id, query=name, limit=5)

        else:

            rows = await product_service.search(organization_id, query=name, limit=5)

        exact = next(

            (

                r for r in rows

                if str(r.get("name", "")).strip().lower() == name.lower()

            ),

            None,

        )

        if not exact and nature != "SERVICE":
            exact = purchase_order_service._match_catalogue_product_for_line(
                {"description": name}, rows
            )
            if not exact:
                if cached_org_products is None:
                    cached_org_products = await purchase_order_service._load_org_products_safe(organization_id)
                exact = purchase_order_service._match_catalogue_product_for_line(
                    {"description": name},
                    [p for p in cached_org_products if p.get("is_active", True) is not False],
                )

        if exact:

            key = "service_id" if nature == "SERVICE" else "product_id"

            item[key] = str(exact["id"])

            continue

        if not confirmed:

            continue  # catalog_skip or unanswered — one-off free-text line

        try:

            if nature == "SERVICE":

                created = await service_service.create(

                    organization_id,

                    name=name,

                    billing_unit="ITEM",

                    standard_rate=float(item.get("unit_price") or 0),

                )

                item["service_id"] = str(created["id"])

            else:

                created = await product_service.create(

                    organization_id,

                    name=name,

                    unit_price=float(item.get("unit_price") or 0),

                    is_stock_tracked=not purchase_order_service._looks_like_service(name),

                )

                item["product_id"] = str(created["id"])

        except Exception as exc:  # noqa: BLE001 — catalog write is best-effort

            log.warning(

                "catalog.create_failed",

                name=name,

                error=str(exc)[:200],

            )





def _credit_note_fast_path_call(

    entities: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """The credit-note fast path (customer + amount + date resolved).



    The tool-layer normalizer derives the priced line and RESOLVES the

    invoice reference (invoice_number -> invoice_id), so this builder only

    gates completeness and passes the facts through untouched — the exact

    fields the 2026-10-19 continuation round had dropped.  ``None`` => the

    question ladder / model path handles it.

    """

    customer = entities.get("customer_name")

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    if not customer or not amount or not txn_date:

        return None

    args: Dict[str, Any] = {

        "customer_name": str(customer),

        "credit_note_date": str(txn_date),

        "amount": float(amount),

    }

    for key in ("invoice_number", "invoice_id", "reason"):

        if entities.get(key):

            args[key] = entities[key]

    if not args.get("reason"):

        # The tool REQUIRES a reason; when the user's wording did not reach

        # the entities, describe the document truthfully (never invent a cause).

        args["reason"] = (

            f"Return of {str(entities.get('item_description') or 'purchased items')}"

        )

    if entities.get("line_items"):

        args["items"] = entities["line_items"]

    elif entities.get("item_description"):

        args["description"] = str(entities["item_description"])

        if entities.get("quantity"):

            args["quantity"] = entities["quantity"]

    if not (args.get("items") or args.get("description")):

        return None  # no line substance — never a hollow note

    return [ToolCall(tool_name="create_credit_note", arguments=args)]





async def _purchase_return_fast_path_call(

    organization_id: uuid.UUID,

    entities: Dict[str, Any],

) -> Optional[List[ToolCall]]:

    """The purchase-return (debit note) fast path — the mirror of the

    credit-note builder with supplier resolution (exact match, or create

    only after the user confirmed the new party; unresolved => None)."""

    supplier_name = entities.get("supplier_name")

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    if not supplier_name or not amount or not txn_date:

        return None

    from app.services import supplier_service



    rows = await supplier_service.search(

        organization_id, query=str(supplier_name), limit=5

    ) or []

    supplier = next(

        (

            r for r in rows

            if (r.get("name") or "").strip().lower()

            == str(supplier_name).strip().lower()

        ),

        None,

    )

    if supplier is None:

        if not entities.get("supplier_create_confirmed"):

            return None  # the party gate / model path asks

        supplier = await supplier_service.create(

            organization_id, name=str(supplier_name)

        )

    args: Dict[str, Any] = {

        "supplier_id": str(supplier["id"]),

        "return_date": str(txn_date),

        "amount": float(amount),

    }

    for key in ("bill_number", "bill_id", "reason"):

        if entities.get(key):

            args[key] = entities[key]

    if not args.get("reason"):

        # The tool REQUIRES a reason; a truthful document description when

        # the user's wording did not reach the entities (never a cause).

        args["reason"] = (

            f"Return of {str(entities.get('item_description') or 'purchased items')}"

        )

    if entities.get("line_items"):

        args["items"] = entities["line_items"]

    elif entities.get("item_description"):

        args["description"] = str(entities["item_description"])

        if entities.get("quantity"):

            args["quantity"] = entities["quantity"]

    if not (args.get("items") or args.get("description")):

        return None

    return [ToolCall(tool_name="create_purchase_return", arguments=args)]


from app.agent_compound import (
    format_compound_journal_summary as _format_compound_journal_summary,
    register_compound_split_fixed_assets as _register_compound_split_fixed_assets,
    single_hop_treatment_review_gate as _single_hop_treatment_review_gate,
)





async def _deterministic_mutation_calls(

    *,

    organization_id: uuid.UUID,

    execution_plan,

    classification,

) -> Optional[List[ToolCall]]:

    """Build the tool calls WITHOUT the LLM, or return None when the plan

    is not fully resolved (the normal model path then handles it)."""

    if execution_plan.intent not in _FAST_PATH_INTENTS:

        return None

    if execution_plan.batch_items:

        return None

    entities = execution_plan.extracted_entities or {}

    if execution_plan.intent in ("supplier_balance", "generate_supplier_ledger"):
        party = entities.get("supplier_name") or entities.get("name")
        if party and not execution_plan.requires_clarification:
            return [ToolCall(tool_name="get_supplier_ledger", arguments={"supplier_name": str(party)})]

    if execution_plan.intent in ("update_document_status", "update_purchase_order_status"):
        ref_nums = list(entities.get("reference_numbers") or [])
        doc_ref = (
            entities.get("document_reference")
            or entities.get("po_number")
            or entities.get("bill_number")
            or entities.get("invoice_number")
        )
        all_refs = [str(r) for r in ([doc_ref] + ref_nums) if r]
        prefix_type: Optional[str] = None
        for r in all_refs:
            up = r.strip().upper()
            if re.match(r"^(?:RFQ|PO|GRN)[-_ \t]*\d+", up):
                prefix_type = "purchase_order"
                break
            if re.match(r"^(?:PUR|BILL)[-_ \t]*\d+", up):
                prefix_type = "purchase_bill"
                break
            if re.match(r"^INV[-_ \t]*\d+", up):
                prefix_type = "invoice"
                break
            if re.match(r"^QTN[-_ \t]*\d+", up):
                prefix_type = "quotation"
                break

        doc_type = (
            prefix_type
            or entities.get("document_type")
            or ("purchase_order" if execution_plan.intent == "update_purchase_order_status" else None)
        )
        target_status = entities.get("target_status")
        if not doc_type or not target_status or not all_refs:
            return None
        norm_st = str(target_status).strip().upper()
        if str(doc_type).lower() == "purchase_order" and norm_st in ("PAID", "OPEN", "VOIDED"):
            return None
        status_args: Dict[str, Any] = {
            "document_type": str(doc_type),
            "target_status": norm_st,
            "reference_numbers": ref_nums,
            "document_reference": str(doc_ref) if doc_ref else None,
        }
        if str(doc_type).lower() == "purchase_order" and norm_st == "BILLED":
            pm_raw = str(entities.get("payment_method") or entities.get("payment_type") or entities.get("payment_channel") or "").strip()
            if not pm_raw:
                return None
            status_args["payment_method"] = pm_raw
            if entities.get("bank_name"):
                status_args["bank_name"] = str(entities["bank_name"]).strip()
            if entities.get("wht_rate_percent") is not None:
                status_args["wht_rate_percent"] = float(entities["wht_rate_percent"])
            try:
                from app.repositories import bank_repository as _b_repo
                _banks = await _b_repo.list_bank_accounts(organization_id, is_active=True, limit=20) or []
                _cash_accts = await _b_repo.list_cash_accounts(organization_id, is_active=True, limit=20) or []
                _hint_txt = f"{pm_raw} {entities.get('bank_name') or ''} {entities.get('account_name') or ''}".lower()
                if "BANK" in pm_raw.upper() or "TRANSFER" in pm_raw.upper():
                    _matched_b = next(
                        (
                            b for b in _banks
                            if (b.get("account_name") and b["account_name"].lower() in _hint_txt)
                            or (b.get("bank_name") and b["bank_name"].lower() in _hint_txt)
                        ),
                        _banks[0] if len(_banks) == 1 else None,
                    )
                    if _matched_b and _matched_b.get("id"):
                        status_args["bank_account_id"] = str(_matched_b["id"])
                        status_args.setdefault("bank_name", _matched_b.get("bank_name") or _matched_b.get("account_name"))
                elif "CASH" in pm_raw.upper():
                    _matched_c = next(
                        (c for c in _cash_accts if c.get("name") and c["name"].lower() in _hint_txt),
                        _cash_accts[0] if len(_cash_accts) == 1 else None,
                    )
                    if _matched_c and _matched_c.get("id"):
                        status_args["cash_account_id"] = str(_matched_c["id"])
            except Exception:
                pass
        return [
            ToolCall(
                tool_name="update_document_status",
                arguments=status_args,
            )
        ]

    if execution_plan.intent in ("customer_balance", "generate_customer_ledger"):
        party = entities.get("customer_name") or entities.get("name")
        if party and not execution_plan.requires_clarification:
            return [ToolCall(tool_name="get_customer_ledger", arguments={"customer_name": str(party)})]

    if execution_plan.intent == "record_expense":

        # CA treatment 3 first: a confirmed settle-existing-payable

        # allocates the payment to THAT bill — never a new expense.

        settle_call = await _settlement_payment_call(organization_id, entities)

        if settle_call:

            return settle_call

        # R3.5: the generic-expense fast path (purpose + settlement

        # confirmed, unambiguous).  Thread a user-resolved account_id into

        # create_expense so the journal debits the correct expense ledger

        # (never a silently-defaulted one).

        if not entities.get("account_id") and entities.get("account_name"):

            from app.repositories import account_repository as _a_repo

            _acct_rows = await _a_repo.search_accounts(

                organization_id, query=str(entities["account_name"]), limit=5

            ) or []

            _exact = next(

                (r for r in _acct_rows

                 if (r.get("name") or "").strip().lower()

                 == str(entities["account_name"]).strip().lower()),

                None,

            )

            if _exact:

                entities["account_id"] = str(_exact["id"])

        # COA Selection: When account_id is not already resolved, retire the rigid consumable bypass
        # so LLM inspects live Chart of Accounts context and selects the best account.
        if not entities.get("account_id"):
            return None

        return _expense_fast_path_call(entities, classification)

    if execution_plan.intent == "record_receipt":

        # R4.5: the receipt fast path (operation + channel + party

        # resolved).  None => the ladder/model path asks instead.

        return await _receipt_fast_path_call(organization_id, entities)

    if execution_plan.intent == "record_payment":

        return await _payment_fast_path_call(organization_id, entities)

    if execution_plan.intent == "record_cash_sale":

        return _cash_sale_fast_path_call(entities)

    if execution_plan.intent == "record_cash_purchase":

        return _cash_purchase_fast_path_call(entities, classification)

    if execution_plan.intent == "record_bank_transfer":

        return _transfer_fast_path_call(entities)

    if execution_plan.intent == "register_fixed_asset":

        # R5: the fixed-asset acquisition fast path (CONFIRMED FIXED_ASSET

        # nature + asset name + cost + date + stated payment treatment) —

        # the tool resolves the asset/depreciation/cash-bank accounts itself.

        return _fixed_asset_fast_path_call(entities)

    if execution_plan.intent == "create_compound_journal":
        from app.multi_item_disaggregator import (
            build_compound_journal_from_entities,
            resolve_compound_lines_to_org_coa,
            sanitize_compound_journal_tool_args,
        )
        comp_args = build_compound_journal_from_entities(entities)
        if not comp_args.get("lines"):
            return None
        comp_args["lines"] = await resolve_compound_lines_to_org_coa(
            organization_id, comp_args["lines"]
        )
        if not str(comp_args.get("description") or "").strip():
            comp_args["description"] = str(
                comp_args.get("narration")
                or entities.get("description")
                or entities.get("item_description")
                or "Compound journal entry"
            ).strip()[:200]
        return [ToolCall(
            tool_name="create_compound_journal",
            arguments=sanitize_compound_journal_tool_args(comp_args),
        )]

    if execution_plan.intent == "record_loan":
        loan_call = _loan_tool_call_from_entities(entities)
        return [loan_call] if loan_call is not None else None

    if execution_plan.intent == "record_asset_depreciation":
        aname = str(entities.get("asset_name") or entities.get("item_description") or "").strip()
        if not aname:
            return None
        dep_args: Dict[str, Any] = {
            "asset_name": aname,
            "transaction_date": str(entities.get("transaction_date") or date.today().isoformat())[:10],
        }
        if entities.get("amount") or entities.get("depreciation_amount"):
            try:
                dep_val = float(entities.get("depreciation_amount") or entities.get("amount"))
                if dep_val > 0:
                    dep_args["depreciation_amount"] = dep_val
            except (TypeError, ValueError):
                pass
        return [ToolCall(tool_name="record_asset_depreciation", arguments=dep_args)]

    if execution_plan.intent == "dispose_fixed_asset":
        aname = str(entities.get("asset_name") or entities.get("item_description") or "").strip()
        if not aname:
            return None
        disp_args: Dict[str, Any] = {
            "asset_name": aname,
            "transaction_date": str(entities.get("transaction_date") or date.today().isoformat())[:10],
            "disposal_type": str(entities.get("disposal_type") or ("SALE" if (entities.get("disposal_amount") or entities.get("proceeds_amount") or entities.get("amount")) else "DISPOSAL")).upper(),
            "disposal_amount": float(entities.get("disposal_amount") or entities.get("proceeds_amount") or entities.get("amount") or 0.0),
        }
        return [ToolCall(tool_name="dispose_fixed_asset", arguments=disp_args)]

    if execution_plan.intent in ("reverse_journal", "reversal") or entities.get("is_reversal"):
        entry_id = entities.get("entry_id") or entities.get("journal_entry_id")
        if not entry_id and entities.get("journal_number"):
            _j = await fetch_one("journal_entries", filters={"organization_id": str(organization_id), "journal_number": str(entities["journal_number"])})
            if _j:
                entry_id = _j["id"]
        if not entry_id:
            _j_recent = await fetch_many("journal_entries", filters={"organization_id": str(organization_id)}, order="created_at.desc", limit=1)
            if _j_recent:
                entry_id = _j_recent[0]["id"]
        if entry_id:
            return [ToolCall(tool_name="reverse_journal", arguments={
                "entry_id": str(entry_id),
                "reason": str(entities.get("reason") or "User requested reversal"),
            })]

    if execution_plan.intent == "create_credit_note":

        # 2026-10-19: the customer-return fast path (party + amount + date

        # resolved).  The tool normalizer prices the line and resolves the

        # invoice reference — never the lossy continuation round.

        return _credit_note_fast_path_call(entities)

    if execution_plan.intent == "create_purchase_return":

        # 2026-10-19: the supplier-return (debit note) mirror.

        return await _purchase_return_fast_path_call(

            organization_id, entities

        )

    # Master data / Setup and Operational fast-path calls across all ERP modules
    if execution_plan.intent == "create_account":
        acct_name = entities.get("account_name") or entities.get("name")
        acct_type = entities.get("account_type")
        if acct_name and acct_type:
            args: Dict[str, Any] = {
                "name": str(acct_name).strip(),
                "account_type": str(acct_type).strip().upper(),
            }
            if entities.get("code") or entities.get("account_code"):
                args["code"] = str(entities.get("code") or entities.get("account_code")).strip()
            if entities.get("parent_account_name"):
                args["parent_account_name"] = str(entities.get("parent_account_name")).strip()
            return [ToolCall(tool_name="create_account", arguments=args)]

    if execution_plan.intent == "get_chart_of_accounts":
        args = {}
        if entities.get("account_type"):
            args["account_type"] = str(entities["account_type"]).strip().upper()
        return [ToolCall(tool_name="get_chart_of_accounts", arguments=args)]

    if execution_plan.intent == "get_inventory_status":
        args = {}
        if entities.get("product_name"):
            args["product_name"] = str(entities["product_name"]).strip()
        if entities.get("only_low_stock"):
            args["only_low_stock"] = bool(entities["only_low_stock"])
        return [ToolCall(tool_name="get_inventory_status", arguments=args)]

    if execution_plan.intent == "create_customer":
        cust_name = entities.get("customer_name") or entities.get("name")
        if cust_name:
            args = {"name": str(cust_name).strip()}
            for f in ("email", "phone", "tax_number", "notes"):
                if entities.get(f):
                    args[f] = entities[f]
            return [ToolCall(tool_name="create_customer", arguments=args)]

    if execution_plan.intent == "create_supplier":
        supp_name = entities.get("supplier_name") or entities.get("name")
        if supp_name:
            args = {"name": str(supp_name).strip()}
            for f in ("email", "phone", "tax_number", "notes"):
                if entities.get(f):
                    args[f] = entities[f]
            return [ToolCall(tool_name="create_supplier", arguments=args)]

    if execution_plan.intent == "create_product":
        p_name = entities.get("product_name") or entities.get("name")
        price = entities.get("sales_price") or entities.get("unit_price")
        if p_name:
            args = {
                "name": str(p_name).strip(),
                "unit_price": float(price) if price is not None else 0.0,
            }
            if entities.get("is_stock_tracked") is not None:
                args["is_stock_tracked"] = bool(entities["is_stock_tracked"])
            if entities.get("cost_price") is not None:
                args["cost_price"] = float(entities["cost_price"])
            return [ToolCall(tool_name="create_product", arguments=args)]

    if execution_plan.intent == "create_service":
        s_name = entities.get("service_name") or entities.get("name")
        rate = entities.get("sales_price") or entities.get("standard_rate")
        if s_name:
            args = {
                "name": str(s_name).strip(),
                "standard_rate": float(rate) if rate is not None else 0.0,
            }
            return [ToolCall(tool_name="create_service", arguments=args)]

    if execution_plan.intent == "create_bank_account":
        bank_name = entities.get("bank_name")
        acct_name = entities.get("account_name") or entities.get("name")
        if bank_name and acct_name:
            args = {
                "bank_name": str(bank_name).strip(),
                "account_name": str(acct_name).strip(),
            }
            if entities.get("account_number"):
                args["account_number_masked"] = str(entities["account_number"]).strip()
            return [ToolCall(tool_name="create_bank_account", arguments=args)]

    if execution_plan.intent == "create_employee":
        emp_name = entities.get("employee_name") or entities.get("name") or entities.get("full_name")
        if emp_name:
            dt = (
                entities.get("date_of_joining")
                or entities.get("joining_date")
                or entities.get("transaction_date")
                or entities.get("date")
                or date.today().isoformat()
            )
            sal = entities.get("basic_salary") or entities.get("salary") or entities.get("amount") or 0.0
            args = {
                "full_name": str(emp_name).strip(),
                "date_of_joining": str(dt).strip(),
                "basic_salary": float(sal) if sal is not None else 0.0,
            }
            if entities.get("designation"):
                args["designation"] = str(entities["designation"]).strip()
            if entities.get("department"):
                args["department"] = str(entities["department"]).strip()
            if entities.get("email"):
                args["email"] = str(entities["email"]).strip()
            if entities.get("phone") or entities.get("phone_number"):
                args["phone"] = str(entities.get("phone") or entities.get("phone_number")).strip()
            return [ToolCall(tool_name="create_employee", arguments=args)]

    if execution_plan.intent == "create_project":
        proj_name = entities.get("project_name") or entities.get("name")
        if proj_name:
            args = {"name": str(proj_name).strip()}
            if entities.get("budget") or entities.get("amount"):
                args["budget"] = float(entities.get("budget") or entities.get("amount"))
            return [ToolCall(tool_name="create_project", arguments=args)]

    if execution_plan.intent == "create_purchase_order":
        supp_name = entities.get("supplier_name") or entities.get("party_name") or entities.get("counterparty") or entities.get("party")
        p_name = entities.get("product_name") or entities.get("item_name") or entities.get("item_description") or entities.get("description")
        price = entities.get("unit_price") or entities.get("price") or entities.get("amount")
        qty = entities.get("quantity") or 1
        args = {
            "supplier_name": str(supp_name).strip() if supp_name else None,
            "status": str(entities.get("order_status") or entities.get("status") or "RFQ").upper(),
        }
        if isinstance(entities.get("line_items"), list) and entities["line_items"]:
            args["items"] = entities["line_items"]
        elif isinstance(entities.get("items"), list) and entities["items"]:
            args["items"] = entities["items"]
        if p_name:
            args["product_name"] = str(p_name).strip()
            try:
                args["quantity"] = float(qty) if qty is not None else 1.0
            except (TypeError, ValueError):
                args["quantity"] = 1.0
            if price is not None and float(price or 0) > 0:
                args["unit_price"] = float(price)
        if entities.get("transaction_date") or entities.get("order_date"):
            args["order_date"] = str(entities.get("transaction_date") or entities.get("order_date"))
        if entities.get("transaction_nature"):
            args["transaction_nature"] = str(entities.get("transaction_nature")).upper()
        if entities.get("tax_amount") is not None:
            args["tax_amount"] = float(entities["tax_amount"])
        if entities.get("tax_rate_percent") is not None or entities.get("tax_rate") is not None:
            args["tax_rate_percent"] = float(entities.get("tax_rate_percent") if entities.get("tax_rate_percent") is not None else entities.get("tax_rate"))
        if supp_name and (p_name or args.get("items")):
            return [ToolCall(tool_name="create_purchase_order", arguments=args)]

    if execution_plan.intent in ("create_invoice", "record_credit_sale"):

        # R4.7: the invoice fast path (nature goods/service + customer +

        # amount + date resolved) — builds the invoice tool call without

        # the LLM; the confirmation gate still applies downstream.

        invoice_params = _invoice_fast_path_call(entities)

        if invoice_params is None:

            return None

        return await _invoice_fast_path_party(

            organization_id, entities, invoice_params

        )

    if classification is not None and getattr(

        classification, "requires_clarification", False

    ):

        # Configuration/nature gap - asking is the safe behaviour.

        return None

    amount = entities.get("amount")

    txn_date = entities.get("transaction_date")

    supplier_name = entities.get("supplier_name")

    if amount is None or not txn_date or not supplier_name:

        # Incomplete plan - never guess; the model path asks for gaps.

        return None

    if classification is not None and getattr(

        classification, "requires_clarification", False

    ):

        # Configuration/nature gap - asking is the safe behaviour.

        return None



    # Party resolution: EXACT match -> reuse.  Otherwise

    # a new party is created ONLY when the user explicitly confirmed it

    # (supplier_create_confirmed from the "Party check" round) - never

    # silently invented.  Anything unresolved goes back to the question.

    from app.services import supplier_service



    confirmed = bool(entities.get("supplier_create_confirmed"))

    rows = await supplier_service.search(

        organization_id, query=str(supplier_name), limit=5

    ) or []

    supplier = next(

        (

            r for r in rows

            if (r.get("name") or "").strip().lower()

            == str(supplier_name).strip().lower()

        ),

        None,

    )

    if supplier is None:

        if not confirmed:

            return None  # the party-resolution question handles this

        supplier = await supplier_service.create(

            organization_id, name=str(supplier_name)

        )



    params: Dict[str, Any] = {

        "supplier_id": str(supplier["id"]),

        "bill_date": str(txn_date),

        "subtotal": float(amount),

        "total": float(amount),

    }

    # R4.10 PARITY: when DISTINCT lines were resolved (multi-item phrasing or

    # the attached-document table), the bill MUST carry them - the manual form

    # records line items and a document bill without its lines loses the very

    # detail the user uploaded.  The stated amount must equal the sum of the

    # lines; any mismatch is never reconciled by guessing (the model path

    # asks instead), and the service recomputes every line_total from

    # quantity x unit_price, so the header can never disagree with its lines.

    line_items = entities.get("line_items")

    if line_items:

        try:

            bill_items = [

                {

                    "description": str(l.get("description") or "").strip(),

                    "quantity": float(l.get("quantity")),

                    "unit_price": float(l.get("unit_price")),

                }

                for l in line_items

            ]

        except (TypeError, ValueError):

            bill_items = None

        if bill_items and any(

            not i["description"] or i["quantity"] <= 0 or i["unit_price"] < 0

            for i in bill_items

        ):

            bill_items = None

        if bill_items:

            derived = round(

                sum(i["quantity"] * i["unit_price"] for i in bill_items), 2

            )

            if abs(derived - float(amount)) <= 0.01:

                params["items"] = bill_items

                params["subtotal"] = derived

                params["total"] = derived

    notes = entities.get("item_description") or (

        "Credit purchase recorded by the agent"

    )

    if notes:

        params["notes"] = str(notes)

    account_hint = (

        getattr(classification, "account_hint_id", None)

        if classification is not None

        else None

    )

    if account_hint:

        # Nature-driven expense/asset account hint - the journal debits

        # THIS account (Dr expense/asset, Cr party payable).

        params["account_id"] = str(account_hint)

    return [ToolCall(tool_name="create_purchase_bill", arguments=params)]

from app.models.schemas import (

    AccountingImpactLine,

    AffectedEntity,

    AgentContext,

    AgentResponse,

    AttachmentRef,

    ExecutionPlan,

    ExecutionStatus,

    ToolCall,

    ToolResult,

)

from app.planner import plan as run_planner

from app.tool_execution import execute_planned_tool_calls

from app.tool_router import route_tool_call

from app.tools import get_handler

from app.accounting_engine import verify_journal

from app.entity_contract import (

    build_accounting_impact,

    build_affected_entities,

)

from app.repositories import account_repository as account_repo



log = structlog.get_logger(__name__)



MAX_TOOL_ITERATIONS = 10





def _make_account_label_resolver(organization_id: uuid.UUID):

    """Return an async resolver: account UUID (or UUID-able str) -> GL label."""



    async def _resolve(account_id: Any) -> Optional[str]:

        try:

            account = await account_repo.get_account(

                organization_id, account_id=uuid.UUID(str(account_id))

            )

        except Exception:  # noqa: BLE001 — label fallback handled by caller

            return None

        return account.get("name") if account else None



    return _resolve

# Hard ceiling on planner-driven clarification rounds per conversation.

# After this the request is passed to Gemini with whatever is known —

# Gemini may still ask via its own question routing, but the planner

# gate can no longer loop.

MAX_CLARIFICATION_ROUNDS = 10

# Ceiling for MODEL-driven clarification rounds.  Missing information is

# resolved RECURSIVELY: each answer may reveal another genuinely-required

# dependency (amount → payment treatment → supplier creation → tax

# treatment …), and the agent must keep asking in the SAME conversation

# until nothing material is missing.  The model is instructed to ask ONLY

# when material information is genuinely absent, so this ceiling is just

# a runaway guard, not a question quota.

MODEL_MAX_CLARIFICATION_ROUNDS = 25


def _count_clarification_turns(prior_qa: List[Dict[str, Any]]) -> int:
    """Return the number of actual conversational clarification rounds.

    A single questionnaire round persists multiple field rows into
    ai_clarifications (or duplicate seeded rows from prior sessions).
    Measuring len(prior_qa) directly counts raw rows instead of user interaction
    turns, prematurely hitting the runaway guard after just 1-2 user replies.
    """
    if not prior_qa:
        return 0
    unique_answers = set()
    for qa in prior_qa:
        ans = str(qa.get("answer") or qa.get("user_response") or "").strip()
        if ans:
            unique_answers.add(ans)
    if unique_answers:
        return len(unique_answers)
    return len(prior_qa)



# Maps a 13-value execution phase (ai.execution_phase_code, written to

# current_phase) onto the 7-value session lifecycle (ai.session_status_code,

# written to status) and whether the session is now complete.





def _looks_like_question(text: str) -> bool:
    """Heuristic: does this model response ask the user for information or clarification?

    The model response may contain questions with or without question marks (e.g.
    numbered requirements '1. The price per door... 2. Whether supplier should be added...').
    Routes model responses asking for missing facts or confirmations into the clarification
    mechanism instead of prematurely terminating with an unverified informational completion.
    """
    t = str(text or "").strip()
    if not t:
        return False

    low = t.lower()
    # Informational report guard: If it's presenting records without asking anything, it's not a question
    if any(m in low for m in ("here are the", "here is the", "most recently recorded", "journal entries in your books", "records found", "retrieved ")) and "?" not in t:
        return False
    if re.search(r"\b(?:JV-\d+|INV-\d+|BILL-\d+|PO-\d+|EMP-\d+|PRD-\d+|SUP-\d+|CUST-\d+)\b", t):
        if "?" not in t and not re.search(r"\b(?:please provide|confirm whether|tell me which|specify)\b", low):
            return False

    # Conversational offer guard:
    # Polite closing offers of further assistance (e.g. "Would you like me to help with anything else?",
    # "Would you like me to: 1. Pull ledger 2. Check trial balance?") at the end of an informational report
    # are courtesy sign-offs or suggestions of next steps, NOT operational clarifications blocking completion.
    has_substantive_body = len(t) > 150 or "|" in t or "\n\n" in t
    if has_substantive_body:
        # Strip trailing offers of next steps or courteous sign-offs
        t_clean = re.sub(
            r"(?i)(?:\n\s*)?(?:would you like me to|should i|shall i|do you want me to|let me know if you (?:need|would like)|can i (?:help|assist)|is there anything else)[\s\S]*$",
            "",
            t,
        ).strip()
    else:
        conversational_offer_patterns = (
            r"(?i)\b(?:would you like me to (?:help|assist|check|look into|do anything else)|"
            r"can i (?:help|assist) you with anything else|"
            r"is there anything else (?:i can help|you would like|i can assist)|"
            r"how else can i (?:help|assist) you|"
            r"do you (?:have any other questions|need any other assistance)|"
            r"let me know if you (?:need|would like|want) (?:anything else|further assistance))\b"
        )
        t_clean = re.sub(conversational_offer_patterns + r"[^?.]*[?]", "", t).strip()

    if "?" in t_clean:
        return True
    if re.search(r"\b(?:missing|tell me|confirm|provide|specify|what is|how should|please answer|let me know)\b", t_clean, re.I):
        if re.search(r"(?:^|\n)\s*(?:1[.)]|[-*•])\s+", t_clean):
            return True
    from app.questionnaire import parse_model_question_text
    parsed = parse_model_question_text(t_clean)
    return bool(parsed and not parsed.is_empty())





def _clean_user_facing_text(text: Optional[str]) -> str:
    """Sanitize user-facing summary text.

    Removes internal reasoning monologue, autonomous recovery diagnostics,
    and raw asterisk clutter for clear, non-accountant friendly presentation.
    """
    if not text:
        return ""
    t = str(text).strip()
    t = re.sub(
        r"(?i)^(?:I'll look into this|I'll start by inspecting|I will start by inspecting|Let me inspect|Let me check the live records first|Let me check live records|Checking the live records|I'll pull the live balances(?: for you)?|Let me pull the balances)[^.\n]*[.\n]*",
        "",
        t,
    ).strip()
    # Drop internal autonomous-recovery diagnosis paragraphs or BUSINESS_RULE_VIOLATION echoes
    cleaned_paras = []
    for para in re.split(r"\n\s*\n", t):
        p_low = para.strip().lower()
        if not p_low:
            continue
        if (
            p_low.startswith(("diagnosis of the failure", "diagnosis:", "recovery summary:", "internal error:"))
            or "business_rule_violation" in p_low
            or ("get_purchase_bill" in p_low and "update_document_status" in p_low)
        ):
            continue
        cleaned_paras.append(para)
    t = "\n\n".join(cleaned_paras).strip() if cleaned_paras else t
    t = re.sub(r"\*\*([^*]+)\*\*", r"\1", t)
    t = re.sub(r"(?<!\w)\*([^*]+)\*(?!\w)", r"\1", t)
    t = re.sub(r"^\s*\*\s+", "- ", t, flags=re.MULTILINE)
    return t.strip()


def _usable_question(text: str) -> Optional[str]:

    """Return the model's question if it is real and meaningful.



    Guards against empty/whitespace-only model responses being stored as

    clarification questions (which would strand the user with nothing to

    answer).

    """

    t = (text or "").strip()

    if t and _looks_like_question(t) and re.search(r"[A-Za-z]{3}", t):

        return t

    return None





# ---- CASH-CONFIG GATE (P5 pattern for the cash ledger) --------------------

# A cash settlement with no drawer configured is a CONFIGURATION state, not

# an execution failure: it must park with a guided question (asked once per

# conversation) instead of dead-ending in "Something went wrong", and the

# drawer may be created only AFTER an explicit YES (never invented).

_AFFIRMATIVE_ANSWER_RE = re.compile(

    r"(?i)^\s*(?:y|yes|yep|yeah|yup|sure|ok|okay|fine|confirm\w*|create\w*"

    r"|create\s+it|do\s+it|go\s+ahead|proceed|please\s+(?:do|create|proceed))"

    r"\s*[.!?,]?\s*$"

)





def _is_affirmative_answer(text: Optional[str]) -> bool:

    """True only for a tight set of clear YES replies (never guessing)."""

    return bool(text) and _AFFIRMATIVE_ANSWER_RE.match(str(text).strip()) is not None





def _is_cash_config_error(error: Optional[str]) -> bool:

    """True when a tool failed solely because no cash drawer is configured."""

    return "No cash account specified" in (error or "")





def _cash_configuration_question(cash_gl: Optional[Dict[str, Any]]) -> str:

    """Ask-once guided question replacing the dead-end cash failure.



    Both variants carry "cash ledger" (the creation trigger) and "cash

    account" (the ask-once marker), so a second miss falls through to the

    genuine FAILED path instead of re-parking forever.

    """

    if cash_gl:

        name = str(cash_gl.get("name") or "Cash")

        code = str(cash_gl.get("code") or "")

        return (

            f"No cash account is configured as the cash ledger for this "

            f"organization, so this cash payment or receipt cannot be "

            f"recorded yet — the money side must hit the cash ledger, never "

            f"the bank. Reply YES to create a default '{name}' cash account "

            f"linked to your existing '{name}' ({code}) GL account, then "

            f"I'll retry; or set it up another way and ask me again."

        )

    return (

        "No cash account is configured as the cash ledger for this "

        "organization, so this cash payment or receipt cannot be recorded "

        "yet — and the chart of accounts has no Cash asset account either. "

        "Add a Cash (ASSET) account under Accounting → Chart of Accounts, "

        "then ask me again — I won't invent a GL account myself."

    )





def _cash_drawer_creation_pending(prior_qa: List[Dict[str, str]]) -> bool:

    """True when the cash-ledger question was asked AND the user said YES."""

    for qa in prior_qa or []:

        question = (qa.get("question") or "").lower()

        if "cash ledger" in question and _is_affirmative_answer(qa.get("answer")):

            return True

    return False





def _cash_config_already_asked(prior_qa: List[Dict[str, str]]) -> bool:

    """Ask-once: any prior cash-account question counts (P5 bank mirror)."""

    return any(

        "cash account" in (qa.get("question") or "").lower()

        for qa in prior_qa or []

    )





def _mutation_executed(tool_calls: List[ToolCall]) -> bool:

    """True if any executed tool MUTATES ERP state (not read-only).



    A model question after only read-only lookups (search/get/list) is a

    safe clarification point — no ERP state has changed.  After a mutation

    the run must proceed to verification instead.

    """

    for tc in tool_calls:

        entry = get_handler(tc.tool_name)

        if entry and not entry.get("read_only", True):

            return True

    return False





def _tool_audit_error_text(tr: Optional[ToolResult]) -> Optional[str]:

    """Durable failure text for ``ai.tool_calls.error_details``.



    The model-facing ``error`` is often a sanitised generic sentence (by

    design — internals must not leak to the model), while ``error_details``

    carries the normalised payload INCLUDING the raw exception message.  Both

    are persisted, so the next failure of this kind is root-causable straight

    from the database instead of from server logs.



    A FAILED row must never hold a NULL reason — otherwise the cause has to

    be reconstructed by hand from the plan snapshot.  A FAILED call is

    therefore never written without a reason.

    """

    if tr is None or tr.success:

        return None

    parts: List[str] = []

    if tr.error_category:

        parts.append(f"[{tr.error_category}]")

    if tr.error:

        parts.append(str(tr.error))

    details = tr.error_details if isinstance(tr.error_details, dict) else {}

    raw = details.get("message") or details.get("reason")

    if raw and str(raw) not in " ".join(parts):

        parts.append(f"raw: {str(raw)[:1000]}")

    text = " ".join(parts).strip()

    return text[:2000] or f"{tr.tool_name}: failed without an error message"



# Statuses that can still move.  Distinct from main.py's set (which

# deliberately EXCLUDES WAITING_FOR_USER so reattach does not re-attach a

# parked run): here a parked run IS non-terminal and must be closed when a

# newer request supersedes it.

_NON_TERMINAL_RUN_STATUSES = {

    "PENDING",

    "PLANNING",

    "EXECUTING",

    "WAITING_FOR_USER",

}





async def _close_superseded_sessions(

    organization_id: uuid.UUID,

    user_id: uuid.UUID,

    *,

    keep_session_id: uuid.UUID,

) -> int:

    """Close non-terminal sessions for this user+org that a NEW request has

    superseded.



    Guard: when a run parks on a clarification question and the user

    simply re-sent the request instead of answering, the parked session was

    left WAITING_FOR_USER for ever (`completed_at` NULL).  Multiple such

    orphans can accumulate, and then

    /api/ai/sessions/latest-active — which walks newest-first and SKIPS

    terminal rows — returned an OLD parked session, so the dashboard showed



        "Your last request is still waiting for your answer.

         Send it again to continue."



    immediately after a run that had already COMPLETED successfully.  Sending

    a new request is an explicit statement that the previous one is abandoned,

    so the abandoned rows are closed here rather than left dangling.



    Only rows the caller owns (same org AND user) are touched.  Best-effort:

    a cleanup failure must never block the run itself.

    """

    superseded = 0

    try:

        rows = await fetch_many(

            "ai_execution_sessions",

            filters={

                "organization_id": str(organization_id),

                "user_id": str(user_id),

            },

            select="id,status,current_phase,updated_at",

            order="created_at.desc",

            limit=25,

        )

    except Exception as exc:  # noqa: BLE001 — never block the new run

        log.warning("agent.supersede_lookup_failed", error=str(exc)[:200])

        return 0



    for row in rows or []:

        try:

            if str(row.get("id")) == str(keep_session_id):

                continue

            status = str(row.get("status") or "").upper()

            if status not in _NON_TERMINAL_RUN_STATUSES:

                continue  # already terminal — never rewrite history

            await _update_status(uuid.UUID(str(row["id"])), ExecutionStatus.CANCELLED)

            superseded += 1

        except Exception as exc:  # noqa: BLE001

            log.warning(

                "agent.supersede_failed",

                session_id=str(row.get("id")),

                error=str(exc)[:200],

            )



    if superseded:

        log.info(

            "agent.superseded_sessions_closed",

            count=superseded,

            kept_session=str(keep_session_id),

        )

    return superseded





# Sale intents whose revenue account must be REVIEWED before execution.

_SALE_REVIEW_INTENTS = frozenset({

    "record_cash_sale",

    "record_sale",

    "record_credit_sale",

    "create_invoice",

})





async def _revenue_ledger_review_gate(

    *,

    organization_id: uuid.UUID,

    execution_plan,

):

    """Ask BEFORE a sale picks a revenue account — and create on approval.



    Returns a clarification payload when the USER must decide, otherwise None.



    When the user has already answered, the decision is APPLIED here: on

    approval the dedicated child ledger is created under the revenue parent, and

    the resolved account id is written into the plan's entities so the executing

    tool credits exactly that account.



    This is the flexible-COA behaviour: the chart grows to match how the business

    actually earns (Chairs, Beds, Mobile Phones ...) instead of every sale being

    squeezed into whichever revenue account happens to exist.  It never guesses

    — an unresolved revenue account blocks the sale with a question.

    """

    intent = str(getattr(execution_plan, "intent", "") or "")

    if intent not in _SALE_REVIEW_INTENTS:

        return None

    entities = getattr(execution_plan, "extracted_entities", None)

    if not isinstance(entities, dict):

        return None



    from app.services import revenue_ledger_service as rls



    item = entities.get("item_description") or entities.get("description")

    decision = entities.get("revenue_ledger_decision")

    label = rls.stream_label(item)

    if (
        str(entities.get("transaction_nature") or "").upper() == "OTHER_INCOME"
        and not decision
    ):
        other_acc = await rls.find_other_income_account(organization_id)
        if other_acc and other_acc.get("id"):
            entities["revenue_account_id"] = str(other_acc["id"])
            entities["revenue_account_resolved"] = "existing"
            return None



    if decision:

        # The user has spoken — apply it (creating the ledger when approved).

        named = entities.get("revenue_account_name")

        account, created = await rls.apply_decision(

            organization_id, label, decision, named_account=named

        )

        if account is not None:
            try:
                resolved_leaf = await rls.resolve_postable_general_revenue(
                    organization_id, preferred_account=account
                )
                if resolved_leaf and resolved_leaf.get("id"):
                    account = resolved_leaf
            except Exception:
                pass

            entities["revenue_account_id"] = str(account["id"])

            entities["revenue_account_resolved"] = (

                "created" if created else "existing"

            )

            log.info(

                "ledger_decision_normalized",

                organization_id=str(organization_id),

                decision=str(decision)[:20],

                outcome="created" if created else "existing",

                revenue_account_id=str(account["id"]),

            )

            return None

        # The decision could not be applied (unknown or ambiguous account

        # name, CREATE without a usable stream, ...).  ASK AGAIN with a

        # targeted error — never let the sale proceed on an unreviewed

        # revenue account, and never silently pick another account.

        log.warning(

            "ledger_decision_invalid",

            organization_id=str(organization_id),

            decision=str(decision)[:20],

        )

        general = await rls.find_general_revenue(organization_id)
        rev_parent = await rls.find_parent_revenue(
            organization_id, item_description=label or item
        )

        parent_name = (rev_parent or general or {}).get("name") or rls.REVENUE_PARENT_NAME
        fallback_leaf_name = (general or rev_parent or {}).get("name") or parent_name

        proposed = rls.suggest_ledger_name(label) if label else "a new ledger"

        rejected = str(named or decision).strip()[:80]

        return {

            "question": (

                f"Revenue ledger check: your answer \"{rejected}\" could not "

                f"be applied — it does not match exactly one existing revenue "

                f"account in your chart. Create a dedicated ledger "

                f"'{proposed}' under '{parent_name}' so this revenue is "

                f"reported separately? Reply YES to create it, or reply with "

                f"the exact name of an existing revenue account to use instead."

            ),

            # Plain strings — the frontend renders each as a tappable chip.

            "options": [

                f"Create '{proposed}' under {parent_name}",

                f"Use the existing '{fallback_leaf_name}' account",

            ],

        }



    if not await rls.needs_review(organization_id, item, decision):

        return None



    # LLM-guided CA proposal: checks chart for closely related existing account

    # vs. creating a dedicated sub-category for separate stream reporting

    proposal = await rls.propose_revenue_structure_with_llm(

        organization_id, item, orchestrator=get_client()

    )

    proposed = proposal.get("dedicated_name") or (rls.suggest_ledger_name(label) if label else "a new ledger")

    parent_name = proposal.get("parent_name") or rls.REVENUE_PARENT_NAME

    related_name = proposal.get("related_existing_name") or parent_name

    reasoning_text = proposal.get("reasoning", "")



    return {

        "question": (

            f"Revenue ledger check: nothing is recorded against '{label}' yet. "

            f"{reasoning_text} "

            f"Create a dedicated sub-category '{proposed}' under '{parent_name}' so "

            f"this revenue is reported separately? Reply YES to create it, or "

            f"use the existing '{related_name}' account."

        ),

        # AgentResponse.options is List[str] — the frontend renders each entry

        # as a tappable chip and calls opt.trim() on it.  Emitting

        # {"value": ..., "label": ...} dicts here raised a Pydantic

        # ValidationError ("Input should be a valid string [type=string_type,

        # input_value={'value': 'yes', 'label': ...}]") that failed the WHOLE

        # session, and would also have thrown a TypeError in the browser.

        # The planner's decision parser accepts these labels: "Create ..."

        # -> CREATE, anything else -> USE_EXISTING.

        "options": [

            f"Create '{proposed}' under {parent_name}",

            f"Use the existing '{related_name}' account",

        ],

    }





_PHASE_STATUS_MAP: Dict[ExecutionStatus, tuple] = {

    ExecutionStatus.RECEIVED: ("PENDING", False),

    ExecutionStatus.INTERPRETING: ("PLANNING", False),

    ExecutionStatus.PLANNING: ("PLANNING", False),

    ExecutionStatus.CONTEXT_LOADING: ("PLANNING", False),

    ExecutionStatus.AWAITING_CLARIFICATION: ("WAITING_FOR_USER", False),

    ExecutionStatus.AWAITING_CONFIRMATION: ("WAITING_FOR_USER", False),

    ExecutionStatus.VALIDATING: ("EXECUTING", False),

    ExecutionStatus.EXECUTING: ("EXECUTING", False),

    ExecutionStatus.VERIFYING: ("EXECUTING", False),

    ExecutionStatus.COMPLETED: ("COMPLETED", True),

    ExecutionStatus.FAILED: ("FAILED", True),

    ExecutionStatus.CANCELLED: ("CANCELLED", True),

    ExecutionStatus.REJECTED: ("CANCELLED", True),

}





# ---------------------------------------------------------------------------

# Confirmation disclosure — the user must be told WHAT WILL HAPPEN before

# approving: transaction, amount, party, and every entity that will be

# created (supplier/customer/account/document).  A bare intent label is NOT

# sufficient disclosure.

# ---------------------------------------------------------------------------



_CASH_INTENTS = {"record_cash_purchase", "record_cash_sale"}

# Party ledgers are NEVER required for cash transactions (one-off-cash

# rule): the named party is informational and must not be created.

_CASH_BLOCKED_PARTY_TOOLS = {"create_supplier", "create_customer"}





def cash_party_creation_blocked(intent: str, tool_name: str) -> bool:

    """True when a party-creation tool must be refused for a cash intent."""

    return (intent in _CASH_INTENTS

            and tool_name in _CASH_BLOCKED_PARTY_TOOLS)





def event_prohibited_tools(

    prohibited_actions: Optional[List[Dict[str, str]]]

) -> set:

    """Tool slugs forbidden by the event's PROHIBITED-ACTION analysis.



    Generic negative-reasoning enforcement: the refusal set is derived

    from the economic-event profile (cash ⇒ no party ledger; SERVICE ⇒ no

    inventory movement; expense ⇒ no capitalisation; REPORTING ⇒ no

    mutations) — never from per-scenario special cases.

    """

    from app.reasoning import (

        EconomicEvent,

        EventProfile,

        ProhibitedAction,

        prohibited_tool_names,

    )



    profile = EventProfile(

        event=EconomicEvent.UNKNOWN,

        intent="",

        affected={},

        prohibited=[

            ProhibitedAction(

                action=(a or {}).get("action", ""),

                reason=(a or {}).get("reason", ""),

            )

            for a in (prohibited_actions or [])

        ],

    )

    return prohibited_tool_names(profile)





# Party-creation slugs: the ONLY tools the shortlist guard may refuse with

# the historical duplicate-party wording (the case that guard was written

# for — a search already resolved the party).

_PARTY_CREATE_TOOLS = frozenset({"create_supplier", "create_customer"})





def excluded_tool_refusal(tool_name: str, intent: str) -> Dict[str, str]:

    """FIX-2: accurate refusal for a shortlist-disabled tool.



    RC-2 (production 2026-09-24, "3 computers" incident): a single guard

    refused EVERY excluded tool with the party-duplicate message —

    ``register_fixed_asset`` failed with "an existing record was already

    found for this party" for a party that never existed in the request.

    Party creation keeps its historical wording (byte-identical); every

    other excluded tool gets an honest not-permitted-for-this-intent

    refusal.  Pure — unit tested directly.

    """

    if tool_name in _PARTY_CREATE_TOOLS:

        return {

            "success": False,

            "error": (

                "BUSINESS_RULE_VIOLATION: an existing record was "

                "already found for this party — reuse it. Creating "

                "a duplicate is forbidden."

            ),

            "error_category": "BUSINESS_RULE_VIOLATION",

        }

    return {

        "success": False,

        "error": (

            f"BUSINESS_RULE_VIOLATION: {tool_name} is not part of the "

            f"'{intent}' transaction's permitted toolset — it was "

            "excluded from this plan. Record the event with the tools "

            "that match its accounting intent, or ask the user to "

            "confirm a different treatment."

        ),

        "error_category": "BUSINESS_RULE_VIOLATION",

    }





def sync_excluded_with_plan(

    planned: Sequence[Any], excluded_tools: Optional[set]

) -> Optional[set]:

    """A tool the PLAN carries must be EXECUTABLE on this turn.



    ``excluded_for_intent`` re-derives the exclusion set on EVERY ``execute()``

    turn, but ``create_account`` can enter the plan through the user's APPROVED

    confirmation: the prerequisite-ledger injection is frozen into the snapshot

    (``APPROVED_PLAN_REUSED: [create_account, register_fixed_asset]``) and the

    approval turn SKIPS the nature probes (``include_nature_probes=False``), so

    the injection never re-runs and its ``discard`` never happens — the

    executor then refused the very call the user approved (production

    2026-10-02, session a6dae819, 8m42s after a5795dd deployed:

    ``BUSINESS_RULE_VIOLATION: create_account is not part of the

    'register_fixed_asset' transaction's permitted toolset``).



    Plan-driven and deliberately narrow: only ``create_account`` is

    un-excluded, and only when the plan actually carries it — a plan-driven

    tool is by definition part of THIS transaction's toolset.

    """

    if excluded_tools is None:

        return None

    for call in planned or ():

        if getattr(call, "tool_name", "") == "create_account":

            excluded_tools.discard("create_account")

    return excluded_tools





def plan_conflict_tools(

    *,

    planned_names: Sequence[str],

    prohibited_actions: Optional[List[Dict[str, str]]],

    unpermitted: Any = (),

    batch: bool = False,

) -> set:

    """FIX-6 decision: which planned tools can NEVER execute, when NOTHING

    in the plan remains executable.



    Fail-closed BEFORE the user is asked to approve a plan that execution

    would refuse (production 2026-09-24: a plan whose ONLY tool was

    prohibited for its own event profile was frozen into a confirmation

    and detonated on the approval turn).  Partial tolerance is preserved:

    when at least one planned tool can still execute the set is empty and

    the executor gates refuse individual tools exactly as before.  Batch

    plans keep their existing sub-intent handling (never flagged here).

    Pure — unit tested directly.

    """

    if batch:

        return set()

    names = {str(n) for n in (planned_names or [])}

    if not names:

        return set()

    blocked = names & (

        event_prohibited_tools(prohibited_actions) | set(unpermitted or ())

    )

    if blocked and not (names - blocked):

        return blocked

    return set()







def party_resolved_in_search(

    result_data: Any, entity_name: Optional[str]

) -> bool:

    """True when a successful supplier/customer search resolved the named party.



    Used by the executor to disable the corresponding creation tool

    (reasoning-level fix): once the party exists, the model must reuse it

    and is no longer offered the creation tool.



    Delegates to :func:`app.reasoning.classify_party_match`, which also

    distinguishes EXACT / RESOLVED_PARTIAL / AMBIGUOUS / NONE so the

    executor can detect multiple-candidate ambiguity instead of silently

    reusing an arbitrary "first hit".

    """

    from app.reasoning import PartyMatchState, classify_party_match



    state, _matches = classify_party_match(result_data, entity_name)

    return state in (

        PartyMatchState.EXACT,

        PartyMatchState.RESOLVED_PARTIAL,

        PartyMatchState.AMBIGUOUS,

    )





def party_search_directive(

    state: "PartyMatchState", entity_name: Optional[str], created_tool: str

) -> str:

    """Executor directive fed back to the model after a party search."""

    from app.reasoning import PartyMatchState



    if state is PartyMatchState.AMBIGUOUS:

        return (

            f"Several existing records partially match "

            f"'{entity_name}' and none is an exact match. Do NOT guess and "

            f"do NOT create a duplicate: either confirm with the user which "

            f"existing record to use, or record the transaction without the "

            f"party ledger when the transaction type allows it. "

            f"{created_tool} has been disabled for this request."

        )

    if state is PartyMatchState.EXACT:

        return (

            f"An exact existing record for '{entity_name}' was found above — "

            f"reuse its authoritative id. {created_tool} has been disabled "

            "for this request."

        )

    return (

        f"An existing record for '{entity_name}' was found above — reuse it. "

        f"{created_tool} has been disabled for this request."

    )







def _reasoning_disclosure(reasoning) -> str:

    """The user-facing disclosure of an ACCEPTED LLM accounting proposal.



    The proposal came from a model that inspected the live books, so the user

    is shown THAT accounting reading — the interpretation, the records it

    affects, the proposed impact, what deliberately will not change, the

    remaining uncertainty and the exact confirmation sentence — instead of the

    planner's keyword-intent summary.

    """

    proposal = getattr(reasoning, "proposal", None) or {}

    if not proposal:

        return ""

    parts: list = []

    interpretation = str(proposal.get("interpretation") or "").strip()

    if interpretation:

        parts.append(interpretation)

    affected = proposal.get("affected_records") or []

    if affected:

        parts.append("Affected: " + "; ".join(str(x) for x in affected[:6]))

    impact = proposal.get("accounting_impact") or []

    for entry in impact[:6]:

        if not isinstance(entry, dict):

            continue

        account = str(entry.get("account") or "").strip()

        for side, verb in (("debit", "Dr"), ("credit", "Cr")):

            value = entry.get(side)

            if value in (None, ""):

                continue

            try:

                shown = f"{float(value):,.2f}"

            except (TypeError, ValueError):

                shown = str(value)

            parts.append(f"{verb} {account} {shown}".strip())

    not_affected = proposal.get("not_affected") or []

    if not_affected:

        parts.append(

            "Not affected: " + "; ".join(str(x) for x in not_affected[:6])

        )

    uncertainty = proposal.get("unresolved_uncertainty") or []

    if uncertainty:

        parts.append(

            "Still uncertain: " + "; ".join(str(x) for x in uncertainty[:6])

        )

    confirmation = str(proposal.get("confirmation") or "").strip()

    if confirmation:

        parts.append(confirmation)

    return "\n".join(parts)





async def _maybe_missing_bank_account_clarification(
    *,
    organization_id: uuid.UUID,
    session_id: uuid.UUID,
    intent: str,
    entities: Dict[str, Any],
    log_step_fn=None,
) -> Optional[AgentResponse]:
    """Deterministically ask before posting/confirming a BANK payment when 0 bank_accounts exist."""
    if intent not in ("record_payment", "record_supplier_payment"):
        return None
    if "BANK" not in str((entities or {}).get("payment_method") or "").upper():
        return None
    if (entities or {}).get("bank_account_id"):
        return None
    try:
        from app.repositories import bank_repository as _mb_bank_repo
        _mb_banks = await _mb_bank_repo.list_bank_accounts(organization_id, is_active=True, limit=10) or []
    except Exception:
        return None
    if _mb_banks != []:
        return None
    _bank_q = (
        "You don't have any bank accounts set up yet in Banking. "
        "Would you like to record this payment from **Cash in Hand** instead, "
        "or set up a bank account first?"
    )
    _bank_opts = [
        "Pay from Cash in Hand instead",
        "Create a new bank account",
    ]
    _bank_ld = None
    try:
        from app.living_draft import build_living_draft
        _bank_ld = build_living_draft(
            intent=intent,
            entities=entities or {},
            missing_fields=["payment_type"],
            session_phase="AWAITING_CLARIFICATION",
        ).to_dict()
    except Exception:
        pass
    await asyncio.gather(
        create_clarification(
            session_id=session_id,
            question=_bank_q,
            required_fields=["payment_type"],
            options=_bank_opts,
            reason=json.dumps({
                "intent": intent,
                "extracted_entities": entities or {},
                "missing_fields": ["payment_type"],
            }),
        ),
        _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION),
    )
    if log_step_fn is not None:
        await log_step_fn(session_id, "AWAITING_CLARIFICATION", {
            "source": "missing_bank_account",
            "intent": intent,
        })
    return AgentResponse(
        status=ExecutionStatus.AWAITING_CLARIFICATION,
        execution_id=session_id,
        question=_bank_q,
        options=_bank_opts,
        question_options=[[{"value": o, "label": o} for o in _bank_opts]],
        required_information=["payment_type"],
        requires_user_input=True,
        living_draft=_bank_ld,
        data={"living_draft": _bank_ld} if _bank_ld else None,
    )


def _confirmation_summary(plan, *, document_type: Optional[str] = None) -> str:

    """Human-readable disclosure of what approval will execute."""

    entities = getattr(plan, "extracted_entities", None) or {}

    if document_type and "transaction draft voucher" not in document_type.lower():
        bits: list = [document_type]
    else:
        intent_label = str(plan.intent or "").replace("_", " ").strip()
        if re.match(
            r"^(record|create|post|update|delete|reverse|dispose|register|issue|pay|receive|transfer)\b",
            intent_label,
            re.IGNORECASE,
        ):
            bits = [intent_label]
        else:
            bits = [f"record {intent_label}"]

    _imp_amt = entities.get("impairment_loss")
    _reval_delta = entities.get("revaluation_delta")
    amount = _imp_amt if _imp_amt is not None else (_reval_delta if _reval_delta is not None else entities.get("amount"))

    if amount is not None:

        try:

            _amt_f = abs(float(amount))
            if _amt_f > 0:
                bits.append(f"amount {_amt_f:,.0f} PKR")

        except (TypeError, ValueError):

            pass

    if getattr(plan, "entity_name", None):

        bits.append(f"party: {plan.entity_name}")

    tools = set(getattr(plan, "potential_tools", None) or [])

    creations: list = []

    if "create_supplier" in tools:

        creations.append(

            f"supplier '{plan.entity_name}' if it does not already exist")

    if "create_customer" in tools:

        creations.append(

            f"customer '{plan.entity_name}' if it does not already exist")

    if "create_account" in tools:

        creations.append(

            "a new chart-of-accounts account if none suitable exists")

    if "create_purchase_bill" in tools:

        creations.append("a purchase bill")

    if "create_invoice" in tools:

        creations.append("a sales invoice")

    if "create_expense" in tools:

        creations.append("an expense record")

    if creations:

        bits.append("will create: " + "; ".join(creations))

    if "credit" in plan.intent:

        bits.append("a payable/receivable balance will be recorded")

    return "Pending confirmation — " + "; ".join(bits) + "."





async def _depreciation_policy_gate(

    *, session_id: uuid.UUID, execution_plan

) -> Optional[AgentResponse]:

    """ASSET-ACQUISITION POLICY (material, never guessed) — asked BEFORE PHASE 5.



    ``plan_incomplete`` only fires for plans with NO financial mutation, so a

    RESOLVED ``register_fixed_asset`` (the R5 fast path) used to reach the

    confirmation snapshot with useful life / method / salvage unanswered:

    ``register_asset`` then silently applied its own defaults (STRAIGHT_LINE,

    no schedule) and the user never saw a depreciation question.  A registered

    asset with no policy is undisposable later — its book value can never be

    corrected — so the policy is material and is asked BEFORE the plan is

    snapshotted, as ONE consolidated round (``planner._missing_fields`` has

    already computed what is missing; an explicit decline settles it too).



    Returns ``None`` when the policy is complete, declined, or the plan is

    not an acquisition — then PHASE 5 continues unchanged.

    """

    if str(getattr(execution_plan, "intent", "") or "") != "register_fixed_asset":

        return None

    ents = getattr(execution_plan, "extracted_entities", None) or {}

    if ents.get("depreciation_declined"):

        return None

    missing = [

        f

        for f in (getattr(execution_plan, "missing_fields", None) or [])

        if f in ("useful_life_years", "depreciation_method", "salvage_value")

    ]

    if not missing:

        return None



    from app.planner import human_questions_for_missing



    lines = human_questions_for_missing(

        "register_fixed_asset", missing, ents, limit=3

    )

    question = " ".join(f"{i + 1}) {q}" for i, q in enumerate(lines))

    try:

        _dep_snap = json.dumps({
            "intent": str(getattr(execution_plan, "intent", "") or "register_fixed_asset"),
            "extracted_entities": ents,
            "missing_fields": list(missing),
        })
        clar = await create_clarification(

            session_id=session_id,

            question=question,

            required_fields=list(missing),

            reason=_dep_snap,

        )

        question = clar.get("question", question)

    except Exception as exc:  # noqa: BLE001 — asking is not optional

        log.warning(

            "agent.depreciation_policy_clarification_failed",

            session_id=str(session_id),

            error=str(exc)[:200],

        )

    await _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION)

    await _log_step(

        session_id,

        "AWAITING_CLARIFICATION",

        {

            "source": "asset_depreciation_policy",

            "fields": list(missing),

            "question": question[:300],

        },

    )

    return AgentResponse(

        status=ExecutionStatus.AWAITING_CLARIFICATION,

        execution_id=session_id,

        question=question,

        required_information=list(missing),

        requires_user_input=True,

    )





async def _account_rescue_question(

    *,

    session_id: uuid.UUID,

    organization_id: uuid.UUID,

    execution_plan,

    failures,

    prior_qa,

    require_no_successful_writes: bool = True,

) -> Optional[AgentResponse]:

    """EXECUTION-AGENT LOOP (rescue): account-DETERMINATION failures become

    the account-creation clarification instead of a dead-end FAILED run.



    Fires only when: every failure is an account-gap error; no creation is

    confirmed yet; the merge-contract question was not asked this

    conversation; clarification rounds remain; and (optionally) no WRITE

    has succeeded — a posted mutation is never re-run behind the user's

    back.  Returns None → the normal FAILED path continues unchanged.

    """

    from app.account_resolution import (

        gap_already_asked,

        gap_from_execution_failure,

        is_account_resolution_error,

        options_for_gap,

        question_for_gap,

    )



    if not failures or not require_no_successful_writes:

        return None

    if not all(

        is_account_resolution_error(getattr(tr, "error", "") or "")

        for tr in failures

    ):

        return None

    entities = getattr(execution_plan, "extracted_entities", None) or {}

    if str(entities.get("create_account") or "").strip():

        return None

    if gap_already_asked(prior_qa) or _count_clarification_turns(prior_qa) >= MODEL_MAX_CLARIFICATION_ROUNDS:

        return None

    gap = gap_from_execution_failure(

        [getattr(tr, "error", "") or "" for tr in failures],

        entities=entities,

        intent=getattr(execution_plan, "intent", "") or "",

    )

    if gap is None:

        return None

    question = question_for_gap(gap)

    try:

        clarification = await create_clarification(

            session_id=session_id,

            question=question,

            required_fields=["account_configuration"],

        )

        question = clarification.get("question", question)

    except Exception as exc:  # noqa: BLE001 — asking is not optional

        log.warning(

            "agent.account_rescue_clarification_failed",

            session_id=str(session_id),

            error=str(exc)[:200],

        )

    options = options_for_gap(gap)

    await _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION)

    await _log_step(session_id, "AWAITING_CLARIFICATION", {

        "source": "account_creation_rescue",

        "gap": {"name": gap.name, "account_type": gap.account_type,

                "source": gap.source},

        "question": question[:300],

    })

    return AgentResponse(

        status=ExecutionStatus.AWAITING_CLARIFICATION,

        execution_id=session_id,

        question=question,

        options=options,

        question_options=[[{"value": o, "label": o} for o in options]],

        required_information=["account_configuration"],

        requires_user_input=True,

    )





# ---------------------------------------------------------------------------

# deterministic report fast-path.  Standard reports and

# simple lookups skip the LLM entirely: the planner's intent is enough to

# call the read-only reporting tools directly and format the rows with

# deterministic code.  Step data records BYPASS_LLM so the audit trail

# honestly shows no model was involved.

# ---------------------------------------------------------------------------

_REPORT_FAST_TOOLS = {

    "generate_trial_balance": "get_trial_balance",

    "generate_balance_sheet": "get_balance_sheet",

    "generate_profit_loss": "get_profit_loss",

    "generate_cash_flow": "get_cash_flow",

    "generate_general_ledger": "get_general_ledger",

    "list_expenses": "list_expenses",

    "list_bank_accounts": "list_bank_accounts",

}

_PARTY_LEDGER_FAST = {

    # intent: (search tool, ledger tool, entity field, id argument)

    "customer_balance": ("search_customer", "get_customer_ledger", "customer_name", "customer_id"),

    "supplier_balance": ("search_supplier", "get_supplier_ledger", "supplier_name", "supplier_id"),

}

# Tiered routing: these intents are simple lookups.  When

# they reach the model at all (fast-path did not apply), they get a light

# output budget instead of the full mutation-sized one.

_LIGHT_BUDGET_INTENTS = set(_REPORT_FAST_TOOLS) | set(_PARTY_LEDGER_FAST)

_FAST_PATH_NUM_KEYS = (

    "debit", "credit", "total", "balance", "amount", "net",

    "inflow", "outflow", "opening_balance", "closing_balance",

)



_FAST_PATH_TITLES = {

    "generate_trial_balance": "Trial Balance",

    "generate_balance_sheet": "Balance Sheet",

    "generate_profit_loss": "Profit & Loss",

    "generate_cash_flow": "Cash Flow",

    "generate_general_ledger": "General Ledger",

    "list_expenses": "Expense Details",

    "list_bank_accounts": "Bank Accounts",

    "customer_balance": "Customer Ledger",

    "supplier_balance": "Supplier Ledger",

}





def _fmt_num(value: Any) -> str:

    try:

        return f"{float(value):,.2f}"

    except (TypeError, ValueError):

        return str(value)





def _format_report_rows(rows: Any) -> str:

    """Deterministic row rendering for the fast-path (never an LLM)."""

    lines: List[str] = []

    for row in rows or []:

        if not isinstance(row, dict):

            continue

        label = (

            row.get("account_name") or row.get("name") or row.get("description")

            or row.get("account") or "row"

        )

        code = row.get("account_code") or row.get("code")

        head = f"{code} {label}" if code else str(label)

        parts: List[str] = [

            f"{k.replace('_', ' ')} {_fmt_num(row[k])}"

            for k in _FAST_PATH_NUM_KEYS

            if row.get(k) is not None

        ]

        extra = row.get("activity") or row.get("type") or row.get("status")

        if extra:

            parts.insert(0, str(extra))

        lines.append(f"- {head}" + (": " + "; ".join(parts) if parts else ""))

    return "\n".join(lines)





def _party_exact_matches(data: Any, name: str) -> List[Dict[str, Any]]:

    """Exact case-insensitive name matches from a party search result."""

    if isinstance(data, dict):

        rows = (

            data.get("results") or data.get("customers")

            or data.get("suppliers") or data.get("data") or []

        )

    else:

        rows = data or []

    low = (name or "").strip().lower()

    return [

        r for r in rows

        if isinstance(r, dict)

        and (r.get("name") or "").strip().lower() == low

    ]





async def _load_org_preferences(organization_id: uuid.UUID) -> Dict[str, str]:

    """Load learned org preferences; best-effort, {} on failure."""

    try:

        from app.services import preference_service



        return await preference_service.get_all_preferences(organization_id)

    except Exception as exc:  # noqa: BLE001 - defaults must never block a run

        log.warning("agent.org_preferences_load_failed", error=str(exc)[:200])

        return {}





async def _preamble_side_effects(

    *,

    session_id: uuid.UUID,

    organization_id: uuid.UUID,

    user_id: uuid.UUID,

    prior_qa: List[Dict[str, str]],

) -> Dict[str, str]:

    """P0-④ (forensic report ④): preamble side-effects as ONE gather.



    (1) SUPERSEDE — a new request closes this user's earlier non-terminal

        runs; without it the abandoned row stays WAITING_FOR_USER for ever

        and reattach reports a live "waiting for your answer" banner right

        after a COMPLETED run. Best-effort: never blocks the run.

    (2) HISTORY SEED — carry this conversation's answered Q&A into the new

        session (BULK — one round-trip, P0-④) so nothing is re-asked.

    (3) PREFERENCE CAPTURE — remember the last preference-shaped answer

        (best-effort, never blocks the run).

    (4) ORG DEFAULTS — learned preferences for reasoning/planner/context.



    All four are independent once session_id exists: 4 sequential RTs → 1

    (measured preamble ~4.2s; report target ~1.5s). Ordering that depends

    on session_id is preserved (the session row is created before this is

    awaited); AWAITING_*/FAILED durable writes happen LATER and stay

    awaited inline in _log_step. Returns (4)'s dict for every consumer.

    """

    coros: List[Any] = [

        _close_superseded_sessions(

            organization_id, user_id, keep_session_id=session_id

        ),

        seed_clarification_history(session_id, prior_qa),

        _load_org_preferences(organization_id),

    ]

    if prior_qa:

        last_qa = prior_qa[-1] or {}

        from app.services import preference_service



        coros.append(

            preference_service.record_answer_preference(

                organization_id,

                last_qa.get("question") or "",

                last_qa.get("answer") or "",

            )

        )

    results = await asyncio.gather(*coros)

    # Positional: org-preferences is always the third coroutine.

    org_prefs = results[2]

    return org_prefs if isinstance(org_prefs, dict) else {}





def _preference_memory_hint(

    org_prefs: Dict[str, str],

    questions: List[str],

    *,

    amount: Optional[float] = None,

) -> str:

    """Clarification-memory hint.



    When a pending question is preference-shaped AND the org already has a

    learned value, offer it inside the question text ("previously: cash -

    reply SAME to reuse") - one round, no extra calls.

    Never nudge CASH on high-value (>= 25,000 PKR) transactions.

    """

    from app.services import preference_service



    for q in questions or []:

        key = preference_service.preference_key_for_question(q)

        val = org_prefs.get(key) if key else None

        if not val:

            continue

        if (

            key in ("payment_method", "payment_type")

            and str(val).strip().upper() == "CASH"

            and amount is not None

            and amount >= 25000.0

        ):

            continue

        return f"previously: {val} - reply SAME to reuse"

    return ""





async def _try_report_fast_path(

    *,

    execution_plan: ExecutionPlan,

    session_id: uuid.UUID,

    organization_id: uuid.UUID,

    user_id: uuid.UUID,

    auth: Optional[AuthContext],

) -> Optional[AgentResponse]:

    """Run a deterministic report/lookup without any LLM involvement.



    Returns ``None`` whenever the request is NOT a plain deterministic

    report (unknown shape, missing/ambiguous party) so the normal model

    path handles it - the fast-path never guesses.

    """

    intent = execution_plan.intent

    calls: List[ToolCall] = []



    tool_slug = _REPORT_FAST_TOOLS.get(intent)

    if tool_slug:

        args: Dict[str, Any] = {}

        ents = execution_plan.extracted_entities or {}

        if intent in ("generate_general_ledger", "list_expenses"):

            if ents.get("date_from"):

                args["from_date"] = ents["date_from"]

            if ents.get("date_to"):

                args["to_date"] = ents["date_to"]

        calls.append(ToolCall(tool_name=tool_slug, arguments=args))

    elif intent in _PARTY_LEDGER_FAST:

        search_slug, ledger_slug, name_field, id_arg = _PARTY_LEDGER_FAST[intent]

        name = (execution_plan.extracted_entities or {}).get(name_field)

        if not name:

            return None  # no party named - the normal path resolves/asks

        search_res = await route_tool_call(

            ToolCall(tool_name=search_slug, arguments={"query": str(name), "limit": 25}),

            organization_id=organization_id,

            user_id=user_id,

            session_id=session_id,

            auth=auth,

        )

        matches = (

            _party_exact_matches(search_res.data, str(name))

            if search_res.success else []

        )

        if len(matches) != 1:

            # Zero or multiple matches: NEVER first-hit.  The normal model

            # path surfaces the ambiguity to the user.

            return None

        calls.append(ToolCall(

            tool_name=ledger_slug,

            arguments={id_arg: str(matches[0]["id"])},

        ))

    else:

        return None



    await _log_step(session_id, "EXECUTING_TOOLS", {

        "BYPASS_LLM": True,

        "fast_path": True,

        "tools": [c.tool_name for c in calls],

    })



    results: List[ToolResult] = []

    for call in calls:

        results.append(await route_tool_call(

            call,

            organization_id=organization_id,

            user_id=user_id,

            session_id=session_id,

            auth=auth,

        ))



    failed = [r for r in results if not r.success]

    if failed:

        await _log_step(session_id, "TOOL_FAILURE", {

            "BYPASS_LLM": True,

            "tool": failed[0].tool_name,

            "error": (failed[0].error or "")[:300],

        })

        await _update_status(session_id, ExecutionStatus.FAILED)

        await create_execution_result(

            session_id=session_id,

            result_data={

                "error": failed[0].error or "report failed",

                "tool": failed[0].tool_name,

                "BYPASS_LLM": True,

            },

            summary=f"Report failed: {failed[0].tool_name}",

            action_type=intent,

            verification_status="FAILED",

            status="FAILED",

        )

        return AgentResponse(

            status=ExecutionStatus.FAILED,

            execution_id=session_id,

            action=intent,

            summary=f"The {intent} could not be completed: {failed[0].error}",

            verification_status="FAILED",

            data={"bypass_llm": True},

        )



    all_rows: List[Dict[str, Any]] = []

    for r in results:

        if isinstance(r.data, list):

            all_rows.extend(r.data)

        elif isinstance(r.data, dict):

            inner = r.data.get("rows") or r.data.get("results") or r.data.get("data")

            if isinstance(inner, list):

                all_rows.extend(inner)

    rows_text = _format_report_rows(all_rows)

    title = _FAST_PATH_TITLES.get(intent, intent.replace("_", " ").title())

    summary = (

        f"{title} - {len(all_rows)} rows (deterministic fast-path, no LLM used)"

        + (f":\n{rows_text}" if rows_text else "")

    )

    if intent == "list_expenses" and all_rows:

        total = 0.0

        for row in all_rows:

            try:

                total += float(row.get("total") or 0)

            except (TypeError, ValueError):

                continue

        summary = (

            f"{title} - {len(all_rows)} expenses, total {total:,.2f}"

            + (f":\n{rows_text}" if rows_text else "")

        )



    await _update_status(session_id, ExecutionStatus.COMPLETED)

    await _log_step(session_id, "COMPLETED", {

        "BYPASS_LLM": True,

        "fast_path": True,

        "rows": len(all_rows),

    })

    await create_execution_result(

        session_id=session_id,

        result_data={

            "summary": summary,

            "tool_count": len(results),

            "rows": len(all_rows),

            "BYPASS_LLM": True,

        },

        summary=summary,

        action_type=intent,

        verification_status="UNVERIFIED",

        status="COMPLETED",

    )

    return AgentResponse(

        status=ExecutionStatus.COMPLETED,

        execution_id=session_id,

        action=intent,

        summary=summary,

        verification_status="UNVERIFIED",

        data={"bypass_llm": True, "rows": len(all_rows)},

    )





def _reasoning_produced_interpretation(reasoning: Any) -> bool:

    """P1-⑥ (forensic latency report ⑥): has THIS request's reasoning stage

    already produced a usable interpretation of the user's sentence?



    True only when the loop RAN (a real outcome exists), did not fail at

    the provider, and returned a non-empty ``understanding`` dict — i.e.

    re-asking the semantic layer for a fresh interpretation would be the

    report's "full interpretation 2x" waste (measured 1-8s on degraded

    turns).

    """

    return bool(

        reasoning is not None

        and not getattr(reasoning, "provider_failed", False)

        and getattr(reasoning, "understanding", None)

    )





def _prefill_from_reasoning(reasoning: Any, preliminary: Any) -> Dict[str, Any]:

    """Extract entities from the LLM reasoning outcome, supplemented by preliminary literals."""

    prefill: Dict[str, Any] = dict(getattr(reasoning, "entities", None) or {})

    literals = (preliminary or {}).get("literals") or {}



    for key in (
        "amount", "transaction_date", "item_description",
        "transaction_purpose", "supplier_name", "customer_name",
        "quantity", "payment_method", "settlement_position", "account_name", "line_items",
        "account_type", "account_code", "product_name", "service_name", "sales_price",
        "bank_name", "employee_name", "project_name",
    ):
        if key not in prefill or prefill[key] in (None, ""):
            val = literals.get(key)
            if val not in (None, ""):
                prefill[key] = val

    decision = getattr(reasoning, "decision", None) or {}
    intent = str(decision.get("intent") or "").strip().lower()
    if intent:
        prefill["semantic_intent"] = intent
    elif (preliminary or {}).get("provisional_intent_hint"):
        prefill["semantic_intent"] = (preliminary or {}).get("provisional_intent_hint")

    treatment = str(decision.get("treatment") or "").strip().upper()
    if treatment:
        prefill["transaction_nature"] = treatment

    if decision.get("economic_event"):
        prefill["economic_event"] = decision["economic_event"]
    elif (preliminary or {}).get("economic_event"):
        prefill["economic_event"] = (preliminary or {}).get("economic_event")

    if decision.get("impact_map"):
        prefill["impact_map"] = decision["impact_map"]
    elif (preliminary or {}).get("impact_map"):
        prefill["impact_map"] = (preliminary or {}).get("impact_map")

    if decision.get("prohibited_actions"):
        prefill["prohibited_actions"] = decision["prohibited_actions"]

    return prefill





def _seed_invoice_reference(preliminary: Any, prefill: Dict[str, Any]) -> None:

    """Carry the intake's INVOICE reference into the plan (PRELIMINARY literal).



    ``preliminary_extraction`` captured the user's own words — the canonical

    ``INV-000011`` or the loose "invoice no.12" — but the literal used to die

    at the PRELIMINARY→PLANNING boundary, so nothing downstream could ever

    see it: every "credit note against invoice …" turn ended at

    plan_incomplete (production 2026-10-15/16, sessions 1063596a / 8191f071 /

    69897b2d / 89713e4e).



    Runs on EVERY path before ``run_planner`` (semantic / bounded understanding

    / reasoning prefill / none) with setdefault semantics: a value a later

    stage grounded still wins, and the model's Phase-4 proposal wins over BOTH

    — its args are what approval-time exact-match resolution validates.  This

    only guarantees the HINT reaches the planner entities, the Phase-4

    ``EXTRACTED ENTITIES`` block, and the materialization alias — Python never

    invents a canonical number.

    """

    ref = (((preliminary or {}).get("literals") or {}).get("invoice_number"))

    if ref and not prefill.get("invoice_number"):

        prefill["invoice_number"] = str(ref).strip()

    # THE BILL TWIN (2026-10-19, debit-note lane): "against purchase bill

    # PUR-000013" extracts into literals.bill_number and must reach the

    # planner entities the same way — the purchase-return builder resolves

    # bill_id from it (exact-match, org-scoped, never invented).

    bill_ref = (((preliminary or {}).get("literals") or {}).get("bill_number"))

    if bill_ref and not prefill.get("bill_number"):

        prefill["bill_number"] = str(bill_ref).strip()

    # THE REASON TWIN (2026-10-19): "with reason wrong item delivered" is

    # the user's own wording and BOTH return tools require it — carry it

    # verbatim so the fast paths never face a reason-less document.

    reason_ref = (((preliminary or {}).get("literals") or {}).get("reason"))

    if reason_ref and not prefill.get("reason"):

        prefill["reason"] = str(reason_ref).strip()


async def _resolve_open_document_reference(
    organization_id: uuid.UUID,
    entities: Dict[str, Any],
) -> None:
    """Pre-resolve invoice or bill references against the tenant's books.

    When a user specifies 'against invoice 12' or 'against bill 5':
    1. Looks up the exact or normalized invoice/bill (e.g. 12 -> INV-000012).
    2. Binds invoice_id / bill_id to guarantee transactional settlement allocation.
    3. Prefills party (customer_name / supplier_name) and outstanding balance (amount)
       so redundant clarification questions are never asked.
    """
    if not isinstance(entities, dict):
        return

    # Document creation / operational setup intents NEVER resolve open bills for settlement
    msg_str = str(entities.get("user_message") or entities.get("original_request") or "").strip()
    msg_l = msg_str.lower()
    intent = str(entities.get("intent") or entities.get("semantic_intent") or entities.get("provisional_intent_hint") or "").lower()
    if intent in (
        "create_purchase_order", "update_purchase_order_status", "update_document_status",
        "create_quotation", "create_invoice", "record_sale", "record_credit_sale",
        "record_purchase", "record_credit_purchase", "create_product", "create_service",
        "create_customer", "create_supplier", "create_employee", "create_project",
        "create_bank_account", "create_account", "create_purchase_bill",
        "record_asset_depreciation", "dispose_fixed_asset", "revalue_fixed_asset",
    ):
        return

    if re.search(r"\b(?:rfq|po|grn)[-_ \t]?\d+\b", msg_l) and not re.search(
        r"\b(?:pay|paid|settle|settlement)\b", msg_l
    ):
        return

    is_creation = any(
        re.search(pat, msg_l)
        for pat in [
            r"\b(?:prepare|create|make|issue|draft|raise|generate|new|open)\s*(?:a\s+)?(?:purchase\s*order|po|rfq|vendor\s*order|quotation|quote|invoice|bill)\b",
            r"\b(?:purchase\s*order|po|rfq)\s+(?:to|for|from|with)\b",
            r"\b(?:invoice|bill|quotation)\s+(?:to|for)\s+[a-zA-Z]",
        ]
    ) and not any(w in msg_l for w in ["pay", "paid", "settle", "settlement", "clear", "against"])
    if is_creation:
        return

    _STOP_WORDS = {"for", "to", "from", "in", "the", "a", "an", "of", "with", "on", "at", "against", "dated", "amounting", "amount", "is", "by", "all", "full", "cash", "bank", "credit"}

    # --- Invoice Resolution ---
    inv_ref = entities.get("invoice_number") or entities.get("invoice_id")
    if not inv_ref:
        m_inv = re.search(r"\b(?:invoice|inv)\s*(?:no\.?|number|#)?\s*([A-Za-z0-9_-]+)\b", msg_str, re.I)
        if m_inv and m_inv.group(1).strip().lower() not in _STOP_WORDS:
            inv_ref = m_inv.group(1).strip()
            entities["invoice_number"] = inv_ref
    if inv_ref and not (entities.get("invoice_id") and entities.get("customer_name") and entities.get("amount")):
        try:
            from app.repositories import invoice_repository
            from app.services import customer_service
            q = str(inv_ref).strip()
            row = None
            try:
                row = await invoice_repository.get_invoice(organization_id, invoice_id=uuid.UUID(q))
            except (ValueError, TypeError):
                row = await invoice_repository.get_invoice_by_number(organization_id, invoice_number=q)
                digits = "".join(ch for ch in q if ch.isdigit())
                if not row and digits:
                    for cand in (f"INV-{int(digits):06d}", f"INV-{digits}", f"INV-00{digits}"):
                        row = await invoice_repository.get_invoice_by_number(organization_id, invoice_number=cand)
                        if row:
                            break
                if not row:
                    invoices = await invoice_repository.list_invoices(organization_id, limit=50)
                    for inv in (invoices or []):
                        inv_num = str(inv.get("invoice_number") or "")
                        if q.lower() in inv_num.lower() or (digits and digits == "".join(ch for ch in inv_num if ch.isdigit())):
                            row = inv
                            break
            if row:
                entities["invoice_id"] = str(row["id"])
                entities["invoice_number"] = str(row.get("invoice_number") or q)
                if row.get("customer_id"):
                    entities.setdefault("customer_id", str(row["customer_id"]))
                    if not entities.get("customer_name"):
                        cust = await customer_service.get(organization_id, customer_id=uuid.UUID(str(row["customer_id"])))
                        if cust and cust.get("name"):
                            c_name = str(cust["name"]).strip()
                            entities["customer_name"] = c_name
                            entities["party_name"] = c_name
                            entities["name"] = c_name
                tot = float(row.get("total") or 0.0)
                paid = float(row.get("amount_paid") or row.get("paid_amount") or 0.0)
                bal = max(0.0, tot - paid)
                if not entities.get("amount") or float(entities.get("amount") or 0.0) <= 0:
                    entities["amount"] = bal if bal > 0 else tot
        except Exception as exc:
            log.warning("agent.resolve_invoice_reference_failed", error=str(exc)[:200])

    # --- Bill Resolution ---
    bill_ref = entities.get("bill_number") or entities.get("bill_id")
    if not bill_ref:
        msg_str = str(entities.get("user_message") or entities.get("original_request") or "")
        m_bill = re.search(r"\b(?:bill|purchase\s*bill|pur)\s*(?:no\.?|number|#)?\s*([A-Za-z0-9_-]+)\b", msg_str, re.I)
        if m_bill and m_bill.group(1).strip().lower() not in _STOP_WORDS:
            bill_ref = m_bill.group(1).strip()
            entities["bill_number"] = bill_ref

    if bill_ref and not (entities.get("bill_id") and entities.get("supplier_name") and entities.get("amount")):
        try:
            from app.repositories import purchase_repository
            from app.services import supplier_service
            from app.database import fetch_one
            q = str(bill_ref).strip()
            row = None
            try:
                row = await purchase_repository.get_purchase_bill(organization_id, bill_id=uuid.UUID(q))
            except (ValueError, TypeError):
                row = await fetch_one("purchase_bills", filters={"bill_number": q, "organization_id": str(organization_id)})
                digits = "".join(ch for ch in q if ch.isdigit())
                if not row and digits:
                    for cand in (f"PUR-{int(digits):06d}", f"BILL-{int(digits):06d}", f"PUR-{digits}", f"BILL-{digits}"):
                        row = await fetch_one("purchase_bills", filters={"bill_number": cand, "organization_id": str(organization_id)})
                        if row:
                            break
                if not row:
                    bills = await purchase_repository.list_purchase_bills(organization_id, limit=50)
                    for b in (bills or []):
                        b_num = str(b.get("bill_number") or "")
                        if q.lower() in b_num.lower() or (digits and digits == "".join(ch for ch in b_num if ch.isdigit())):
                            row = b
                            break
            if row:
                entities["bill_id"] = str(row["id"])
                entities["bill_number"] = str(row.get("bill_number") or q)
                if row.get("supplier_id"):
                    entities.setdefault("supplier_id", str(row["supplier_id"]))
                    if not entities.get("supplier_name"):
                        supp = await supplier_service.get(organization_id, supplier_id=uuid.UUID(str(row["supplier_id"])))
                        if supp and supp.get("name"):
                            s_name = str(supp["name"]).strip()
                            entities["supplier_name"] = s_name
                            entities["party_name"] = s_name
                            entities["name"] = s_name
                tot = float(row.get("total") or 0.0)
                paid = float(row.get("amount_paid") or row.get("paid_amount") or 0.0)
                bal = max(0.0, tot - paid)
                if not entities.get("amount") or float(entities.get("amount") or 0.0) <= 0:
                    entities["amount"] = bal if bal > 0 else tot
        except Exception as exc:
            log.warning("agent.resolve_bill_reference_failed", error=str(exc)[:200])

    # --- Live Multi-Record Disambiguation Harness ---
    try:
        from app.conversation_harness import (
            probe_live_records,
            evaluate_disambiguation_need,
            build_detailed_disambiguation_card,
            resolve_user_selection,
        )

        # Skeptical Check: If bill_id or invoice_id is already set, verify whether it is already fully settled
        from app.repositories import purchase_repository as pur_repo, invoice_repository as inv_repo
        if entities.get("bill_id"):
            try:
                b_row = await pur_repo.get_purchase_bill(organization_id, bill_id=uuid.UUID(str(entities["bill_id"])))
                if b_row:
                    b_tot = float(b_row.get("total") or 0.0)
                    b_paid = float(b_row.get("amount_paid") or 0.0)
                    b_due = max(0.0, b_tot - b_paid)
                    if b_due <= 0.01 or str(b_row.get("status") or "").upper() in ("PAID", "SETTLED"):
                        from app.conversation_harness import DocumentCandidate
                        c_cand = DocumentCandidate(
                            doc_type="bill",
                            id=uuid.UUID(str(b_row["id"])),
                            number=str(b_row.get("bill_number") or ""),
                            doc_date=str(b_row.get("bill_date") or ""),
                            due_date=str(b_row.get("due_date") or "") if b_row.get("due_date") else None,
                            party_id=uuid.UUID(str(b_row["supplier_id"])) if b_row.get("supplier_id") else uuid.uuid4(),
                            party_name=str(entities.get("supplier_name") or "Supplier"),
                            total=b_tot,
                            amount_paid=b_paid,
                            balance_due=0.0,
                            status="PAID",
                            notes=b_row.get("notes"),
                            currency_code=str(b_row.get("currency_code") or "PKR"),
                        )
                        card_text, options = build_detailed_disambiguation_card([c_cand], c_cand.party_name, reason="bill_already_paid")
                        entities["requires_disambiguation"] = True
                        entities["disambiguation_reason"] = "bill_already_paid"
                        entities["disambiguation_question"] = card_text
                        entities["disambiguation_options"] = options
                        return
            except Exception:
                pass
        elif entities.get("invoice_id"):
            try:
                inv_row = await inv_repo.get_invoice(organization_id, invoice_id=uuid.UUID(str(entities["invoice_id"])))
                if inv_row:
                    i_tot = float(inv_row.get("total") or 0.0)
                    i_paid = float(inv_row.get("amount_paid") or 0.0)
                    i_due = max(0.0, i_tot - i_paid)
                    if i_due <= 0.01 or str(inv_row.get("status") or "").upper() in ("PAID", "SETTLED"):
                        from app.conversation_harness import DocumentCandidate
                        c_cand = DocumentCandidate(
                            doc_type="invoice",
                            id=uuid.UUID(str(inv_row["id"])),
                            number=str(inv_row.get("invoice_number") or ""),
                            doc_date=str(inv_row.get("invoice_date") or ""),
                            due_date=str(inv_row.get("due_date") or "") if inv_row.get("due_date") else None,
                            party_id=uuid.UUID(str(inv_row["customer_id"])) if inv_row.get("customer_id") else uuid.uuid4(),
                            party_name=str(entities.get("customer_name") or "Customer"),
                            total=i_tot,
                            amount_paid=i_paid,
                            balance_due=0.0,
                            status="PAID",
                            notes=inv_row.get("notes"),
                            currency_code=str(inv_row.get("currency_code") or "PKR"),
                        )
                        card_text, options = build_detailed_disambiguation_card([c_cand], c_cand.party_name, reason="invoice_already_paid")
                        entities["requires_disambiguation"] = True
                        entities["disambiguation_reason"] = "invoice_already_paid"
                        entities["disambiguation_question"] = card_text
                        entities["disambiguation_options"] = options
                        return
            except Exception:
                pass

        user_reply = entities.get("selected_document_id")
        if not user_reply:
            for qa in (entities.get("prior_qa") or []):
                q_text = str(qa.get("question") or "").lower()
                if ("disambiguation" in q_text or "matching records" in q_text) and qa.get("answer"):
                    user_reply = str(qa["answer"]).strip()
                    break

        ctx = await probe_live_records(organization_id, msg_str, entities)
        all_candidates = [*ctx.matching_bills, *ctx.matching_invoices]

        if user_reply and all_candidates:
            selected = resolve_user_selection(user_reply, all_candidates)
            if selected:
                if selected.doc_type == "bill":
                    entities["bill_id"] = str(selected.id)
                    entities["bill_number"] = selected.number
                    entities["supplier_id"] = str(selected.party_id)
                    entities["supplier_name"] = selected.party_name
                    entities["amount"] = selected.balance_due
                else:
                    entities["invoice_id"] = str(selected.id)
                    entities["invoice_number"] = selected.number
                    entities["customer_id"] = str(selected.party_id)
                    entities["customer_name"] = selected.party_name
                    entities["amount"] = selected.balance_due
                entities["requires_disambiguation"] = False
                return

        if not (entities.get("bill_id") or entities.get("invoice_id")):
            is_amb, reason, candidates = evaluate_disambiguation_need(ctx, msg_str)
            if is_amb and candidates:
                card_text, options = build_detailed_disambiguation_card(candidates, ctx.extracted_party, reason=reason)
                entities["requires_disambiguation"] = True
                entities["disambiguation_reason"] = reason
                entities["disambiguation_question"] = card_text
                entities["disambiguation_options"] = options
            elif reason == "single_open_bill" and candidates:
                selected = candidates[0]
                entities["bill_id"] = str(selected.id)
                entities["bill_number"] = selected.number
                entities["supplier_id"] = str(selected.party_id)
                entities["supplier_name"] = selected.party_name
                entities["balance_due"] = selected.balance_due
                entities["bill_total"] = selected.total
                if not entities.get("amount") or entities.get("in_full"):
                    entities["amount"] = selected.balance_due
            elif reason == "single_open_invoice" and candidates:
                selected = candidates[0]
                entities["invoice_id"] = str(selected.id)
                entities["invoice_number"] = selected.number
                entities["customer_id"] = str(selected.party_id)
                entities["customer_name"] = selected.party_name
                entities["balance_due"] = selected.balance_due
                entities["invoice_total"] = selected.total
                if not entities.get("amount") or entities.get("in_full"):
                    entities["amount"] = selected.balance_due
    except Exception as harness_exc:
        log.warning("agent.harness_probe_failed", error=str(harness_exc)[:200])






async def _resolve_gate_questions(

    *,

    organization_id: uuid.UUID,

    execution_plan: ExecutionPlan,

) -> tuple:

    """P1-⑨ (forensic latency report §5): the four clarification gates

    (party / settlement / catalog / revenue-ledger) are pure read-only

    lookups — run them CONCURRENTLY, then ask in the original deterministic

    order (party → settlement → catalog → revenue) so observable behaviour

    is unchanged while ~3 sequential RTs collapse to ~1 (−0.1-0.3s).

    """

    return tuple(

        await asyncio.gather(

            _party_resolution_question(

                organization_id=organization_id, execution_plan=execution_plan

            ),

            _settlement_check_question(

                organization_id=organization_id, execution_plan=execution_plan

            ),

            _catalog_check_question(

                organization_id=organization_id, execution_plan=execution_plan

            ),

            _revenue_ledger_review_gate(

                organization_id=organization_id, execution_plan=execution_plan

            ),

        )

    )





async def _log_intent_comparison(

    session_id: uuid.UUID, reasoning: Any, legacy_intent: str

) -> None:

    """WAVE A: record MODEL_INTENT vs LEGACY_INTENT (AUDIT_REPORT §8).



    Observation only — it never mutates ``execution_plan.intent``.  Results:



    * ``AGREEMENT`` — model intent is canonical and equals the legacy intent

    * ``DIVERGENT_INTENT`` — model intent is canonical and differs

    * ``MODEL_ABSENT`` — no reasoning outcome, provider failed, or block omitted

    * ``MODEL_NONCANONICAL`` — the model answered with a value outside the

      canonical set: recorded for the metric, never silently accepted

    * ``LEGACY_ABSENT`` — the deterministic path produced no intent



    Payload carries intents and counts only — never chain-of-thought

    (mirrors the progress-endpoint rule, ``main.py:543-549``).  Any failure to

    record must never break the turn it is observing.

    """

    from app.accounting_vocabulary import is_canonical_intent



    decision = getattr(reasoning, "decision", None) or {}

    model_intent = str(decision.get("intent") or "").strip().lower()

    legacy = str(legacy_intent or "").strip().lower()

    if not model_intent:

        result = "MODEL_ABSENT"

    elif not is_canonical_intent(model_intent):

        result = "MODEL_NONCANONICAL"

    elif not legacy:

        result = "LEGACY_ABSENT"

    elif model_intent == legacy:

        result = "AGREEMENT"

    else:

        result = "DIVERGENT_INTENT"

    try:

        await _log_step(session_id, "INTENT_COMPARISON", {

            "result": result,

            "model_intent": model_intent[:64],

            "legacy_intent": legacy[:64],

            "treatment": str(decision.get("treatment") or "")[:40],

            "document_nature": str(decision.get("document_nature") or "")[:40],

            "prerequisites": len(getattr(reasoning, "prerequisites", None) or []),

        })

    except Exception as exc:  # noqa: BLE001 — observation must never break a turn

        log.warning("agent.intent_comparison_failed", error=str(exc)[:200])





def _record_phase_timing(

    store: Dict[str, Any], t0: float, marker: str, extra: Dict[str, Any]

) -> None:

    """P2-⑪: mirror one phase marker into the request timings dict.



    Values are SQL-friendly scalars (bounded strings) so

    ``result_payload.timings`` stays a flat JSON object per request —

    p50/p95 per stage = percentile over these after every change ships.

    """

    snapshot: Dict[str, Any] = {"elapsed_ms": int((time.monotonic() - t0) * 1000)}

    for key, value in (extra or {}).items():

        snapshot[key] = (

            value

            if isinstance(value, (int, float, bool, type(None)))

            else str(value)[:120]

        )

    store[marker] = snapshot





# P2-⑫: whitelists for the reasoning prompt's ORGANIZATION PROFILE /

# ACCOUNTING PERIOD blocks (full rows still flow to build_context — only

# the prompt projection is slimmed).

_ORG_PROFILE_FIELDS = (

    "name", "legal_name", "currency", "base_currency", "country",

    "tax_number", "email", "phone", "address",

)

_FY_FIELDS = ("label", "name", "code", "start_date", "end_date", "is_current")

_PERIOD_FIELDS = ("label", "name", "start_date", "end_date", "status", "is_open")





def _slim_row(

    row: Optional[Dict[str, Any]], fields: Sequence[str]

) -> Dict[str, Any]:

    """Whitelist projection for prompt rendering (never raw timestamps)."""

    if not row:

        return {}

    return {k: row[k] for k in fields if row.get(k) is not None}





def _flatten_period(

    fy: Optional[Dict[str, Any]], period: Optional[Dict[str, Any]]

) -> Dict[str, Any]:

    """Flat, prompt-friendly {fy_*, period_*} dict (empty when unknown)."""

    out: Dict[str, Any] = {}

    for key, value in (fy or {}).items():

        out[f"fy_{key}"] = value

    for key, value in (period or {}).items():

        out[f"period_{key}"] = value

    return out





async def _load_org_facts(

    organization_id: uuid.UUID,

) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:

    """P2-⑫: organization + financial year + open accounting period.



    The reasoning prompt rendered ORGANIZATION PROFILE / ACCOUNTING PERIOD

    as "(none provided)" — risking a wasted evidence round on org/period

    kinds the pipeline could have supplied. Started as a BACKGROUND task at

    execute() entry so it runs concurrently with the preamble (zero added

    serial round-trips); build_context receives the same rows (moved, not

    added — total query count unchanged). Any failure degrades to

    ``(None, None, None)`` and every consumer falls back to fetching (or

    rendering empty) exactly as before.

    """

    from app.repositories import organization_repository



    try:

        org, fy, period = await asyncio.gather(

            organization_repository.get_organization(

                organization_id=organization_id

            ),

            organization_repository.get_current_financial_year(organization_id),

            organization_repository.get_open_accounting_period(organization_id),

        )

        return org, fy, period

    except Exception as exc:  # noqa: BLE001 — facts are best-effort

        log.warning("agent.org_facts_load_failed", error=str(exc)[:200])

        return None, None, None





def _flush_cap_for(close_marker: Optional[str]) -> Optional[float]:

    """P2-⑮ flush policy: ~250ms ONLY for PARKING responses.



    Audit-loss review (report ⑮): the durable AWAITING_*/FAILED rows are

    awaited inline in _log_step and can never be lost; a capped flush only

    risks NON-durable progress rows beyond the cap on a hard serverless

    freeze — observability, never correctness (and the P1-⑤ memo load

    fails soft to a plain refetch). Terminal (COMPLETED/FAILED/REJECTED/

    CANCELLED) and unknown markers keep the report's leave-as-is default:

    the FULL drain.

    """

    if close_marker in ("AWAITING_CLARIFICATION", "AWAITING_CONFIRMATION"):

        return 0.25

    return None





async def _attach_client_ttfb(

    *,

    session_id: uuid.UUID,

    ttfb_ms: float,

    transport: str,

    organization_id: uuid.UUID,

) -> bool:

    """P2-⑪: persist the browser's TTFB as a CLIENT_TTFB step.



    Cold start happens BEFORE the server's ``started_at`` — the browser is

    the only place it is visible. Org-scoped (the session must belong to

    the caller's organisation) and best-effort: returns False instead of

    raising, so observability can never break a client. CLIENT_TTFB is

    unknown to _STEP_TYPE_MAP — ``description`` keeps the marker for SQL

    and the phase defaults to REASON.

    """

    try:

        session = await fetch_one(

            "ai_execution_sessions",

            filters={

                "id": str(session_id),

                "organization_id": str(organization_id),

            },

        )

        if not session:

            return False

        await create_execution_step(

            session_id=session_id,

            step_type="CLIENT_TTFB",

            step_data={

                "ttfb_ms": max(0, int(ttfb_ms)),

                "transport": str(transport)[:16],

            },

        )

        return True

    except Exception as exc:  # noqa: BLE001 — observability never fails

        log.warning("agent.client_ttfb_failed", error=str(exc)[:200])

        return False





def _resolve_declared_aliases_from_evidence(

    calls: List[Any],

    evidence_results: List[Any],

) -> List[Dict[str, Any]]:

    """P1-⑤: replace DECLARED party name-aliases in the frozen plan with

    canonical ids already present in THIS request's own evidence.



    Zero extra queries — the reasoning layer's ``parties`` rows (role, id,

    name) were fetched during this turn. Exact single match per declared

    alias AND role only; otherwise the argument is untouched and the

    approval turn's materialization resolves it exactly as before

    (fail-toward-existing-behaviour). The substitution is recorded as a

    durable step for audit.

    """

    from app.plan_materialization import DECLARED_REFERENCES



    rows: List[Dict[str, Any]] = []

    for res in evidence_results or ():

        if (

            getattr(res, "error", None) is None

            and getattr(res, "kind", "") == "parties"

        ):

            rows.extend(r for r in (res.records or []) if isinstance(r, dict))

    if not rows:

        return []

    replacements: List[Dict[str, Any]] = []

    for call in calls or ():

        tool = getattr(call, "tool_name", None)

        args = getattr(call, "arguments", None)

        if not tool or not isinstance(args, dict):

            continue

        for param, spec in (DECLARED_REFERENCES.get(tool) or {}).items():

            if spec.role not in ("customer", "supplier") or args.get(param):

                continue

            alias = next((a for a in spec.aliases if args.get(a)), None)

            if alias is None:

                continue

            name = str(args.get(alias) or "").strip()

            matches = [

                r

                for r in rows

                if str(r.get("name") or "").strip().lower() == name.lower()

                and str(r.get("role") or "").strip().lower() == spec.role

                and r.get("id")

            ]

            if len(matches) != 1:

                continue  # 0 or ambiguous -> materialization handles it

            args[param] = str(matches[0]["id"])

            args.pop(alias, None)

            replacements.append(

                {

                    "tool": tool,

                    "parameter": param,

                    "alias": alias,

                    "requested": name,

                    "resolved_id": str(matches[0]["id"]),

                }

            )

    return replacements





def _two_call_runtime_enabled(settings: Any) -> bool:

    """STAGE 3 flag — fail-closed; separate from the observation flag."""

    return bool(getattr(settings, "two_call_runtime_enabled", False))





async def _two_call_turn_response(

    session_id: uuid.UUID, outcome: Any

) -> AgentResponse:

    """Map a CANDIDATE-ONLY two-call outcome onto the session (nothing runs).



    The runtime never executes; this translator only records the candidate,

    parks on a genuine clarification need (existing mechanism) or fails

    honestly.  It never falls back to the monolithic interpretation.

    """

    from app.two_call_runtime import (

        AWAITING_CLARIFICATION as _TC_AWAIT,

        CANDIDATE_COMPLETE as _TC_COMPLETE,

        CANDIDATE_READY as _TC_READY,

        CANDIDATE_REFUSAL as _TC_REFUSAL,

    )



    if outcome.status == _TC_AWAIT:

        question = str((outcome.question or {}).get("text") or "").strip() or (

            "I need one more detail before this can be recorded."

        )

        required = list(outcome.required_fields or ["information"])

        clarification = await create_clarification(

            session_id=session_id, question=question, required_fields=required

        )

        await _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION)

        await _log_step(session_id, "AWAITING_CLARIFICATION", {

            "source": "two_call_runtime",

            "question": question[:500],

            "required_information": required,

        })

        authored_payload = None

        try:

            from app.questionnaire import questionnaire_from_authored



            authored = questionnaire_from_authored(

                outcome.question or {}, intent="", known={}

            )

            if authored is not None and not authored.is_empty():

                authored_payload = authored.to_payload()

        except Exception:  # noqa: BLE001 — the park must never fail on shape

            authored_payload = None

        return AgentResponse(

            status=ExecutionStatus.AWAITING_CLARIFICATION,

            execution_id=session_id,

            question=clarification.get("question", question),

            questionnaire=authored_payload,

            required_information=required,

            requires_user_input=True,

        )



    if outcome.status == _TC_READY:

        candidate = dict(outcome.candidate or {})

        await _update_status(session_id, ExecutionStatus.COMPLETED)

        await _log_step(session_id, "COMPLETED", {

            "reason": "two_call_candidate_only",

            "intent": candidate.get("intent"),

            "document_nature": candidate.get("document_nature"),

            "treatment": candidate.get("treatment"),

            "prerequisite_count": candidate.get("prerequisites"),

            "proposed_tools": candidate.get("tools"),

            "note": "STAGE 3 candidate — nothing was executed",

        })

        return AgentResponse(

            status=ExecutionStatus.COMPLETED,

            execution_id=session_id,

            summary=(

                "Two-call candidate interpretation recorded (Stage 3 — nothing "

                f"was executed). Intent: {candidate.get('intent') or '—'}; "

                f"treatment: {candidate.get('treatment') or '—'}; "

                f"prerequisites: {candidate.get('prerequisites') or 0}."

            ),

        )



    if outcome.status == _TC_REFUSAL:

        from app.accounting_reasoning import refusal_text as _refusal_text_fn



        text = _refusal_text_fn(outcome.refusal) or (

            "This request cannot be executed safely as stated."

        )

        await _update_status(session_id, ExecutionStatus.REJECTED)

        await _log_step(session_id, "REFUSED_BY_REASONING", {

            "source": "two_call_runtime", "reason": text,

        })

        return AgentResponse(

            status=ExecutionStatus.REJECTED, execution_id=session_id, summary=text

        )



    if outcome.status == _TC_COMPLETE:

        await _update_status(session_id, ExecutionStatus.COMPLETED)

        await _log_step(session_id, "COMPLETED", {

            "reason": "two_call_already_recorded",

            "note": "candidate only — nothing was executed",

        })

        return AgentResponse(

            status=ExecutionStatus.COMPLETED,

            execution_id=session_id,

            summary=(

                "The decision role reports this is already recorded. "

                "Nothing was executed."

            ),

        )



    await _update_status(session_id, ExecutionStatus.FAILED)

    await _log_step(session_id, "FAILED", {

        "reason": "two_call_runtime_failed",

        "detail": str(outcome.reason or "")[:200],

    })

    return AgentResponse(

        status=ExecutionStatus.FAILED,

        execution_id=session_id,

        summary=(

            "The two-call runtime could not produce a valid accounting "

            "decision. Nothing was recorded; please try again."

        ),

    )





# ---------------------------------------------------------------------------

# CLARIFICATION TELEMETRY — a STABLE contract (clarification.v1)

# ---------------------------------------------------------------------------

# Every clarification event stamps the same keys, so trail analytics can

# measure per-owner park rates, repeat rounds and latency against real

# denominators (RECEIVED = turns; AWAITING_CLARIFICATION = parked turns).

# *source* is the question's OWNER and follows the EXISTING trail values

# (bank_accounts_configuration, account_creation_gap, model,

# plan_incomplete, …) — RENAMING ONE SILENTLY SPLITS THE PRODUCTION

# METRICS; add, never rename.  *branch* sub-labels the classifier gate's

# decisions (nature_4way | config_gap | treatment) and is None for owners

# without sub-branches; coalesce(branch, source) yields every label an

# analytics consumer needs.  Unknown/absent values are stamped as-is,

# never dropped — the trail reports reality.

CLARIFICATION_TELEMETRY_VERSION = "clarification.v1"





def _clarification_telemetry(

    source: str, *, branch: Optional[str] = None, **extra: Any

) -> Dict[str, Any]:

    """The stamped payload for one clarification event (contract above)."""

    return {

        "source": source,

        "branch": branch,

        "telemetry": CLARIFICATION_TELEMETRY_VERSION,

        **extra,

    }





async def execute(

    *,

    user_message: str,

    user_id: uuid.UUID,

    organization_id: uuid.UUID,

    auth: Optional[AuthContext] = None,

    conversation_id: Optional[str] = None,

    clarification_history: Optional[List[Dict[str, Any]]] = None,

    confirmation_granted: bool = False,

    attachments: Optional[List[AttachmentRef]] = None,

    approved_tool_calls: Optional[List[ToolCall]] = None,

    confirmed_intent: Optional[str] = None,

    questionnaire_client: Optional[Any] = None,

) -> AgentResponse:

    """Main entry point — process a user message through the full agent lifecycle.



    ``clarification_history`` carries prior Q&A from earlier rounds of the

    SAME conversation.  It is (a) merged into entity extraction so answered

    questions are never re-asked, and (b) forwarded to Gemini as context.



    ``confirmation_granted`` is set by ``resume_with_confirmation`` after the

    user approved the pending confirmation, so the PHASE 5 gate does not

    re-raise a new confirmation and execution can actually proceed.



    ``approved_tool_calls`` is the plan snapshot the user approved (migration

    079).  When present the tool selection is NOT re-derived — neither the

    deterministic fast path nor the LLM planning call runs — so the executed

    plan is exactly what the user reviewed.



    ``confirmed_intent`` is the confirmation's ``action_type`` — the intent

    the ORIGINAL turn planned and the user approved.  It is re-applied over

    the keyword planner on approved turns (the semantic prefill those turns

    deliberately skip may be what gave the request its intent), so Phase 7/8

    verification keys on the APPROVED economic event, never on a keyword

    guess.

    """



    session_id: Optional[uuid.UUID] = None

    prior_qa: List[Dict[str, str]] = clarification_history or []

    _t0 = time.monotonic()

    # PER-BUSINESS CONTEXT default (2026-10-19): every consumer below reads

    # this block; a path that never reaches the profile build simply passes

    # an empty string (the calls behave exactly as before).

    _profile_block = ""

    # P2-⑪ (forensic report ⑪): structlog phase timings are LOST on Vercel

    # (runtime-logs 404, DEFECT3) — mirror every marker into a per-request

    # dict carried on this task's context; create_execution_result persists

    # it as result_payload.timings (spawned/zero critical-path cost).

    _timings: Dict[str, Any] = {}

    REQUEST_TIMINGS.set(_timings)



    def _phase_elapsed(marker: str, **extra) -> None:

        _record_phase_timing(_timings, _t0, marker, extra)

        log.info(

            "agent.phase_timing",

            phase=marker,

            elapsed=round(time.monotonic() - _t0, 2),

            **extra,

        )



    try:

        # P2-⑫: org/period facts load CONCURRENTLY with the whole preamble

        # (normally finished before the reasoning loop starts — zero added

        # serial round-trips; failure degrades to None below).

        _org_facts_task = asyncio.create_task(_load_org_facts(organization_id))

        # ---- PHASE 1: RECEIVED -------------------------------------------

        session = await create_execution_session(

            organization_id=organization_id,

            user_id=user_id,

            user_message=user_message,

            conversation_id=conversation_id,

        )

        session_id = uuid.UUID(session["id"])
        if conversation_id:
            _SESSION_TO_CID[str(session_id)] = str(conversation_id)

        # Claude-style persistent thread history: when within an active conversation thread,
        # load prior turns so LLM reasoning, entity extraction, and consultative advice
        # retain full conversational context across separate execution sessions.
        if conversation_id and not clarification_history:
            try:
                from app.database import get_conversation_turns
                _past_turns = await get_conversation_turns(str(conversation_id), limit=10)
                _past_turns = [t for t in _past_turns if t.get("session_id") != str(session_id)]
                if _past_turns:
                    for i in range(0, len(_past_turns) - 1, 2):
                        if _past_turns[i].get("role") == "user" and _past_turns[i + 1].get("role") == "assistant":
                            prior_qa.append({
                                "question": _past_turns[i].get("content", ""),
                                "answer": _past_turns[i + 1].get("content", ""),
                            })
            except Exception as _th_exc:
                log.warning("agent.load_conversation_turns_failed", error=str(_th_exc)[:200])

        # P2-⑪: wall-clock start for this session → every step row gets

        # elapsed_ms (stamped synchronously in _log_step, before any spawn).

        if len(_STEP_START) > 512:

            _STEP_START.clear()

        _STEP_START[str(session_id)] = time.monotonic()

        await _log_step(session_id, "RECEIVED", {"message": user_message})



        # P0-④ (forensic report ④): preamble side-effects as ONE gather —

        # supersede abandoned runs + BULK-seed this conversation's Q&A +

        # capture the last preference-shaped answer + load org defaults

        # were 4 sequential round-trips before thinking (measured preamble

        # ~4.2s; report target ~1.5s). Ordering only depends on session_id

        # (created above); AWAITING_*/FAILED durable writes happen later

        # and stay awaited inline in _log_step. Returns org_prefs for the

        # reasoning/planner/build_context consumers — the old sequential

        # load after document extraction is gone.

        org_prefs = await _preamble_side_effects(

            session_id=session_id,

            organization_id=organization_id,

            user_id=user_id,

            prior_qa=prior_qa,

        )



        # ---- PHASE 1b: DOCUMENT / VISION EXTRACTION ------------------------

        # Attachments are processed in-memory by the vision-capable Qwen

        # chain (qwen3-vl-*). The structured extraction becomes FACTUAL

        # CONTEXT appended to the user message — the ERP Agent (planner,

        # classifier, accounting engine), NOT the vision model, decides

        # what the document means operationally.

        if attachments:

            from app.document_extractor import (

                DocumentValidationError,

                extract_attachments,

            )

            try:

                document_context = await extract_attachments(

                    attachments, orchestrator=get_client()

                )

            except DocumentValidationError as exc:

                # User-fixable upload problem — never a provider fallback.

                await _update_status(session_id, ExecutionStatus.FAILED)

                await _log_step(session_id, "FAILED", {"reason": str(exc)[:300]})

                return AgentResponse(

                    status=ExecutionStatus.FAILED,

                    execution_id=session_id,

                    summary=str(exc),

                )

            if document_context:

                user_message = (

                    f"{user_message}\n\n[Attached document information]\n"

                    f"{document_context}"

                )

                # Persist the enriched request so the extracted facts

                # survive clarification/confirmation resume (continuity

                # rule): resume_with_clarification / resume_with_confirmation

                # re-enter execute() with session.user_request as the

                # message — the document context must still be there.

                await update_one(

                    "ai_execution_sessions",

                    row_id=session_id,

                    data={"user_request": user_message},

                )

                await _log_step(session_id, "DOCUMENT_EXTRACTED", {

                    "attachments": len(attachments),

                    "context_chars": len(document_context),

                })



        # ---- PHASE 2: INTERPRETING / PLANNING ----------------------------

        await _update_status(session_id, ExecutionStatus.INTERPRETING)

        # ---- CONSULTATIVE STATUTORY & WHAT-IF INQUIRY FLOOR ----------------
        # Only fast-path purely general textbook/policy questions when no LLM router/reasoning
        # is handling the turn (and no transactional posting cues appear in the message).
        if (
            getattr(settings, "conversational_partner_enabled", True)
            and not attachments
            and not getattr(settings, "accounting_reasoning_enabled", False)
            and not getattr(settings, "llm_router_enabled", True)
        ):
            try:
                from app.consultative_advisory import detect_consultative_query, generate_consultative_advisory
                _has_txn_action = bool(re.search(r"\b(?:paid|bought|purchased|sold|record|post|create|issued)\b", user_message, re.I))
                _consult_topic = None if _has_txn_action else detect_consultative_query(user_message)
                if _consult_topic:
                    _advice = generate_consultative_advisory(
                        topic=_consult_topic,
                        user_message=user_message,
                    )
                    from app.conversational_manager import enrich_frontier_metadata
                    _f_meta = enrich_frontier_metadata(
                        user_message=user_message,
                        entities={"topic": _consult_topic},
                        is_completed=True,
                    )
                    await _update_status(session_id, ExecutionStatus.COMPLETED)
                    await _log_step(session_id, "REASON", {
                        "consultative_topic": _consult_topic,
                        "statutory_ref": _advice.statutory_reference,
                    })
                    await create_execution_result(
                        session_id=session_id,
                        result_data={"advisory": _advice.model_dump(), "frontier": _f_meta},
                        summary=_advice.advisory_markdown,
                        action_type="consultative_advisory",
                        verification_status="VERIFIED",
                        status="COMPLETED",
                    )
                    return AgentResponse(
                        status=ExecutionStatus.COMPLETED,
                        execution_id=session_id,
                        action=_consult_topic,
                        summary=_advice.advisory_markdown,
                        options=_advice.suggested_chips,
                        simulations=_f_meta.get("simulations"),
                        interactive_artifacts=_f_meta.get("interactive_artifacts"),
                        vendor_insights=_f_meta.get("vendor_insights"),
                        next_best_actions=_f_meta.get("next_best_actions"),
                        data={"advisory": _advice.model_dump()},
                    )
            except Exception as _c_fast_err:
                log.warning("agent.consultative_fastpath_failed", error=str(_c_fast_err)[:200])

        # learned org defaults feed the planner as answered-for entities

        # (an explicit user value always wins). P0-④: loaded concurrently

        # in the preamble gather above — no sequential wait here.

        # ---- PHASE 2a: AI-FIRST SEMANTIC UNDERSTANDING ---

        # The user's request goes to the LLM FIRST. The semantic layer

        # (app/semantic_layer.py) understands the BUSINESS MEANING in any

        # natural wording, grounds every fact against the user's own words

        # (verbatim names, traceable numbers/dates, validated enums), and

        # normalization maps that meaning into the ERP's deterministic

        # vocabulary (activity x terms -> intent; role -> party field). The

        # planner then computes missing-information analysis against the

        # MERGED facts, so the questionnaire contains ONLY genuinely

        # missing/ambiguous fields. The keyword regex extractor is the

        # FALLBACK: provider down / timeout / bad JSON -> {} -> regex-only

        # behaviour, unchanged. Deterministic safeguards (auth, validation,

        # balancing, idempotency, confirmation) are NOT AI. Batch

        # (enumerated) requests keep their per-item deterministic protocol.

        # ---- PHASE 2a0: PRELIMINARY EXTRACTION + LLM ACCOUNTING REASONING --

        #   Python extracts ONLY the literal values from the

        # user's own words and labels them PRELIMINARY.  The LLM is then given

        # the request + that preliminary extraction + a closed catalog of

        # read-only evidence lookups, and it decides what to inspect, what to

        # ask, or what to propose.  Python's role in this stage is purely

        # enforcement: evidence kinds/arguments are validated, every read is

        # organization-scoped and permission-checked, proposals must be

        # complete, and nothing executes here.

        #

        # Nothing below replaces the existing pipeline: when the provider is

        # unavailable, returns no parsable decision, or the request is a batch,

        # the previous behaviour runs unchanged.

        from app.accounting_reasoning import (

            COMPLETE as _R_COMPLETE,

            NEEDS_INPUT as _R_NEEDS_INPUT,

            PROPOSAL as _R_PROPOSAL,

            REFUSAL as _R_REFUSAL,

            ReasoningFacts as _ReasoningFacts,

            preliminary_extraction as _preliminary_extraction,

            proposed_mutation_tools as _proposed_mutation_tools,

            refusal_text as _refusal_text,

            run_reasoning_loop as _run_reasoning_loop,

        )

        from app.config import get_settings as _get_settings



        _settings = _get_settings()

        _preliminary = _preliminary_extraction(user_message)
        _early_disagg = None
        if approved_tool_calls is None and getattr(_settings, "multi_item_disaggregator_enabled", True):
            try:
                from app.multi_item_disaggregator import disaggregate_conversational_items
                _early_disagg = await disaggregate_conversational_items(user_message, entities=_preliminary)
                if _early_disagg and _early_disagg.is_composite and _early_disagg.line_items:
                    _preliminary["line_items"] = [ln.to_dict() for ln in _early_disagg.line_items]
                    _preliminary["is_composite"] = True
                    _preliminary["provisional_intent_hint"] = "create_compound_journal"
                    _preliminary["transaction_nature"] = "COMPOUND"
                    if _preliminary.get("literals"):
                        _preliminary["literals"]["line_items"] = _preliminary["line_items"]
            except Exception as _e_disagg_err:
                log.warning("agent.early_disaggregation_failed", error=str(_e_disagg_err)[:200])

        # ---- PER-BUSINESS CONTEXT (one live read-set per turn) -----------

        # The profile below feeds the extractor, classifier, questionnaire

        # authorizer and the continuation directive — the "five generic

        # calls" fix (2026-10-19).  Built ONCE here so every call of this

        # turn sees the SAME snapshot; rebuilt next turn, so new products,

        # parties and documents are visible immediately.  Org-filtered

        # reads only (app.org_context docstring = the isolation contract).

        from app.org_context import business_profile as _business_profile

        from app.org_context import render_profile as _render_profile

        from app.org_context import invalidate_business_profile as _invalidate_business_profile



        try:

            _org_profile = await _business_profile(organization_id, use_cache=True)

            if _org_facts_task is not None and not _org_profile.get("organization"):

                try:

                    _facts_res = await asyncio.wait_for(asyncio.shield(_org_facts_task), timeout=0.5)

                    if _facts_res and _facts_res[0]:

                        _org_profile["organization"] = _facts_res[0]

                except Exception:

                    pass

        except Exception as exc:  # noqa: BLE001 — context never breaks a turn

            log.warning(

                "agent.org_profile_failed", error=str(exc)[:200]

            )

            _org_profile = {}

        _profile_block = _render_profile(_org_profile)

        # ---- STRUCTURED LLM EXTRACTION (Pydantic schema) -------------------
        _structured_draft = None
        _structured_prefill: Dict[str, Any] = {}
        _should_extract_structured = (
            approved_tool_calls is None
            and (
                bool(getattr(_settings, "llm_preliminary_extraction_enabled", False))
                or extract_structured is not _ORIG_EXTRACT_STRUCTURED
                or _extraction_mod.extract_structured is not _ORIG_EXTRACT_STRUCTURED
                or _gemini_client_mod.get_client is not _ORIG_GEMINI_GET_CLIENT
                or _extraction_mod.get_client is not _ORIG_EXTRACTION_GET_CLIENT
            )
        )
        if _should_extract_structured:
            try:
                _extract_fn = (
                    extract_structured
                    if extract_structured is not _ORIG_EXTRACT_STRUCTURED
                    else _extraction_mod.extract_structured
                )
                _structured_draft = await asyncio.wait_for(
                    _extract_fn(
                        user_message=user_message,
                        conversation_history=prior_qa,
                        org_context=_org_profile if isinstance(_org_profile, dict) else {},
                    ),
                    timeout=10.0,
                )
                if _structured_draft is not None and _structured_draft.confidence >= 0.6:
                    _structured_prefill = draft_to_prefill_entities(_structured_draft)
                    await _log_step(session_id, "STRUCTURED_EXTRACTION", {
                        "intent": _structured_draft.intent,
                        "user_intent_type": _structured_draft.user_intent_type,
                        "confidence": _structured_draft.confidence,
                        "missing_fields": list(_structured_draft.missing_fields),
                        "fields": sorted(_structured_prefill.keys()),
                    })
                    if (
                        _structured_draft.intent
                        and isinstance(_preliminary, dict)
                        and not _preliminary.get("provisional_intent_hint")
                    ):
                        _preliminary["provisional_intent_hint"] = _structured_draft.intent
            except Exception as exc:  # noqa: BLE001 — fall through to run_planner()
                log.warning("agent.structured_extraction_failed", error=str(exc)[:200])
                _structured_draft = None
                _structured_prefill = {}

        # STAGE-2 LLM EXTRACTION (flag-gated, 2026-10-20 inversion): the model

        # is now AUTHORITATIVE for party/item/quantity/reason (it can override

        # a regex capture); amount/date stay deterministic-first (the rules'

        # literal wins, model fills gaps only) under schema validation.

        # Disabled/unavailable/invalid -> the deterministic extraction ships

        # unchanged; the audit step is logged only when the model was asked.

        if not clarification_history and approved_tool_calls is None:
            try:
                from app.llm_extraction import enrich_preliminary as _enrich_prelim

                _preliminary, _prelim_audit = await _enrich_prelim(
                    user_message=user_message, preliminary=_preliminary,
                    org_context=_profile_block,
                )
                if _prelim_audit.get("llm") not in (None, "skipped_disabled"):
                    await _log_step(session_id, "LITERAL_ENRICHMENT", _prelim_audit)
            except Exception as exc:  # noqa: BLE001 — enrichment never breaks a turn
                log.warning(
                    "agent.preliminary_enrichment_failed", error=str(exc)[:200]
                )
        if not _is_read_only_inquiry(user_message):
            await _log_step(session_id, "PRELIMINARY_EXTRACTION", _preliminary)

        # ---- VIRTUAL CFO ADVISORY ROUTE (Recommendation 1) ----------------
        if approved_tool_calls is None and _is_advisory_inquiry(user_message, confirmed_intent):
            _adv_plan = run_planner(
                user_message,
                clarification_history=prior_qa,
                org_preferences=org_prefs,
            )
            await _log_step(session_id, "PLANNING", {
                "intent": _adv_plan.intent,
                "extracted_entities": _adv_plan.extracted_entities,
                "advisory_route": True,
            })
            await _log_step(session_id, "ADVISORY_ROUTING", {
                "route": "financial_advisory",
                "intent": _adv_plan.intent,
            })
            evidence: Dict[str, Any] = {}
            advisory_report = ""
            try:
                from app.financial_advisor import generate_cfo_advisory, collect_cfo_evidence
                if collect_cfo_evidence is not None:
                    evidence = await collect_cfo_evidence(organization_id)
                if generate_cfo_advisory is not None:
                    advisory_report = await generate_cfo_advisory(
                        user_query=user_message,
                        evidence=evidence,
                        org_context=_org_profile if isinstance(_org_profile, dict) else {},
                    )
            except Exception as _cfo_err:
                log.warning("agent.cfo_advisory_failed", error=str(_cfo_err))

            if not advisory_report:
                try:
                    from app.financial_advisor import generate_deterministic_cfo_summary
                    advisory_report = generate_deterministic_cfo_summary(
                        evidence,
                        org_context=_org_profile if isinstance(_org_profile, dict) else {},
                    )
                except Exception:
                    advisory_report = f"Financial advisory assessment completed for: {user_message}"

            await _update_status(session_id, ExecutionStatus.COMPLETED)
            await _log_step(session_id, "COMPLETED", {
                "route": "financial_advisory",
                "intent": _adv_plan.intent,
            })
            try:
                await create_execution_result(
                    session_id=session_id,
                    result_data={
                        "summary": advisory_report,
                        "route": "financial_advisory",
                        "intent": _adv_plan.intent,
                        "evidence": evidence,
                    },
                    summary=advisory_report,
                    action_type=_adv_plan.intent,
                    verification_status="UNVERIFIED",
                    status="COMPLETED",
                )
            except Exception as _res_exc:
                log.warning("agent.advisory_result_save_failed", error=str(_res_exc)[:200])

            return AgentResponse(
                status=ExecutionStatus.COMPLETED,
                execution_id=session_id,
                action=_adv_plan.intent,
                summary=advisory_report,
                data={"intent": _adv_plan.intent, "route": "advisory"},
            )

        # ---- ROUTING + ANALYTICS AGENT (flag-gated) ------------------------
        # LLM-FIRST: EVERY message goes through a short bounded routing call
        # that decides "analytics" (answer from existing data, READ-ONLY) vs
        # "record" (identify nature/accounts and record a transaction ->
        # the unchanged pipeline below). The deterministic question/imperative
        # gate is the FALLBACK when routing is off or the provider fails, so
        # routing can never block a turn. Never raises; no answer falls
        # through to the normal pipeline.
        try:
            from app.analytics_agent import (
                answer_analytics_question as _analytics_answer,
                render_markdown as _analytics_render,
                route_message as _route_message,
            )

            # LLM-FIRST ROUTING: Every fresh user message goes directly through
            # the bounded LLM router (_route_message) to decide "analytics" (read-only
            # reporting) vs "record" (transaction / operational state mutation) vs "clarify".
            # The deterministic gate inside _route_message serves as the fallback if the
            # provider is unreachable or times out, guaranteeing the system never blocks.
            if clarification_history or approved_tool_calls is not None:
                _route = "record"
                _route_audit = {
                    "source": (
                        "approved_plan_fast_path"
                        if approved_tool_calls is not None
                        else "clarification_fast_path"
                    ),
                    "route": "record",
                    "confidence": 1.0,
                    "intent": (_preliminary or {}).get("provisional_intent_hint") or "",
                }
            else:
                _route, _route_audit = await _route_message(question=user_message)

            if _route_audit.get("source") != "fallback_gate":
                await _log_step(session_id, "ROUTING", _route_audit)

            if _route == "clarify":

                if clarification_history:

                    _answered_text = ""

                    for _h in reversed(clarification_history):

                        if _h.get("answer"):

                            _answered_text = str(_h.get("answer")).strip().lower()

                            break

                    if any(_w in _answered_text for _w in ["report", "analytics", "check", "view", "show", "list", "existing", "balance"]):

                        _route = "analytics"

                        _route_audit = {"stage": "routing", "source": "clarification_resolved", "route": "analytics", "reason": f"user clarified: {_answered_text[:60]}"}

                    else:

                        _route = "record"

                        _route_audit = {"stage": "routing", "source": "clarification_resolved", "route": "record", "reason": f"user clarified: {_answered_text[:60]}"}

                else:

                    # UNCERTAINTY NEVER GUESSES: the router asked ONE targeted

                    # question; stop before anything runs - after the answer the

                    # next turn routes with certainty.

                    _clarify_q = str(_route_audit.get("question") or "").strip()
                    _clarify_opts = _route_audit.get("options") or None

                    try:

                        await create_clarification(

                            session_id=session_id,

                            question=_clarify_q,

                            required_fields=["resolution"],

                            options=_clarify_opts,

                        )

                    except Exception as persist_exc:  # noqa: BLE001

                        log.warning(

                            "agent.routing_clarification_persist_failed",

                            error=str(persist_exc)[:200],

                        )

                    await _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION)

                    await _log_step(session_id, "AWAITING_CLARIFICATION", {

                        "question": _clarify_q[:500],

                        "source": "router",

                    })

                    return AgentResponse(

                        status=ExecutionStatus.AWAITING_CLARIFICATION,

                        execution_id=session_id,

                        question=_clarify_q[:1500],

                        required_information=["resolution"],

                        options=_clarify_opts,

                        requires_user_input=True,

                    )

            if _route == "analytics":

                _analytics = await _analytics_answer(

                    organization_id=organization_id,

                    question=user_message,

                )

                await _log_step(

                    session_id, "ANALYTICS", _analytics["audit"]

                )

                if _analytics.get("answer"):

                    _answer = _analytics["answer"]

                    await _log_step(session_id, "ANALYTICS_RESULT", {

                        "answer_type": _answer["answer_type"],

                        "synth": _answer["synth"],

                        "results": _answer["results"],

                    })

                    await _update_status(session_id, ExecutionStatus.COMPLETED)

                    await _log_step(session_id, "COMPLETED", {

                        "route": "analytics",

                        "answer_type": _answer["answer_type"],

                    })

                    _summary_md = _analytics_render(_answer)

                    try:

                        await create_execution_result(

                            session_id=session_id,

                            result_data={

                                "summary": _summary_md,

                                "answer_type": _answer["answer_type"],

                                "results": _answer.get("results"),

                                "route": "analytics",

                            },

                            summary=_summary_md,

                            action_type=_answer["answer_type"],

                            verification_status="UNVERIFIED",

                            status="COMPLETED",

                        )

                    except Exception as _res_exc:  # noqa: BLE001

                        log.warning("agent.analytics_result_save_failed", error=str(_res_exc)[:200])

                    return AgentResponse(

                        status=ExecutionStatus.COMPLETED,

                        execution_id=session_id,

                        summary=_summary_md,

                    )

                # A question routed to analytics NEVER falls through to the

                # RECORDING pipeline (live E2E catch: report questions were

                # being asked for amounts to "record"). Fail honestly.

                _why = str(_analytics["audit"].get("error")

                           or _analytics["audit"].get("llm") or "unavailable")

                await _update_status(session_id, ExecutionStatus.FAILED)

                await _log_step(session_id, "FAILED", {

                    "route": "analytics",

                    "reason": _why[:160],

                })

                _fail_msg = (

                    "I couldn't prepare that report right now "

                    f"({_why[:160]}). Nothing was recorded. Please try "

                    "again in a moment."

                )

                try:

                    await create_execution_result(

                        session_id=session_id,

                        result_data={"error": _why, "route": "analytics"},

                        summary=_fail_msg,

                        action_type="analytics",

                        verification_status="FAILED",

                        status="FAILED",

                    )

                except Exception as _res_exc:  # noqa: BLE001

                    log.warning("agent.analytics_result_save_failed", error=str(_res_exc)[:200])

                return AgentResponse(

                    status=ExecutionStatus.FAILED,

                    execution_id=session_id,

                    summary=_fail_msg,

                )

        except Exception as exc:  # noqa: BLE001 — routing/analytics never breaks a turn

            log.warning("agent.analytics_failed", error=str(exc)[:200])

            if locals().get("_route") == "analytics":

                _exc_why = str(exc)[:160]

                await _update_status(session_id, ExecutionStatus.FAILED)

                await _log_step(session_id, "FAILED", {

                    "route": "analytics",

                    "error": _exc_why,

                })

                _err_msg = (

                    "I couldn't prepare that report right now "

                    f"({_exc_why[:120]}). Nothing was recorded. Please try "

                    "again in a moment."

                )

                try:

                    await create_execution_result(

                        session_id=session_id,

                        result_data={"error": _exc_why, "route": "analytics"},

                        summary=_err_msg,

                        action_type="analytics",

                        verification_status="FAILED",

                        status="FAILED",

                    )

                except Exception as _res_exc:  # noqa: BLE001

                    log.warning("agent.analytics_result_save_failed", error=str(_res_exc)[:200])

                return AgentResponse(

                    status=ExecutionStatus.FAILED,

                    execution_id=session_id,

                    summary=_err_msg,

                )



        _reasoning = None

        # P2-⑫: harvest the background org/period facts (started at entry;

        # normally already finished during the preamble — no added serial

        # round-trip; None rows fall back downstream exactly as before).

        _org_row, _fy_row, _period_row = await _org_facts_task

        _reasoning_calls: Optional[List[ToolCall]] = None

        from app.planner import split_batch_request as _split_batch_now



        # ---- STAGE 3: TWO-CALL SEMANTIC RUNTIME (flag-gated, candidate) ----

        # TWO_CALL_RUNTIME_ENABLED (default False) — separate from

        # TWO_CALL_OBSERVATION_ENABLED.  Fresh interpretation turns run

        # Call 1 → Python acquisition → Call 2 → validation and STOP as a

        # candidate.  Approved-plan resumes and batch requests keep their

        # existing paths.  Nothing below this branch runs while the flag is

        # TRUE, so a two-call failure can never fall back to the monolithic

        # interpretation (§18); that path exists only when the flag is OFF.

        if (

            approved_tool_calls is None

            and not _split_batch_now(user_message)

            and _two_call_runtime_enabled(_settings)

        ):

            from app.two_call_runtime import (

                run_two_call_runtime as _run_two_call_runtime,

            )



            _two_call_context = {

                "organization": {

                    key: (_org_row or {}).get(key)

                    for key in ("name", "legal_name", "currency", "country")

                    if (_org_row or {}).get(key) is not None

                },

                "fiscal_year": {

                    key: (_fy_row or {}).get(key)

                    for key in ("name", "start_date", "end_date", "is_current")

                    if (_fy_row or {}).get(key) is not None

                },

                "accounting_period": {

                    key: (_period_row or {}).get(key)

                    for key in ("name", "start_date", "end_date", "status",

                                "is_closed")

                    if (_period_row or {}).get(key) is not None

                },

            }

            _two_call_result = await _run_two_call_runtime(

                user_request=user_message,

                organization_id=organization_id,

                session_id=session_id,

                auth=auth,

                conversation_history=list(prior_qa),

                orchestrator=get_client(),

                preliminary=_preliminary,

                accounting_context=_two_call_context,

                step_logger=lambda event, payload: _spawn_step_write(

                    _log_step(session_id, event, payload)

                ),

            )

            return await _two_call_turn_response(session_id, _two_call_result)



        # P0-① (forensic latency report): an APPROVED turn re-enters with a

        # FROZEN plan — nothing downstream of the approved-reuse branch

        # consults a fresh reasoning outcome, so running the loop here was

        # 10-30s of pure discarded work per approval, and its NEEDS_INPUT /

        # REFUSAL early-returns could park or REJECT a run the user had

        # already confirmed.  Skipped entirely on approved turns.

        _prov_hint = (_preliminary or {}).get("provisional_intent_hint") or ""
        _READ_ONLY_LOOKUPS = frozenset({
            "supplier_balance", "customer_balance",
            "generate_supplier_ledger", "generate_customer_ledger",
            "generate_general_ledger", "generate_trial_balance",
            "generate_balance_sheet", "generate_profit_loss",
            "generate_cash_flow", "project_profitability",
            "list_expenses", "list_bank_accounts", "list_customers",
            "list_suppliers", "list_employees", "get_chart_of_accounts",
            "get_recurring_templates", "get_inventory_status",
        })
        _PURE_SETUP_INTENTS = frozenset({
            "create_account", "get_chart_of_accounts", "create_customer",
            "create_supplier", "create_product", "create_service",
            "create_bank_account", "create_employee", "create_project",
            "create_recurring_template",
        })
        _has_commercial_value = bool(
            (_preliminary or {}).get("amount")
            or (_preliminary or {}).get("line_items")
            or (_preliminary or {}).get("is_composite")
        )
        # Skip LLM reasoning ONLY for trivial pure read-only lookups or pure master-data setup
        # with no commercial amounts/splits (never exclude commercial bank/composite transactions).
        _is_operational = (
            _prov_hint in _READ_ONLY_LOOKUPS
            or (_prov_hint in _PURE_SETUP_INTENTS and not _has_commercial_value)
        )

        if (
            getattr(_settings, "accounting_reasoning_enabled", False)
            and not _split_batch_now(user_message)
            and approved_tool_calls is None
            and not _is_operational
        ):

            # The model may only propose names from the TRUSTED registry, so it

            # is given exactly that vocabulary — Python decides which tools

            # exist, the model decides which one the event needs.

            from app.tools import list_tools as _list_registered_tools

            from app.tools import tool_contracts as _tool_argument_contracts



            # P1-⑤: seed the loop with this conversation's validated prior

            # evidence (the DATABASE is the memo carrier — serverless-safe:

            # any instance, any turn). Freshness/invalidation is enforced in

            # _load_prior_evidence; zero cost when no fresh snapshot exists.

            _prior_evidence = (

                await _load_prior_evidence(

                    conversation_id=conversation_id,

                    organization_id=organization_id,

                    current_session_id=session_id,

                )

                if conversation_id

                else []

            )

            _reasoning = await _run_reasoning_loop(

                _ReasoningFacts(

                    user_request=user_message,

                    conversation_history=list(prior_qa),

                    preliminary=_preliminary,

                    org_policies=dict(org_prefs or {}),

                    today=_preliminary.get("today", ""),

                    # P2-⑫: real org/period instead of "(none provided)" —

                    # those blocks risked a wasted evidence round on

                    # org/period kinds (report §2). Rows were loaded in the

                    # background at entry; slimmed for the prompt only.

                    organization=_slim_row(_org_row, _ORG_PROFILE_FIELDS),

                    accounting_period=_flatten_period(_fy_row, _period_row),

                ),

                organization_id=organization_id,

                auth=auth,

                session_id=session_id,

                orchestrator=get_client(),

                offered_tools=list(_list_registered_tools()),

                # The ARGUMENT contracts of the tools that will execute the

                # plan.  The model is offered tool NAMES only, so Python must

                # reject an un-bindable argument set BEFORE the user is asked to

                # approve it (2026-09-20: an approved create_invoice plan died at

                # call-binding time).  See app/tool_contract.py.

                tool_contracts=_tool_argument_contracts(),

                max_rounds=int(

                    getattr(_settings, "accounting_reasoning_max_rounds", 3)

                ),

                step_logger=lambda event, payload: _spawn_step_write(

                    _log_step(session_id, event, payload)

                ),

                # P1-⑤: prior_evidence seeds the in-loop cache (P0-③ keying)

                # so a re-requested kind is served with zero database reads.

                prior_evidence=_prior_evidence,

                # P1-⑩: speculative evidence prefetch ∥ round-1 model call

                # (report §5) — flag-controlled, default from settings.

                prefetch_enabled=bool(

                    getattr(_settings, "accounting_reasoning_prefetch", True)

                ),

            )

            # Defense in depth: run_reasoning_loop() contractually returns a

            # populated ReasoningOutcome on every reachable terminal path.

            # If the contract is ever violated, fail CONTROLLED here — never

            # crash on ``as_dict()``, never continue to planning, a confirmation

            # snapshot or execution from a missing reasoning result, and

            # never let the generic handler mask a programming error.

            if _reasoning is None:

                log.error(

                    "agent.reasoning_result_missing",

                    session_id=str(session_id),

                )

                await _update_status(session_id, ExecutionStatus.FAILED)

                await _log_step(session_id, "FAILED", {

                    "reason": "reasoning_result_missing",

                    "stage": "reasoning",

                    "controlled": True,

                })

                return AgentResponse(

                    status=ExecutionStatus.FAILED,

                    execution_id=session_id,

                    summary=(

                        "The accounting reasoning stage failed unexpectedly. "

                        "Nothing was recorded yet. Please send your request "

                        "again — everything you have already told me is kept "

                        "in this conversation."

                    ),

                )

            _reasoning_step = _reasoning.as_dict()

            # P1-⑤: carry the full (bounded, cacheable) evidence rows on the

            # durable step — this is the memo the NEXT turn of this

            # conversation seeds from (freshness is checked at load; the

            # step writer raises its cap ONLY for payloads with this key).

            from app.accounting_reasoning import serialize_evidence_memo



            _reasoning_step["evidence_full"] = serialize_evidence_memo(

                _reasoning.evidence_results

            )

            await _log_step(session_id, "ACCOUNTING_REASONING", _reasoning_step)

            _phase_elapsed(

                "accounting_reasoning.done",

                status=_reasoning.status,

                rounds=_reasoning.rounds,

            )



        # The provider was CALLED in this request and failed (timeout, error or

        # unparseable answer).  Retrying the same chain twice more (perception,

        # then planning) only multiplies the user-visible wait and risks a

        # stale deterministic route.  The request is closed honestly instead.

        _provider_down = bool(

            _reasoning is not None

            and _reasoning.provider_failed

            and getattr(_reasoning, "provider_attempted", False)

        )

        if _provider_down:

            await _log_step(session_id, "REASONING_DEGRADED", {

                "reason": "provider_unavailable",

                "rounds": _reasoning.rounds,

                "note": (

                    "the reasoning round failed; no second identical provider "

                    "round-trip is attempted in this request"

                ),

            })



        if _reasoning is not None and not _reasoning.provider_failed:

            if _reasoning.status == _R_REFUSAL:

                _text = _refusal_text(_reasoning.refusal) or (

                    "This request cannot be executed safely as stated."

                )

                await _update_status(session_id, ExecutionStatus.REJECTED)

                await _log_step(session_id, "REFUSED_BY_REASONING", {"reason": _text})

                return AgentResponse(

                    status=ExecutionStatus.REJECTED,

                    execution_id=session_id,

                    summary=_text,

                )

            if _reasoning.status == _R_COMPLETE:

                _text = _refusal_text(_reasoning.refusal) or (

                    "The records already reflect this request."

                )

                await _update_status(session_id, ExecutionStatus.COMPLETED)

                await _log_step(session_id, "ALREADY_REFLECTED_IN_BOOKS", {

                    "understanding": _reasoning.understanding,

                })

                return AgentResponse(

                    status=ExecutionStatus.COMPLETED,

                    execution_id=session_id,

                    summary=_text,

                )



            if _reasoning.status == _R_PROPOSAL and _reasoning.proposal:

                _mutations = _proposed_mutation_tools(_reasoning)

                if _mutations:

                    _reasoning_calls = [

                        ToolCall(

                            tool_name=call["tool_name"],

                            arguments=dict(call.get("arguments") or {}),

                        )

                        for call in _mutations

                    ]

                    await _log_step(session_id, "REASONING_PROPOSAL_ACCEPTED", {

                        "interpretation": (

                            _reasoning.proposal.get("interpretation") or ""

                        )[:500],

                        "tools": [c.tool_name for c in _reasoning_calls],

                        "not_affected": _reasoning.proposal.get("not_affected"),

                        "uncertainty": _reasoning.proposal.get(

                            "unresolved_uncertainty"

                        ),

                        "confirmation": _reasoning.proposal.get("confirmation"),

                    })



        from app.semantic_layer import extract_semantic_facts, normalize_to_erp

        from app.planner import split_batch_request as _split_batch



        _ai_prefill: Dict[str, Any] = {}
        if _preliminary:
            _prelim_lits = _preliminary.get("literals") or {}
            for _k, _v in _prelim_lits.items():
                if _v is not None:
                    _ai_prefill[_k] = _v
            for _k, _v in _preliminary.items():
                if _v is not None and _k not in ("literals", "original_request"):
                    _ai_prefill.setdefault(_k, _v)
            if _preliminary.get("provisional_intent_hint"):
                _ai_prefill["semantic_intent"] = _preliminary["provisional_intent_hint"]

        # P1-⑥ (forensic latency report ⑥): the semantic layer and the

        # reasoning stage BOTH interpret the same sentence. When reasoning

        # already produced an understanding, a fresh semantic LLM call is

        # the report's "full interpretation 2x" waste (1-8s on degraded

        # turns). _would_interpret is byte-for-byte the pre-P1-⑥ condition —

        # the change below only reroutes its TRUE branch; semantic stays for

        # provider-down / reasoning-skipped / understanding-less paths.

        _would_interpret = (

            not _split_batch(user_message)

            and _reasoning_calls is None

            # P0-①: approved turns already carry a validated plan; a second

            # LLM interpretation of the original sentence is pure waste.

            and approved_tool_calls is None

            and not _provider_down

            and not (

                _reasoning is not None

                and _reasoning.usable

                and _reasoning.status in (_R_NEEDS_INPUT, _R_COMPLETE, _R_REFUSAL)

            )

        )

        if _would_interpret and _reasoning_produced_interpretation(_reasoning):

            # P1-⑥: planner prefill derived from the reasoning outcome

            # instead of a fresh semantic LLM call.

            _ai_prefill = _prefill_from_reasoning(_reasoning, _preliminary)

            await _log_step(session_id, "AI_PERCEPTION", {

                "facts": sorted(_ai_prefill.keys()),

                "intent": None,

                "ambiguous": False,

                "source": "accounting_reasoning_prefill",

            })

        elif _would_interpret:

            _semantic = await extract_semantic_facts(

                user_message, orchestrator=get_client()

            )

            _ai_prefill = normalize_to_erp(_semantic)

            if _semantic:

                await _log_step(session_id, "AI_PERCEPTION", {

                    "facts": sorted(_semantic.keys()),

                    "intent": _ai_prefill.get("semantic_intent"),

                    "ambiguous": bool(_semantic.get("ambiguous")),

                    "source": "semantic_llm",

                })

        # BOUNDED UNDERSTANDING (measured output-safe: thinking off, ~411

        # output tokens, finish_reason=stop at a 600-token cap — see

        # scripts/short_understanding_probe.py).  ONE short call, made ONLY

        # when the deterministic pass cannot read a material field from the

        # user's own words, so free wording and typos ("sale of tax servcies")

        # answer the nature/item instead of triggering those questions.

        # THE FIRST HIT OWNS NATURE *AND* ROUTE (per transaction): it also

        # receives the planner's own whitelisted intents, so a request the

        # keyword ladder could not classify (the loans case) is delegated to

        # the right workflow by THIS call — Python never invents the route

        # (planner._SEMANTIC_INTENTS re-validates before execution).

        if (

            not _ai_prefill

            and approved_tool_calls is None

            and not _provider_down

            and bool(getattr(_settings, "bounded_understanding_enabled", False))

            and not clarification_history

        ):

            try:

                from app.planner import (

                    _SEMANTIC_INTENTS,

                    intent_for_message,

                    text_understanding_gaps,

                )

                from app.reasoning import accepted_nature_values



                _has_settled_llm = bool((_preliminary or {}).get("provisional_intent_hint"))

                if not _has_settled_llm:

                    from app.entity_segregation import extract_request_facts



                    _facts = await extract_request_facts(

                        user_message,

                        orchestrator=get_client(),

                        thinking_off=True,

                        max_output_tokens=int(

                            getattr(_settings, "bounded_understanding_max_tokens", 600)

                        ),

                        timeout_seconds=float(

                            getattr(

                                _settings, "bounded_understanding_timeout_seconds", 20.0

                            )

                        ),

                        nature_values=None,

                        intent_values=sorted(_SEMANTIC_INTENTS),

                    )

                    if _facts:

                        _ai_prefill = {**_ai_prefill, **_facts}

                        if _facts.get("semantic_intent") and not (_preliminary or {}).get("provisional_intent_hint"):

                            _preliminary["provisional_intent_hint"] = _facts["semantic_intent"]

                        await _log_step(session_id, "AI_PERCEPTION", {

                            "facts": sorted(_facts.keys()),

                            "intent": _facts.get("semantic_intent"),

                            "ambiguous": False,

                            "source": "bounded_understanding",

                        })

            except Exception as exc:  # noqa: BLE001 — reading is best-effort

                log.warning(

                    "agent.bounded_understanding_failed", error=str(exc)[:200]

                )



        # PRELIMINARY carry-through: the intake's invoice reference must reach

        # the plan on every path (see _seed_invoice_reference — production

        # "credit note against invoice …" turns died without it).

        _seed_invoice_reference(_preliminary, _ai_prefill)
        if approved_tool_calls is None:
            await _resolve_open_document_reference(organization_id, _ai_prefill)
        if (_preliminary or {}).get("provisional_intent_hint") and not _ai_prefill.get("semantic_intent"):
            _ai_prefill["semantic_intent"] = _preliminary["provisional_intent_hint"]
        if _reasoning is not None and not _reasoning.provider_failed:
            _rf = _prefill_from_reasoning(_reasoning, _preliminary)
            for _k, _v in _rf.items():
                if _v not in (None, "") and not _ai_prefill.get(_k):
                    _ai_prefill[_k] = _v
        if _structured_prefill:
            for _sk, _sv in _structured_prefill.items():
                if _sv not in (None, "", []):
                    _ai_prefill[_sk] = _sv
        if _preliminary:
            _lits = _preliminary.get("literals") or {}
            for _k, _v in _lits.items():
                if _v not in (None, "") and not _ai_prefill.get(_k):
                    _ai_prefill[_k] = _v
            for _k, _v in _preliminary.items():
                if _v not in (None, "") and _k not in ("literals", "original_request") and not _ai_prefill.get(_k):
                    _ai_prefill[_k] = _v
            if _preliminary.get("service_name") and not _ai_prefill.get("item_description"):
                _ai_prefill["item_description"] = _preliminary["service_name"]
            if _preliminary.get("product_name") and not _ai_prefill.get("item_description"):
                _ai_prefill["item_description"] = _preliminary["product_name"]
        if _ai_prefill.get("item_description") and not _ai_prefill.get("quantity"):
            if str(_ai_prefill.get("transaction_nature") or "").upper() == "SERVICE" or "service" in str(_ai_prefill.get("item_description") or "").lower() or _ai_prefill.get("amount"):
                _ai_prefill["quantity"] = 1.0



        execution_plan = run_planner(

            user_message,

            clarification_history=prior_qa,

            org_preferences=org_prefs,

            prefill_entities=_ai_prefill or None,

        )

        if confirmed_intent:

            # P0-①: the approval is keyed to the confirmation's action_type —

            # the intent the user actually approved.  Re-apply it over the

            # keyword planner (which runs WITHOUT the semantic prefill this

            # path skips) so tool shortlisting, guards and Phase 7/8

            # verification all operate on the APPROVED event.

            execution_plan.intent = str(confirmed_intent)

        _phase_elapsed("planner.done", intent=execution_plan.intent)

        # ---- WAVE A: INTENT COMPARISON (observation only) ------------------

        # AUDIT_REPORT §7 Wave A: record MODEL_INTENT vs LEGACY_INTENT and the

        # result (AGREEMENT / DIVERGENT_INTENT / MODEL_ABSENT /

        # MODEL_NONCANONICAL).  This block deliberately does NOT touch

        # execution_plan.intent — the model becomes authoritative only in

        # Wave B, after the A→B gate has measured divergence on real turns

        # (AUDIT_REPORT §8).  Payload carries intents only, never CoT.

        if not is_operational_task(execution_plan.intent):
            await _log_intent_comparison(session_id, _reasoning, execution_plan.intent)

        # ---- WAVE B: MODEL INTENT PROMOTION (Single-Owner Authority) ------
        # AUDIT_REPORT §7 Wave B: When reasoning yields a canonical intent,
        # it governs execution_plan.intent over legacy keyword guessing.
        # Python enforces invariants (balanced journals, valid account UUIDs,
        # schemas), but the model's canonical reasoned intent guides execution.
        from app.accounting_vocabulary import is_canonical_intent, is_supported_treatment
        from app.reasoning import build_event_profile
        from app.planner import _tools_for_intent

        _decision = getattr(_reasoning, "decision", None) or {}
        _model_intent = str(_decision.get("intent") or "").strip().lower()
        _generic_single_intents = {"", "record_expense", "expense", "create_expense", "record_purchase", "record_cash_purchase", "record_credit_purchase"}
        if _early_disagg and _early_disagg.is_composite and _early_disagg.line_items and _model_intent in _generic_single_intents:
            _model_intent = "create_compound_journal"
        _model_nat = str(
            _decision.get("treatment")
            or (execution_plan.extracted_entities or {}).get("transaction_nature")
            or (getattr(_reasoning, "entities", None) or {}).get("transaction_nature")
            or ""
        ).strip().upper()
        if _model_nat in ("OWNER_DRAWING", "EQUITY_DRAWING") and _model_intent in ("record_expense", "record_payment"):
            _model_intent = "create_compound_journal"

        if not confirmed_intent and _model_intent and is_canonical_intent(_model_intent):
            execution_plan.intent = _model_intent
            if not execution_plan.potential_tools:
                execution_plan.potential_tools = _tools_for_intent(_model_intent)
            _treatment = str(_decision.get("treatment") or "").strip().upper()
            if _treatment and is_supported_treatment(_treatment):
                execution_plan.transaction_nature = _treatment
                execution_plan.transaction_nature_source = "ACCOUNTING_REASONING"

            # Merge LLM-extracted entities into the execution plan
            if hasattr(_reasoning, "entities") and _reasoning.entities:
                execution_plan.extracted_entities = {
                    **execution_plan.extracted_entities,
                    **_reasoning.entities,
                }

            # Re-evaluate missing fields based on model intent and authoritative entities
            from app.planner import _missing_fields, _questions_for_fields
            _rem_missing = _missing_fields(_model_intent, execution_plan.extracted_entities)
            if _model_intent in _READ_ONLY_LOOKUPS_GATE:
                execution_plan.requires_clarification = False
                execution_plan.clarification_questions = []
            else:
                execution_plan.missing_fields = _rem_missing
                if not _rem_missing:
                    execution_plan.requires_clarification = False
                    execution_plan.clarification_questions = []
                else:
                    execution_plan.requires_clarification = True
                    execution_plan.clarification_questions = _questions_for_fields(
                        _model_intent, _rem_missing, execution_plan.extracted_entities
                    )

        if execution_plan.intent in _READ_ONLY_LOOKUPS_GATE or _is_advisory_inquiry(user_message, execution_plan.intent):
            execution_plan.requires_clarification = False
            execution_plan.clarification_questions = []
            execution_plan.missing_fields = []


        # LLM-Authoritative Economic Event & 360° Impact Map:
        _llm_event = _decision.get("economic_event") or getattr(execution_plan, "economic_event", None)
        _llm_impact = _decision.get("impact_map") or getattr(execution_plan, "impact_map", None)
        _llm_prohibited = _decision.get("prohibited_actions") or getattr(execution_plan, "prohibited_actions", None)

        _ev_prof = build_event_profile(
            execution_plan.intent,
            llm_event=_llm_event,
            llm_impact_map=_llm_impact,
            llm_prohibited_actions=_llm_prohibited,
            llm_nature=execution_plan.transaction_nature,
        )
        execution_plan.economic_event = _ev_prof.event.value
        execution_plan.impact_map = dict(_ev_prof.affected)
        execution_plan.prohibited_actions = [p.as_dict() for p in _ev_prof.prohibited]

        for _k in (
            "product_name", "account_name", "bank_name", "employee_name",
            "supplier_name", "customer_name", "project_name", "invoice_id", "invoice_number",
            "bill_id", "bill_number", "item_description", "description", "service_name",
            "line_items", "quantity", "payment_method", "payment_channel", "payment_type",
            "transaction_date", "transaction_purpose", "transaction_nature", "wht_rate_percent", "wht_rate",
            "sales_tax_status", "strn"
        ):
            if (_preliminary or {}).get(_k) and not execution_plan.extracted_entities.get(_k):
                execution_plan.extracted_entities[_k] = _preliminary[_k]
            if ((_preliminary or {}).get("literals") or {}).get(_k) and not execution_plan.extracted_entities.get(_k):
                execution_plan.extracted_entities[_k] = _preliminary["literals"][_k]
            if _ai_prefill.get(_k) and not execution_plan.extracted_entities.get(_k):
                execution_plan.extracted_entities[_k] = _ai_prefill[_k]

        if not execution_plan.extracted_entities.get("date_of_joining"):
            _d = (
                execution_plan.extracted_entities.get("transaction_date")
                or execution_plan.extracted_entities.get("date")
                or ((_preliminary or {}).get("literals") or {}).get("transaction_date")
            )
            if _d:
                execution_plan.extracted_entities["date_of_joining"] = _d

        execution_plan.extracted_entities["prior_qa"] = prior_qa
        # Service description and quantity defaulting
        if not execution_plan.extracted_entities.get("item_description") and execution_plan.extracted_entities.get("service_name"):
            execution_plan.extracted_entities["item_description"] = execution_plan.extracted_entities["service_name"]
        if execution_plan.extracted_entities.get("item_description") and execution_plan.extracted_entities.get("quantity") is None:
            if (
                str(execution_plan.transaction_nature).upper() == "SERVICE"
                or "service" in str(execution_plan.extracted_entities.get("item_description") or "").lower()
                or execution_plan.extracted_entities.get("amount") is not None
            ):
                execution_plan.extracted_entities["quantity"] = 1

        if not execution_plan.extracted_entities.get("payment_method") and execution_plan.extracted_entities.get("payment_channel"):
            execution_plan.extracted_entities["payment_method"] = execution_plan.extracted_entities["payment_channel"]

        if approved_tool_calls is None and getattr(settings, "multi_item_disaggregator_enabled", True):
            _existing_li = execution_plan.extracted_entities.get("line_items")
            _li_needs_enrichment = not _existing_li or (
                isinstance(_existing_li, list)
                and len(_existing_li) > 1
                and any(
                    not isinstance(it, dict)
                    or not it.get("nature")
                    or not it.get("account_code")
                    or it.get("amount") in (None, 0, 0.0)
                    for it in _existing_li
                )
            )
            if _li_needs_enrichment:
                try:
                    from app.multi_item_disaggregator import disaggregate_conversational_items
                    if _early_disagg is not None:
                        _disagg_res = _early_disagg
                    else:
                        _disagg_res = await disaggregate_conversational_items(
                            user_message,
                            entities=execution_plan.extracted_entities,
                        )
                    if _disagg_res.is_composite and _disagg_res.line_items:
                        from app.conversational_manager import (
                            _match_asset_category,
                            format_claude_style_progressive_question,
                        )
                        if _reasoning_calls:
                            _r_tools = {tc.tool_name for tc in _reasoning_calls}
                            if not (_r_tools & {"create_compound_journal", "create_invoice", "create_purchase_bill", "create_purchase_order", "record_supplier_payment", "record_customer_receipt"}):
                                _reasoning_calls = None
                        execution_plan.extracted_entities["line_items"] = [
                            ln.to_dict() for ln in _disagg_res.line_items
                        ]
                        has_fa = any(
                            ln.nature == "FIXED_ASSET"
                            or "IAS 16" in str(ln.ifrs_standard or "")
                            or _match_asset_category(ln.description) in ("IT_EQUIPMENT", "FURNITURE", "VEHICLE", "MACHINERY")
                            for ln in _disagg_res.line_items
                        )
                        if has_fa and execution_plan.intent not in (
                            "create_purchase_order",
                            "create_sales_order",
                            "create_quotation",
                            "update_purchase_order_status",
                        ):
                            execution_plan.transaction_nature = "COMPOUND"
                            execution_plan.extracted_entities["transaction_nature"] = "COMPOUND"
                            if execution_plan.prohibited_actions:
                                execution_plan.prohibited_actions = [
                                    p for p in execution_plan.prohibited_actions
                                    if p.get("action") != "fixed_asset_capitalization"
                                ]
                            if not execution_plan.extracted_entities.get("useful_life_years"):
                                execution_plan.requires_clarification = True
                                curr_missing = list(execution_plan.missing_fields or [])
                                for _f in ("useful_life_years", "depreciation_method"):
                                    if _f not in curr_missing:
                                        curr_missing.append(_f)
                                execution_plan.missing_fields = curr_missing
                                if not execution_plan.clarification_questions:
                                    _dyn_q, _, _ = format_claude_style_progressive_question(
                                        intent=execution_plan.intent,
                                        missing_fields=curr_missing,
                                        entities=execution_plan.extracted_entities,
                                        nature="FIXED_ASSET",
                                    )
                                    execution_plan.clarification_questions = [_dyn_q]
                        else:
                            execution_plan.requires_confirmation = True

                        if "create_compound_journal" not in (execution_plan.potential_tools or []):
                            execution_plan.potential_tools = ["create_compound_journal", *list(execution_plan.potential_tools or [])]

                        if not execution_plan.extracted_entities.get("amount") or float(execution_plan.extracted_entities.get("amount") or 0) <= 0:
                            if _disagg_res.total_amount > 0:
                                execution_plan.extracted_entities["amount"] = _disagg_res.total_amount
                                execution_plan.extracted_entities["total_amount"] = _disagg_res.total_amount
                        if _disagg_res.payment_method and not execution_plan.extracted_entities.get("payment_method"):
                            execution_plan.extracted_entities["payment_method"] = _disagg_res.payment_method
                        if _disagg_res.bank_name and not execution_plan.extracted_entities.get("bank_name"):
                            execution_plan.extracted_entities["bank_name"] = _disagg_res.bank_name
                except Exception as _exc:  # noqa: BLE001
                    log.warning("agent.multi_item_disaggregation_failed", error=str(_exc)[:200])

            if isinstance(execution_plan.extracted_entities.get("line_items"), list) and len(execution_plan.extracted_entities["line_items"]) > 1:
                try:
                    from app.multi_item_disaggregator import resolve_compound_lines_to_org_coa
                    execution_plan.extracted_entities["line_items"] = await resolve_compound_lines_to_org_coa(
                        organization_id, execution_plan.extracted_entities["line_items"]
                    )
                except Exception:
                    pass

        if approved_tool_calls is None:
            await _resolve_open_document_reference(organization_id, execution_plan.extracted_entities)

        # Pillar 1 & 3: Conversational Standard Schedule Expansion & Correction Absorption
        if getattr(settings, "conversational_partner_enabled", True):
            try:
                from app.conversational_manager import (
                    expand_standard_schedule_answers,
                    extract_conversational_corrections,
                )
                _std_sched = expand_standard_schedule_answers(user_message, execution_plan.extracted_entities)
                if _std_sched:
                    execution_plan.extracted_entities.update(_std_sched)

                _corrections = extract_conversational_corrections(user_message, execution_plan.extracted_entities)
                if _corrections:
                    execution_plan.extracted_entities.update(_corrections)
            except Exception as _conv_exc:
                log.warning("agent.conversational_processing_failed", error=str(_conv_exc)[:200])

        if execution_plan.extracted_entities.get("requires_disambiguation"):
            execution_plan.requires_clarification = True
            execution_plan.clarification_questions = [
                execution_plan.extracted_entities["disambiguation_question"]
            ]
            execution_plan.extracted_entities["question_options"] = [
                execution_plan.extracted_entities.get("disambiguation_options") or []
            ]
        if execution_plan.missing_fields:
            _resolved_fields = set()
            if execution_plan.extracted_entities.get("supplier_name"):
                _resolved_fields.add("supplier_name")
            if execution_plan.extracted_entities.get("customer_name"):
                _resolved_fields.add("customer_name")
            if execution_plan.extracted_entities.get("employee_name"):
                _resolved_fields.add("employee_name")
            if execution_plan.extracted_entities.get("date_of_joining"):
                _resolved_fields.add("date_of_joining")
            if execution_plan.extracted_entities.get("amount") and float(execution_plan.extracted_entities.get("amount") or 0) > 0:
                _resolved_fields.add("amount")
            if execution_plan.extracted_entities.get("item_description"):
                _resolved_fields.add("item_description")
            if execution_plan.extracted_entities.get("quantity") is not None:
                _resolved_fields.add("quantity")
            if execution_plan.extracted_entities.get("transaction_purpose"):
                _resolved_fields.add("transaction_purpose")
            if execution_plan.extracted_entities.get("payment_method"):
                _resolved_fields.add("payment_method")
            if execution_plan.extracted_entities.get("payment_type"):
                _resolved_fields.add("payment_type")
            if execution_plan.extracted_entities.get("transaction_date"):
                _resolved_fields.add("transaction_date")
            if execution_plan.extracted_entities.get("useful_life_years") is not None:
                _resolved_fields.add("useful_life_years")
            if execution_plan.extracted_entities.get("depreciation_method"):
                _resolved_fields.add("depreciation_method")
            if execution_plan.extracted_entities.get("salvage_value") is not None:
                _resolved_fields.add("salvage_value")
            if _resolved_fields:
                execution_plan.missing_fields = [f for f in execution_plan.missing_fields if f not in _resolved_fields]
                from app.planner import _questions_for_fields
                if not execution_plan.missing_fields:
                    execution_plan.requires_clarification = False
                    execution_plan.clarification_questions = []
                else:
                    execution_plan.clarification_questions = _questions_for_fields(
                        execution_plan.intent, execution_plan.missing_fields, execution_plan.extracted_entities
                    )

        # Section 73 Cash Limitation Guard (> PKR 50,000 cash payment, > PKR 250,000 for fixed assets)
        _sec73_limit = 250000.0 if execution_plan.intent == "register_fixed_asset" else 50000.0
        _pm_upper = str(execution_plan.extracted_entities.get("payment_method") or "").upper()
        _msg_l = user_message.lower()
        _explicit_cash = (
            _pm_upper == "CASH"
            or (
                "not cash" not in _msg_l
                and "cash discount" not in _msg_l
                and bool(re.search(r"\b(?:in|via|by|through|paid)\s+cash\b|\bcash\s+(?:paid|payment|purchase)\b", _msg_l))
            )
        )
        if (
            execution_plan.intent in ("record_payment", "record_supplier_payment", "record_expense", "create_expense", "record_cash_purchase", "register_fixed_asset")
            and _explicit_cash
            and float(execution_plan.extracted_entities.get("amount") or 0.0) > _sec73_limit
        ):
            from app.conversation_harness import validate_compliance_prerequisites
            _guard = validate_compliance_prerequisites(
                action_type=execution_plan.intent,
                amount=float(execution_plan.extracted_entities.get("amount") or 0.0),
                payment_method="CASH",
            )
            if _guard:
                execution_plan.requires_clarification = True
                if not execution_plan.clarification_questions:
                    execution_plan.clarification_questions = [
                        f"⚠️ {_guard[0]}\n\nPlease confirm how you would like to proceed:"
                    ]
                    execution_plan.extracted_entities["question_options"] = [
                        ["Pay via Bank Transfer (Recommended)", "Pay via Crossed Cheque", "Proceed with Cash (disallowance risk)"]
                    ]



        # deterministic semantic tool shortlist.  Seeds the

        # exclusion set so the model only SEES the tools relevant to this

        # economic event plus its entity-type lookups (<= 15 tools).

        # NEVER excludes a planner-listed tool; batch plans keep the full

        # toolset - every sub-intent needs its own tools.

        from app.tool_selector import excluded_for_intent

        from app.tools import list_tools as _list_all_tools



        excluded_tools: set = set()

        if not execution_plan.batch_items:

            excluded_tools |= excluded_for_intent(

                execution_plan.intent,

                execution_plan.potential_tools,

                _list_all_tools(),

            )

        # the audit trail records WHY the treatment was

        # chosen - the resolved nature and its source (USER_ANSWER /

        # PREFERENCE / DETERMINISTIC_RULE).

        planning_details: Dict[str, Any] = {

            "intent": execution_plan.intent,

            "extracted_entities": execution_plan.extracted_entities,

        }

        if execution_plan.transaction_nature:

            planning_details["transaction_nature"] = (

                execution_plan.transaction_nature

            )

            planning_details["nature_source"] = (

                execution_plan.transaction_nature_source

            )

        await _log_step(session_id, "PLANNING", planning_details)

        if not is_operational_task(execution_plan.intent) and execution_plan.economic_event and execution_plan.economic_event != "UNKNOWN":
            await _log_step(session_id, "ECONOMIC_EVENT", {

            "event": execution_plan.economic_event,

            "impact_map": execution_plan.impact_map,

            "prohibited_actions": execution_plan.prohibited_actions,

        })

        if prior_qa:

            # Post-answer FULL re-evaluation marker: after clarification

            # answers the complete operation is re-planned from scratch —

            # original request + all answers + merged entities — never a

            # narrow "just the newly answered field" pass.

            await _log_step(session_id, "RE_EVALUATION", {

                "prior_answers": len(prior_qa),

                "merged_entities": execution_plan.extracted_entities,

                "intent": execution_plan.intent,

            })

        await _update_status(session_id, ExecutionStatus.PLANNING)



        # ---- PHASE 2a0b: NEEDS_INPUT — the FIRST call's own questionnaire --

        # The reasoning model asked instead of proposing: its SAME response carried

        # analysis AND the fixed-format questionnaire (tap-ready options), so it is

        # returned here — ONE provider round-trip, no authoring call.  Placed AFTER

        # the planner binds execution_plan (the authored field vocabulary and the

        # known-fact filter need its intent + extracted entities).  Before this move

        # the branch used execution_plan BEFORE its binding — a latent NameError

        # that silently killed every authored single-call questionnaire.

        if (

            _reasoning is not None

            and not _reasoning.provider_failed

            and _reasoning.status == _R_NEEDS_INPUT

            and _reasoning.question

        ):

            # The LLM asked a question GROUNDED in the records it just

            # inspected — never a template question.

            _question = str(_reasoning.question.get("text") or "").strip()

            if _question:

                _needed = [

                    str(f.get("fact") or "information")

                    for f in (_reasoning.missing_facts or [])

                ] or ["information"]

                _clar = await create_clarification(

                    session_id=session_id,

                    question=_question,

                    required_fields=_needed,

                )

                await _update_status(

                    session_id, ExecutionStatus.AWAITING_CLARIFICATION

                )

                await _log_step(session_id, "AWAITING_CLARIFICATION", {

                    "source": "accounting_reasoning",

                    "question": _question[:500],

                    "evidence": _reasoning.as_dict().get("evidence"),

                })

                # 360° questionnaire: per-numbered-line tap-chips ride

                # along as question_options (aligned by line index; the

                # frontend renders one answer box + chips per line and

                # still accepts free text).  When the reasoning model

                # authored the FIXED-FORMAT questionnaire, its

                # `questions[]` (field/kind/text/options) is the

                # authoritative payload — validated here, with any

                # question about a fact the user already stated

                # dropped.

                from app.questionnaire import questionnaire_from_authored



                _authored = questionnaire_from_authored(

                    _reasoning.question,

                    intent=execution_plan.intent,

                    known=execution_plan.extracted_entities,

                )

                if _authored is not None and not _authored.is_empty():

                    _q_opts = _authored.render_options()

                    _authored_payload = _authored.to_payload()

                else:

                    _q_parts = _reasoning.question.get("options_per_part") or []

                    _q_opts = [

                        [

                            {"value": str(o), "label": str(o)}

                            for o in (part or [])

                        ]

                        for part in _q_parts

                        if isinstance(part, list)

                    ] or None

                    _authored_payload = None

                return AgentResponse(

                    status=ExecutionStatus.AWAITING_CLARIFICATION,

                    execution_id=session_id,

                    question=_clar.get("question", _question),

                    options=_reasoning.question.get("options") or None,

                    question_options=_q_opts,

                    questionnaire=_authored_payload,

                    required_information=_needed,

                    requires_user_input=True,

                )



        # ---- PHASE 3-early: TRANSACTION CLASSIFICATION (CALL 2 — the ACCOUNT

        # decision) hoisted ABOVE the clarification gate.  The account-to-hit

        # and the material-ambiguity decision are identified FIRST, so every

        # question this turn is grounded in a classified event — previously

        # any questionnaire turn returned at PHASE 2b and NEVER classified

        # (the account call was unreachable on clarifying rounds).  Runs

        # exactly ONCE per turn: PHASE 3b below only reuses it.  Classification

        # consumes the entity hints only — build_context stores them verbatim

        # as extracted_entities — so no context is needed yet.  The hints

        # themselves are computed HERE (plus merged clarification answers and

        # the resolved entity name) and travel to the context unchanged.

        entity_hints: Dict[str, Any] = dict(execution_plan.extracted_entities)

        if execution_plan.entity_name and execution_plan.entity_type:

            entity_hints.setdefault(

                f"{execution_plan.entity_type}_name", execution_plan.entity_name

            )

        from app.classifier import classify_transaction, _classification_question



        # HINT GATING (Option 3 of the perf split): the account-hint

        # consumers are the PROCEEDING path (fastpath / Phase-4 prompt /

        # config-gap question) and the QUESTION authored below.  On a

        # clarifying turn with no authoring client (hermetic floor) neither

        # exists — the ~6 round-trips would be trail-only, so they are

        # skipped.  The NATURE decision is independent of this flag and

        # always runs (products/COA-item lookups feed the prohibited-set

        # guard); full per-question laziness is the later Option-2 split.

        _hints_needed = (

            _reasoning_calls is None

            and approved_tool_calls is None

            and (

                not execution_plan.requires_clarification

                or questionnaire_client is not None

            )

        )

        if is_operational_task(execution_plan.intent):
            from app.classifier import TransactionClassification
            classification = TransactionClassification(
                transaction_nature="OPERATIONAL",
                confidence="HIGH",
                source="OPERATIONAL_TASK",
                requires_clarification=False,
            )
        else:
            classification = await classify_transaction(

                organization_id=organization_id,

                intent=execution_plan.intent,

                entities=entity_hints,

                message=user_message,

            # P1-⑧ (forensic latency report ⑧): skip ONLY the account-hint /

            # config-gap DB work on proposal/approved paths (its consumers —

            # fastpath, Phase-4 prompt, config-gap question — do not run

            # there). Nature-affecting lookups still run: build_event_profile

            # consumes transaction_nature for the executor's prohibited-set

            # guard (traced; P0-① kept classification running for this).

            resolve_account_hints=_hints_needed,

            # RC-4a: honest provenance — a learned org preference must not

            # be reported as USER_ANSWER ("the user said so").

            explicit_nature_source=execution_plan.transaction_nature_source,

            # PER-BUSINESS CONTEXT (2026-10-19): the live profile block the

            # turn built once at stage 2 — evidence for the decision call.

            org_context=_profile_block,

        )

        if approved_tool_calls is None and getattr(settings, "llm_contextual_nature_enabled", False):
            if (
                getattr(classification, "requires_clarification", False)
                or classification.transaction_nature in (None, "UNKNOWN", "OTHER", "OPERATING_EXPENSE")
                or getattr(classification, "confidence", "") == "LOW"
            ):
                try:
                    from app.contextual_nature import classify_contextual_nature
                    _org_prof = {
                        "business_type": getattr(execution_plan, "business_type", None) or "",
                        "industry": getattr(execution_plan, "industry", None) or "",
                        "profile_block": _profile_block,
                    }
                    _nature_res = await classify_contextual_nature(
                        query=user_message,
                        org_profile=_org_prof,
                        catalog_items=[],
                        asset_items=[],
                        preliminary=execution_plan.extracted_entities,
                        timeout=getattr(settings, "llm_contextual_nature_timeout", 10.0),
                    )
                    if _nature_res.confidence >= 0.65:
                        classification.transaction_nature = _nature_res.nature
                        classification.confidence = "HIGH"
                        classification.requires_clarification = _nature_res.requires_clarification
                        classification.source = _nature_res.decision_source
                        execution_plan.extracted_entities["transaction_nature"] = _nature_res.nature
                        if (
                            execution_plan.transaction_nature_source != "USER_ANSWER"
                            or (
                                execution_plan.intent in ("create_invoice", "record_cash_sale", "record_credit_sale", "create_quotation")
                                and execution_plan.transaction_nature == "FIXED_ASSET"
                            )
                        ):
                            execution_plan.transaction_nature = _nature_res.nature
                            execution_plan.transaction_nature_source = _nature_res.decision_source or "ACCOUNTING_REASONING"
                        if _nature_res.nature == "FIXED_ASSET":
                            execution_plan.extracted_entities["capitalization_threshold_met"] = _nature_res.is_capitalized
                            if (
                                not _model_intent
                                and execution_plan.intent != "create_compound_journal"
                                and not (isinstance(execution_plan.extracted_entities.get("line_items"), list) and len(execution_plan.extracted_entities["line_items"]) > 1)
                                and execution_plan.intent in (
                                    "record_purchase",
                                    "record_cash_purchase",
                                    "record_credit_purchase",
                                    "create_purchase_bill",
                                    "record_expense",
                                )
                            ):
                                if "register_fixed_asset" not in (execution_plan.potential_tools or []):
                                    execution_plan.potential_tools = ["register_fixed_asset", *list(execution_plan.potential_tools or [])]
                                excluded_tools.discard("register_fixed_asset")
                except Exception as _exc:  # noqa: BLE001
                    log.warning("agent.contextual_nature_failed", error=str(_exc)[:200])

        execution_plan.classification = classification
        _cls_ents = execution_plan.extracted_entities
        if isinstance(_cls_ents, dict):
            _cls_nat = getattr(classification, "transaction_nature", None)
            if (
                _cls_nat not in (None, "UNKNOWN", "OTHER")
                and execution_plan.transaction_nature_source != "USER_ANSWER"
                and (not _cls_ents.get("transaction_nature") or _cls_nat == "PREPAID_EXPENSE")
            ):
                _cls_ents["transaction_nature"] = _cls_nat
            if getattr(classification, "account_hint_code", None) and not _cls_ents.get("account_hint"):
                _hint_name_l = str(getattr(classification, "account_hint_name", "") or "").lower()
                _purpose_u = str(_cls_ents.get("transaction_purpose") or "").upper()
                _repair_text_l = " ".join(
                    str(_cls_ents.get(k) or "") for k in ("description", "item_description", "reason")
                ).lower() + " " + (user_message or "").lower()
                _is_repair_ctx = _purpose_u == "REPAIRS_MAINTENANCE" or bool(
                    re.search(r"\b(?:repair|repairs|repaired|maintenance|overhaul|servicing)\b", _repair_text_l)
                )
                _hint_is_wrong_for_repair = (
                    _is_repair_ctx
                    and (
                        str(classification.account_hint_code) in ("6131", "6140", "6120", "6151", "6010")
                        or any(
                            w in _hint_name_l
                            for w in ("utilit", "electric", "water", "gas", "internet", "rent", "salar", "freight")
                        )
                    )
                )
                if not _hint_is_wrong_for_repair:
                    _cls_ents["account_hint"] = classification.account_hint_code

        await _log_step(session_id, "CLASSIFICATION", {

            "transaction_nature": classification.transaction_nature,

            "confidence": classification.confidence,

            "source": classification.source,

            # Phase 1 experiment signal: did the MODEL's validated account

            # decision actually get used?  `source` alone cannot answer this

            # (explicit-nature turns keep the nature's provenance).

            "account_source": classification.account_source,

            "account_hint": classification.account_hint_code,

            "requires_clarification": classification.requires_clarification,

            # trail queries split hint-fed rounds from hint-skipped ones

            "hints_resolved": _hints_needed,

            # Criterion-1 population (pinned 2026-10-17): decision-eligible

            # ⇔ intent ∉ _PAYMENT_INTENTS AND hints_resolved=true.  Without

            # the intent on THIS step the scoring SQL cannot tell a payment

            # early-return from a real fallback — same additive pattern as

            # account_source; pure telemetry, no behavior change.

            "intent": execution_plan.intent,

        })

        _phase_elapsed("classification.done", nature=classification.transaction_nature)

        # Ambiguous asset spend (e.g. "Spent 85,000 on the generator"):
        # never silently capitalize as a new fixed asset when the owner did not
        # clarify repair/maintenance vs capital overhaul vs new purchase.
        _ambig_asset_spend_q = _ambiguous_asset_spend_question(
            user_message,
            entities=getattr(execution_plan, "extracted_entities", None) or {},
            prior_qa=prior_qa,
        )
        if _ambig_asset_spend_q and approved_tool_calls is None:
            _ambig_options = [
                "Repair or routine maintenance (Expense)",
                "Major overhaul / upgrade extending useful life (Fixed Asset)",
                "Purchased a new asset (Fixed Asset)",
            ]
            await _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION)
            await create_clarification(
                session_id=session_id,
                question=_ambig_asset_spend_q,
                required_fields=["transaction_purpose"],
                options=_ambig_options,
                reason=json.dumps({
                    "intent": execution_plan.intent,
                    "extracted_entities": execution_plan.extracted_entities,
                    "missing_fields": ["transaction_purpose"],
                    "requires_confirmation": False,
                }, default=str),
            )
            await _log_step(session_id, "AWAITING_CLARIFICATION", {
                "source": "ambiguous_asset_spend",
                "question": _ambig_asset_spend_q,
            })
            return AgentResponse(
                status=ExecutionStatus.AWAITING_CLARIFICATION,
                execution_id=session_id,
                question=_ambig_asset_spend_q,
                options=_ambig_options,
                required_information=["transaction_purpose"],
                requires_user_input=True,
            )



        # ---- PHASE 2b: CONSOLIDATED clarification check -------------------

        # Ask ONLY when the planner found genuinely-missing material info

        # AND the clarification budget is not exhausted.  Everything already

        # provided in the message (any format) or answered in prior rounds

        # has been merged into extracted_entities by the planner, so it is

        # never re-asked here.  ALL independent gaps are gathered into ONE

        # questionnaire — the user answers everything in a single round

        # (360° analysis is mandatory; 360° questioning is minimal).

        # DETERMINISTIC GUARD (2026-10-18, ALPHA TRADERS session): strip a

        # classifier-RESOLVED nature from the planner's missing fields —

        # the model re-listed transaction_nature although USER_ANSWER had

        # settled it, and the authored questionnaire re-asked the resolved

        # fact in letterless prose (six dead-ended rounds).  With nothing

        # left to ask, the turn proceeds to execution instead of parking.

        from app.questionnaire import drop_resolved_fields as _drop_resolved

        _dropped_missing = _drop_resolved(
            execution_plan.missing_fields, classification
        )
        _non_posting_order = execution_plan.intent in (
            "create_purchase_order",
            "create_sales_order",
            "create_quotation",
            "update_purchase_order_status",
        )
        if _non_posting_order:
            _dropped_missing = [
                f
                for f in _dropped_missing
                if f not in (
                    "useful_life_years",
                    "depreciation_method",
                    "salvage_value",
                    "capitalization_decision",
                    "payment_method",
                    "payment_type",
                )
            ]
        # Polish 1: When the owner already explicitly classified a spend as a
        # routine repair/maintenance expense, do not re-ask capitalization_decision.
        _ents_pol = execution_plan.extracted_entities or {}
        if (
            str(_ents_pol.get("transaction_purpose") or "").upper() == "REPAIRS_MAINTENANCE"
            and "capitalization_decision" in _dropped_missing
            and re.search(
                r"\b(?:just\s+a\s+repair|routine\s+(?:repair|maintenance)|repair\s+or\s+routine\s+maintenance)\b|\(expense\)",
                (user_message or "") + " " + " ".join(str(qa.get("answer") or "") for qa in prior_qa),
                re.IGNORECASE,
            )
            and not re.search(r"\b(?:overhaul|upgrade|extend(?:ing)?\s+(?:useful\s+)?life)\b", (user_message or ""), re.IGNORECASE)
        ):
            _ents_pol["capitalization_decision"] = "EXPENSE"
            _dropped_missing = [f for f in _dropped_missing if f != "capitalization_decision"]

        _nature_val = (
            getattr(classification, "transaction_nature", None)
            or execution_plan.extracted_entities.get("transaction_nature")
        )
        if _nature_val and not getattr(classification, "requires_clarification", False):
            _nature_str = str(_nature_val).upper()
            execution_plan.extracted_entities["transaction_nature"] = _nature_str
            _is_acquisition_intent = execution_plan.intent in (
                "register_fixed_asset",
                "record_purchase",
                "record_cash_purchase",
                "record_credit_purchase",
                "create_purchase_bill",
                "record_expense",
            )
            if (
                _nature_str == "FIXED_ASSET"
                and _is_acquisition_intent
                and not _non_posting_order
            ):
                if (
                    not _model_intent
                    and execution_plan.intent != "create_compound_journal"
                    and not (isinstance(execution_plan.extracted_entities.get("line_items"), list) and len(execution_plan.extracted_entities["line_items"]) > 1)
                ):
                    if "register_fixed_asset" not in (execution_plan.potential_tools or []):
                        execution_plan.potential_tools = ["register_fixed_asset", *list(execution_plan.potential_tools or [])]
                    excluded_tools.discard("register_fixed_asset")
                declined = bool(execution_plan.extracted_entities.get("depreciation_declined"))
                if not declined:
                    for _fa_f in ("useful_life_years", "depreciation_method", "salvage_value"):
                        if execution_plan.extracted_entities.get(_fa_f) is None and _fa_f not in _dropped_missing:
                            _dropped_missing.append(_fa_f)

        if _dropped_missing != execution_plan.missing_fields:
            execution_plan.missing_fields = _dropped_missing
            from app.planner import _questions_for_fields
            if not execution_plan.missing_fields:
                execution_plan.requires_clarification = False
                execution_plan.clarification_questions = []
            else:
                execution_plan.requires_clarification = True
                execution_plan.clarification_questions = _questions_for_fields(
                    execution_plan.intent,
                    execution_plan.missing_fields,
                    execution_plan.extracted_entities,
                )

        if (

            execution_plan.requires_clarification

            and execution_plan.missing_fields

            and _count_clarification_turns(prior_qa) < MAX_CLARIFICATION_ROUNDS

            and _reasoning_calls is None

            # P0-①: an approved plan is frozen — a questionnaire gap can

            # never park a turn whose plan the user already confirmed.

            and approved_tool_calls is None

            and execution_plan.intent not in _READ_ONLY_LOOKUPS_GATE

            and not _is_read_only_inquiry(user_message, execution_plan.intent)

        ):

            from app.questionnaire import (

                author_questionnaire,

                build_questionnaire_with_llm,

            )



            # AUTHORED QUESTIONNAIRE — the Token Harbor model analyses the

            # request + facts + answered history and WRITES the questions in

            # the fixed JSON format the frontend renders (validated: the

            # answer-routing field vocabulary only, never a known fact).

            # The deterministic bank authors NOTHING on this path — it

            # stands ONLY as the provider-down floor (same fixed format).

            # `questionnaire_client` is injected by the API layer (None in

            # hermetic tests → floor).

            _questionnaire = await author_questionnaire(

                client=questionnaire_client,

                user_request=user_message,

                intent=execution_plan.intent,

                missing_fields=execution_plan.missing_fields,

                entities=execution_plan.extracted_entities,

                history=prior_qa,

                today=(_preliminary or {}).get("today", ""),

                # GROUNDING (Option 3): the CALL 2 account decision rides

                # WITH the question — decided context to name, never to ask.

                classification=execution_plan.classification,

                # PER-BUSINESS CONTEXT (2026-10-19): the live profile lets

                # the authored questions cite THIS business's real records.

                org_context=_profile_block,

            )

            if _questionnaire is None or _questionnaire.is_empty():

                _questionnaire = await build_questionnaire_with_llm(

                    missing_fields=execution_plan.missing_fields,

                    questions=execution_plan.clarification_questions,

                    entities=execution_plan.extracted_entities,

                    intent=execution_plan.intent,

                    client=questionnaire_client,

                    # the questionnaire model sees what was ALREADY answered —

                    # a field answered in a prior round is skip-and-filled

                    # (validated), never re-asked.

                    context_summary=(

                        {"answered_history": prior_qa} if prior_qa else None

                    ),

                )

            # LLM-DECIDED SKIPS (validated): facts the model confirmed from

            # the known facts/context replace their questions.  They are

            # merged into the entities AND persisted as ANSWERED history

            # (bank question + validated value), so every later round's

            # merge picks them up and never re-asks what is already known.

            _filled = getattr(_questionnaire, "filled_facts", None) or {}

            if _filled:

                try:

                    execution_plan.extracted_entities.update(_filled)

                except Exception:  # noqa: BLE001 — merge is best-effort

                    pass

                from app.questionnaire import spec_for as _spec_for



                try:

                    await seed_clarification_history(

                        session_id,

                        [

                            {

                                "question": (_spec_for(_f).question or _f),

                                "answer": str(_v),

                            }

                            for _f, _v in _filled.items()

                        ],

                    )

                except Exception:  # noqa: BLE001 — persistence is best-effort

                    pass

            # Only the questions actually ASKED stay in the contract — a

            # filled (already answered) field must never reappear as

            # required.

            _asked_fields = list(_questionnaire.fields()) or list(

                execution_plan.missing_fields

            )

            question = _questionnaire.render_text()
            if not question or question == "Please provide more details.":
                if execution_plan.clarification_questions:
                    question = "\n".join(
                        f"{i}. {q}" if len(execution_plan.clarification_questions) > 1 else q
                        for i, q in enumerate(execution_plan.clarification_questions, 1)
                    )
                elif execution_plan.missing_fields:
                    from app.questionnaire import spec_for as _spec_for
                    _specs = [_spec_for(f) for f in execution_plan.missing_fields]
                    if len(_specs) == 1:
                        question = _specs[0].question
                    else:
                        question = "Please clarify the following details:\n" + "\n".join(
                            f"{i}. {s.question}" for i, s in enumerate(_specs, 1)
                        )
                else:
                    question = "Could you please clarify how this transaction should be recorded?"

            # offer the learned default inside the question

            # ("previously: cash - reply SAME to reuse").

            _hint_amt: Optional[float] = None
            try:
                _raw_amt = (execution_plan.extracted_entities or {}).get("amount")
                if _raw_amt is not None:
                    _hint_amt = float(_raw_amt)
            except (TypeError, ValueError):
                _hint_amt = None

            memory_hint = _preference_memory_hint(

                org_prefs, execution_plan.clarification_questions,

                amount=_hint_amt,

            )

            if memory_hint:

                question = f"{question}\n({memory_hint})"

            # R3.4a: never render model markdown in the question card.

            question = strip_markdown(question) or question

            # R3.4b: data-driven tap-to-answer options — INDEX-ALIGNED with

            # the numbered sub-questions (a None placeholder keeps the

            # alignment when a question has no finite option set).

            question_options = _questionnaire.render_options()
            if not question_options and question:
                derived = options_for_question(question)
                if derived:
                    question_options = [derived]

            # TRAIL: the hint exists for the QUESTION, not for the trail —

            # record whether this round actually consumed it (present in

            # the authored context / named in the rendered question), so

            # quality and latency queries can separate hint-fed rounds

            # from hint-skipped ones.

            _hint_name = str(

                getattr(classification, "account_hint_name", None) or ""

            ).strip()

            await _log_step(session_id, "QUESTIONNAIRE", {

                "fields": list(_asked_fields),

                # authoring provenance (llm_authored / llm_assisted / floor)

                # — NOT the clarification owner (that is telemetry.contract's

                # ``source`` on the AWAITING_CLARIFICATION step below).

                "authoring_source": str(getattr(_questionnaire, "source", "") or ""),

                "filled": sorted(_filled),

                "account_hint_present": bool(_hint_name),

                "account_hint_cited": bool(_hint_name)

                and _hint_name.lower() in question.lower(),

            })

            # Pillar 2 / Decision 2A: Living Draft Voucher Card in Sidebar/Preview Pane
            _living_draft_dict = None
            if getattr(settings, "living_draft_enabled", True):
                try:
                    from app.living_draft import build_living_draft
                    _draft_obj = build_living_draft(
                        intent=execution_plan.intent,
                        entities=execution_plan.extracted_entities,
                        missing_fields=list(_asked_fields),
                        nature=(
                            getattr(classification, "transaction_nature", None)
                            or execution_plan.extracted_entities.get("transaction_nature")
                        ),
                    )
                    _living_draft_dict = _draft_obj.to_dict() if hasattr(_draft_obj, "to_dict") else (_draft_obj.model_dump() if hasattr(_draft_obj, "model_dump") else dict(_draft_obj))
                except Exception as _ld_exc:
                    log.warning("agent.living_draft_failed", error=str(_ld_exc)[:200])

            # Pillar 1 & 3: Consultative Advisory & Progressive Single-Turn Dialogue Pacing
            _conv_q = question
            _conv_options = question_options
            _prog_chips: List[str] = []
            if getattr(settings, "conversational_partner_enabled", True):
                try:
                    from app.consultative_advisory import get_consultative_advice, is_consultative_query
                    from app.conversational_manager import (
                        compose_consultative_response_with_draft,
                        format_claude_style_progressive_question,
                    )
                    _prog_q, _prog_chips, _prog_opts = format_claude_style_progressive_question(
                        intent=execution_plan.intent,
                        missing_fields=list(_asked_fields),
                        entities=execution_plan.extracted_entities,
                        nature=(
                            getattr(classification, "transaction_nature", None)
                            or execution_plan.extracted_entities.get("transaction_nature")
                        ),
                    )
                    _q_src = str(getattr(_questionnaire, "source", "") or "")
                    _has_llm_authored_q = _q_src in ("llm_authored", "llm_assisted") and bool(question and question.strip())
                    if is_consultative_query(user_message):
                        _advice = get_consultative_advice(user_message, entities=execution_plan.extracted_entities)
                        _conv_q = compose_consultative_response_with_draft(
                            user_query=user_message,
                            living_draft=_living_draft_dict or {},
                            next_question=question if _has_llm_authored_q else _prog_q,
                            advice=_advice,
                        )
                    elif _has_llm_authored_q:
                        _conv_q = question
                    elif (
                        any(f in _asked_fields for f in ("useful_life_years", "depreciation_method", "salvage_value", "transaction_nature"))
                        or bool(execution_plan.extracted_entities.get("line_items"))
                        or _q_src == "floor"
                    ):
                        _conv_q = _prog_q

                    _sync_schedule_pacing = bool(
                        _prog_chips
                        and (
                            any(f in _asked_fields for f in ("useful_life_years", "depreciation_method", "salvage_value"))
                            or bool(execution_plan.extracted_entities.get("line_items"))
                            or not _has_llm_authored_q
                            or not _conv_options
                        )
                    )
                    if _sync_schedule_pacing:
                        _conv_options = [[{"value": c, "label": c} for c in _prog_chips]]
                except Exception as _cp_exc:
                    log.warning("agent.conversational_pacing_failed", error=str(_cp_exc)[:200])

            # Dynamic live bank/cash payment options for PO/GRN -> BILLED clarification
            if (
                execution_plan.intent in ("update_document_status", "update_purchase_order_status")
                and str(execution_plan.extracted_entities.get("target_status") or "").upper() == "BILLED"
                and "payment_type" in list(_asked_fields or [])
            ):
                _po_chips: List[str] = []
                try:
                    from app.repositories import bank_repository as _clar_bank_repo
                    _cbanks = await _clar_bank_repo.list_bank_accounts(organization_id, is_active=True, limit=10) or []
                    _ccash = await _clar_bank_repo.list_cash_accounts(organization_id, is_active=True, limit=10) or []
                    for _b in _cbanks:
                        _lbl = str(_b.get("account_name") or _b.get("bank_name") or "Bank").strip()
                        _po_chips.append(f"Bank Transfer ({_lbl})")
                    if not _cbanks:
                        _po_chips.append("Bank Transfer")
                    for _c in _ccash:
                        _clbl = str(_c.get("name") or "Cash").strip()
                        _po_chips.append(f"Cash ({_clbl})")
                    if not _ccash:
                        _po_chips.append("Cash")
                except Exception:
                    _po_chips.extend(["Bank Transfer", "Cash"])
                _po_chips.append("On Credit (Keep Bill Open)")
                _doc_lbl = str(execution_plan.extracted_entities.get("document_reference") or "this GRN")
                _conv_q = (
                    f"How was **{_doc_lbl}** settled when converting to a Purchase Bill? "
                    "Choose one of your configured Bank or Cash accounts below, or select **On Credit** to keep the bill OPEN."
                )
                _prog_chips = _po_chips
                _conv_options = [[{"value": c, "label": c} for c in _po_chips]]
                _sync_schedule_pacing = True

            _clar_chips = (
                _prog_chips
                if (_sync_schedule_pacing or not (_conv_options or question_options))
                else None
            )
            _clar_snap = json.dumps({
                "intent": execution_plan.intent,
                "extracted_entities": execution_plan.extracted_entities,
                "missing_fields": list(_asked_fields or execution_plan.missing_fields or []),
                "requires_confirmation": getattr(execution_plan, "requires_confirmation", False),
            })
            clarification = await create_clarification(
                session_id=session_id,
                question=_conv_q or question,
                required_fields=_asked_fields,
                options=_clar_chips,
                reason=_clar_snap,
            )

            # TRAIL (clarification.v1): the parking EVENT itself — planner
            # questionnaires previously returned without ever logging an
            # AWAITING marker, so per-source rates had no denominator here.
            await _log_step(
                session_id,
                "AWAITING_CLARIFICATION",
                _clarification_telemetry(
                    "planner_questionnaire",
                    required_fields=list(_asked_fields),
                    question=(_conv_q or question)[:500],
                ),
            )

            _frontier = {}
            try:
                from app.conversational_manager import enrich_frontier_metadata
                _frontier = enrich_frontier_metadata(
                    user_message=user_message,
                    living_draft=_living_draft_dict,
                    entities=execution_plan.extracted_entities,
                    intent=execution_plan.intent,
                )
            except Exception as _f_exc:
                log.warning("agent.enrich_frontier_clarification_failed", error=str(_f_exc)[:160])

            _safe_question = _conv_q or (clarification.get("question", question) if isinstance(clarification, dict) else question)
            _prog_state = _frontier.get("intent_progression")
            if not _prog_state:
                try:
                    from app.conversational_manager import build_intent_progression
                    _prog_state = build_intent_progression(
                        intent=execution_plan.intent,
                        entities=execution_plan.extracted_entities,
                        missing_fields=list(_asked_fields),
                        status="clarifying",
                        active_question=_safe_question,
                    )
                except Exception:
                    pass

            _resp_data = {"living_draft": _living_draft_dict} if _living_draft_dict else {}
            if _prog_state:
                _resp_data["intent_progression"] = _prog_state

            return AgentResponse(

                status=ExecutionStatus.AWAITING_CLARIFICATION,

                execution_id=session_id,

                question=_safe_question,

                required_information=_asked_fields,

                options=_clar_chips,

                question_options=_conv_options or question_options,

                questionnaire=_questionnaire.to_payload(),

                requires_user_input=True,

                living_draft=_living_draft_dict,

                intent_progression=_prog_state,

                interactive_artifacts=_frontier.get("interactive_artifacts"),

                simulations=_frontier.get("simulations"),

                vendor_insights=_frontier.get("vendor_insights"),

                next_best_actions=_frontier.get("next_best_actions"),

                data=_resp_data or None,

            )

        if execution_plan.requires_clarification:

            log.warning(

                "agent.clarification_budget_exhausted",

                rounds=len(prior_qa),

                proceeding_with_partial_info=True,

            )



        # ---- PHASE 2c: DETERMINISTIC REPORT FAST-PATH ----

        # Plain reports/lookups with no open questions skip the LLM: the
        # planner's intent directly drives the read-only tools and the
        # rows are formatted deterministically.  Returns None for anything
        # ambiguous - the normal model path then handles it.
        #
        # CA COGNITIVE RULE: An analytical or filtered user inquiry
        # (e.g. "what are the last 3 entries", "show recent transactions",
        # "who are top customers?") is an intelligent question requiring LLM
        # reasoning and synthesis — NEVER hijack it with a raw database dump!
        _msg_lower = (user_message or "").strip().lower()
        _is_analytical_inquiry = any(
            kw in _msg_lower
            for kw in ("last", "recent", "latest", "what", "which", "how", "why", "who", "top", "tell me", "?")
        )
        if not _is_analytical_inquiry:
            fast_response = await _try_report_fast_path(
                execution_plan=execution_plan,
                session_id=session_id,
                organization_id=organization_id,
                user_id=user_id,
                auth=auth,
            )
            if fast_response is not None:
                return fast_response

        # Fallback completion for Virtual CFO advisory route
        if execution_plan.intent in (
            "financial_advisory", "financial_analysis", "health_check",
            "cash_flow_analysis", "expense_analysis", "tax_advisory",
        ):
            evidence: Dict[str, Any] = {}
            advisory_report = ""
            try:
                from app.financial_advisor import generate_cfo_advisory, collect_cfo_evidence
                if collect_cfo_evidence is not None:
                    evidence = await collect_cfo_evidence(organization_id)
                if generate_cfo_advisory is not None:
                    advisory_report = await generate_cfo_advisory(
                        user_query=user_message,
                        evidence=evidence,
                        org_context=_org_profile if isinstance(_org_profile, dict) else {},
                    )
            except Exception as _cfo_err:
                log.warning("agent.cfo_advisory_failed", error=str(_cfo_err))

            if not advisory_report:
                try:
                    from app.financial_advisor import generate_deterministic_cfo_summary
                    advisory_report = generate_deterministic_cfo_summary(
                        evidence,
                        org_context=_org_profile if isinstance(_org_profile, dict) else {},
                    )
                except Exception:
                    advisory_report = f"Financial advisory assessment completed for: {user_message}"

            await _update_status(session_id, ExecutionStatus.COMPLETED)
            await _log_step(session_id, "COMPLETED", {
                "route": "financial_advisory",
                "intent": execution_plan.intent,
            })
            try:
                await create_execution_result(
                    session_id=session_id,
                    result_data={
                        "summary": advisory_report,
                        "route": "financial_advisory",
                        "intent": execution_plan.intent,
                        "evidence": evidence,
                    },
                    summary=advisory_report,
                    action_type=execution_plan.intent,
                    verification_status="UNVERIFIED",
                    status="COMPLETED",
                )
            except Exception as _res_exc:
                log.warning("agent.advisory_result_save_failed", error=str(_res_exc)[:200])

            return AgentResponse(
                status=ExecutionStatus.COMPLETED,
                execution_id=session_id,
                action=execution_plan.intent,
                summary=advisory_report,
                data={"intent": execution_plan.intent, "route": "advisory"},
            )




        # ---- P5 GUARD: bank accounts are never invented. ------------------

        # A transfer needs EXISTING bank accounts; an empty lookup is a

        # configuration state the user must resolve — the agent must not

        # create bank accounts (and GL accounts) on its own initiative.

        if execution_plan.intent == "record_bank_transfer" and not confirmation_granted:

            from app.services import bank_service



            # Ask ONCE per conversation — after the user has answered the

            # bank-configuration question, the model proceeds (creation is

            # then user-sanctioned or explicitly declined).

            already_asked = any(

                "bank account" in (qa.get("question") or "").lower()

                for qa in prior_qa

            )

            banks = await bank_service.list_bank_accounts(organization_id)

            if not banks and not already_asked:

                question = (

                    "No bank accounts are configured for this organization, "

                    "so a bank-to-cash transfer cannot be recorded yet. I "

                    "will not create bank accounts on my own. Please add "

                    "them under Banking → Bank Accounts (or tell me to "

                    "create them, including the bank name and account "

                    "details), then ask me again."

                )

                await create_clarification(

                    session_id=session_id,

                    question=question,

                    required_fields=["bank_accounts_configuration"],

                )

                await _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION)

                await _log_step(session_id, "AWAITING_CLARIFICATION", {

                    "source": "bank_accounts_configuration",

                    "question": question[:500],

                })

                return AgentResponse(

                    status=ExecutionStatus.AWAITING_CLARIFICATION,

                    execution_id=session_id,

                    question=question,

                    required_information=["bank_accounts_configuration"],

                    requires_user_input=True,

                )



        # ---- CASH-CONFIG GATE: a user-sanctioned YES on the parked

        # cash-ledger question creates the default drawer before any

        # execution path (model, fast path, or approval re-run) can settle

        # in cash.  P5 pattern: creation ONLY after an explicit YES — never

        # on the agent's own initiative; links the EXISTING cash GL account

        # (never invents a GL, never falls back to the bank ledger).

        if _cash_drawer_creation_pending(prior_qa):

            from app.services import bank_service



            drawer_before = await bank_service.repo.get_default_cash_account(

                organization_id

            )

            created_drawer = await bank_service.ensure_default_cash_account(

                organization_id

            )

            if created_drawer and not drawer_before:

                # Durable observability marker (structlog is lost on Vercel

                # — DEFECT3) — written only on the turn that actually

                # created the drawer, never on later idempotent passes.

                await _log_step(session_id, "CASH_DRAWER_CREATED", {

                    "cash_account_id": str(created_drawer.get("id")),

                    "name": created_drawer.get("name"),

                    "gl_account_id": str(created_drawer.get("gl_account_id")),

                    "source": "cash_accounts_configuration",

                })



        _phase_elapsed("context.start")

        # ---- PHASE 3: CONTEXT LOADING ------------------------------------

        await _update_status(session_id, ExecutionStatus.CONTEXT_LOADING)

        # entity_hints was computed at the classification hoist above — the

        # same dict, carried unchanged into the context below.

        if approved_tool_calls is not None:

            # P0-①: the frozen approved plan has NO consumer for the domain

            # context — Phase 4 (its only heavy reader) is skipped, and

            # verification reads tool results, not context rows.  Build the

            # STRUCTURE from the planner's entities + already-loaded org

            # preferences: zero DB round-trips (kills the 12-query build AND

            # the duplicate org-preferences fetch on this path).

            context = AgentContext(

                organization={},

                user={"user_id": str(user_id)},

                extracted_entities=entity_hints,

                clarification_history=list(prior_qa),

                org_preferences=dict(org_prefs or {}),

            )

        else:

            context = await build_context(

                organization_id=organization_id,

                user_id=user_id,

                intent=execution_plan.intent,

                entity_hints=entity_hints,

                clarification_history=prior_qa,

                # The PLANNER owns which evidence this intent needs; the DB

                # rules table only covers a handful of intents, so passing the

                # plan's own sources is what keeps the Phase-4 model from

                # planning blind (see context_manager: required_slugs union).

                required_context=list(execution_plan.required_context or []),

                # P1-⑦ (forensic latency report ⑦): org preferences were

                # already loaded this turn — pass them through (kills the

                # duplicate query) — and skip the seven domain fetches when a

                # validated reasoning proposal owns the plan (Phase 4, their

                # only heavy consumer, does not run; traced: open_questions

                # feeds logs only, gates look up their own rows, prompts.py

                # renders relevant_* only for the Phase-4 prompt).

                org_preferences=dict(org_prefs or {}),

                domain_fetches=_reasoning_calls is None,

                # P2-⑫: rows already loaded at entry (moved, not added —

                # the same queries build_context used to run itself).

                organization=_org_row,

                financial_year=_fy_row,

                accounting_period=_period_row,

            )

        # the classification rode in with the hoist above — its products now

        # travel WITH the context so every later LLM call reassesses them

        # instead of silently replacing them with a keyword route.

        context.classification = classification

        context.preliminary_extraction = dict(_preliminary or {})

        # PER-BUSINESS CONTEXT carrier: the continuation round (a different

        # function) reads this off the context when it composes its directive.

        context.org_profile_text = _profile_block

        if _reasoning is not None:

            context.live_evidence = [

                result.as_dict() for result in (_reasoning.evidence_results or [])

            ]

            context.accounting_reasoning = {

                "status": _reasoning.status,

                "understanding": _reasoning.understanding,

                "proposal": _reasoning.proposal,

                "evidence_summary": render_evidence_compact(

                    _reasoning.evidence_results or []

                ),

            }

        await _log_step(session_id, "CONTEXT_LOADING", {

            "customers": len(context.relevant_customers),

            "suppliers": len(context.relevant_suppliers),

            "accounts": len(context.relevant_accounts),

            "live_evidence": len(context.live_evidence),

            # Why a count is zero must be recoverable from the trail: the

            # sources the planner asked for vs. what came back.

            "required_sources": list(

                execution_plan.required_context or []

            ),

        })



        _phase_elapsed("context.built")

        # ---- PHASE 3b: CLASSIFICATION — computed once, above PHASE 2b ------

        # The CALL 2 hoist owns the run (account identified BEFORE any

        # question); its products — already on execution_plan — ride the

        # context set above, and every later consumer (3c requirements, 3d

        # impact map, the config-gap gate, Phase 4/5) reads the same object.

        # ---- PHASE 3c: 360° DEPENDENCY GRAPH (requirement gap analysis) ---

        # Every materially relevant dimension gets an explicit resolution

        # state; only genuinely-open user decisions become questions.  An

        # empty ERP context is valid information — never a failure.

        from app.reasoning import analyze_requirements, collect_open_questions



        dependency_nodes = analyze_requirements(
            intent=execution_plan.intent,
            entities=execution_plan.extracted_entities,
            missing_fields=execution_plan.missing_fields,
            classification=classification,
            relevant_customers=context.relevant_customers,
            relevant_suppliers=context.relevant_suppliers,
            relevant_bank_accounts=context.relevant_bank_accounts,
            impact_map=execution_plan.impact_map,
        )

        open_questions = collect_open_questions(dependency_nodes)

        await _log_step(session_id, "REQUIREMENT_ANALYSIS", {

            "dependencies": [n.as_dict() for n in dependency_nodes],

            "open_questions": [q["field"] for q in open_questions],

        })



        _phase_elapsed("requirements.done", open_questions=[q["field"] for q in open_questions])

        # ---- PHASE 3d: NATURE-REFINED IMPACT MAP (negative reasoning) -----

        # With the economic NATURE known, refine the event profile: the

        # 360° impact map becomes precise (INVENTORY stock vs FIXED_ASSET

        # capitalisation vs EXPENSE vs SERVICE) and the PROHIBITED mutation

        # set is finalised.  This is authoritative context for the model

        # and enforced by the executor below.

        from app.reasoning import build_event_profile as build_refined_profile



        event_profile = build_refined_profile(
            execution_plan.intent,
            classification=classification,
            llm_event=execution_plan.economic_event,
            llm_impact_map=execution_plan.impact_map,
            llm_prohibited_actions=execution_plan.prohibited_actions,
            llm_nature=execution_plan.transaction_nature,
        )

        execution_plan.economic_event = event_profile.event.value
        execution_plan.impact_map = dict(event_profile.affected)
        execution_plan.prohibited_actions = [
            p.as_dict() for p in event_profile.prohibited
        ]

        context.economic_event = event_profile.event.value

        context.impact_map = dict(event_profile.affected)

        context.prohibited_actions = [

            p.as_dict() for p in event_profile.prohibited

        ]

        await _log_step(session_id, "IMPACT_ANALYSIS", event_profile.as_dict())



        if (

            classification.requires_clarification

            and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS

            and _reasoning_calls is None

            # P0-①: the classification still RUNS on approved turns (its

            # nature refines the event profile that powers the executor's

            # prohibited-tools guard) but its question must never park a

            # confirmed plan — any configuration gap was resolved during the

            # original turn.

            and approved_tool_calls is None

            and execution_plan.intent not in _READ_ONLY_LOOKUPS_GATE

            and not _is_read_only_inquiry(user_message, execution_plan.intent)

        ):

            if execution_plan.extracted_entities.get("requires_disambiguation"):
                question = execution_plan.extracted_entities["disambiguation_question"]
                options_list = execution_plan.extracted_entities.get("disambiguation_options") or []
                opt_labels = [o["label"] for o in options_list] if options_list else []
                await _log_step(
                    session_id,
                    "AWAITING_CLARIFICATION",
                    _clarification_telemetry(
                        "classifier_gate",
                        branch="multi_record_disambiguation",
                        required_fields=["selected_document_id"],
                        question=question[:500],
                    ),
                )
                clarification = await create_clarification(
                    session_id=session_id,
                    question=question,
                    required_fields=["selected_document_id"],
                )
                return AgentResponse(
                    status=ExecutionStatus.AWAITING_CLARIFICATION,
                    execution_id=session_id,
                    question=clarification.get("question", question),
                    required_information=["selected_document_id"],
                    options=opt_labels,
                    question_options=[options_list] if options_list else None,
                    requires_user_input=True,
                )

            if classification.transaction_nature:

                # Configuration gap: the nature is decided (user answer /

                # rules) but no matching account exists.  Ask a targeted

                # CONFIGURATION question — asked only ONCE per conversation

                # (afterwards the model creates/selects the account itself).

                already_asked = any(

                    "chart of accounts" in (qa.get("question") or "").lower()

                    for qa in prior_qa

                )

                if already_asked:

                    pass  # continue to the model with the config-gap context

                else:

                    nature_label = classification.transaction_nature.replace("_", " ").lower()

                    # Smart account resolution: offer the user the most

                    # relevant EXISTING accounts (e.g. 'bonus' → Salaries /

                    # Wages) AND the option to create a dedicated account.

                    candidates = list(

                        getattr(classification, "candidate_accounts", None) or []

                    )

                    # CONTRACT-FIRST: the decision layer's clarification_reason

                    # is a planner-merge contract question ("should i create" +

                    # no '<name>' account + under '<head>') — show IT, so YES

                    # -> create the child under its heading and "use <related>"

                    # -> the named account posts next turn (informed consent

                    # closes BOTH legs of the treatment round).

                    _clar = str(

                        getattr(classification, "clarification_reason", None) or ""

                    ).strip()

                    _contract_ok = bool(

                        getattr(classification, "proposed_account_name", None)

                    ) and (

                        "should i create" in _clar.lower()

                        and re.search(r"no '(.+?)' account", _clar) is not None

                    )

                    if _contract_ok:

                        question = _clar

                        if getattr(classification, "account_hint_id", None):

                            # RELATED leg: both choices of the treatment

                            # round are tappable — use the near-relevant

                            # ledger, or create the dedicated child.

                            options = [

                                f"Use {classification.account_hint_name}",

                                "Yes, create it",

                            ]

                        else:

                            # NONE leg: "Yes, create it" is the proposal;

                            # the model's own candidate alternatives stay

                            # tappable too (a bare name answers the merge

                            # into entities["account_name"] and posts to

                            # exactly that ledger).

                            _cands = [

                                str(c)

                                for c in (

                                    getattr(

                                        classification, "candidate_accounts", None

                                    )

                                    or []

                                )

                            ][:3]

                            options = (

                                ["Yes, create it", *_cands]

                                if _cands

                                else ["Yes, create it", "Use an existing account"]

                            )

                    elif candidates:

                        suggestion = ", ".join(

                            f"'{c}'" for c in candidates[:4]

                        )

                        question = (

                            f"There is no dedicated account for this entry "

                            f"(nature: {nature_label}). You can classify it "

                            f"under an existing account — for example "

                            f"{suggestion} — or I can create a new dedicated "

                            f"account for it. Which do you prefer? "

                            f"(Say 'create' for a new account, or name the "

                            f"account to use.)"

                        )

                        options = [*candidates[:4], "Create new account"]

                    else:

                        question = (

                            f"There is no {nature_label} account in your chart of "

                            f"accounts for this entry. Should I create one (for "

                            f"example a 'Computer Equipment' fixed-asset account), "

                            f"or do you want to use a specific existing account?"

                        )

                        options = ["Create new account"]

                    # R3.4: account NAMES only in user-facing text (never

                    # internal codes) and tappable options.

                    question = strip_markdown(question) or question

                    await _log_step(

                        session_id,

                        "AWAITING_CLARIFICATION",

                        _clarification_telemetry(

                            "classifier_gate",

                            branch=(

                                "treatment" if _contract_ok else "config_gap"

                            ),

                            required_fields=["account_configuration"],

                            question=question[:500],

                        ),

                    )

                    clarification = await create_clarification(

                        session_id=session_id,

                        question=question,

                        required_fields=["account_configuration"],

                    )

                    return AgentResponse(

                        status=ExecutionStatus.AWAITING_CLARIFICATION,

                        execution_id=session_id,

                        question=clarification.get("question", question),

                        required_information=["account_configuration"],

                        options=options,

                        question_options=[

                            [

                                {"value": str(o), "label": str(o)}

                                for o in options

                            ]

                        ],

                        requires_user_input=True,

                    )

            else:
                _extracted = execution_plan.extracted_entities or {}
                if execution_plan.intent in ("unknown", None, "") and not (_extracted.get("item_description") or _extracted.get("description")):
                    from app.questionnaire import QUESTION_BANK
                    spec = QUESTION_BANK.get("transaction_intent")
                    question = spec.question if spec else "Could you please clarify what action you would like to take? (a) Pay a Supplier Bill, (b) Receive Customer Payment against an Invoice, (c) Record an Expense, (d) Direct Sale, or (e) Direct Purchase?"
                    nature_options = ["Pay a Supplier Bill", "Receive Customer Payment", "Record an Expense", "Record a Sale", "Record a Purchase"]
                    req_fields = ["transaction_intent"]
                    branch_name = "transaction_intent"
                else:
                    question = _classification_question(classification)
                    nature_options = options_for_question(question)
                    req_fields = ["transaction_nature"]
                    branch_name = "nature_4way"

                question = strip_markdown(question) or question

                await _log_step(

                    session_id,

                    "AWAITING_CLARIFICATION",

                    _clarification_telemetry(

                        "classifier_gate",

                        branch=branch_name,

                        required_fields=req_fields,

                        question=question[:500],

                    ),

                )

                clarification = await create_clarification(

                    session_id=session_id,

                    question=question,

                    required_fields=req_fields,

                )

                return AgentResponse(

                    status=ExecutionStatus.AWAITING_CLARIFICATION,

                    execution_id=session_id,

                    question=clarification.get("question", question),

                    required_information=["transaction_nature"],

                    question_options=[nature_options] if nature_options else None,

                    requires_user_input=True,

                )



        # ---- PHASE 3.5: DETERMINISTIC MUTATION FAST PATH (instant mode) ---

        # When the reasoning layers have fully resolved the transaction,

        # the tool call is built here and the 30-85s LLM planning call is

        # SKIPPED entirely (see _deterministic_mutation_calls).  Returns

        # None whenever anything is unresolved - the model path below then

        # handles it exactly as before.

        # BEFORE the tool call, the named party is

        # RESOLVED like a chartered accountant would - exact match → use

        # it; similar matches → the user picks the real party; nothing

        # found → the user confirms the new party ledger.  Never silently

        # invented.

        _phase_elapsed("party_question.start")

        # P1-⑨ (forensic latency report §5): all four gate LOOKUPS run once,

        # concurrently, up front — then each ask-check below runs in the

        # original deterministic order (party → settlement → catalog →

        # revenue), so which question the user sees is unchanged.

        party_question = settlement_question = catalog_question = review = None

        if _reasoning_calls is None and approved_tool_calls is None:

            (

                party_question,

                settlement_question,

                catalog_question,

                review,

            ) = await _resolve_gate_questions(

                organization_id=organization_id,

                execution_plan=execution_plan,

            )

        else:

            _gate_skip_reason = (

                "approved plan reuse — plan frozen by confirmation"

                if approved_tool_calls is not None

                else "validated LLM accounting proposal is in force"

            )

            # A validated LLM accounting proposal already inspected the books

            # and declared which records are — and are NOT — affected. Python

            # does not re-invent a party requirement on top of that; it still

            # enforces registry, permissions, constraints and the confirmation

            # gate at execution time.

            for _skipped_gate in (

                "party_resolution",

                "settlement_check",

                "catalog_check",

                "revenue_ledger_review",

            ):

                await _log_step(session_id, "GATE_SKIPPED", {

                    "gate": _skipped_gate,

                    "reason": _gate_skip_reason,

                })

        if party_question:

            party_required = party_question.get("required_fields") or [

                "supplier_name"

            ]

            clarification = await create_clarification(

                session_id=session_id,

                question=party_question["question"],

                required_fields=party_required,

            )

            await _log_step(session_id, "AWAITING_CLARIFICATION", {

                "source": "party_resolution",

                "question": party_question["question"][:300],

            })

            return AgentResponse(

                status=ExecutionStatus.AWAITING_CLARIFICATION,

                execution_id=session_id,

                question=clarification.get("question", party_question["question"]),

                options=party_question.get("options"),

                required_information=party_required,

                requires_user_input=True,

            )

        _phase_elapsed("party_question.done", asked=bool(party_question))

        # CA treatment 3 — SETTLEMENT CHECK: a settle-existing-payable

        # request locates the unpaid payable and CONFIRMS it with the

        # user before any payment is recorded (never silently settled,

        # never a second expense).  No unpaid payable → the fallback

        # re-picks the treatment.

        _phase_elapsed("settlement_question.start")

        # P1-⑨: lookup already resolved concurrently above.

        if settlement_question:

            settle_required = settlement_question.get("required_fields") or [

                "settlement_check"

            ]

            clarification = await create_clarification(

                session_id=session_id,

                question=settlement_question["question"],

                required_fields=settle_required,

            )

            await _log_step(session_id, "AWAITING_CLARIFICATION", {

                "source": "settlement_check",

                "question": settlement_question["question"][:300],

            })

            return AgentResponse(

                status=ExecutionStatus.AWAITING_CLARIFICATION,

                execution_id=session_id,

                question=clarification.get(

                    "question", settlement_question["question"]

                ),

                options=settlement_question.get("options"),

                required_information=settle_required,

                requires_user_input=True,

            )

        _phase_elapsed("settlement_question.done", asked=bool(settlement_question))

        # invoice lines naming items

        # that are not in the product/service catalog are resolved the

        # same way the party gate works — the user decides ONCE whether

        # the catalog grows; nothing is silently invented.

        _phase_elapsed("catalog_question.start")

        # P1-⑨: lookup already resolved concurrently above.

        if catalog_question:

            # A DECISION question, not an item question.  The old tag here was

            # ["item_description"], so the chip answer ("Yes - add to catalog")

            # was stored as the invoice item — destroying "consultancy

            # charges" — while `continue` skipped the branch below, so the

            # decision was never recorded either; the next turn then proposed

            # a revenue ledger literally named "Yes - add to catalog Sales".

            # "catalog_decision" is not a merge field, so the answer falls to

            # the keyword chain where the decision IS parsed.

            clarification = await create_clarification(

                session_id=session_id,

                question=catalog_question["question"],

                required_fields=["catalog_decision"],

            )

            await _log_step(session_id, "AWAITING_CLARIFICATION", {

                "source": "catalog_check",

                "question": catalog_question["question"][:300],

            })

            return AgentResponse(

                status=ExecutionStatus.AWAITING_CLARIFICATION,

                execution_id=session_id,

                question=clarification.get(

                    "question", catalog_question["question"]

                ),

                options=catalog_question.get("options"),

                required_information=["item_description"],

                requires_user_input=True,

            )

        _phase_elapsed("catalog_question.done", asked=bool(catalog_question))



        # ---- PHASE 3c: SALE REVENUE-LEDGER REVIEW (flexible COA) ----------

        # A sale must never be booked to an arbitrary revenue account.  When the

        # item sold names a stream with no dedicated ledger, ASK — and create the

        # ledger on approval — BEFORE any execution.  Never assumes.

        # P1-⑨: lookup already resolved concurrently above (None on the

        # proposal/approved path — the GATE_SKIPPED logs moved up front).

        if review is not None:

            # PERSIST the question — the answer round must find a pending

            # clarification row.  (Without this row the answer was silently

            # discarded on resume and the SAME question was re-asked forever.)

            clarification = await create_clarification(

                session_id=session_id,

                question=review["question"],

                required_fields=["revenue_ledger_decision"],

                options=review.get("options"),

                reason=json.dumps({

                    "intent": getattr(execution_plan, "intent", "create_invoice"),

                    "extracted_entities": execution_plan.extracted_entities or {},

                    "missing_fields": ["revenue_ledger_decision"],

                }, default=str),

            )

            log.info(

                "ledger_question_created",

                session_id=str(session_id),

                clarification_id=str(clarification.get("id")),

            )

            await _log_step(session_id, "AWAITING_CLARIFICATION", {

                "source": "revenue_ledger",

                "question": review["question"][:300],

            })

            return AgentResponse(

                status=ExecutionStatus.AWAITING_CLARIFICATION,

                execution_id=session_id,

                question=review["question"],

                options=review.get("options"),

                required_information=["revenue_ledger_decision"],

                requires_user_input=True,

            )



        if approved_tool_calls:

            # The user approved THIS plan (snapshot stored with the

            # confirmation): reuse it verbatim — no re-planning, no fresh

            # LLM tool selection, no way to lose the approved entities.

            deterministic_calls: Optional[List[ToolCall]] = list(approved_tool_calls)

            await _log_step(session_id, "APPROVED_PLAN_REUSED", {

                "tools": [tc.tool_name for tc in deterministic_calls],

            })

        elif _reasoning_calls:

            # The validated LLM accounting proposal IS the plan: the model

            # inspected the live books, stated the interpretation, the affected

            # records, the impact, what will NOT change and the uncertainty, and

            # Python accepted it.  Execution still passes through the full

            # security/validation/confirmation stack below.

            deterministic_calls = list(_reasoning_calls)
            if execution_plan.extracted_entities.get("order_status") == "ORDERED":
                for _tc in deterministic_calls:
                    if _tc.tool_name == "create_purchase_order" and str(_tc.arguments.get("status") or "RFQ").upper() == "RFQ":
                        _tc.arguments["status"] = "ORDERED"

            execution_plan.requires_confirmation = True

            await _log_step(session_id, "REASONING_PLAN_EXECUTION", {

                "tools": [tc.tool_name for tc in deterministic_calls],

                "source": "llm_accounting_reasoning",

            })

        else:

            deterministic_calls = await _deterministic_mutation_calls(

                organization_id=organization_id,

                execution_plan=execution_plan,

                classification=classification,

            )

        _phase_elapsed("deterministic.done", fast=deterministic_calls is not None)

        llm_text = ""

        planned_tool_calls: List[ToolCall] = []

        # The provider client exists only on the MODEL path (the deterministic

        # fast path never talks to a provider).  Declared here so the Phase-5

        # lookup-continuation round can safely check for it.

        client: Optional[Any] = None

        if deterministic_calls is not None:

            planned_tool_calls = deterministic_calls

            await _log_step(session_id, "DETERMINISTIC_EXECUTION", {

                "intent": execution_plan.intent,

                "bypass_llm": True,

                "tools": [tc.tool_name for tc in planned_tool_calls],

            })

        else:

            # ---- PHASE 4: AI REASONING (planning call — Qwen → Gemini) ----

            # First call WITHOUT executor — gets the model's planned tool calls

            # so we can check the confirmation gate BEFORE executing anything.

            # The orchestrator dispatches to Qwen (primary) and falls back to

            # Gemini only on genuine provider failure.

            if _provider_down:

                # The SAME provider chain already failed the accounting

                # reasoning round in this request.  A second (and third) attempt

                # adds tens of seconds and can only produce a route that was not

                # decided on the books — so the run stops honestly instead, with

                # nothing recorded and every fact kept for the resend.

                await _update_status(session_id, ExecutionStatus.FAILED)

                _fail_reason = str(

                    getattr(_reasoning, "failure_reason", "") or ""

                )

                await _log_step(session_id, "FAILED", {

                    "reason": "provider_unavailable",

                    "stage": "reasoning",

                    "rounds": _reasoning.rounds,

                    # Distinguishes "no answer was produced" (finish_reason=length,

                    # empty content) from a genuine timeout/provider outage — the

                    # user-facing wording keys off it below.

                    "failure_reason": _fail_reason or "unknown",

                })

                # `failure_reason` distinguishes an empty answer from a real

                # timeout — the wording must not lie about which happened.

                _summary = _provider_down_summary(_fail_reason)

                return AgentResponse(

                    status=ExecutionStatus.FAILED,

                    execution_id=session_id,

                    summary=_summary,

                )

            client = get_client()

            # simple lookup intents that reached

            # the model (the deterministic fast-path did not apply - ambiguous

            # phrasing) get a lighter output budget.

            light_budget = execution_plan.intent in _LIGHT_BUDGET_INTENTS

            # PROGRESS VISIBILITY: the planning round-trip is the first point

            # where a request sits for tens of seconds doing nothing the user

            # can see (measured 6-16s; the provider endpoint itself costs

            # ~15-20s per probe from ap-southeast-1).  Emit the INTERPRETING

            # phase so the progress UI shows a real stage with rotating status

            # text instead of freezing on the last recorded one.

            # _STEP_TYPE_MAP already maps INTERPRETING -> REASON.

            await _log_step(session_id, "INTERPRETING", {

                "source": "llm_planning",

                "intent": execution_plan.intent,

            })

            _phase_elapsed("llm_call.start")

            planning_result, provider_stall = await _bounded_provider_call(

                client.generate_with_tools(

                    user_message=user_message,

                    context=context,

                    light_budget=light_budget,

                    excluded_tools=excluded_tools or None,

                ),

                budget=_LLM_PLANNING_BUDGET_SECONDS,

                stage="planning",

            )

            if planning_result is None:

                # Bounded failure instead of a platform kill: the session is

                # closed honestly and the user can simply answer again — every

                # fact already given is preserved in this conversation.

                await _update_status(session_id, ExecutionStatus.FAILED)

                await _log_step(session_id, "FAILED", {

                    "reason": provider_stall,

                    "stage": "planning",

                })

                return AgentResponse(

                    status=ExecutionStatus.FAILED,

                    execution_id=session_id,

                    summary=_provider_stall_summary(provider_stall),

                )

            _phase_elapsed("llm_call.done")

            llm_text = planning_result.get("text", "")

            planned_tool_calls = planning_result.get("tool_calls", [])

            # The planning RESULT was previously invisible in the trail (only

            # the pre-call marker was logged), so a read-only-only plan looked

            # like a mystery (production 2026-10-01, building session

            # 6b78909c).  Record the tools and a slice of the model's text.

            await _log_step(session_id, "PLANNING", {

                "source": "llm_planning_result",

                "intent": execution_plan.intent,

                "tools": [tc.tool_name for tc in planned_tool_calls],

                "text": str(llm_text or "")[:400],

            })



        # ---- PHASE 4b: Model-driven clarification gate ---------------------

        # The model may respond with a TEXT-ONLY question (no tool calls)

        # when it genuinely cannot proceed — e.g. the supplier named in the

        # request does not exist.  An AI response is NOT a completed ERP

        # operation: route it through the existing clarification mechanism

        # so the user can answer and the SAME conversation resumes.

        if (
            not planned_tool_calls
            and _usable_question(llm_text)
            and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS
        ):
            from app.questionnaire import parse_model_question_text
            _raw_q = _usable_question(llm_text) or llm_text
            _parsed_q = parse_model_question_text(_raw_q, intent=execution_plan.intent)
            _q_text = _parsed_q.render_text() if _parsed_q else _raw_q
            _q_opts = _parsed_q.render_options() if _parsed_q else None
            _q_payload = _parsed_q.to_payload() if _parsed_q else None
            _req_fields = _parsed_q.fields() if _parsed_q else execution_plan.missing_fields

            # Enrich with Claude-style progressive question, suggestion chips & intent tracker
            _chips = []
            _living_draft_dict = None
            _prog_state = None
            try:
                from app.conversational_manager import (
                    format_claude_style_progressive_question,
                    build_intent_progression,
                )
                from app.living_draft import build_living_draft
                _prog_q, _prog_chips, _prog_opts = format_claude_style_progressive_question(
                    intent=execution_plan.intent,
                    missing_fields=list(_req_fields or []),
                    entities=execution_plan.extracted_entities,
                    nature=execution_plan.transaction_nature or execution_plan.extracted_entities.get("transaction_nature"),
                )
                # Preserve grounded Phase-4 LLM question when it already wrote one; only fall back when missing.
                if not (_q_text and _usable_question(_raw_q)) and _prog_q:
                    _q_text = _prog_q
                elif _q_text and "?" not in _q_text:
                    _q_text = f"Should I proceed with {_q_text.rstrip('.')}?"
                if _prog_chips and not _q_opts:
                    _chips = _prog_chips
                    _q_opts = [[{"value": c, "label": c} for c in _prog_chips]]
                elif _prog_chips:
                    _chips = _prog_chips

                _ld_obj = build_living_draft(
                    intent=execution_plan.intent,
                    entities=execution_plan.extracted_entities,
                    missing_fields=list(_req_fields or []),
                    nature=execution_plan.transaction_nature or execution_plan.extracted_entities.get("transaction_nature"),
                )
                _living_draft_dict = _ld_obj.to_dict() if hasattr(_ld_obj, "to_dict") else dict(_ld_obj)

                _prog_state = build_intent_progression(
                    intent=execution_plan.intent,
                    entities=execution_plan.extracted_entities,
                    missing_fields=list(_req_fields or []),
                    status="clarifying",
                    active_question=_q_text,
                )
            except Exception as _en_exc:
                log.warning("agent.model_clarification_enrichment_failed", error=str(_en_exc)[:200])

            _snap = json.dumps({
                "intent": execution_plan.intent,
                "extracted_entities": execution_plan.extracted_entities,
                "missing_fields": list(_req_fields or []),
                "requires_confirmation": getattr(execution_plan, "requires_confirmation", False),
            })

            await create_clarification(
                session_id=session_id,
                question=_q_text,
                required_fields=_req_fields,
                options=_chips,
                reason=_snap,
            )
            await _log_step(session_id, "AWAITING_CLARIFICATION", {
                "source": "model",
                "stage": "planning",
                "question": _q_text[:500],
            })
            return AgentResponse(
                status=ExecutionStatus.AWAITING_CLARIFICATION,
                execution_id=session_id,
                question=_q_text,
                options=_chips,
                question_options=_q_opts,
                questionnaire=_q_payload,
                required_information=_req_fields,
                requires_user_input=True,
                living_draft=_living_draft_dict,
                intent_progression=_prog_state,
                data={
                    **({"living_draft": _living_draft_dict} if _living_draft_dict else {}),
                    **({"intent_progression": _prog_state} if _prog_state else {}),
                },
            )





        # ---- FIX-5 / FIX-1: reconcile the INTENT with the planned tools,

        # then never let the shortlist guard refuse the plan itself.

        # RC-1/RC-5 (production 2026-09-24, "3 computers" incident): the

        # reasoning layer proposed register_fixed_asset while the plan/

        # confirmation intent said record_expense; the approved turn then

        # re-seeded the shortlist from the MISMATCHED intent, the plan's own

        # tool landed in excluded_tools, and the executor refused the only

        # planned call with the party-duplicate story -> FAILED.  The

        # reconciliation is GENERIC — derived from the intent->tool table,

        # never an event template.  Batch plans keep full toolsets (the

        # shortlist seed skips them too).

        _unpermitted: set = set()

        if planned_tool_calls and not execution_plan.batch_items:

            from app.planner import intent_requires_confirmation

            from app.tool_selector import reconcile_intent_with_tools



            _planned_names = [tc.tool_name for tc in planned_tool_calls]

            _intent_before = execution_plan.intent

            _recon_intent, _unpermitted = reconcile_intent_with_tools(

                _intent_before,

                _planned_names,

                execution_plan.potential_tools,

            )

            if _recon_intent != _intent_before:

                execution_plan.intent = _recon_intent

                # Re-seed the shortlist from the RECONCILED intent so the

                # offering, the guards and Phase 7/8 verification all agree

                # with the economic event the plan actually performs.

                excluded_tools = excluded_for_intent(

                    _recon_intent,

                    execution_plan.potential_tools,

                    _list_all_tools(),

                )

                if intent_requires_confirmation(_recon_intent):

                    # The reconciled event class needs user authorization —

                    # never silently execute it merely because the old

                    # intent (e.g. record_expense) did not.

                    execution_plan.requires_confirmation = True

                await _log_step(session_id, "PLANNING", {

                    "intent_before": _intent_before,

                    "intent_after": _recon_intent,

                    "planned_tools": _planned_names,

                    "source": "intent_tool_reconcile",

                })

            # FIX-1: tools the plan is ALLOWED to run are never refused by

            # the shortlist guard — the (frozen) plan is the authority at

            # this point.  Tools OUTSIDE the reconciled intent stay

            # excluded and are refused honestly by excluded_tool_refusal.

            excluded_tools -= set(_planned_names) - _unpermitted



        # ---- PHASE 4c: EXECUTION-AGENT LOOP — ACCOUNT PRE-FLIGHT ----------

        # Every account the planned calls REQUIRE (register_fixed_asset

        # needs a PPE ledger; a known expense category needs its own ledger)

        # or NAME (explicit args, journal lines) is resolved against the live

        # chart BEFORE the user approves anything.  A missing ledger spawns

        # the IFRS-aware account-creation clarification — never a deep

        # execution failure ("No fixed-asset account could be determined…").

        # A user-confirmed creation is injected as the FIRST planned call so

        # the approval snapshot covers it and the tool-order guard unblocks

        # the recording mutation — any intent, any activity.

        if planned_tool_calls and not execution_plan.batch_items:

            from app.account_resolution import (

                account_exists,

                ensure_create_account_first,

                gap_already_asked,

                options_for_gap,

                pin_planned_asset_accounts,

                preflight_account_gaps,

                question_for_gap,

            )



            _ents = execution_plan.extracted_entities or {}

            _confirmed_acct = str(_ents.get("create_account") or "").strip()

            # ---- PLAN-TIME LEDGER PINNING (every path) --------------------

            # Production 2026-10-03 ("Building @ Model Town" → "No fixed-asset

            # account could be determined"): the plan carried NO account, the

            # tool's keyword match was ambiguous and the rescue ladder was

            # exhausted.  Every register_fixed_asset call is now PINNED to a

            # decided ledger BEFORE the confirmation snapshot — reuse a

            # fitting existing ledger, or pin the ledger the plan creates

            # ("Building - Model Town") by name.  The gap it returns feeds

            # the same prerequisite-create / ask-the-user flows below.

            #

            # FAIL-CLOSED FIRST (FIX-6): never rescue a plan whose recording

            # tool is itself prohibited for this event — the injected

            # create_account would make the doomed plan "partial" and skip

            # the conflict gate (computers incident B: the confirmation bomb

            # fired).  The accounting-treatment question outranks the ledger.

            _pin_ok = "register_fixed_asset" not in plan_conflict_tools(

                planned_names=[tc.tool_name for tc in planned_tool_calls],

                prohibited_actions=execution_plan.prohibited_actions,

                unpermitted=_unpermitted,

                batch=bool(execution_plan.batch_items),

            )

            _pinned_gap = None

            if _pin_ok:

                try:

                    _pinned_gap = await pin_planned_asset_accounts(

                        organization_id,

                        tool_calls=planned_tool_calls,

                        entities=_ents,

                    )

                except Exception as exc:  # noqa: BLE001 — never break a run

                    log.warning("agent.asset_ledger_pin_failed",

                                session_id=str(session_id), error=str(exc)[:200])

            _pinned = [

                {

                    "name": _args.get("name"),

                    "asset_account_id": _args.get("asset_account_id"),

                    "asset_account_name": _args.get("asset_account_name"),

                }

                for tc in planned_tool_calls

                if str(getattr(tc, "tool_name", "")) == "register_fixed_asset"

                and isinstance(_args := (getattr(tc, "arguments", None) or {}), dict)

                and (

                    _args.get("asset_account_id")

                    or _args.get("asset_account_name")

                )

            ]

            if _pinned:

                await _log_step(session_id, "ASSET_LEDGER_PINNED", {

                    "assets": _pinned,

                    "gap": (

                        {"name": _pinned_gap.name,

                         "candidates": list(_pinned_gap.candidates)}

                        if _pinned_gap is not None else None

                    ),

                })

            try:

                _gaps = await preflight_account_gaps(

                    organization_id,

                    tool_calls=planned_tool_calls,

                    entities=_ents,

                    intent=execution_plan.intent,

                    message=user_message,

                    # P1-⑧ parity: nature probes are the classifier's

                    # account-hint DB work — proposal/approved paths skip

                    # them (the execution-time rescue covers those).

                    include_nature_probes=(

                        _reasoning_calls is None and approved_tool_calls is None

                    ),

                )

            except Exception as exc:  # noqa: BLE001 — never break a run

                log.warning("agent.account_preflight_failed",

                            session_id=str(session_id), error=str(exc)[:200])

                _gaps = []

            if _pinned_gap is not None:

                # The pinning decision is authoritative for the asset ledger:

                # drop any probe-derived duplicate of the same source and use

                # ITS name/candidates (segregated name, fit-based candidates).

                _gaps = [

                    g for g in _gaps

                    if getattr(g, "source", "") != "fixed_asset_nature"

                ]

                _gaps.insert(0, _pinned_gap)

            if _confirmed_acct:

                _gaps = [g for g in _gaps

                         if (g.name or "").strip().lower() != _confirmed_acct.lower()]

            if not _pin_ok:

                # The FIX-6 treatment conflict outranks the ledger: a

                # prohibited recording tool must never be rescued (injected

                # with create_account) or parked behind an account question —

                # the conflict gate below asks THE real question.

                _gaps = [g for g in _gaps

                         if getattr(g, "source", "") != "fixed_asset_nature"]

            # ---- PREREQUISITE ACCOUNT RESOLUTION (execution time) ----------

            # A planned MUTATION must not die at execution because a ledger it

            # needs is absent ("No fixed-asset account could be determined").

            # When the missing ledger is a PREREQUISITE of the planned write

            # and the gap carries its determined shape, create it FIRST — the

            # create_account tool reuses an EXACT name match and resolves a

            # free code in the series, so an existing COA is never duplicated.

            # Anything the plan does not require still asks the user below.

            if _gaps and not _confirmed_acct and _pin_ok:

                _prereq = _prerequisite_gap_for_plan(

                    gaps=_gaps,

                    planned=planned_tool_calls,

                    intent=str(execution_plan.intent or ""),

                )

                if _prereq is not None:

                    _create_args = await _prerequisite_create_args(_prereq)

                    _already = None

                    if _create_args:

                        try:

                            _already = await account_exists(

                                organization_id, _create_args["name"]

                            )

                        except Exception as exc:  # noqa: BLE001 — best effort

                            log.warning(

                                "agent.prereq_account_probe_failed",

                                session_id=str(session_id),

                                error=str(exc)[:200],

                            )

                    if _create_args and _already is None:

                        planned_tool_calls = ensure_create_account_first(

                            planned_tool_calls, arguments=_create_args

                        )

                        excluded_tools.discard("create_account")

                        _gaps = [g for g in _gaps if g is not _prereq]

                        await _log_step(

                            session_id, "PREREQUISITE_ACCOUNT_RESOLVED", {

                                "account": _create_args["name"],

                                "account_type": _create_args["account_type"],

                                "code_seed": _create_args["code"],

                                "gap_source": getattr(_prereq, "source", ""),

                                "tools": [

                                    tc.tool_name for tc in planned_tool_calls

                                ],

                            },

                        )


            # ---- PRE-FLIGHT ENTITY DEPENDENCY RESOLVER (Swiss Cheese Layer 2) ----
            # When planned mutations depend on missing master records (suppliers,
            # customers, products), chain prerequisite creation calls inline.
            if planned_tool_calls:
                from app.reasoning import resolve_preflight_entity_dependencies
                planned_tool_calls, _injected_pre = await resolve_preflight_entity_dependencies(
                    organization_id=organization_id,
                    planned_tool_calls=planned_tool_calls,
                    extracted_entities=getattr(execution_plan, "extracted_entities", None) or {},
                    intent=getattr(execution_plan, "intent", None),
                )
                if _injected_pre:
                    await _log_step(
                        session_id, "PREFLIGHT_DEPENDENCIES_RESOLVED", {
                            "injected_count": len(_injected_pre),
                            "prerequisites": _injected_pre,
                            "tools_planned": [tc.tool_name for tc in planned_tool_calls],
                        }
                    )

            # Gate ORDER is contractual: a confirmation-pending plan must

            # reach PHASE 5 first (reconcile/approval tests pin it).  The ask

            # is deferred there — explicit-ref gaps are asked on the approved

            # turn (refs are checked on every path), nature gaps by the

            # execution-time rescue.  Never a dead end.

            _confirmation_pending = bool(

                execution_plan.requires_confirmation

                and planned_tool_calls

                and not confirmation_granted

            )

            if (_gaps and not _confirmation_pending

                    and not gap_already_asked(prior_qa)

                    and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS):

                _gap = _gaps[0]

                _q = question_for_gap(_gap)

                try:

                    _clar = await create_clarification(

                        session_id=session_id, question=_q,

                        required_fields=["account_configuration"],

                    )

                    _q = _clar.get("question", _q)

                except Exception as exc:  # noqa: BLE001 — asking is not optional

                    log.warning("agent.account_gap_clarification_failed",

                                session_id=str(session_id), error=str(exc)[:200])

                _opts = options_for_gap(_gap)

                await _log_step(

                    session_id,

                    "AWAITING_CLARIFICATION",

                    _clarification_telemetry(

                        "account_creation_gap",

                        required_fields=["account_configuration"],

                        gap={"name": _gap.name, "account_type": _gap.account_type,

                             "source": _gap.source},

                        question=_q[:300],

                    ),

                )

                return AgentResponse(

                    status=ExecutionStatus.AWAITING_CLARIFICATION,

                    execution_id=session_id,

                    question=_q,

                    options=_opts,

                    question_options=[[{"value": o, "label": o} for o in _opts]],

                    required_information=["account_configuration"],

                    requires_user_input=True,

                )

            # User-confirmed creation → create_account FIRST (injected before

            # the confirmation snapshot, so the approval covers it).

            if _confirmed_acct:

                try:

                    _acct_now = await account_exists(organization_id, _confirmed_acct)

                except Exception:  # noqa: BLE001

                    _acct_now = None

                if _acct_now is None and not any(

                    tc.tool_name == "create_account" for tc in planned_tool_calls

                ):

                    _cls = classification or execution_plan.classification

                    # Name/code/type AND the parent heading are resolved by

                    # the helper (validated proposal parent -> entities'

                    # "under '<head>'" clause -> ASSET PPE-heading fallback),

                    # so the created child lands segregated under the right

                    # statement section.

                    from app.account_resolution import InvalidAccountingNature



                    _create_args = None

                    try:

                        _create_args = await _confirmed_create_args(

                            _cls,

                            organization_id,

                            entities=_ents,

                            name=_confirmed_acct,

                        )

                    except InvalidAccountingNature as _shape_exc:

                        # Wave A (AUDIT_REPORT §3.1): this treatment has no

                        # determined account shape, so injecting create_account

                        # would invent account_type / code series.  REJECTION:

                        # the plan proceeds without the creation and the tool's

                        # own account-gap path asks which ledger applies.

                        log.warning(

                            "agent.account_creation_rejected_unsupported_treatment",

                            error=str(_shape_exc)[:200],

                            session_id=str(session_id),

                        )

                        await _log_step(session_id, "ACCOUNT_CREATION_REJECTED", {

                            "reason": "unsupported_treatment",

                            "account": _confirmed_acct,

                        })

                    if _create_args is not None:

                        planned_tool_calls = ensure_create_account_first(

                            planned_tool_calls,

                            arguments=_create_args,

                        )

                        if "create_account" not in (

                            execution_plan.potential_tools or []

                        ):

                            execution_plan.potential_tools = [

                                *(execution_plan.potential_tools or []), "create_account",

                            ]

                        excluded_tools.discard("create_account")

                        await _log_step(session_id, "PLANNING", {

                            "source": "account_creation_injected",

                            "account": _confirmed_acct,

                            "tools": [tc.tool_name for tc in planned_tool_calls],

                        })



        # ---- PHASE 5: CONFIRMATION GATE (BEFORE execution) ---------------

        # Skipped when resuming an already-approved session

        # (confirmation_granted=True from resume_with_confirmation).

        _phase_elapsed("confirmation_gate.start")

        if (

            execution_plan.requires_confirmation

            and planned_tool_calls

            and not confirmation_granted

        ):

            # ---- ASSET-ACQUISITION POLICY (material, never guessed) --------

            # Asked HERE, before the plan is snapshotted: the completeness card

            # below only fires for plans with NO financial mutation, so a

            # RESOLVED register_fixed_asset (the R5 fast path) used to reach

            # confirmation with useful life / method / salvage unanswered.

            _policy_gate = await _depreciation_policy_gate(

                session_id=session_id,

                execution_plan=execution_plan,

            )

            if _policy_gate is not None:

                return _policy_gate

            # ---- PLAN COMPLETENESS: fail closed BEFORE the user approves ----

            # An approved plan that performs no financial mutation cannot deliver

            # the operation the user asked for.  Refuse to snapshot it: ask

            # instead, so no partial state is written and the user is never

            # asked to approve something impossible (production 2026-09-22).

            if _plan_performs_no_financial_mutation(

                intent=execution_plan.intent, calls=planned_tool_calls

            ):

                # ---- DETERMINISTIC PROMOTION FLOOR (systemic) --------------

                # A recording plan that is complete must NEVER dead-end in

                # lookups (production 2026-10-14, session ae043ec3: every

                # value known — customer confirmed, amount, date, item, qty —

                # yet the model planned search_customer/search_product in BOTH

                # rounds and the gate below bounced the run with "please

                # resend").  Before spending the lookup-continuation round,

                # promote the plan to its own deterministic write: the fast-

                # path builders gate THEMSELVES (None = not resolved), so

                # nothing is guessed and an incomplete plan keeps its exact

                # old behaviour (continuation → the question below).

                try:

                    _promoted = await _deterministic_mutation_calls(

                        organization_id=organization_id,

                        execution_plan=execution_plan,

                        classification=classification,

                    )

                except Exception as exc:  # noqa: BLE001 — the floor never breaks a run

                    log.warning(

                        "agent.deterministic_promotion_failed",

                        session_id=str(session_id),

                        error=str(exc)[:200],

                    )

                    _promoted = None

                if _promoted:

                    planned_tool_calls = _promoted

                    llm_text = ""

                    _continuation_text = None

                    _continuation_evidence = []

                    await _log_step(session_id, "DETERMINISTIC_EXECUTION", {

                        "intent": execution_plan.intent,

                        "bypass_llm": True,

                        "source": "lookup_only_fallback",

                        "tools": [tc.tool_name for tc in planned_tool_calls],

                    })

                else:

                    # A LOOKUP-ONLY plan is not impossible — it is UNFINISHED.

                    # Read-only calls mutate nothing, so run them and give the

                    # model one bounded round to finish the plan with what it

                    # found, instead of bouncing the user with a question about

                    # fields that have nothing to do with the real blocker

                    # (production 2026-10-01, building session 6b78909c).

                    _lookup_calls = list(planned_tool_calls)

                    _c_calls, _c_text, _c_evidence = await _continue_lookup_only_plan(

                        client=client,

                        session_id=session_id,

                        execution_plan=execution_plan,

                        planned_tool_calls=planned_tool_calls,

                        context=context,

                        user_message=user_message,

                        organization_id=organization_id,

                        user_id=user_id,

                        auth=auth,

                        excluded_tools=excluded_tools,

                    )

                    if _c_calls is not None:

                        planned_tool_calls = _c_calls

                        llm_text = _c_text or llm_text

                    _continuation_text = _c_text

                    _continuation_evidence = _c_evidence

                    # ---- BOUNDED RE-PLAN (fix 2026-10-17, sale 7d46349f) ----

                    # The continuation announced "…then create the invoice" in

                    # prose but proposed only create_customer — a party-master

                    # write that cannot deliver record_credit_sale.  ONE

                    # escalated round demands the financial write explicitly

                    # (evidence reused, lookups never re-queried); if it still

                    # fails, the original result stands and the gate + card

                    # below behave exactly as before.

                    if (

                        _c_calls is not None

                        and _plan_performs_no_financial_mutation(

                            intent=execution_plan.intent, calls=_c_calls

                        )

                        and not [

                            f

                            for f in (execution_plan.missing_fields or [])

                            if (execution_plan.extracted_entities or {}).get(f)

                            in (None, "", [], {})

                        ]

                        and any(

                            t in FINANCIAL_WRITE_TOOLS

                            and t not in (excluded_tools or set())

                            for t in (execution_plan.potential_tools or [])

                        )

                    ):

                        _r_calls, _r_text, _r_evidence = await _continue_lookup_only_plan(

                            client=client,

                            session_id=session_id,

                            execution_plan=execution_plan,

                            planned_tool_calls=_lookup_calls,

                            context=context,

                            user_message=user_message,

                            organization_id=organization_id,

                            user_id=user_id,

                            auth=auth,

                            excluded_tools=excluded_tools,

                            previous_calls=_c_calls,

                            escalated=True,

                        )

                        if _r_calls is not None:

                            if not _plan_performs_no_financial_mutation(

                                intent=execution_plan.intent, calls=_r_calls

                            ):

                                planned_tool_calls = _r_calls

                                llm_text = _r_text or llm_text

                            # Even a write-less retry NAMED its missing value —

                            # prefer that text: the card renders it as the

                            # question instead of the "resend it" dead-end.

                            _continuation_text = _r_text or _continuation_text

                            if _r_evidence:

                                _continuation_evidence = _r_evidence

            if _plan_performs_no_financial_mutation(

                intent=execution_plan.intent, calls=planned_tool_calls

            ):

                _tools = ", ".join(tc.tool_name for tc in planned_tool_calls)

                # The user must be told WHAT to answer, in the same words the

                # questionnaire uses — raw field names told them nothing.

                from app.planner import human_questions_for_missing



                _ents_now = dict(

                    getattr(execution_plan, "extracted_entities", None) or {}

                )

                # NEVER re-ask a value the plan already carries: the

                # life/method/salvage trio came back three rounds in a row

                # because this list was used as-is.

                _missing_fields = [

                    f

                    for f in list(execution_plan.missing_fields or [])

                    if _ents_now.get(f) in (None, "", [], {})

                ]

                _questions = human_questions_for_missing(

                    str(execution_plan.intent),

                    _missing_fields,

                    _ents_now,

                    limit=3,

                )

                _remaining = max(0, len(_missing_fields) - len(_questions))

                _missing = (

                    " ".join(

                        f"{i + 1}) {q}" for i, q in enumerate(_questions)

                    )

                    + (f" (and {_remaining} more)" if _remaining else "")

                )

                # ---- ROUTE THE REAL OPEN GAPS (fix 2026-10-17, sale 7d46349f)

                # When the questionnaire is fully answered but REQUIREMENT_

                # ANALYSIS still holds open user decisions (here: the line

                # detail), the card MUST ask THOSE.  The "nothing is missing,

                # please resend" dead-end (kept only for the truly-empty case,

                # production 2026-10-02 session 5939bf30) left the user with an

                # answer box and no question while the real gap stayed silent.

                _open_qs = [q for q in (open_questions or []) if q.get("question")]

                _open_ask = " ".join(

                    f"{i + 1}) {q['question']}" for i, q in enumerate(_open_qs[:3])

                )

                _required_info = (

                    list(execution_plan.missing_fields or [])

                    or [str(q.get("field") or "") for q in _open_qs if q.get("field")]

                    or ["missing_details"]

                )

                # The lookups I just ran are part of the answer: say what they

                # found (or that they found nothing) instead of pretending the

                # plan was never started.

                _lookup_note = ""

                if _continuation_evidence:

                    _empty = all(

                        not item.get("records") for item in _continuation_evidence

                    )

                    _lookup_note = (

                        " I checked your own records first "

                        f"({_tools}): "

                        + (

                            "nothing matched, so nothing can reference it yet."

                            if _empty

                            else "here is what I found."

                        )

                    )

                _model_question = (

                    _usable_question(_continuation_text)

                    if _continuation_text

                    else None

                )

                _question = _model_question or (

                    f"Nothing has been recorded yet. I could not build the "

                    f"{str(execution_plan.intent).replace('_', ' ')} from the details "

                    f"I have, so there is nothing for you to approve. The steps I "

                    f"could prepare were: {_tools}.{_lookup_note} "

                    + (

                        f"Please answer: {_missing} — or rephrase the request, "

                        "and I will try again."

                        if _missing

                        else (

                            # The questionnaire is answered but REQUIREMENT_

                            # ANALYSIS still holds open decisions — ask THOSE

                            # (fix 2026-10-17, sale 7d46349f: the line-detail

                            # gap was silent while the card said nothing was

                            # missing).

                            f"Please answer: {_open_ask} — or rephrase the "

                            "request, and I will try again."

                            if _open_ask

                            else

                            # NOTHING is missing: the plan simply never contained the

                            # write step.  Asking for "the remaining details" is a

                            # dead end the user cannot answer (production 2026-10-02,

                            # plant session 5939bf30: every value was known and

                            # REQUIREMENT_ANALYSIS reported open_questions=[], yet the

                            # run asked for details that did not exist).

                            "Nothing in your request is missing, so there is no "

                            "value for you to supply — please resend it, or tell me "

                            "in your own words how to record it, and I will do that."

                        )

                    )

                )

                # Deterministic missing-dependency check before falling back to
                # generic plan_incomplete: BANK payment with 0 bank_accounts configured.
                _pi_bank_resp = await _maybe_missing_bank_account_clarification(
                    organization_id=organization_id,
                    session_id=session_id,
                    intent=execution_plan.intent,
                    entities=execution_plan.extracted_entities or {},
                    log_step_fn=_log_step,
                )
                if _pi_bank_resp is not None:
                    return _pi_bank_resp

                try:

                    _clarification = await create_clarification(

                        session_id=session_id,

                        question=_question,

                        required_fields=_required_info,

                    )

                    _question = _clarification.get("question", _question)

                except Exception as exc:  # noqa: BLE001 — asking is not optional

                    log.warning(

                        "agent.clarification_write_failed",

                        session_id=str(session_id),

                        error=str(exc)[:200],

                    )

                await _log_step(session_id, "AWAITING_CLARIFICATION", {

                    "source": "plan_incomplete",

                    "intent": execution_plan.intent,

                    "planned_tools": [tc.tool_name for tc in planned_tool_calls],

                    "question": _question[:300],

                    "open_questions": [q.get("field") for q in _open_qs],

                })

                return AgentResponse(

                    status=ExecutionStatus.AWAITING_CLARIFICATION,

                    execution_id=session_id,

                    question=_question,

                    required_information=_required_info,

                    requires_user_input=True,

                )



            # ---- FIX-6: FAIL CLOSED before the user approves a plan that

            # execution would refuse (RC-1/RC-3: the computers incident

            # froze a plan whose only tool contradicted its own event

            # profile and detonated it on the approval turn).  When NOTHING

            # executable remains, ask for the accounting treatment instead

            # of creating a doomed confirmation.  Partial plans keep

            # today's tolerance — the executor gates refuse individual

            # tools with accurate messages.

            _conflict = plan_conflict_tools(

                planned_names=[tc.tool_name for tc in planned_tool_calls],

                prohibited_actions=execution_plan.prohibited_actions,

                unpermitted=_unpermitted,

                batch=bool(execution_plan.batch_items),

            )

            if _conflict:

                _c_reason = next(

                    (

                        str((a or {}).get("reason") or "")

                        for a in (execution_plan.prohibited_actions or [])

                        if event_prohibited_tools([a]) & _conflict

                    ),

                    "the planned step is not permitted for this "

                    "transaction's intent",

                )

                _c_question = (

                    f"Nothing has been recorded yet. I cannot prepare an "

                    f"executable plan: {', '.join(sorted(_conflict))} "

                    f"cannot be recorded for this transaction as it is "

                    f"classified ({_c_reason}). How should this transaction "

                    f"be treated? Confirm the accounting treatment and I "

                    f"will propose a valid plan."

                )

                try:

                    _c_clar = await create_clarification(

                        session_id=session_id,

                        question=_c_question,

                        required_fields=["accounting_treatment"],

                    )

                    _c_question = _c_clar.get("question", _c_question)

                except Exception as exc:  # noqa: BLE001 — asking is not optional

                    log.warning(

                        "agent.treatment_conflict_clarification_failed",

                        session_id=str(session_id),

                        error=str(exc)[:200],

                    )

                await _log_step(session_id, "AWAITING_CLARIFICATION", {

                    "source": "intent_tool_conflict",

                    "intent": execution_plan.intent,

                    "blocked_tools": sorted(_conflict),

                    "question": _c_question[:300],

                })

                return AgentResponse(

                    status=ExecutionStatus.AWAITING_CLARIFICATION,

                    execution_id=session_id,

                    question=_c_question,

                    required_information=["accounting_treatment"],

                    requires_user_input=True,

                )



            # When the plan came from the accounting reasoning layer, the user

            # sees the MODEL's accounting disclosure (interpretation, affected

            # records, impact, what will NOT change, uncertainty and the exact

            # confirmation sentence) — not a keyword-intent summary.

            _disclosure = _reasoning_disclosure(_reasoning)

            if getattr(settings, "statutory_tax_auditor_enabled", False):
                try:
                    from app.statutory_tax_auditor import preflight_tax_compliance_audit
                    _ent_tax = execution_plan.extracted_entities or {}
                    _pay_m = str(
                        _ent_tax.get("payment_method")
                        or _ent_tax.get("payment_channel")
                        or _ent_tax.get("payment_type")
                        or ""
                    ).upper()
                    _tot_amt = float(
                        _ent_tax.get("amount")
                        or _ent_tax.get("total_amount")
                        or 0.0
                    )
                    _party_inf = {
                        "name": (
                            _ent_tax.get("supplier_name")
                            or _ent_tax.get("customer_name")
                            or _ent_tax.get("party_name")
                            or ""
                        ),
                        "filer_status": _ent_tax.get("filer_status", "filer"),
                        "ntn": _ent_tax.get("ntn", ""),
                    }
                    _is_fa = (
                        str(getattr(execution_plan, "transaction_nature", "")).upper() == "FIXED_ASSET"
                        or execution_plan.intent == "register_fixed_asset"
                        or bool(_ent_tax.get("has_fixed_asset_lines"))
                    )
                    _audit_res = await preflight_tax_compliance_audit(
                        transaction_type=execution_plan.intent,
                        payment_method=_pay_m,
                        total_amount=_tot_amt,
                        party_info=_party_inf,
                        line_items=_ent_tax.get("line_items") or [],
                        is_fixed_asset=_is_fa,
                    )
                    _audit_payload = (
                        _audit_res.model_dump()
                        if hasattr(_audit_res, "model_dump")
                        else _audit_res.to_dict()
                    )
                    await _log_step(session_id, "STATUTORY_TAX_AUDIT", _audit_payload)
                    if _audit_res.statutory_warnings or _audit_res.section_73_violation:
                        _warn_text = "\n".join(f"[STATUTORY NOTICE] {w}" for w in _audit_res.statutory_warnings)
                        if _disclosure:
                            _disclosure = f"{_disclosure}\n\n{_warn_text}"
                        else:
                            _disclosure = _warn_text
                except Exception as _exc:  # noqa: BLE001
                    log.warning("agent.statutory_tax_audit_failed", error=str(_exc)[:200])

            # P1-⑤: carry THIS request's already-fetched evidence into the

            # frozen plan — declared party name-aliases become canonical ids

            # HERE, so the approval turn's materialization skips its party

            # search (zero new queries; exact single match only; recorded).

            _alias_fixes = _resolve_declared_aliases_from_evidence(

                planned_tool_calls,

                (_reasoning.evidence_results if _reasoning is not None else None)

                or [],

            )

            if _alias_fixes:

                await _log_step(

                    session_id,

                    "REFERENCE_RESOLVED_FROM_EVIDENCE",

                    {"replacements": _alias_fixes},

                )

            # Deterministic missing-dependency check before asking the user to
            # confirm a BANK payment when 0 bank_accounts exist in Banking.
            _conf_bank_resp = await _maybe_missing_bank_account_clarification(
                organization_id=organization_id,
                session_id=session_id,
                intent=execution_plan.intent,
                entities=execution_plan.extracted_entities or {},
                log_step_fn=_log_step,
            )
            if _conf_bank_resp is not None:
                return _conf_bank_resp

            confirmation = await create_confirmation(

                session_id=session_id,

                action_type=execution_plan.intent,

                description=(

                    _disclosure.splitlines()[-1]

                    if _disclosure

                    else (

                        f"Execute: {execution_plan.intent}"

                        f" — {execution_plan.entity_name or ''}"

                    )

                ),

                risk_level="MEDIUM",

                # Snapshot the EXACT plan the user is approving (migration

                # 079): the resumed run reuses these tool calls verbatim.

                plan=[

                    {

                        "tool_name": tc.tool_name,

                        "arguments": dict(tc.arguments or {}),

                    }

                    for tc in planned_tool_calls

                ],

            )

            await _log_step(session_id, "AWAITING_CONFIRMATION", {

                "confirmation_id": confirmation.get("id"),

                "source": "llm_accounting_reasoning" if _disclosure else "plan",

            })

            _conf_ents = dict(execution_plan.extracted_entities or {})
            if execution_plan.intent in ("impair_fixed_asset", "revalue_fixed_asset"):
                try:
                    from app.services.ifrs_subledger_service import _resolve_asset, _effective_carrying_amount
                    _asset_row = await _resolve_asset(
                        organization_id,
                        asset_id=_conf_ents.get("asset_id"),
                        asset_name=_conf_ents.get("asset_name") or _conf_ents.get("item_description"),
                    )
                    if _asset_row:
                        _carrying = _effective_carrying_amount(_asset_row)
                        _conf_ents["carrying_amount"] = _carrying
                        _conf_ents["revaluation_surplus_balance"] = float(
                            _asset_row.get("revaluation_surplus_balance") or 0.0
                        )
                        if execution_plan.intent == "impair_fixed_asset":
                            _rec = float(
                                _conf_ents.get("recoverable_amount")
                                or _conf_ents.get("amount")
                                or 0.0
                            )
                            _conf_ents["recoverable_amount"] = _rec
                            _conf_ents["impairment_loss"] = round(max(0.0, _carrying - _rec), 2)
                        else:
                            _fv = float(
                                _conf_ents.get("new_fair_value")
                                or _conf_ents.get("amount")
                                or 0.0
                            )
                            _conf_ents["new_fair_value"] = _fv
                            _conf_ents["revaluation_delta"] = round(_fv - _carrying, 2)
                        execution_plan.extracted_entities.update({
                            k: _conf_ents[k]
                            for k in (
                                "carrying_amount",
                                "revaluation_surplus_balance",
                                "impairment_loss",
                                "revaluation_delta",
                            )
                            if k in _conf_ents
                        })
                except Exception as _as_err:
                    log.warning("agent.confirmation_asset_lookup_failed", error=str(_as_err)[:160])

            _conf_ld = None
            try:
                from app.living_draft import build_living_draft
                _conf_ld_obj = build_living_draft(
                    intent=execution_plan.intent,
                    entities=_conf_ents,
                    missing_fields=[],
                    nature=(
                        getattr(classification, "transaction_nature", None)
                        or _conf_ents.get("transaction_nature")
                    ),
                    session_phase="AWAITING_CONFIRMATION",
                )
                _conf_ld = _conf_ld_obj.to_dict()
            except Exception as _cld_err:
                log.warning("agent.confirmation_living_draft_failed", error=str(_cld_err)[:160])

            _conf_frontier = {}
            try:
                from app.conversational_manager import enrich_frontier_metadata
                _conf_frontier = enrich_frontier_metadata(
                    user_message=user_message,
                    living_draft=_conf_ld,
                    entities=execution_plan.extracted_entities,
                    intent=execution_plan.intent,
                )
            except Exception:
                pass

            _conf_impact_lines = None
            if _conf_ld and isinstance(_conf_ld.get("voucher_preview"), list) and _conf_ld["voucher_preview"]:
                from app.models.schemas import AccountingImpactLine as _AILine
                _built_impact = []
                for _vp in _conf_ld["voucher_preview"]:
                    if isinstance(_vp, dict) and str(_vp.get("account_name") or "").strip():
                        _dv = float(_vp.get("debit") or 0.0)
                        _cv = float(_vp.get("credit") or 0.0)
                        _built_impact.append(_AILine(
                            account=str(_vp["account_name"]).strip(),
                            debit=_dv if _dv > 0 else None,
                            credit=_cv if _cv > 0 else None,
                            description=str(_vp.get("description") or "").strip() or None,
                        ))
                if _built_impact:
                    _conf_impact_lines = _built_impact

            return AgentResponse(

                status=ExecutionStatus.AWAITING_CONFIRMATION,

                execution_id=session_id,

                action=execution_plan.intent,

                summary=_disclosure or _confirmation_summary(
                    execution_plan,
                    document_type=(_conf_ld or {}).get("document_type"),
                ),

                accounting_impact=_conf_impact_lines,

                confirmation_required=True,

                risk_level="MEDIUM",

                living_draft=_conf_ld,

                intent_progression=_conf_frontier.get("intent_progression"),

                interactive_artifacts=_conf_frontier.get("interactive_artifacts"),

                simulations=_conf_frontier.get("simulations"),

                vendor_insights=_conf_frontier.get("vendor_insights"),

                next_best_actions=_conf_frontier.get("next_best_actions"),

                data={
                    **({"living_draft": _conf_ld} if _conf_ld else {}),
                    **({"intent_progression": _conf_frontier["intent_progression"]} if _conf_frontier.get("intent_progression") else {}),
                } or None,

            )



        # ---- PHASE 6: TOOL EXECUTION (iterative with Gemini) -------------

        await _update_status(session_id, ExecutionStatus.EXECUTING)



        # Deterministic execution state used by the reasoning guards below:

        # - excluded_tools: seeded BEFORE the planning call with the Work

        #   Stream E semantic shortlist; party/account-creation tools are

        #   REMOVED from the model's offered tool set once a search has

        #   resolved the party - the model cannot attempt what it is not

        #   offered.

        # - account_creation: an explicit account-creation request that has

        #   not succeeded BLOCKS default-account mutations — no silent

        #   degradation to the default expense account.

        account_creation = {"requested": False, "succeeded": False}



        # Build an executor closure that routes through the full

        # security + validation + handler stack.

        # A tool the PLAN carries is executable on THIS turn: the exclusion

        # set is re-derived per turn, so the create_account the user approved

        # (frozen into the confirmation) must be un-excluded here — otherwise

        # the executor refuses the user's own plan (production 2026-10-02,

        # session a6dae819).

        sync_excluded_with_plan(planned_tool_calls, excluded_tools)



        # CANCELLATION MEMO (production 2026-10-08): once ONE mutation has

        # seen the session CANCELLED, every later mutation is refused without

        # re-reading — the status can never un-cancel (set_session_phase's

        # terminal guard), so a single confirmed read is enough for the run.

        _cancel_state = {"cancelled": False}

        _tool_failure_counts: Dict[str, int] = {}
        _tool_succeeded_writes: set = set()



        async def _executor(tool_name: str, args: dict) -> dict:

            # CANCELLATION GATE: a run the user cancelled mid-way must never

            # reach the books.  Reads stay allowed (harmless, and they let the

            # loop wind down and report honestly); every MUTATION checks the

            # control plane first.  The status read is best-effort — on a

            # transient failure the run proceeds exactly as before (fail

            # open), because refusing writes on a DB blip would break runs

            # nobody cancelled.

            from app.tool_execution import is_read_only_tool



            if not is_read_only_tool(tool_name):

                if not _cancel_state["cancelled"]:

                    _status = await get_session_status(session_id)

                    _cancel_state["cancelled"] = _status == "CANCELLED"

                if _cancel_state["cancelled"]:

                    log.warning(

                        "agent.mutation_blocked_after_cancel",

                        session_id=str(session_id),

                        tool=tool_name,

                    )

                    return {

                        "success": False,

                        "error": (

                            "REQUEST_CANCELLED: the user cancelled this run — "

                            "nothing will be recorded. Do NOT retry the same "

                            "call; stop and report that no changes were made."

                        ),

                        "error_category": "REQUEST_CANCELLED",

                    }

            # GENERIC negative-reasoning gate: refuse any tool the economic

            # event profile PROHIBITS (cash ⇒ party-ledger creation; SERVICE

            # ⇒ inventory movement; expense/consumable ⇒ fixed-asset

            # capitalisation; REPORTING ⇒ any mutation).  Correct execution

            # includes correct NON-execution.

            _prohibited = event_prohibited_tools(

                execution_plan.prohibited_actions

            )

            if tool_name in _prohibited:

                _reason = next(

                    (

                        a.get("reason", "")

                        for a in execution_plan.prohibited_actions

                        if tool_name in event_prohibited_tools([a])

                    ),

                    "prohibited by the economic event classification",

                )

                log.warning(

                    "agent.event_prohibited_tool_blocked",

                    session_id=str(session_id),

                    intent=execution_plan.intent,

                    tool=tool_name,

                )

                return {

                    "success": False,

                    "error": (

                        f"BUSINESS_RULE_VIOLATION: {tool_name} is prohibited "

                        f"for this economic event — {_reason}. Do NOT retry "

                        "the same call; adapt the plan accordingly."

                    ),

                    "error_category": "BUSINESS_RULE_VIOLATION",

                }

            # Reasoning-level enforcement of the one-off-cash rule: for

            # cash transactions a party ledger is NEVER required — the

            # named supplier/customer is informational.  Block the CREATE

            # at the plan owner (here), not merely at the DB service

            # layer, so the model's dependency plan itself stays correct.

            if cash_party_creation_blocked(execution_plan.intent, tool_name):

                log.warning(

                    "agent.cash_party_creation_blocked",

                    session_id=str(session_id),

                    intent=execution_plan.intent,

                    tool=tool_name,

                )

                return {

                    "success": False,

                    "error": (

                        "BUSINESS_RULE_VIOLATION: a supplier/customer ledger "

                        "is NOT required for a cash transaction — the named "

                        "party is informational only. Do not create party "

                        "records for cash transactions; record the "

                        "transaction without it."

                    ),

                    "error_category": "BUSINESS_RULE_VIOLATION",

                }

            # Reasoning-level guard: once a party has been resolved by

            # search, its creation tool is disabled — refuse any attempt so

            # the model reuses the resolved record instead.  FIX-2 (RC-2):

            # the refusal TEXT is tool-specific — party tools keep the

            # duplicate-party wording; anything else is honestly reported

            # as not-permitted-for-this-intent, never a fabricated party

            # story ("3 computers" incident).

            if tool_name in excluded_tools:

                log.warning(

                    "agent.excluded_tool_refused",

                    session_id=str(session_id),

                    intent=execution_plan.intent,

                    tool=tool_name,

                )

                return excluded_tool_refusal(tool_name, execution_plan.intent)

            # Reasoning-level guard: the user explicitly requested a new

            # account; until that account is successfully created, default-

            # account mutations are forbidden (no silent degradation).

            if (

                tool_name in ("create_expense", "create_purchase_bill", "create_invoice")

                and account_creation["requested"]

                and not account_creation["succeeded"]

            ):

                return {

                    "success": False,

                    "error": (

                        "BLOCKED: the user explicitly requested a NEW account "

                        "and it has not been created yet. Create the requested "

                        "account first (the create_account tool resolves a "

                        "free code automatically), or ask the user. Do NOT "

                        "record this transaction against a default account."

                    ),

                    "error_category": "BUSINESS_RULE_VIOLATION",

                }

            if tool_name == "create_account":

                account_creation["requested"] = True



            if (
                not is_read_only_tool(tool_name)
                and tool_name not in _tool_succeeded_writes
                and _tool_failure_counts.get(tool_name, 0) >= 1
                and "idempotency_key" not in (args or {})
            ):
                args = {
                    **(args or {}),
                    "idempotency_key": f"{session_id}:{tool_name}:retry:{_tool_failure_counts[tool_name]}",
                }

            tc = ToolCall(tool_name=tool_name, arguments=args)

            result = await route_tool_call(

                tc,

                organization_id=organization_id,

                user_id=user_id,

                session_id=session_id,

                auth=auth,

            )

            if result.success and not is_read_only_tool(tool_name):
                _tool_succeeded_writes.add(tool_name)
                _invalidate_business_profile(organization_id)

            if tool_name == "create_account":

                if result.success:

                    account_creation["succeeded"] = True

                    # The explicit account now exists — no further

                    # create_account attempts are needed.

                    excluded_tools.add("create_account")

            # Reasoning-level narrowing: a successful party search that

            # resolved the named party disables the corresponding creation

            # tool for all subsequent iterations (planning-level fix — the

            # model is no longer OFFERED the creation tool).

            if tool_name in ("search_supplier", "search_customer") and result.success:

                from app.reasoning import PartyMatchState, classify_party_match



                match_state, _matches = classify_party_match(

                    result.data, execution_plan.entity_name

                )

                if match_state in (

                    PartyMatchState.EXACT,

                    PartyMatchState.RESOLVED_PARTIAL,

                    PartyMatchState.AMBIGUOUS,

                ):

                    created_tool = (

                        "create_supplier" if tool_name == "search_supplier"

                        else "create_customer"

                    )

                    excluded_tools.add(created_tool)

                    await _log_step(session_id, "PLANNING", {

                        "party_resolved": execution_plan.entity_name,

                        "party_match_state": match_state.value,

                        "creation_tool_disabled": created_tool,

                    })

                    # Explicit directive fed back with the tool result — the

                    # model must reuse the resolved record, not create one.

                    # For AMBIGUOUS matches the model must NOT silently pick

                    # a candidate: it asks the user or proceeds without the

                    # party ledger — never "first hit", never a duplicate.

                    directive = party_search_directive(

                        match_state, execution_plan.entity_name, created_tool

                    )

                    if isinstance(result.data, dict):

                        return {

                            "success": result.success,

                            **result.data,

                            "directive": directive,

                        }

                    if isinstance(result.data, list):

                        return {

                            "success": result.success,

                            "count": len(result.data),

                            "results": result.data,

                            "directive": directive,

                        }

            # Search tools return LISTS (supplier_service.search etc.) — a

            # dict-only branch would DROPPED them, so the model would receive

            # {"success": true} with no rows and keep re-searching or create

            # records blindly. All result shapes are fed back.

            if result.data is not None:

                if isinstance(result.data, dict):

                    return {"success": result.success, **result.data}

                if isinstance(result.data, list):

                    return {

                        "success": result.success,

                        "count": len(result.data),

                        "results": result.data,

                    }

                return {"success": result.success, "data": result.data}

            # ---- P1: COGNITIVE SELF-HEALING & ENDPOINT CONTRACT GROUNDING ----
            if not result.success:
                raw_err = result.error or "tool invocation failed"
                if "already being processed" not in raw_err.lower():
                    _tool_failure_counts[tool_name] = _tool_failure_counts.get(tool_name, 0) + 1
                fail_count = _tool_failure_counts.get(tool_name, 0)

                from app.tools import tool_contracts
                contract = tool_contracts().get(tool_name) or {}

                grounding = ""
                if contract:
                    grounding = (
                        f"\n[ENDPOINT CONTRACT for '{tool_name}']:\n"
                        f"- Required arguments: {list(contract.get('required', ()))} \n"
                        f"- Accepted arguments: {list(contract.get('accepted', ()))} \n"
                        f"- UUID parameters: {list(contract.get('uuid_params', ()))} \n"
                        f"- Extra arguments allowed: {contract.get('accepts_extra', False)}\n"
                    )

                augmented_err = (
                    f"Tool '{tool_name}' failed with error: {raw_err}.{grounding}"
                    "COGNITIVE RECOVERY INSTRUCTION: Read the error and inspect your book state. "
                    "If a prerequisite (account, supplier, customer, product, period) is missing, execute the "
                    "necessary search or creation tool first. If arguments were invalid or missing, match the contract "
                    "above and retry. If the underlying ledger event is already satisfied, complete your answer."
                )

                await _log_step(session_id, "SELF_CORRECTION", {
                    "tool": tool_name,
                    "attempt": fail_count,
                    "contract_grounded": True,
                    "error": raw_err[:400],
                })
                return {
                    "success": False,
                    "error": augmented_err,
                    "raw_error": raw_err,
                    "error_category": getattr(result, "error_category", None) or "EXECUTION_FAILURE",
                    "error_details": getattr(result, "error_details", None),
                    "endpoint_contract": {
                        "required": list(contract.get("required", ())),
                        "accepted": list(contract.get("accepted", ())),
                    } if contract else None,
                }

            return {"success": result.success, "error": result.error}



        # Second AI call WITH executor — full iterative tool loop.

        # The model receives real parameters, executes tools, gets results

        # fed back, and can make follow-up calls until done.

        #

        # This call may only run on the LLM planning path: `client` and

        # `light_budget` are bound there (the `else` above).  On the

        # deterministic fast path they do not exist, so running it would

        # raise ``UnboundLocalError: cannot access local variable 'client'``

        # the moment a confirmed mutation resumed after user approval.  The

        # fast path executes its pre-built tool calls DIRECTLY — no LLM

        # round-trip, exactly what "bypass_llm" promises.

        if deterministic_calls is not None:

            # PROGRESS VISIBILITY: mirror the LLM path so the pipeline lights

            # the same EXECUTING stage on the fast path too.

            await _log_step(session_id, "EXECUTING", {

                "source": "deterministic",

                "intent": execution_plan.intent,

                "tools_planned": len(planned_tool_calls),

            })

            # ---- PLAN MATERIALIZATION (approved plans only) ----------------

            # An approved plan is expressed in the user's own terms

            # (`customer_name`, `product_name`); the tools need canonical ids.

            # Python resolves those references against the LIVE, tenant-scoped

            # books and BLOCKS with an explicit question when it cannot: it

            # never invents an id, never picks between ambiguous records, and

            # never creates anything the user did not approve.  The approved

            # snapshot in ai.confirmations.plan is left untouched — the mapping

            # is recorded durably in the step below.

            from app.plan_materialization import (

                bind_deferred as _bind_deferred,

                captured_ids as _captured_ids,

                prepare_plan as _prepare_plan,

                step_payload as _materialization_payload,

            )

            from app.tools import tool_contracts as _tool_argument_contracts



            # CONFIRMED TREATMENT HAND-OFF (production 2026-10-18, session

            # a2af6ba1): the classification's nature and the confirmed entities

            # must survive into the tool arguments — the accounting engine can

            # only route an inventory purchase to the Inventory valuation

            # ledger when it RECEIVES the nature.  Built defensively: nothing

            # here may ever break the turn.

            _treatment = {

                "intent": getattr(execution_plan, "intent", "") or "",

                "transaction_nature": str(

                    getattr(classification, "transaction_nature", "") or ""

                ),

                "entities": dict(

                    getattr(execution_plan, "extracted_entities", None) or {}

                ),

            }

            materialization = await _prepare_plan(

                organization_id=organization_id,

                calls=planned_tool_calls,

                contracts=_tool_argument_contracts(),

                treatment=_treatment,

            )

            await _log_step(

                session_id,

                "PLAN_MATERIALIZATION",

                _materialization_payload(materialization, original=planned_tool_calls),

            )

            if materialization.blocked:

                # STOP — ask, never guess.  Nothing has been executed.

                reason = " ".join(materialization.blocks)[:1500]

                question = reason

                try:

                    clarification = await create_clarification(

                        session_id=session_id,

                        question=reason,

                        required_fields=["resolution"],

                    )

                    question = clarification.get("question", reason)

                except Exception as exc:  # noqa: BLE001 — asking is not optional

                    # The question IS the contract with the user; a bookkeeping

                    # write must never turn "which record did you mean?" into a

                    # generic system failure (that is how a resolvable stop

                    # becomes an unexplained crash).

                    log.warning(

                        "agent.clarification_write_failed",

                        session_id=str(session_id),

                        error=str(exc)[:200],

                    )

                await _log_step(session_id, "AWAITING_CLARIFICATION", {

                    "source": "plan_materialization",

                    "question": reason[:300],

                })

                return AgentResponse(

                    status=ExecutionStatus.AWAITING_CLARIFICATION,

                    execution_id=session_id,

                    question=question,

                    required_information=["resolution"],

                    requires_user_input=True,

                )



            # ---- STAGE 15: TREATMENT REVIEW (flag-gated, 2026-10-18) --------

            # An INDEPENDENT bounded reader of the same confirmed facts: it

            # may FLAG a plan-versus-treatment contradiction and BLOCK with a

            # question before anything executes.  It never modifies arguments

            # and never overrides the engine; disabled/unavailable -> skipped

            # (deterministic safeguards remain authoritative).  Never raises.

            try:

                from app.treatment_review import review_plan_treatment as _review



                _treatment_review = await _review(

                    organization_id=organization_id,

                    intent=str(getattr(execution_plan, "intent", "") or ""),

                    classification=classification,

                    entities=dict(

                        getattr(execution_plan, "extracted_entities", None) or {}

                    ),

                    calls=planned_tool_calls,

                    skip_llm=approved_tool_calls is not None,

                )

                await _log_step(

                    session_id, "TREATMENT_REVIEW", _treatment_review.audit

                )

                if _treatment_review.blocked:

                    # STOP before execution — persist clarification, update status, and park safely.

                    await create_clarification(

                        session_id=session_id,

                        question=_treatment_review.question[:1500],

                        required_fields=["resolution"],

                    )

                    await _update_status(

                        session_id, ExecutionStatus.AWAITING_CLARIFICATION

                    )

                    await _log_step(

                        session_id,

                        "AWAITING_CLARIFICATION",

                        {

                            "source": "treatment_review",

                            "flags": _treatment_review.flags,

                            "question": _treatment_review.question[:500],

                        },

                    )

                    return AgentResponse(

                        status=ExecutionStatus.AWAITING_CLARIFICATION,

                        execution_id=session_id,

                        question=_treatment_review.question[:1500],

                        required_information=["resolution"],

                        requires_user_input=True,

                    )

            except Exception as exc:  # noqa: BLE001 — review never breaks a turn

                log.warning(

                    "agent.treatment_review_failed", error=str(exc)[:200]

                )



            # Execute in dependency order: a call whose id comes from an

            # approved prerequisite step runs only AFTER that step produced the

            # id (captured from the real record — never invented).

            executed: List[Dict[str, Any]] = []

            provided_ids: Dict[str, str] = {}

            binding_problems: List[str] = []

            for batch in materialization.batches:

                batch_calls: List[ToolCall] = []

                for position in batch:

                    call = materialization.calls[position]

                    specs = materialization.deferred.get(position)

                    if specs:

                        call, issues = _bind_deferred(

                            call=call,

                            specs=specs,

                            provided_ids=provided_ids,

                            index=position,

                            decisions=materialization.decisions,

                        )

                        binding_problems.extend(issues)

                        if not issues:

                            # keep the canonical record equal to what runs

                            materialization.calls[position] = call

                    batch_calls.append(call)

                batch_results = await execute_planned_tool_calls(batch_calls, _executor)

                _invalidate_business_profile(organization_id)

                provided_ids.update(

                    _captured_ids(calls=batch_calls, results=batch_results)

                )

                executed.extend(batch_results)

            if binding_problems:

                # A prerequisite did not produce a record: the dependent call was

                # skipped rather than filled with an invented id.

                await _log_step(session_id, "FAILED", {

                    "reason": "prerequisite_missing",

                    "stage": "materialization",

                    "detail": " ".join(binding_problems)[:1000],

                    "controlled": True,

                })

            final_result = {

                "text": "",

                "tool_calls": materialization.calls,

                "tool_results": [

                    ToolResult(

                        tool_name=tc.tool_name,

                        success=bool(data.get("success", True)),

                        data=data,

                        error=data.get("error"),

                    )

                    for tc, data in zip(materialization.calls, executed)

                ],

            }

        else:

            # PROGRESS VISIBILITY: the iterative executor loop (up to

            # MAX_TOOL_ITERATIONS model round-trips) is the single longest

            # silent stretch of a run — measured 46-129s with NOTHING written

            # to ai.execution_steps.  Emit EXECUTING first so the UI reports

            # "Executing trusted tools" for the whole loop instead of

            # appearing hung.

            await _log_step(session_id, "EXECUTING", {

                "source": "llm_execution",

                "intent": execution_plan.intent,

                "tools_planned": len(planned_tool_calls),

            })

            final_result, provider_stall = await _bounded_provider_call(

                client.generate_with_tools(

                    user_message=user_message,

                    context=context,

                    executor=_executor,

                    excluded_tools=excluded_tools,

                    light_budget=light_budget,

                    # THINKING OFF for the tool loop.  The chain leads with the

                    # Token Harbor primary — a THINKING model whose hidden

                    # reasoning measured 20.4s / 0 answer chars on a

                    # mechanical prompt (ai_orchestrator._candidate_providers)

                    # — and this loop makes up to MAX_TOOL_ITERATIONS round

                    # trips inside _LLM_EXECUTION_BUDGET_SECONDS (120s).

                    # Production 2026-09-30 (sessions 387b7cb8 "…Returned

                    # Chairs…" and f2166d3f "we buy a car …") both expired

                    # this budget mid-loop.  The tool selection is already

                    # shaped by the deterministic plan + confirmation, so the

                    # loop needs speed, not reasoning.

                    thinking_off=True,

                ),

                budget=_LLM_EXECUTION_BUDGET_SECONDS,

                stage="execution",

            )

            if final_result is None:

                # The run is closed honestly instead of being killed by the

                # host's function limit (which left the session stuck in

                # EXECUTING with no result and no recorded tool calls).  The

                # interruption is disclosed plainly: the tool loop may have

                # been cut short, so the user is told to check before

                # re-recording.

                await _update_status(session_id, ExecutionStatus.FAILED)

                await _log_step(session_id, "FAILED", {

                    "reason": provider_stall,

                    "stage": "execution",

                })

                return AgentResponse(

                    status=ExecutionStatus.FAILED,

                    execution_id=session_id,

                    summary=(

                        f"{provider_stall} The run was stopped before it could "

                        "finish, so please check the affected records before "

                        "asking again — anything already saved stays saved."

                    ),

                )

        llm_text = final_result.get("text", "") or llm_text

        tool_calls: List[ToolCall] = final_result.get("tool_calls", [])

        tool_results: List[ToolResult] = final_result.get("tool_results", [])



        # ---- BATCH per-document result breakdown -----------

        # Every sub-document is an INDEPENDENT mutation: a failed one never

        # rolls back its successful siblings. The result card must state

        # EXACTLY which documents succeeded and which failed - honestly,

        # derived from actual tool results, never assumed.

        if execution_plan.batch_items:

            breakdown = _build_batch_breakdown(

                execution_plan.batch_items, tool_calls, tool_results

            )

            if breakdown:

                await _log_step(session_id, "BATCH_EXECUTION", {

                    "documents": len(execution_plan.batch_items),

                    "breakdown": breakdown,

                })

                llm_text = (llm_text + "\n\n" + breakdown).strip()



        # Log every tool call for the audit trail (fire-and-forget; drained

        # by flush_step_logs before return).  A FAILED call also records WHY

        # it failed (error_details) — without it the cause of a failure

        # cannot be recovered from the database.

        for i, tc in enumerate(tool_calls):

            tr = tool_results[i] if i < len(tool_results) else None

            _spawn_step_write(

                log_tool_call(

                    session_id=session_id,

                    tool_name=tc.tool_name,

                    tool_input=tc.arguments,

                    tool_output=(

                        {"data": str(tr.data)[:2000], "success": tr.success}

                        if tr else None

                    ),

                    status="COMPLETED" if (tr and tr.success) else "FAILED",

                    error_details=_tool_audit_error_text(tr),

                )

            )



        # ---- NO ERP STATE CHANGED: the model wants user input, or answered

        # informationally.  An AI response is NOT a completed ERP operation.

        # If only read-only lookups ran (search/get/list) and the model asks

        # a question, route it to the clarification mechanism so the user

        # can answer and the SAME conversation resumes.  Anything else with

        # no mutations is an informational answer: COMPLETED but explicitly

        # NOT VERIFIED.

        if not _mutation_executed(tool_calls):
            model_question = _usable_question(llm_text)
            if _should_suppress_model_question(user_message, execution_plan, llm_text, tool_results):
                model_question = None

            if model_question and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS:
                from app.questionnaire import parse_model_question_text
                _parsed_q = parse_model_question_text(model_question, intent=execution_plan.intent)
                _q_text = _parsed_q.render_text() if _parsed_q else model_question
                _q_opts = _parsed_q.render_options() if _parsed_q else None
                _q_payload = _parsed_q.to_payload() if _parsed_q else None
                _req_fields = _parsed_q.fields() if _parsed_q else execution_plan.missing_fields

                await create_clarification(
                    session_id=session_id,
                    question=_q_text,
                    required_fields=_req_fields,
                )
                await _log_step(session_id, "AWAITING_CLARIFICATION", {
                    "source": "model",
                    "stage": "execution",
                    "question": _q_text[:500],
                })
                return AgentResponse(
                    status=ExecutionStatus.AWAITING_CLARIFICATION,
                    execution_id=session_id,
                    question=_q_text,
                    question_options=_q_opts,
                    questionnaire=_q_payload,
                    required_information=_req_fields,
                    requires_user_input=True,
                )
            _is_op_query = is_operational_task(execution_plan.intent) or execution_plan.intent in _READ_ONLY_LOOKUPS_GATE
            _succ = [tr for tr in tool_results if tr.success]
            primary_data = getattr(_succ[-1], "data", {}) if _succ else {}

            if execution_plan.intent == "get_open_payables" and isinstance(primary_data, list):
                if not primary_data:
                    llm_text = "No outstanding supplier bills found in your books. All purchase bills have been settled!"
                else:
                    tot_pay = sum(float(b.get("outstanding") or 0.0) for b in primary_data)
                    lines = [
                        f"**Outstanding Supplier Bills ({len(primary_data)} total — Rs. {tot_pay:,.2f} total payable):**\n",
                        "| Bill # | Supplier | Bill Date | Due Date | Total (PKR) | Outstanding (PKR) |",
                        "|---|---|---|---|---|---|",
                    ]
                    for b in primary_data[:25]:
                        b_num = b.get("bill_number") or b.get("id", "—")
                        supp = b.get("supplier_name") or "—"
                        b_date = str(b.get("bill_date") or "—")
                        d_date = str(b.get("due_date") or "—")
                        tot = float(b.get("total") or 0.0)
                        out = float(b.get("outstanding") or 0.0)
                        lines.append(f"| {b_num} | {supp} | {b_date} | {d_date} | {tot:,.2f} | {out:,.2f} |")
                    llm_text = "\n".join(lines)
            elif execution_plan.intent == "get_open_receivables" and isinstance(primary_data, list):
                if not primary_data:
                    llm_text = "No outstanding customer invoices found in your books. All sales invoices have been settled!"
                else:
                    tot_rec = sum(float(inv.get("outstanding") or 0.0) for inv in primary_data)
                    lines = [
                        f"**Outstanding Customer Invoices ({len(primary_data)} total — Rs. {tot_rec:,.2f} total receivable):**\n",
                        "| Invoice # | Customer | Invoice Date | Due Date | Total (PKR) | Outstanding (PKR) |",
                        "|---|---|---|---|---|---|",
                    ]
                    for inv in primary_data[:25]:
                        i_num = inv.get("invoice_number") or inv.get("id", "—")
                        cust = inv.get("customer_name") or "—"
                        i_date = str(inv.get("invoice_date") or "—")
                        d_date = str(inv.get("due_date") or "—")
                        tot = float(inv.get("total") or 0.0)
                        out = float(inv.get("outstanding") or 0.0)
                        lines.append(f"| {i_num} | {cust} | {i_date} | {d_date} | {tot:,.2f} | {out:,.2f} |")
                    llm_text = "\n".join(lines)
            elif not (llm_text or "").strip() and _is_op_query and _succ:
                if isinstance(primary_data, dict):
                    llm_text = format_operational_summary(execution_plan.intent, primary_data)
                elif isinstance(primary_data, list):
                    llm_text = f"Retrieved {len(primary_data)} records for {execution_plan.intent}."

            if not (llm_text or "").strip():

                # The model stalled (empty response) after only read-only

                # lookups — nothing was recorded.  Continue the conversation

                # instead of stranding the user.

                generic_question = (

                    "I couldn't complete this request with the information "

                    "available. Could you confirm or provide the remaining "

                    "details (e.g. the payee/vendor, the account to use, or "

                    "the exact amounts)?"

                )

                if _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS:

                    await create_clarification(

                        session_id=session_id,

                        question=generic_question,

                        required_fields=["missing_details"],

                    )

                    return AgentResponse(

                        status=ExecutionStatus.AWAITING_CLARIFICATION,

                        execution_id=session_id,

                        question=generic_question,

                        required_information=["missing_details"],

                        requires_user_input=True,

                    )

            _intent_str = str(getattr(execution_plan, "intent", "") or "")
            _is_write_intent = _intent_str.startswith((
                "record_", "create_", "register_", "post_", "pay_", "receive_", "issue_",
                "add_", "update_", "delete_", "void_", "reverse_",
            ))

            if _is_write_intent:
                try:
                    _auto_mut = await _deterministic_mutation_calls(
                        organization_id=organization_id,
                        execution_plan=execution_plan,
                        classification=classification,
                    )
                except Exception as _exc:
                    log.warning("post_lookup_mutation_attempt_failed", error=str(_exc))
                    _auto_mut = None

                if _auto_mut:
                    _mut_results = []
                    for _tc in _auto_mut:
                        _res_dict = await _executor(_tc.tool_name, _tc.arguments)
                        _mut_results.append(ToolResult(
                            tool_name=_tc.tool_name,
                            success=_res_dict.get("success", True),
                            data=_res_dict.get("data", _res_dict),
                            error=_res_dict.get("error"),
                        ))
                    tool_calls = list(tool_calls) + list(_auto_mut)
                    tool_results = list(tool_results) + _mut_results

            if not _mutation_executed(tool_calls):
                if _is_write_intent:
                    intent_label = str(getattr(execution_plan, "intent", "transaction") or "transaction").replace("_", " ")
                    write_ask = (
                        f"Lookups completed, but no {intent_label} mutation was recorded. "
                        f"Could you please confirm or provide the remaining details to complete the record?"
                    )
                    if _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS:
                        await create_clarification(
                            session_id=session_id,
                            question=write_ask,
                            required_fields=["confirm_record"],
                        )
                        await _log_step(session_id, "AWAITING_CLARIFICATION", {
                            "source": "write_intent_no_mutation",
                            "intent": execution_plan.intent,
                            "question": write_ask[:300],
                        })
                        return AgentResponse(
                            status=ExecutionStatus.AWAITING_CLARIFICATION,
                            execution_id=session_id,
                            question=write_ask,
                            required_information=["confirm_record"],
                            requires_user_input=True,
                        )

                _clean_llm_reply = _clean_user_facing_text(llm_text) or ""
                if (
                    "?" in _clean_llm_reply
                    and any(
                        p in _clean_llm_reply.lower()
                        for p in (
                            "please tell me",
                            "please provide",
                            "before i post",
                            "before i can post",
                            "before i record",
                            "before i can record",
                            "before posting",
                            "before recording",
                            "once you give me",
                            "once you confirm",
                            "i need the following",
                            "i need three facts",
                            "i need a value",
                            "i need the fair value",
                            "i need the recoverable",
                            "i need the amount",
                            "to post this entry, i need",
                            "to record this, i need",
                            "to proceed, i need",
                            "what is the fair value",
                        )
                    )
                    and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS
                ):
                    await create_clarification(
                        session_id=session_id,
                        question=_clean_llm_reply,
                        required_fields=["user_input"],
                    )
                    await _log_step(session_id, "AWAITING_CLARIFICATION", {
                        "source": "llm_text_asks_user_input",
                        "intent": execution_plan.intent,
                        "question": _clean_llm_reply[:300],
                    })
                    return AgentResponse(
                        status=ExecutionStatus.AWAITING_CLARIFICATION,
                        execution_id=session_id,
                        question=_clean_llm_reply,
                        required_information=["user_input"],
                        requires_user_input=True,
                    )

                await _update_status(session_id, ExecutionStatus.COMPLETED)

                # Terminal marker for an INFORMATIONAL run: nothing was recorded,

                # so without this step the session looked "OPEN"/crashed in the

                # trail (production 2026-10-01, employee session 514fdddb).

            await _log_step(session_id, "COMPLETED", {

                "stage": "informational",

                "mutations": 0,

                "tools": [tr.tool_name for tr in tool_results],

            })

            await create_execution_result(

                session_id=session_id,

                result_data={

                    "summary": llm_text,

                    "tool_count": len(tool_results),

                    "mutations": 0,

                },

                summary=_clean_user_facing_text(llm_text) or execution_plan.expected_outcome or "Done.",

                action_type=execution_plan.intent,

                verification_status="UNVERIFIED",

                status="COMPLETED",

            )

            return AgentResponse(

                status=ExecutionStatus.COMPLETED,

                execution_id=session_id,

                action=execution_plan.intent,

                summary=_clean_user_facing_text(llm_text) or execution_plan.expected_outcome or "Done.",

                verification_status="UNVERIFIED",

                data=primary_data if isinstance(primary_data, dict) else {"items": primary_data},

            )



        # ---- PHASE 7: VALIDATION -----------------------------------------

        # FAILED must mean a GENUINE execution/system/validation failure —

        # never "the user hasn't provided enough information yet" (that is

        # AWAITING_CLARIFICATION, handled earlier) and never a tool error

        # the model already recovered from (a later successful tool call

        # completed the operation).

        successful_results = [tr for tr in tool_results if tr.success]

        failed_results = [tr for tr in tool_results if not tr.success]



        # ---- PHASE 6b: recoverable missing mandatory fields → clarify -----

        # A tool that failed because a MANDATORY backend value is missing

        # (e.g. PostgreSQL NOT NULL) must NOT terminate the operation: ask

        # the user a targeted question and resume the same pending

        # operation.  Genuine infrastructure failures never take this path

        # (they carry requires_user_input=False).

        user_input_failures = [

            tr for tr in failed_results

            if (tr.error_details or {}).get("requires_user_input")

        ]

        if (

            user_input_failures

            and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS

        ):

            det = user_input_failures[0].error_details or {}

            question = build_missing_field_question(

                det.get("entity"),

                det.get("field"),

                record_name=(

                    context.extracted_entities.get("supplier_name")

                    or context.extracted_entities.get("customer_name")

                    or context.extracted_entities.get("entity_name")

                ),

            )

            await create_clarification(

                session_id=session_id,

                question=question,

                required_fields=[det.get("field") or "missing_value"],

            )

            await _log_step(session_id, "AWAITING_CLARIFICATION", {

                "source": "semantic_error",

                "category": det.get("category"),

                "operation": det.get("operation"),

                "field": det.get("field"),

                "question": question[:500],

            })

            return AgentResponse(

                status=ExecutionStatus.AWAITING_CLARIFICATION,

                execution_id=session_id,

                question=question,

                required_information=[det.get("field") or "missing_value"],

                requires_user_input=True,

            )



        if execution_plan.requires_validation and tool_results:

            await _update_status(session_id, ExecutionStatus.VALIDATING)

            if not successful_results:

                # Nothing succeeded — the operation genuinely failed.

                first_error = failed_results[0].error or "unknown error"

                # ---- CASH-CONFIG GATE (P5 mirror): no configured cash

                # drawer is a configuration state, not an execution failure —

                # park with a guided question ONCE instead of dead-ending in

                # "Something went wrong".  A second miss (already asked)

                # falls through to the genuine FAILED path below.

                if _is_cash_config_error(

                    first_error

                ) and not _cash_config_already_asked(prior_qa):

                    from app.services import bank_service



                    question = _cash_configuration_question(

                        await bank_service.find_cash_gl_account(organization_id)

                    )

                    await create_clarification(

                        session_id=session_id,

                        question=question,

                        required_fields=["cash_accounts_configuration"],

                    )

                    await _update_status(

                        session_id, ExecutionStatus.AWAITING_CLARIFICATION

                    )

                    await _log_step(

                        session_id,

                        "AWAITING_CLARIFICATION",

                        {

                            "source": "cash_accounts_configuration",

                            "question": question[:500],

                        },

                    )

                    return AgentResponse(

                        status=ExecutionStatus.AWAITING_CLARIFICATION,

                        execution_id=session_id,

                        question=question,

                        required_information=["cash_accounts_configuration"],

                        requires_user_input=True,

                    )

                # ---- EXECUTION-AGENT LOOP (RESCUE A): an account-

                # DETERMINATION failure with NOTHING recorded yet becomes the

                # account-creation clarification instead of a dead-end FAILED

                # run (mirrors the cash-config gate above; one-shot).

                _rescue = await _account_rescue_question(

                    session_id=session_id,

                    organization_id=organization_id,

                    execution_plan=execution_plan,

                    failures=failed_results,

                    prior_qa=prior_qa,

                )

                if _rescue is not None:

                    return _rescue

                # ---- P1 SELF-CORRECTION REMEDIATION TURN (Swiss Cheese Layer 1) ----
                # When a planned mutation fails execution, re-prompt the LLM
                # grounded with the endpoint contract before marking FAILED — unless
                # it is a deterministic business/period guard (e.g. already posted).
                _layer1_prior_errors = [
                    str(getattr(rf, "error", "") or "").strip()
                    for rf in failed_results
                    if getattr(rf, "error", None)
                ]
                if failed_results and not _is_non_recoverable_block(failed_results):
                    succeeded_summary = "\n".join([f"- Tool '{r.tool_name}' succeeded: {r.data}" for r in successful_results]) or "None"
                    failed_summary = "\n".join([f"- Tool '{r.tool_name}' failed with error: {r.error}" for r in failed_results])

                    from app.tools import tool_contracts
                    contracts = tool_contracts()
                    c_blocks = []
                    for r in failed_results:
                        c = contracts.get(r.tool_name)
                        if c:
                            c_blocks.append(
                                f"Contract for '{r.tool_name}':\n"
                                f"  - Required args: {list(c.get('required', ()))} \n"
                                f"  - Accepted args: {list(c.get('accepted', ()))} \n"
                                f"  - UUID parameters: {list(c.get('uuid_params', ()))} \n"
                            )
                    contract_info_str = "\n".join(c_blocks)

                    remediation_prompt = (
                        "You are an expert Chartered Accountant acting as the ERP Autonomous Self-Healing Engine.\n"
                        f"User request: '{user_message}'\n\n"
                        f"Execution State so far:\n"
                        f"Operations Succeeded:\n{succeeded_summary}\n\n"
                        f"Operations Failed:\n{failed_summary}\n\n"
                        f"{contract_info_str}\n"
                        "Your objective is to diagnose the failure, resolve any prerequisite or parameter gap, and complete the transaction.\n"
                        "RECOVERY PROTOCOL:\n"
                        "1. Read the exact failure message and inspect the live books.\n"
                        "2. If the user's financial transaction was already posted/recorded by a preceding tool (e.g. entry already POSTED or VALIDATED), verify the record and output the final completion summary without repeating redundant posting calls.\n"
                        "3. If a prerequisite record (account head, counterparty, product, or period) is missing, call the appropriate discovery or creation tool first, then complete the transaction.\n"
                        "4. If parameter names or types were wrong, correct them to match the contract and call the tool.\n"
                        "5. CRITICAL OUTPUT RULE: In your final reply to the user, NEVER mention internal tool names, previous failures, error codes, diagnosis, or inspection steps. State ONLY the confirmed business outcome.\n"
                        "Execute any necessary corrective tool calls now."
                    )
                    try:
                        rem_client = get_client()
                        await _log_step(session_id, "SELF_CORRECTION_TRIGGERED", {
                            "failed_tool": failed_results[0].tool_name,
                            "error": str(failed_results[0].error)[:300],
                        })
                        rem_out = await rem_client.generate_with_tools(
                            user_message=remediation_prompt,
                            context=context,
                            executor=_executor,
                            max_tool_iterations=4,
                            thinking_off=True,
                        )
                        rem_trs = rem_out.get("tool_results", [])
                        if any(r.success for r in rem_trs):
                            tool_calls = rem_out.get("tool_calls", tool_calls)
                            tool_results = [r for r in rem_trs if r.success] or rem_trs
                            successful_results = [r for r in tool_results if r.success]
                            failed_results = [r for r in tool_results if not r.success]
                            llm_text = _clean_user_facing_text(rem_out.get("text", "")) or "Operation successfully completed."
                            await _log_step(session_id, "SELF_CORRECTION_SUCCEEDED", {
                                "tools": [r.tool_name for r in rem_trs if r.success],
                            })
                    except Exception as rem_exc:
                        log.warning("agent.remediation_turn_failed", error=str(rem_exc)[:200])

                if not successful_results:
                    _clean_first_err = _strip_contract_grounding(first_error)
                    await _update_status(session_id, ExecutionStatus.FAILED)

                    await create_execution_result(
                        session_id=session_id,
                        result_data={
                            "error": _clean_first_err,
                            "tool": failed_results[0].tool_name if failed_results else (execution_plan.intent or "unknown"),
                            "failed_tools": [
                                {"tool": tr.tool_name, "error": _strip_contract_grounding(tr.error)}
                                for tr in failed_results
                            ],
                        },
                        summary=f"Error: {_clean_first_err}",
                        verification_status="FAILED",
                    )

                    await _log_step(session_id, "FAILED", {
                        "stage": "execution",
                        "reason": "no_tool_succeeded",
                        "failed": [tr.tool_name for tr in failed_results],
                        "controlled": True,
                    })

                    return AgentResponse(
                        status=ExecutionStatus.FAILED,
                        execution_id=session_id,
                        summary=f"Operation failed: {_clean_first_err}",
                    )

            # Operation-level verification: a successful AUXILIARY step never

            # proves the user's PRIMARY requested operation succeeded.  A

            # failed financial mutation — and always a failed/missing primary

            # mutation — makes the whole execution FAILED (fail-closed), even

            # though successful auxiliary mutations are retained and reported.

            required_failures = _financial_mutation_failures(tool_results)

            if _primary_mutation_failed(

                tool_results, intent=execution_plan.intent

            ):

                # Match the intent's OWN tools (record_expense -> create_expense;

                # record_sale/record_credit_sale -> create_invoice) — comparing

                # the intent string with a tool-result name matched nothing for

                # those intents and turned a RECORDED expense into "primary

                # operation did not execute".

                primary_tools = _intent_tool_names(execution_plan.intent)

                primary = [

                    tr for tr in tool_results

                    if tr.tool_name in primary_tools

                ]

                if primary:

                    required_failures.extend(

                        tr for tr in primary

                        if not tr.success

                        and all(tr is not r for r in required_failures)

                    )

                else:

                    _fallback_err = (

                        _layer1_prior_errors[0]

                        if "_layer1_prior_errors" in locals() and _layer1_prior_errors

                        else "primary operation did not execute"

                    )

                    required_failures.append(

                        ToolResult(

                            tool_name=execution_plan.intent,

                            success=False,

                            error=_fallback_err,

                        )

                    )

            if required_failures:

                # ---- EXECUTION-AGENT LOOP (RESCUE B): the primary mutation

                # failed on an account-DETERMINATION error while no WRITE has

                # succeeded (read-only lookups may have) and no creation is

                # confirmed yet → ask the same account-creation question

                # instead of parking FAILED.  Account resolution is

                # dependency-first in the services, so nothing financial was

                # posted when this error fires.

                from app.tool_execution import is_read_only_tool



                _rescue = await _account_rescue_question(

                    session_id=session_id,

                    organization_id=organization_id,

                    execution_plan=execution_plan,

                    failures=required_failures,

                    prior_qa=prior_qa,

                    require_no_successful_writes=all(

                        not tr.success or is_read_only_tool(tr.tool_name)

                        for tr in tool_results

                    ),

                )

                if _rescue is not None:
                    return _rescue

                _no_writes_yet = all(
                    not tr.success or is_read_only_tool(tr.tool_name)
                    for tr in tool_results
                )
                if (
                    _no_writes_yet
                    and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS
                ):
                    _req_input_question = _user_input_required_question(required_failures)
                    if _req_input_question:
                        try:
                            _clar = await create_clarification(
                                session_id=session_id,
                                question=_req_input_question,
                                required_fields=["missing_details"],
                            )
                            _req_input_question = _clar.get("question", _req_input_question)
                        except Exception as exc:  # noqa: BLE001 — asking is not optional
                            log.warning(
                                "agent.required_value_clarification_write_failed",
                                session_id=str(session_id),
                                error=str(exc)[:200],
                            )
                        await _log_step(session_id, "AWAITING_CLARIFICATION", {
                            "source": "required_mutation_user_input",
                            "failed_tools": [tr.tool_name for tr in required_failures],
                            "question": _req_input_question[:300],
                        })
                        return AgentResponse(
                            status=ExecutionStatus.AWAITING_CLARIFICATION,
                            execution_id=session_id,
                            question=_req_input_question,
                            required_information=["missing_details"],
                            requires_user_input=True,
                        )

                # ---- AUTONOMOUS LLM RECOVERY TURN FOR REQUIRED MUTATIONS ----
                _non_recoverable_business_block = _is_non_recoverable_block(required_failures)
                if (
                    required_failures
                    and not _non_recoverable_business_block
                    and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS
                ):
                    try:
                        rem_client = get_client()
                        if rem_client:
                            succeeded_summary = "\n".join([f"- Tool '{r.tool_name}' succeeded: {r.data}" for r in successful_results]) or "None"
                            failed_summary = "\n".join([f"- Tool '{r.tool_name}' failed with error: {r.error}" for r in required_failures])

                            from app.tools import tool_contracts
                            contracts = tool_contracts()
                            c_blocks = []
                            for r in required_failures:
                                c = contracts.get(r.tool_name)
                                if c:
                                    c_blocks.append(
                                        f"Contract for '{r.tool_name}':\n"
                                        f"  - Required args: {list(c.get('required', ()))} \n"
                                        f"  - Accepted args: {list(c.get('accepted', ()))} \n"
                                        f"  - UUID parameters: {list(c.get('uuid_params', ()))} \n"
                                    )
                            contract_info_str = "\n".join(c_blocks)

                            remediation_prompt = (
                                "You are an expert Chartered Accountant acting as the ERP Autonomous Self-Healing Engine.\n"
                                f"User request: '{user_message}'\n\n"
                                f"Current Execution Trajectory:\n"
                                f"Operations Succeeded so far:\n{succeeded_summary}\n\n"
                                f"Operations Failed:\n{failed_summary}\n\n"
                                f"{contract_info_str}\n"
                                "Your objective is to diagnose the failure, resolve the issue, and complete the transaction.\n"
                                "RECOVERY PROTOCOL:\n"
                                "1. Read the exact failure message and inspect the live books.\n"
                                "2. If the user's financial transaction was already posted/recorded by a preceding tool (e.g. entry already POSTED or VALIDATED), verify the record and output the final completion summary without repeating redundant posting calls.\n"
                                "3. If a prerequisite record (account head, counterparty, product, or period) is missing, call the appropriate discovery or creation tool first, then complete the transaction.\n"
                                "4. If parameter names or types were wrong, correct them to match the contract and call the tool.\n"
                                "5. CRITICAL OUTPUT RULE: In your final reply to the user, NEVER mention internal tool names, previous failures, error codes, diagnosis, or inspection steps. State ONLY the confirmed business outcome.\n"
                                "Execute any necessary corrective tool calls now."
                            )

                            await _log_step(session_id, "SELF_CORRECTION_TRIGGERED", {
                                "failed_tools": [r.tool_name for r in required_failures],
                                "error": str(required_failures[0].error)[:300],
                            })
                            rem_out = await rem_client.generate_with_tools(
                                user_message=remediation_prompt,
                                context=context,
                                executor=_executor,
                                max_tool_iterations=4,
                                thinking_off=True,
                            )
                            rem_trs = rem_out.get("tool_results", [])
                            _pre_recovery_failures = list(required_failures)
                            if any(r.success for r in rem_trs) or (
                                successful_results and not any(
                                    r.tool_name in _intent_tool_names(execution_plan.intent) and not r.success
                                    for r in rem_trs
                                )
                            ):
                                _prior_ok_writes = [
                                    r for r in successful_results
                                    if r.tool_name in FINANCIAL_WRITE_TOOLS
                                ]
                                _rem_ok = [r for r in rem_trs if r.success]
                                if _prior_ok_writes:
                                    tool_calls = list(tool_calls) + rem_out.get("tool_calls", [])
                                    tool_results = _prior_ok_writes + _rem_ok
                                else:
                                    # Replace wrong pre-recovery detour so superseded wrong-doc lookups/errors never leak
                                    tool_calls = rem_out.get("tool_calls", []) or list(tool_calls)
                                    tool_results = _rem_ok if _rem_ok else list(rem_trs)
                                successful_results = [r for r in tool_results if r.success]
                                failed_results = [r for r in tool_results if not r.success]
                                required_failures = [
                                    tr for tr in _financial_mutation_failures(tool_results)
                                    if not any(sr.tool_name == tr.tool_name and sr.success for sr in successful_results)
                                ]
                                if _primary_mutation_failed(
                                    tool_results, intent=execution_plan.intent
                                ):
                                    _rec_primary_tools = _intent_tool_names(execution_plan.intent)
                                    _rec_primary = [
                                        tr for tr in tool_results
                                        if tr.tool_name in _rec_primary_tools
                                    ]
                                    if _rec_primary:
                                        required_failures.extend(
                                            tr for tr in _rec_primary
                                            if not tr.success
                                            and all(tr is not r for r in required_failures)
                                        )
                                    else:
                                        _prior_primary_err = next(
                                            (str(pf.error) for pf in _pre_recovery_failures if getattr(pf, "error", None)),
                                            "primary operation did not execute",
                                        )
                                        required_failures.append(
                                            ToolResult(
                                                tool_name=execution_plan.intent,
                                                success=False,
                                                error=_prior_primary_err,
                                            )
                                        )
                                if not required_failures:
                                    _clean_rem = _clean_user_facing_text(rem_out.get("text", ""))
                                    llm_text = _clean_rem or llm_text or "Operation successfully completed."
                                    await _log_step(session_id, "SELF_CORRECTION_SUCCEEDED", {
                                        "tools": [r.tool_name for r in rem_trs if r.success],
                                    })
                    except Exception as rem_exc:
                        log.warning("agent.autonomous_recovery_failed", error=str(rem_exc)[:200])

                if required_failures:
                    failed_ops = [tr.tool_name for tr in required_failures]
                    failed_detail = "; ".join(
                        f"{tr.tool_name}: {(tr.error or 'failed')[:160]}"
                        for tr in required_failures
                    )
                    failure_summary = _execution_failure_summary(
                        successful_results, required_failures,
                        intent=execution_plan.intent,
                    )
                    affected = build_affected_entities(tool_results)
                    accounting_impact = await build_accounting_impact(
                        tool_results,
                        resolve_account_name=_make_account_label_resolver(
                            organization_id
                        ),
                    )
                    await _update_status(session_id, ExecutionStatus.FAILED)
                    await _log_step(session_id, "FAILED", {
                        "stage": "execution",
                        "reason": "required_mutation_failed",
                        "failed_operations": failed_ops,
                        "succeeded_operations": [
                            tr.tool_name for tr in successful_results
                        ],
                        "detail": failed_detail[:300],
                        "controlled": True,
                    })
                    await create_execution_result(
                        session_id=session_id,
                        result_data={
                            "summary": failure_summary,
                            "tool_count": len(tool_results),
                            "succeeded_operations": [
                                tr.tool_name for tr in successful_results
                            ],
                            "failed_operations": [
                                {
                                    "tool": tr.tool_name,
                                    "error": _strip_contract_grounding(tr.error)[:300],
                                }
                                for tr in required_failures
                            ],
                            "affected_entities": affected,
                            "accounting_impact": accounting_impact,
                        },
                        summary=failure_summary,
                        action_type=execution_plan.intent,
                        affected_entities=affected,
                        verification_status="FAILED",
                        status="FAILED",
                    )
                    return AgentResponse(
                        status=ExecutionStatus.FAILED,
                        execution_id=session_id,
                        action=execution_plan.intent,
                        summary=failure_summary,
                        affected_entities=affected if affected else None,
                        accounting_impact=(
                            accounting_impact if accounting_impact else None
                        ),
                        verification_status="FAILED",
                    )

            if failed_results:

                # Recovered partial failure — only NON-required operations

                # (read-only lookups, non-financial auxiliaries) can reach

                # here.  Keep executing; report them transparently.

                await _log_step(session_id, "VALIDATING", {

                    "recovered_failures": [

                        {"tool": tr.tool_name, "error": (tr.error or "")[:300]}

                        for tr in failed_results

                    ],

                })

                # ...UNLESS the refusal explicitly demands a value only the

                # USER can give (a NOT NULL / contract field with no default).

                # Closing such a run silently is how "Set up a project …"

                # failed with project_code missing and nobody was ever asked

                # (production 2026-10-01, project session 03221efb).

                _input_question = _user_input_required_question(failed_results)

                if (

                    _input_question

                    and _count_clarification_turns(prior_qa) < MODEL_MAX_CLARIFICATION_ROUNDS

                ):

                    try:

                        _clar = await create_clarification(

                            session_id=session_id,

                            question=_input_question,

                            required_fields=["missing_details"],

                        )

                        _input_question = _clar.get("question", _input_question)

                    except Exception as exc:  # noqa: BLE001 — asking is not optional

                        log.warning(

                            "agent.value_clarification_write_failed",

                            session_id=str(session_id),

                            error=str(exc)[:200],

                        )

                    await _log_step(session_id, "AWAITING_CLARIFICATION", {

                        "source": "tool_required_value",

                        "failed_tools": [tr.tool_name for tr in failed_results],

                        "question": _input_question[:300],

                    })

                    return AgentResponse(

                        status=ExecutionStatus.AWAITING_CLARIFICATION,

                        execution_id=session_id,

                        question=_input_question,

                        required_information=["missing_details"],

                        requires_user_input=True,

                    )



        # ---- PHASE 8: VERIFICATION ---------------------------------------

        # VERIFIED means the ERP operation actually executed and its

        # resulting DB state was verified (accounting engine).  A response

        # with no executed tools can never be VERIFIED.

        await _update_status(session_id, ExecutionStatus.VERIFYING)

        verified = (

            bool(successful_results)

            and not _primary_mutation_failed(

                tool_results, intent=execution_plan.intent

            )

        )

        for tr in tool_results:

            if tr.success and tr.data and isinstance(tr.data, dict):

                entry = tr.data.get("entry")

                if entry and entry.get("id"):

                    vr = await verify_journal(

                        organization_id=organization_id,

                        entry_id=uuid.UUID(entry["id"]),

                    )

                    if not vr.get("verified"):

                        verified = False

                        log.warning(

                            "journal_verification_failed",

                            session_id=str(session_id),

                            entry_id=str(entry["id"]),

                            tool=tr.tool_name,

                        )

                    else:

                        log.info(

                            "journal_verified",

                            session_id=str(session_id),

                            entry_id=str(entry["id"]),

                            tool=tr.tool_name,

                        )



        # ---- DOCUMENT-INTEGRITY RULES (2026-10-19) -----------------------

        # A successful return document must carry substance, a posted

        # journal and (when the user named one) its source reference —

        # balance alone can never prove the document did what was asked.

        _integrity = _document_integrity_violations(

            tool_results,

            entities=execution_plan.extracted_entities or {},

        )

        if _integrity:

            verified = False

            log.warning(

                "document_integrity_violated",

                session_id=str(session_id),

                violations=_integrity,

            )



        # ---- PHASE 9: GOAL DECISION FINALISATION & COMPLETED -------------

        _comp_cap_assets: List[str] = []
        _comp_asset_entities: List[AffectedEntity] = []
        _comp_life = 3
        _comp_dep = "STRAIGHT_LINE"
        if verified:
            (
                _comp_cap_assets,
                _comp_asset_entities,
                _comp_life,
                _comp_dep,
            ) = await _register_compound_split_fixed_assets(
                organization_id=organization_id,
                user_id=user_id,
                entities=execution_plan.extracted_entities or {},
                tool_results=tool_results,
                tool_calls=tool_calls,
            )

        affected = build_affected_entities(tool_results)
        if _comp_asset_entities:
            affected.extend(e.model_dump() for e in _comp_asset_entities)

        accounting_impact = await build_accounting_impact(

            tool_results,

            resolve_account_name=_make_account_label_resolver(organization_id),

        )

        from app.reasoning import evaluate_goal_finalisation as _eval_goal_finalisation

        _goal_verdict = _eval_goal_finalisation(
            intent=execution_plan.intent,
            entities=execution_plan.extracted_entities or {},
            successful_tools=[tr.tool_name for tr in successful_results],
            failed_tools=[tr.tool_name for tr in failed_results],
            affected_entities=affected,
            accounting_impact=accounting_impact,
            capitalized_assets_count=len(_comp_cap_assets),
        )

        await _log_step(session_id, "GOAL_FINALIZATION", _goal_verdict)

        status = ExecutionStatus.COMPLETED if verified else ExecutionStatus.FAILED

        if status == ExecutionStatus.COMPLETED:
            _invalidate_business_profile(organization_id)

        await _update_status(session_id, status)

        # EVERY run leaves a TERMINAL step.  Without it a session whose status

        # was set (COMPLETED via the API) still looks "OPEN" in the trail —

        # indistinguishable from a crashed run, which is exactly how the

        # 2026-10-01 project and employee sessions appeared during the

        # post-mortem.

        await _log_step(session_id, str(status.value), {

            "stage": "terminal",

            "verified": verified,

            "intent": execution_plan.intent,

            "tools": [tr.tool_name for tr in tool_results],

            "goal_achieved": _goal_verdict.get("goal_achieved"),

        })

        # surface the recorded transaction date so the result

        # card can state "Dated: YYYY-MM-DD" honestly (including a defaulted

        # today-assumption flagged by the tool router).

        recorded_date, date_defaulted = _extract_recorded_date(tool_results)

        # surface the resolved nature (and its source) so

        # the result card can state "Nature: Fixed Asset - you confirmed"

        # honestly, next to the Dated badge.

        _resolved_nature = (
            execution_plan.extracted_entities.get("transaction_nature")
            or execution_plan.transaction_nature
        )
        nature_data: Dict[str, Any] = (

            {

                "transaction_nature": _resolved_nature,

                "transaction_nature_source": (

                    execution_plan.transaction_nature_source

                ),

            }

            if _resolved_nature

            else {}

        )

        response_data = {

            **({"transaction_date": recorded_date, "date_defaulted": date_defaulted} if recorded_date else {}),

            **nature_data,

            "goal_finalisation": _goal_verdict,

        }



        _comp_ok_tr = next(
            (tr for tr in successful_results if tr.tool_name == "create_compound_journal"),
            None,
        )
        if verified and _comp_ok_tr is not None:
            result_summary = _format_compound_journal_summary(
                tool_result_data=_comp_ok_tr.data,
                entities=execution_plan.extracted_entities or {},
                capitalized_assets=_comp_cap_assets,
                useful_life_years=_comp_life,
                depreciation_method=_comp_dep,
            )
        else:
            _tool_summary_override = (
                _format_tool_verified_summary(
                    successful_results,
                    execution_plan.extracted_entities or {},
                )
                if verified
                else None
            )
            result_summary = (
                _tool_summary_override
                or _clean_user_facing_text(llm_text)
                or execution_plan.expected_outcome
                or "Operation completed."
            )

        if is_operational_task(execution_plan.intent) and successful_results:
            primary_data = getattr(successful_results[-1], "data", {}) or {}
            if isinstance(primary_data, dict):
                result_summary = format_operational_summary(execution_plan.intent, primary_data)
        elif execution_plan.intent in ("update_document_status", "update_purchase_order_status") and successful_results:
            _status_res = next(
                (
                    r for r in reversed(successful_results)
                    if r.tool_name == "update_document_status"
                    and isinstance(r.data, dict)
                    and r.data.get("summary")
                ),
                None,
            )
            if _status_res is not None:
                result_summary = str(_status_res.data["summary"])

        if execution_plan.intent in ("supplier_balance", "generate_supplier_ledger"):
            for res in successful_results:
                if res.tool_name == "get_supplier_ledger":
                    supp_name = execution_plan.extracted_entities.get("supplier_name", "Supplier")
                    bal = 0.0
                    if isinstance(res.data, list) and res.data:
                        bal = float(res.data[-1].get("running_balance") or 0.0)
                        supp_name = res.data[-1].get("supplier_name") or supp_name
                    elif isinstance(res.data, dict):
                        bal = float(res.data.get("current_balance") or res.data.get("balance") or 0.0)
                        supp_name = res.data.get("supplier_name") or res.data.get("name") or supp_name
                    result_summary = f"### 📊 Payables Summary: **{supp_name}**\n\n* **Outstanding Balance:** **Rs. {bal:,.2f}**\n* **Status:** {'Payable due' if bal > 0 else 'Settled / No pending payables'}\n\n[View Supplier Ledger in Purchases →](/purchases/bills)"

        if execution_plan.intent in ("customer_balance", "generate_customer_ledger"):
            for res in successful_results:
                if res.tool_name == "get_customer_ledger":
                    cust_name = execution_plan.extracted_entities.get("customer_name", "Customer")
                    bal = 0.0
                    if isinstance(res.data, list) and res.data:
                        bal = float(res.data[-1].get("running_balance") or 0.0)
                        cust_name = res.data[-1].get("customer_name") or cust_name
                    elif isinstance(res.data, dict):
                        bal = float(res.data.get("current_balance") or res.data.get("balance") or 0.0)
                        cust_name = res.data.get("customer_name") or res.data.get("name") or cust_name
                    result_summary = f"### 📊 Customer Balance: **{cust_name}**\n\n* **Receivable Balance:** **Rs. {bal:,.2f}**\n* **Status:** {'Receivable due' if bal > 0 else 'Settled / No pending dues'}\n\n[View Customer Invoices in Sales →](/sales/invoices)"

        if not verified and _primary_mutation_failed(

            tool_results, intent=execution_plan.intent

        ):

            # Belt-and-braces: the VALIDATION phase already returns on a failed

            # primary mutation, so this is unreachable for a real plan

            # (requires_validation is True for every mutation intent).  If it

            # ever IS reached, the execution is NOT verified — so the persisted

            # summary must be the mechanical failure truth, never the LLM

            # narrative or the plan's expected_outcome.

            result_summary = _execution_failure_summary(

                successful_results,

                [

                    tr for tr in tool_results

                    if not tr.success and tr.tool_name in FINANCIAL_WRITE_TOOLS

                ],

                intent=execution_plan.intent,

            )

        elif failed_results:

            # Guard against internal BUSINESS_RULE_VIOLATION or superseded read-only

            # lookup noise leaking into user responses once the primary operation passed.

            _surface_failures = [

                tr for tr in failed_results

                if "BUSINESS_RULE_VIOLATION" not in str(tr.error or "")

                and not (

                    verified

                    and tr.tool_name.startswith(("get_", "search_", "list_", "classify_"))

                )

            ]

            if _surface_failures:

                remaining = "; ".join(

                    f"{tr.tool_name} failed: {_strip_contract_grounding(tr.error)[:120]}"

                    for tr in _surface_failures

                )

                result_summary = (

                    f"{result_summary}\n\nNote — some operations failed "

                    f"(they were not retried): {remaining}"

                )

            elif failed_results:

                log.info(

                    "agent.suppressed_auxiliary_failures",

                    tools=[tr.tool_name for tr in failed_results],

                )



        await create_execution_result(

            session_id=session_id,

            result_data={

                "summary": result_summary,

                "tool_count": len(tool_results),

                "affected_entities": affected,

                "accounting_impact": accounting_impact,

                **({"transaction_date": recorded_date,

                    "date_defaulted": date_defaulted} if recorded_date else {}),

                **nature_data,

            },

            summary=result_summary,

            action_type=execution_plan.intent,

            affected_entities=affected,

            verification_status="VERIFIED" if verified else "FAILED",

            status="COMPLETED" if verified else "FAILED",

        )



        _comp_prog = None
        try:
            from app.conversational_manager import build_intent_progression
            _comp_prog = build_intent_progression(
                intent=execution_plan.intent,
                entities=execution_plan.extracted_entities,
                missing_fields=[],
                status="completed" if verified else "reviewing",
            )
            if _comp_prog and isinstance(response_data, dict):
                response_data["intent_progression"] = _comp_prog
        except Exception:
            pass

        return AgentResponse(

            status=status,

            execution_id=session_id,

            action=execution_plan.intent,

            summary=result_summary,

            affected_entities=affected if affected else None,

            accounting_impact=accounting_impact if accounting_impact else None,

            verification_status="VERIFIED" if verified else "FAILED",

            intent_progression=_comp_prog,

            data=response_data,

        )



    except Exception as exc:

        import httpx as _httpx



        # A DROPPED CONNECTION is an infrastructure event, not an application

        # bug (production 2026-10-14, session 7fdd9860: postgrest 2.x's

        # process-wide HTTP/2 pool lost stream 17 to Supabase's gateway

        # mid-request; the raw httpx.RemoteProtocolError surfaced here as the

        # generic "Something went wrong").  app.database already replays READS

        # once on such a fault; when one still escapes (a WRITE, or the second

        # strike) the user gets the honest "nothing was recorded, resend"

        # story and the step is marked CONTROLLED, never "unexpected".

        _transport = isinstance(exc, _httpx.TransportError)

        log.error("agent.execute.error", error=str(exc), session_id=str(session_id) if session_id else None)

        if session_id:

            await _update_status(session_id, ExecutionStatus.FAILED)

            await create_execution_result(

                session_id=session_id,

                result_data={"error": str(exc)},

                summary=f"Error: {exc}",

                verification_status="FAILED",

                status="FAILED",

            )

            # Durable timeline: an unhandled exception must be visible in the

            # execution timeline as FAILED, not leave it silently ending at

            # the previous successful step.  "FAILED" is in

            # _DURABLE_STEP_TYPES, so this write is awaited inline — it

            # cannot be lost to a queue flush or a torn-down serverless

            # invocation.  The result row above is written as before.

            await _log_step(session_id, "FAILED", {

                "stage": "agent_execute",

                "reason": str(exc)[:300],

                "error_type": type(exc).__name__,

                "controlled": _transport,

                "category": (

                    "INFRASTRUCTURE_ERROR" if _transport else "UNKNOWN_ERROR"

                ),

            })

        return AgentResponse(

            status=ExecutionStatus.FAILED,

            execution_id=session_id,

            summary=(

                _transport_failure_summary()

                if _transport

                else "An unexpected error occurred. Please try again."

            ),

        )

    finally:

        # all fire-and-forget audit writes are drained

        # before the request returns - the user never waited on them,

        # but every one of them has landed by now.

        # P2-⑪/⑮: compute this session's flush policy BEFORE releasing its

        # bookkeeping, then drain the step queue (250ms cap only when the

        # run PARKED; terminal keeps the full drain — audit-loss review in

        # flush_step_logs / _flush_cap_for).

        _flush_cap = (

            _flush_cap_for(_CLOSE_MARKERS.get(str(session_id)))

            if session_id is not None

            else None

        )

        if session_id is not None:

            _STEP_START.pop(str(session_id), None)

            _CLOSE_MARKERS.pop(str(session_id), None)

        await flush_step_logs(cap_seconds=_flush_cap)





def _session_is_owned(
    session: Optional[Dict[str, Any]],
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    role_code: str = "",
) -> bool:
    """The session exists AND belongs to the caller's organisation and user."""
    if not session:
        return False
    if str(session.get("organization_id") or "") != str(organization_id):
        return False
    if str(session.get("user_id") or "") == str(user_id):
        return True
    if str(role_code or "").upper() in ("OWNER", "ADMIN"):
        return True
    return False





def _session_is_pending(session: Dict[str, Any]) -> bool:

    """The session is still parked on a user decision."""

    st = str(session.get("status") or "")

    return st in ("WAITING_FOR_USER", "AWAITING_CLARIFICATION", "AWAITING_CONFIRMATION")





def _tag_numbered_answers(

    history: List[Dict[str, Any]],

) -> List[Dict[str, Any]]:

    """Field-tag a round's TYPED numbered answer by line position.



    An LLM-authored question may be worded any way, so a typed

    ``1) … 2) …`` answer cannot be matched against keyword patterns.  The

    round's ``required_information`` holds the fields in the SAME order as

    the rendered lines (both come from ``questionnaire.fields()``), so each

    line is zipped with its field and tagged — the merge's field-routed

    branch then routes a typed answer exactly like a tap.  A line/field

    count mismatch is NEVER zipped (no guessing); everything else falls

    through to the keyword chain untouched.

    """

    tagged: List[Dict[str, Any]] = []

    for row in history:

        fields = row.get("required_information") or []

        answer = str(row.get("answer") or "")

        lines = [ln.strip() for ln in answer.splitlines() if ln.strip()]

        if not fields or len(lines) != len(fields):

            continue

        for field_name, line in zip(list(fields), lines):

            value = re.sub(r"^\d+\s*[.)]\s*", "", line).strip()

            if field_name and value:

                tagged.append(

                    {

                        "field": str(field_name),

                        "question": str(field_name),

                        "answer": value,

                    }

                )

    return tagged





async def _get_clarification_snapshot(session_id: uuid.UUID) -> Optional[Dict[str, Any]]:
    """Retrieve the snapshot of intent and extracted entities for a pending clarification."""
    import json
    try:
        pending = await fetch_one(
            "ai_clarifications",
            filters={"execution_session_id": str(session_id)},
            select="reason,required_information",
        )
        if pending and pending.get("reason"):
            try:
                data = json.loads(pending["reason"])
                if isinstance(data, dict) and data.get("intent"):
                    return data
            except Exception as e:
                log.warning("agent.clarification_snapshot_json_error", error=str(e))
    except Exception as e:
        log.warning("agent.clarification_snapshot_fetch_error", error=str(e))

    try:
        steps = await fetch_many(
            "ai_execution_steps",
            filters={"execution_session_id": str(session_id)},
            select="description,input_summary",
            order="step_order.desc",
            limit=10,
        )
        for s in steps or []:
            desc = s.get("description")
            if desc in ("AWAITING_CLARIFICATION", "PLANNING"):
                summary = s.get("input_summary")
                if summary:
                    try:
                        data = json.loads(summary)
                        if isinstance(data, dict) and data.get("intent") and "extracted_entities" in data:
                            return data
                    except Exception:
                        continue
    except Exception:
        pass

    return None


async def resume_with_clarification(

    *,

    session_id: uuid.UUID,

    user_answer: str,

    user_id: uuid.UUID,

    organization_id: uuid.UUID,

    auth: Optional[AuthContext] = None,

    structured_answers: Optional[List[Dict[str, str]]] = None,

    questionnaire_client: Optional[Any] = None,

) -> AgentResponse:

    """Resume a session after the user answered a clarification.



    The answer is merged with the ORIGINAL request (not treated as a new

    isolated request): the full Q&A history for this session — including

    the just-answered question — is reloaded from the database and passed

    through ``execute(clarification_history=...)`` so the Planner folds

    every answered value into entity extraction and never re-asks it.



    Authorisation + idempotency:

      * the session must exist AND belong to the caller (organisation + user);

      * an empty/whitespace answer is rejected — the clarification stays

        pending with a targeted error;

      * a non-WAITING session has already been answered (duplicate retry,

        double click, replayed HTTP request) and returns a SAFE idempotent

        response — it never re-enters execute() and can never create a

        second ledger, invoice or journal.

    """

    session = await fetch_one("ai_execution_sessions", filters={"id": str(session_id)})

    _caller_role = auth.role_code if auth else (session.get("role") or "" if session else "")
    if not _session_is_owned(session, organization_id, user_id, role_code=_caller_role):

        # Not found / not yours — the same response for both, so an

        # attacker learns nothing about other organisations' sessions.

        return AgentResponse(

            status=ExecutionStatus.FAILED,

            summary="Session not found.",

        )

    if auth is None:
        role = session.get("role") or "OWNER"
        auth = AuthContext(
            user_id=user_id,
            organization_id=organization_id,
            role_code=str(role),
        )

    answer = str(user_answer or "").strip()

    if not answer:

        # Empty or whitespace answers must not consume the pending

        # question — the user is asked again with a targeted error.

        return AgentResponse(

            status=ExecutionStatus.AWAITING_CLARIFICATION,

            execution_id=session_id,

            question=str(session.get("user_request") or "").splitlines()[0]

            if session.get("user_request") else "An answer is required.",

            required_information=["revenue_ledger_decision"],

            requires_user_input=True,

            summary="An answer is required.",

        )

    if not _session_is_pending(session):

        # Already answered/completed — the answer round already ran (or this

        # request is a duplicate).  Replaying execute() here would re-plan and

        # could create a SECOND mutation.  Return a safe idempotent response.

        log.info(

            "duplicate_resume_rejected",

            session_id=str(session_id),

            endpoint="clarify",

            session_status=str(session.get("status"))[:20],

        )

        return await _idempotent_resume_response(session, endpoint="clarify")



    log.info(

        "ledger_answer_received",

        session_id=str(session_id),

        answer_length=len(answer),

    )

    # Record the user's answer on the pending clarification BEFORE resume —

    # the answer must survive even if the resumed run later fails.

    # Record the user's answer and retrieve history + snapshot in ONE collapsed pass
    snapshot: Optional[Dict[str, Any]] = None
    try:
        from app.database import resolve_and_fetch_clarifications
        _resolved_clar, history, snapshot = await resolve_and_fetch_clarifications(
            session_id=session_id,
            user_response=answer,
        )
    except Exception as _r_err:
        log.warning("agent.resolve_and_fetch_fallback", error=str(_r_err))
        await resolve_clarification(session_id=session_id, user_response=answer)
        history = await get_clarification_history(session_id)
    log.info("clarification_resumed", session_id=str(session_id))

    # ------------------------------------------------------------------
    # Mid-Flow Consultative Query Handling (Pillar 3 / Decision 3)
    # ------------------------------------------------------------------
    try:
        from app.consultative_advisory import is_consultative_query, get_consultative_advice
        from app.living_draft import build_living_draft
        from app.conversational_manager import (
            compose_consultative_response_with_draft,
            format_claude_style_progressive_question,
            expand_standard_schedule_answers,
            extract_conversational_corrections,
        )

        if is_consultative_query(answer):
            _ents = dict((snapshot.get("extracted_entities") if snapshot else {}) or {})
            _missing = list((snapshot.get("missing_fields") if snapshot else []) or [])
            _intent = str((snapshot.get("intent") if snapshot else "") or session.get("user_request") or "")
            _advice = get_consultative_advice(answer, entities=_ents)
            _ld = build_living_draft(
                intent=_intent,
                entities=_ents,
                missing_fields=_missing,
            )
            _ld_dict = _ld.to_dict()
            _prog_q, _prog_chips, _prog_opts = format_claude_style_progressive_question(
                intent=_intent,
                missing_fields=_missing,
                entities=_ents,
            )
            _composed_q = compose_consultative_response_with_draft(
                user_query=answer,
                living_draft=_ld_dict,
                next_question=_prog_q,
                advice=_advice,
            )
            await create_clarification(
                session_id=session_id,
                question=_composed_q,
                required_fields=_missing or ["consultative_resolution"],
                options=_advice.suggested_chips or _prog_chips,
                reason=json.dumps({
                    "intent": _intent,
                    "extracted_entities": _ents,
                    "missing_fields": _missing,
                    "is_consultative": True,
                }),
            )
            await _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION)
            _prog_consult = None
            try:
                from app.conversational_manager import build_intent_progression
                _prog_consult = build_intent_progression(
                    intent=_intent,
                    entities=_ents,
                    missing_fields=_missing,
                    status="clarifying",
                    custom_reasoning=_advice.advisory_markdown if hasattr(_advice, "advisory_markdown") else str(_advice),
                    active_question=_composed_q,
                )
            except Exception:
                pass

            return AgentResponse(
                status=ExecutionStatus.AWAITING_CLARIFICATION,
                execution_id=session_id,
                question=_composed_q,
                summary=_advice.advisory_markdown,
                options=_advice.suggested_chips or _prog_chips,
                question_options=[[{"value": c, "label": c} for c in (_advice.suggested_chips or _prog_chips)]] if (_advice.suggested_chips or _prog_chips) else None,
                required_information=_missing,
                requires_user_input=True,
                living_draft=_ld_dict,
                intent_progression=_prog_consult,
                data={
                    "living_draft": _ld_dict,
                    "advisory": _advice.model_dump(),
                    **({"intent_progression": _prog_consult} if _prog_consult else {}),
                },
            )
    except Exception as _c_err:
        log.warning("agent.consultative_intercept_failed", error=str(_c_err)[:200])

    # ------------------------------------------------------------------
    # Out-of-Order Correction Absorption & Smart Schedule Expansion
    # ------------------------------------------------------------------
    try:
        from app.conversational_manager import (
            expand_standard_schedule_answers,
            extract_conversational_corrections,
        )
        _current_ents = dict((snapshot.get("extracted_entities") if snapshot else {}) or {})
        _corr = extract_conversational_corrections(answer, _current_ents)
        if _corr:
            log.info("agent.correction_absorbed", session_id=str(session_id), corrections=list(_corr.keys()))
            for _ck, _cv in _corr.items():
                history = [*history, {"field": _ck, "question": _ck, "answer": str(_cv)}]
                _current_ents[_ck] = _cv

        _sched = expand_standard_schedule_answers(answer, _current_ents)
        if _sched:
            log.info("agent.standard_schedule_absorbed", session_id=str(session_id), fields=list(_sched.keys()))
            for _sk, _sv in _sched.items():
                history = [*history, {"field": _sk, "question": _sk, "answer": str(_sv)}]
                _current_ents[_sk] = _sv

        if snapshot and (_corr or _sched):
            snapshot["extracted_entities"] = _current_ents
    except Exception as _cor_err:
        log.warning("agent.correction_expansion_failed", error=str(_cor_err)[:200])

    # LLM-PARSED FIELD ROUTING (Issue 2):

    # If the user answered with an unstructured or packed reply (e.g. "150000, 5 years, 0"),

    # invoke the grounded endpoint parser to map reply parts directly to canonical fields.

    try:

        from app.answer_parsing import parse_packed_reply_to_endpoints, parse_line_items_reply_with_llm

        latest_question = ""

        for h in reversed(history or []):

            if h.get("question") and str(h.get("question")) != str(h.get("field")):

                latest_question = h.get("question")

                break

        req_info = None
        for h in reversed(history or []):
            if h.get("required_information"):
                req_info = h.get("required_information")
                break

        is_multi_endpoint = (
            ("," in answer or "\n" in answer or ";" in answer)
            or (req_info and len(req_info) > 1 and " " in answer)
        )
        should_parse_reply = bool(
            latest_question and str(answer or "").strip()
            and (
                is_multi_endpoint
                or (req_info and len(req_info) >= 1)
                or any(sep in answer for sep in (",", "\n", ";", ":", "-", " and "))
            )
        )
        if should_parse_reply:

            parsed_endpoints = await parse_packed_reply_to_endpoints(

                question_text=latest_question,

                user_reply=answer,

                allowed_endpoints=req_info,

                client=questionnaire_client,

            )

            # Multi-item line pricing resolution via LLM
            _existing_li = (snapshot.get('extracted_entities') or {}).get('line_items') if snapshot else None
            if not _existing_li and history:
                for _h in reversed(history):
                    if _h.get('field') == 'line_items' and isinstance(_h.get('answer'), list):
                        _existing_li = _h['answer']
                        break
            _multi_reply_text = str(parsed_endpoints.get('line_items') or parsed_endpoints.get('amount') or answer).strip()
            _existing_has_prices = (
                isinstance(_existing_li, list)
                and len(_existing_li) > 0
                and all(
                    isinstance(_it, dict)
                    and (_it.get('amount') or _it.get('line_total') or _it.get('unit_price'))
                    for _it in _existing_li
                )
            )
            _dep_only_reply = any(
                k in answer.lower()
                for k in ('straight line', 'reducing balance', 'useful life', 'no depreciation', 'expense immediately', 'salvage', 'residual')
            ) and not any(k in _multi_reply_text.lower() for k in (' each', ' total', ' per ', ' chairs', ' tables', ' units', ' pcs'))
            _wants_line_price_parse = (
                ('line_items' in parsed_endpoints or 'amount' in parsed_endpoints)
                or (bool(_existing_li) and not _existing_has_prices and not _dep_only_reply)
                or (not _existing_li and any(_w in _multi_reply_text.lower() for _w in [' each', ' total', ' and ', ' chairs', ' tables', ' units', ' pcs', ' per ']))
            )
            if _wants_line_price_parse:
                _parsed_multi = await parse_line_items_reply_with_llm(
                    user_reply=_multi_reply_text,
                    existing_items=_existing_li,
                    client=questionnaire_client,
                )
                if _parsed_multi and _parsed_multi.get('line_items'):
                    history = [
                        *history,
                        {'field': 'line_items', 'question': 'line_items', 'answer': json.dumps(_parsed_multi['line_items'])},
                        {'field': 'amount', 'question': 'amount', 'answer': str(_parsed_multi.get('total_amount', ''))},
                    ]
            if parsed_endpoints:

                for f_name, f_val in parsed_endpoints.items():

                    history = [

                        *history,

                        {"field": f_name, "question": f_name, "answer": f_val},

                    ]

    except Exception as _ep_err:

        log.warning("agent.endpoint_parsing_failed", error=str(_ep_err)[:160])



    # POSITIONAL FIELD TAGS — a TYPED numbered answer is zipped with the

    # round's own required_information (same order as the rendered lines),

    # so it routes by FIELD exactly like a tap — never by matching the

    # model's wording against keyword patterns.  Appended AFTER the

    # free-text pairs: an explicit field answer wins over a keyword match.

    _positional = _tag_numbered_answers(history)

    if _positional:

        history = [*history, *_positional]



    # FIELD-ROUTED ANSWERS (fixed-format questionnaire): each entry carries

    # the field it answers, so merging never depends on the question's

    # wording (an LLM-authored question can be reworded freely).  They are

    # appended AFTER the free-text pair, so an explicit field answer wins

    # over a keyword match from the same round.

    if structured_answers:
        from app.clarification_schema import ClarificationAnswer as _TypedClarificationAnswer

        for pair in structured_answers[:12]:
            if isinstance(pair, _TypedClarificationAnswer):
                field_name = pair.field_id.strip()
                raw_val = pair.value
                value = str(raw_val).strip() if raw_val is not None else ""
            elif isinstance(pair, dict):
                field_name = str(pair.get("field") or pair.get("field_id") or "").strip()
                raw_val = pair.get("answer") if pair.get("answer") is not None else pair.get("value")
                value = str(raw_val).strip() if raw_val is not None else ""
            else:
                continue

            if not field_name or not value:

                continue

            history = [

                *history,

                {"field": field_name, "field_id": field_name, "question": field_name, "answer": value},

            ]



    # ------------------------------------------------------------------
    # SINGLE-HOP RESOLUTION (Turn 2 Fast-Path: <500ms)
    # ------------------------------------------------------------------
    if not snapshot:
        snapshot = await _get_clarification_snapshot(session_id)
    if snapshot and snapshot.get("intent"):
        from app.date_parser import parse_transaction_date
        import re

        intent = snapshot["intent"]
        merged_entities = dict(snapshot.get("extracted_entities") or {})
        missing_fields = list(snapshot.get("missing_fields") or [])

        # Fold answers from history / structured_answers
        for h in history or []:
            f_name = h.get("field")
            f_ans = h.get("answer")
            if f_name and f_ans not in (None, ""):
                f_key = str(f_name).strip()
                if f_key == "line_items" and isinstance(f_ans, str):
                    try:
                        parsed_li = json.loads(f_ans)
                        if isinstance(parsed_li, list):
                            existing_li = merged_entities.get("line_items")
                            if isinstance(existing_li, list) and len(existing_li) == len(parsed_li):
                                f_ans = [{**ex, **nw} if isinstance(ex, dict) and isinstance(nw, dict) else nw for ex, nw in zip(existing_li, parsed_li)]
                            else:
                                f_ans = parsed_li
                    except Exception:
                        pass
                merged_entities[f_key] = f_ans

        # Multi-field answer extraction & flexible goal diversion for Turn 2+ user response
        _divert_to_reasoning = False
        _divert_reason = None
        _synth_keys: set = set()
        if answer:
            try:
                from app.conversational_manager import synthesize_cumulative_dialogue_intent
                _latest_q = ""
                for _h in reversed(history or []):
                    if _h.get("question") and str(_h.get("question")) != str(_h.get("field")):
                        _latest_q = str(_h.get("question"))
                        break
                _synth_res = await synthesize_cumulative_dialogue_intent(
                    user_request=str(session.get("user_request") or ""),
                    history=history,
                    current_entities=merged_entities,
                    latest_question=_latest_q,
                    user_reply=answer,
                    missing_fields=missing_fields,
                    client=questionnaire_client,
                )
                if _synth_res:
                    _next_act = str(_synth_res.get("next_action") or "PROCEED").upper()
                    if _next_act == "CANCEL":
                        await asyncio.gather(
                            _update_status(session_id, ExecutionStatus.CANCELLED),
                            _log_step(session_id, "CANCELLED", {
                                "source": "clarification_cancel",
                                "reason": _synth_res.get("reasoning") or "User cancelled",
                            }),
                        )
                        return AgentResponse(
                            status=ExecutionStatus.CANCELLED,
                            execution_id=session_id,
                            summary="Cancelled as requested — nothing was recorded on the ledger.",
                            requires_user_input=False,
                        )
                    _res_intent = str(_synth_res.get("resolved_intent") or "").strip()
                    _compatible_compound = (
                        intent in ("create_compound_journal", "split_transaction", "compound_journal")
                        and _res_intent in ("create_compound_journal", "split_transaction", "compound_journal", "")
                    )
                    _same_workflow_divert = (
                        _next_act == "DIVERT"
                        and (not _res_intent or _res_intent == intent)
                        and any(
                            p in str(_synth_res.get("diversion_reason") or _synth_res.get("reasoning") or "").lower()
                            for p in (
                                "all material facts",
                                "all mandatory parameters",
                                "now confirmed",
                                "now resolved",
                                "ready to proceed",
                                "user's latest answer confirms",
                            )
                        )
                    )
                    if (
                        (_next_act == "DIVERT" and not _same_workflow_divert)
                        or (
                            _res_intent
                            and _res_intent != intent
                            and not _compatible_compound
                        )
                    ):
                        _divert_to_reasoning = True
                        _divert_reason = _synth_res.get("diversion_reason") or _synth_res.get("reasoning") or f"Intent diverted from {intent} to {_res_intent or 'full reasoning'}"
                    if _synth_res.get("entities"):
                        _synth_keys = set(_synth_res.get("llm_keys") or [])
                        merged_entities.update(_synth_res["entities"])
            except Exception as _synth_err:
                log.warning("agent.cumulative_synthesis_fallback", error=str(_synth_err)[:200])

            if _divert_to_reasoning:
                await _log_step(session_id, "CLARIFICATION_DIVERTED", {
                    "from_intent": intent,
                    "reason": str(_divert_reason or "")[:300],
                    "answer": answer[:300],
                })
                _orig_req = (session.get("user_request", "") or "").strip()
                _diverted_prompt = f"{_orig_req}\n[User direction update]: {answer}" if _orig_req else answer
                return await execute(
                    user_message=_diverted_prompt,
                    user_id=user_id,
                    organization_id=organization_id,
                    auth=auth,
                    conversation_id=session.get("conversation_id"),
                    clarification_history=history,
                    questionnaire_client=questionnaire_client,
                )

            _ans_strip_low = answer.lower().strip(" .)'\"")
            if (
                answer.strip().upper() in ("OWNER_DRAWING", "EQUITY_DRAWING")
                or any(
                    k in _ans_strip_low
                    for k in (
                        "owner's drawing",
                        "owner drawing",
                        "owner withdrawal",
                        "drawings against owner",
                        "personal use",
                        "personal withdrawal",
                        "for myself",
                    )
                )
            ):
                merged_entities["transaction_nature"] = "OWNER_DRAWING"
                merged_entities["intent"] = "create_compound_journal"
                intent = "create_compound_journal"
                missing_fields = [
                    f for f in missing_fields
                    if f not in ("transaction_purpose", "settlement_position", "account_type", "transaction_nature", "resolution")
                ]
            elif any(k in _ans_strip_low for k in ("not an asset", "scrap sale is income", "other income")):
                merged_entities["transaction_nature"] = "OTHER_INCOME"
                _m_inc = re.match(
                    r"^(?:yes,?\s*)?(?:use|pick|post(?:\s+it)?\s+to)?\s*(?:the\s+)?(?:existing\s+)?(\d{4}(?:-\d{3,4})?)\s*[-–:]\s*([A-Za-z0-9 &/()-]+?)(?:\s+(?:since|because|as)\b|[.,;]|$)",
                    answer.strip(),
                    re.IGNORECASE,
                )
                if _m_inc:
                    merged_entities["account_code"] = _m_inc.group(1).strip()
                    merged_entities["account_name"] = _m_inc.group(2).strip()
                merged_entities["intent"] = "create_compound_journal"
                missing_fields = [
                    f for f in missing_fields
                    if f not in ("useful_life_years", "depreciation_method", "salvage_value", "account_type", "transaction_nature", "resolution")
                ]

            parts = [p.strip() for p in re.split(r"[,;\n]+", answer) if p.strip()]
            for part in parts:
                if merged_entities.get("transaction_nature") in ("OWNER_DRAWING", "OTHER_INCOME") and part.strip().upper() in ("OWNER_DRAWING", "EQUITY_DRAWING"):
                    continue
                if intent == "record_loan":
                    _lp_low = part.lower().strip(" .)'\"")
                    if "borrow" in _lp_low:
                        merged_entities["loan_direction"] = "BORROWED"
                        continue
                    if any(k in _lp_low for k in ("lend", "lent", "given", "give")):
                        merged_entities["loan_direction"] = "GIVEN"
                        continue
                    _ld_p = parse_transaction_date(part)
                    if _ld_p.ok:
                        merged_entities["first_payment_date"] = _ld_p.iso_date
                        continue
                    _m_ten = re.fullmatch(r"(\d{1,3})(?:\s*months?)?", _lp_low)
                    if _m_ten and 1 <= int(_m_ten.group(1)) <= 600:
                        merged_entities["tenure_months"] = int(_m_ten.group(1))
                        continue
                    _fq_p = _lp_low.replace("-", "_").replace(" ", "_")
                    if _fq_p.startswith("year"):
                        _fq_p = "annually"
                    _hit_freq = False
                    for _canon in ("monthly", "quarterly", "semi_annual", "annually", "custom"):
                        if _fq_p.startswith(_canon):
                            merged_entities["frequency"] = _canon.upper()
                            _hit_freq = True
                            break
                    if _hit_freq:
                        continue

                m_life = re.search(r"(\d+)[-\s]*(?:years?|yrs?|yr)(?:\s*useful\s*life)?|\buseful\s*life\s*(?:of|:)?\s*(\d+)", part, re.IGNORECASE)
                if m_life:
                    val = int(m_life.group(1) or m_life.group(2))
                    merged_entities["useful_life_years"] = val
                    merged_entities["useful_life"] = val

                m_party = re.search(r"\b(?:to|vendor|supplier|payee)\s+([A-Za-z0-9\s&.-]+)", part, re.IGNORECASE)
                if m_party and "supplier_name" not in _synth_keys:
                    raw_p = m_party.group(1).strip()
                    raw_p = re.split(r"\b(?:via|using|through|with|for|bank)\b", raw_p, flags=re.IGNORECASE)[0].strip()
                    if raw_p:
                        merged_entities["supplier_name"] = raw_p
                        merged_entities["vendor_name"] = raw_p

                date_res = parse_transaction_date(part)
                if date_res.ok and "transaction_date" not in _synth_keys:
                    merged_entities["transaction_date"] = date_res.iso_date
                    merged_entities["expense_date"] = date_res.iso_date
                merged_entities["_raw_payment_answer"] = answer
                if any(k in part.upper() for k in ("CASH", "BANK", "TRANSFER", "CREDIT", "CARD", "CHEQUE", "CHECK", "OPEN", "UNPAID", "LATER")) and "payment_method" not in _synth_keys:
                    ans_up = part.upper()
                    if "CHEQUE" in ans_up or "CHECK" in ans_up:
                        pm = "CHEQUE"
                    elif "CARD" in ans_up:
                        pm = "CARD"
                    elif "CASH" in ans_up:
                        pm = "CASH"
                    elif "BANK" in ans_up or "TRANSFER" in ans_up or "ONLINE" in ans_up:
                        pm = "BANK_TRANSFER"
                    elif any(k in ans_up for k in ("CREDIT", "LATER", "PAYABLE", "OPEN", "UNPAID")):
                        pm = "CREDIT"
                    else:
                        pm = "CASH"
                    merged_entities["payment_method"] = pm
                    merged_entities["payment_type"] = pm
                    for b_keyword in ("MEEZAN", "HBL", "MCB", "UBL", "ALFALAH", "ALLIED", "STANDARD CHARTERED", "ASKARI", "FAYSAL", "SONERI", "BANK ISLAMI"):
                        if b_keyword in ans_up:
                            merged_entities["bank_name"] = b_keyword.title()
                            break
                elif (
                    any(k in part.upper() for k in ("FIXED_ASSET", "FIXED ASSET", "INVENTORY", "OPERATING_EXPENSE", "CONSUMABLE"))
                    and "NOT AN ASSET" not in part.upper()
                    and "NOT A FIXED ASSET" not in part.upper()
                    and intent != "create_compound_journal"
                    and "transaction_nature" not in _synth_keys
                ):
                    ans_up = part.upper()
                    if "FIXED" in ans_up:
                        merged_entities["transaction_nature"] = "FIXED_ASSET"
                    elif "INVENTORY" in ans_up or "RESALE" in ans_up:
                        merged_entities["transaction_nature"] = "INVENTORY"
                    elif "CONSUMABLE" in ans_up or "OPERATING" in ans_up:
                        merged_entities["transaction_nature"] = "OPERATING_EXPENSE"
                elif (
                    any(k in part.upper() for k in ("EXPENSE", "ASSET", "LIABILITY", "REVENUE", "EQUITY"))
                    and "NOT AN ASSET" not in part.upper()
                    and "NOT A FIXED ASSET" not in part.upper()
                    and intent != "create_compound_journal"
                ):
                    ans_up = part.upper()
                    for c_type in ("EXPENSE", "ASSET", "LIABILITY", "REVENUE", "EQUITY"):
                        if c_type in ans_up:
                            merged_entities["account_type"] = c_type
                            break
                    else:
                        merged_entities["account_type"] = ans_up
                elif any(k in part.lower() for k in ("exemption certificate", "certificate provided", "exempt", "has certificate", "certificate available", "valid certificate", "zero tax", "no tax", "no wht", "no deduction", "deduct", "withhold", "tax deduction", "no certificate", "without certificate", "no exemption", "not exempt")) or re.search(r"\b\d+(?:\.\d+)?\s*(?:%|percent)\b", part.lower()) or (part.strip().lower() in ("1", "2", "3", "4", "a", "b", "c", "d", "(a)", "(b)", "(c)", "(d)", "(1)", "(2)", "(3)", "(4)") and "wht_certificate" in missing_fields):
                    from app.services.tax_service import (
                        parse_wht_answer_fallback as _parse_wht_fb,
                        resolve_wht_rate_with_db_and_schedule as _resolve_wht_chain,
                    )
                    _ctx_wht = f"{merged_entities.get('item_description') or ''} {merged_entities.get('description') or ''} {merged_entities.get('notes') or ''}"
                    _parsed_wht = _parse_wht_fb(
                        part,
                        context_text=_ctx_wht,
                        supplier_name=str(merged_entities.get("supplier_name") or ""),
                        payment_category=merged_entities.get("payment_category"),
                        payee_type=merged_entities.get("payee_type"),
                        allow_numeric_choice=("wht_certificate" in missing_fields),
                    )
                    if _parsed_wht:
                        merged_entities.update(_parsed_wht)
                        if not _parsed_wht.get("wht_exempt") and not re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)", part.lower()):
                            _tier = await _resolve_wht_chain(
                                organization_id,
                                payment_category=merged_entities.get("payment_category"),
                                payee_type=merged_entities.get("payee_type"),
                                context_text=f"{part} {_ctx_wht}",
                                supplier_name=str(merged_entities.get("supplier_name") or ""),
                            )
                            merged_entities["wht_rate_percent"] = _tier["rate_percent"]
                            merged_entities["wht_rate_source"] = _tier["source"]
                            merged_entities["wht_rate_label"] = _tier["label"]
                            merged_entities["wht_category"] = _tier["category_code"]
                elif any(k in part.upper() for k in ("REGISTERED_ACTIVE", "REGISTERED ACTIVE", "ACTIVE ON ATL", "ACTIVE", "ATL", "REGISTERED_INACTIVE", "INACTIVE", "SUSPENDED", "UNREGISTERED", "NON-REGISTERED")) or (part.strip().lower() in ("a", "b", "c", "1", "2", "3", "(a)", "(b)", "(c)") and "sales_tax_status" in missing_fields):
                    ans_up = part.upper()
                    ans_clean = part.strip().lower()
                    if any(k in ans_up for k in ("REGISTERED_ACTIVE", "REGISTERED ACTIVE", "ACTIVE")) or ans_clean in ("a", "1", "(a)", "(1)"):
                        st_status = "REGISTERED_ACTIVE"
                    elif any(k in ans_up for k in ("REGISTERED_INACTIVE", "INACTIVE", "SUSPENDED", "NON_ACTIVE")) or ans_clean in ("b", "2", "(b)", "(2)"):
                        st_status = "REGISTERED_INACTIVE"
                    else:
                        st_status = "UNREGISTERED"
                    merged_entities["sales_tax_status"] = st_status
                elif "strn" in missing_fields or re.search(r"\b\d{2}[-\s]?\d{2}[-\s]?\d{4}[-\s]?\d{3}[-\s]?\d{2}\b", part):
                    strn_val = part.strip()
                    if strn_val.upper() not in ("NONE", "N/A", "NO", "UNREGISTERED"):
                        merged_entities["strn"] = strn_val
                    else:
                        merged_entities["strn"] = None
                else:
                    m_num = re.search(r"^\s*(?:(?:rs|pkr|usd|\$)\.?\s*)?(\d+(?:,\d+)*(?:\.\d+)?)\s*$", part, re.IGNORECASE)
                    if m_num and any(f in missing_fields for f in ("basic_salary", "salary", "amount", "subtotal", "total", "sales_price", "unit_price")):
                        clean_n = float(m_num.group(1).replace(",", ""))
                        if "basic_salary" in missing_fields:
                            merged_entities["basic_salary"] = clean_n
                        elif "salary" in missing_fields:
                            merged_entities["salary"] = clean_n
                        elif "sales_price" in missing_fields:
                            merged_entities["sales_price"] = clean_n
                        elif "unit_price" in missing_fields:
                            merged_entities["unit_price"] = clean_n
                        elif "amount" in missing_fields:
                            merged_entities["amount"] = clean_n
                        elif "subtotal" in missing_fields:
                            merged_entities["subtotal"] = clean_n
                        elif "total" in missing_fields:
                            merged_entities["total"] = clean_n
                    else:
                        unfulfilled = [f for f in missing_fields if merged_entities.get(f) in (None, "", []) and f not in ("transaction_date", "expense_date", "date_of_joining", "payment_type", "payment_method", "account_type")]
                        if unfulfilled:
                            merged_entities[unfulfilled[0]] = part.strip()
                        elif len(missing_fields) == 1:
                            merged_entities[missing_fields[0]] = part.strip()

        # Fallback / sync date_of_joining if missing
        if not merged_entities.get("date_of_joining"):
            _d = (
                merged_entities.get("transaction_date")
                or merged_entities.get("date")
                or (snapshot.get("extracted_entities") or {}).get("date_of_joining")
                or (snapshot.get("extracted_entities") or {}).get("transaction_date")
                or (snapshot.get("extracted_entities") or {}).get("date")
            )
            if _d:
                merged_entities["date_of_joining"] = str(_d).strip()

        if intent in ("record_expense", "expense", "create_expense"):
            desc_known = merged_entities.get("description") or merged_entities.get("item_description") or merged_entities.get("transaction_purpose")
            if not desc_known and session.get("user_request"):
                req = session["user_request"]
                m = re.search(r"\b(?:for|on)\s+([a-zA-Z0-9\s&/-]+)", req, re.IGNORECASE)
                if m:
                    desc_known = m.group(1).strip()
            if desc_known:
                merged_entities.setdefault("transaction_purpose", desc_known)
                merged_entities.setdefault("item_description", desc_known)
                merged_entities.setdefault("description", desc_known)

        # Strip stale FIXED_ASSET fields that must never leak into supplier payments.
        if intent in ("record_payment", "record_supplier_payment"):
            for _stale_fa in ("useful_life_years", "useful_life", "depreciation_method", "salvage_value"):
                merged_entities.pop(_stale_fa, None)
            if str(merged_entities.get("transaction_nature") or "").upper() == "FIXED_ASSET":
                merged_entities.pop("transaction_nature", None)

        # Sync payment_method <-> payment_type alias and check remaining missing fields
        if merged_entities.get("payment_method") and not merged_entities.get("payment_type"):
            merged_entities["payment_type"] = merged_entities["payment_method"]
        elif merged_entities.get("payment_type") and not merged_entities.get("payment_method"):
            merged_entities["payment_method"] = merged_entities["payment_type"]
        still_missing = [f for f in missing_fields if merged_entities.get(f) in (None, "", [])]
        if (
            merged_entities.get("wht_status")
            or merged_entities.get("wht_decision")
            or merged_entities.get("wht_exempt") is not None
            or merged_entities.get("wht_rate_percent") is not None
        ):
            still_missing = [f for f in still_missing if f != "wht_certificate"]

        # Deterministic missing-dependency check: BANK payment with 0 bank_accounts configured.
        if not still_missing:
            _sh_bank_resp = await _maybe_missing_bank_account_clarification(
                organization_id=organization_id,
                session_id=session_id,
                intent=intent,
                entities=merged_entities,
                log_step_fn=_log_step,
            )
            if _sh_bank_resp is not None:
                return _sh_bank_resp

        if still_missing:
            from app.conversational_manager import (
                pick_next_leverage_field,
                author_single_focused_question,
            )
            from app.living_draft import build_living_draft

            _ld = build_living_draft(
                intent=intent,
                entities=merged_entities,
                missing_fields=still_missing,
            )
            _ld_dict = _ld.to_dict()

            next_field = pick_next_leverage_field(still_missing) or still_missing[0]
            prog_q = author_single_focused_question(
                field_to_ask=next_field,
                entities=merged_entities,
                intent=intent,
                missing_fields=still_missing,
            )

            import app.database as _clar_db
            await asyncio.gather(
                _clar_db.create_clarification(
                    session_id=session_id,
                    question=prog_q.question_text,
                    required_fields=[next_field],
                    options=prog_q.chips,
                    reason=json.dumps({
                        "intent": intent,
                        "extracted_entities": merged_entities,
                        "missing_fields": still_missing,
                    }),
                ),
                _update_status(session_id, ExecutionStatus.AWAITING_CLARIFICATION),
            )
            _prog_clar = None
            try:
                from app.conversational_manager import build_intent_progression
                _prog_clar = build_intent_progression(
                    intent=intent,
                    entities=merged_entities,
                    missing_fields=still_missing,
                    status="clarifying",
                    active_question=prog_q.question_text,
                )
            except Exception:
                pass

            return AgentResponse(
                status=ExecutionStatus.AWAITING_CLARIFICATION,
                execution_id=session_id,
                summary=prog_q.question_text,
                question=prog_q.question_text,
                options=prog_q.chips,
                question_options=[[{"value": c, "label": c} for c in prog_q.chips]] if prog_q.chips else None,
                required_information=[next_field],
                requires_user_input=True,
                living_draft=_ld_dict,
                intent_progression=_prog_clar,
                data={
                    "living_draft": _ld_dict,
                    **({"intent_progression": _prog_clar} if _prog_clar else {}),
                },
            )

        if not still_missing:

            single_hop_call: Optional[ToolCall] = None

            if intent == "create_account":
                acct_name = merged_entities.get("account_name") or merged_entities.get("name")
                acct_type = str(merged_entities.get("account_type") or "EXPENSE").strip().upper()
                if acct_name and acct_type:
                    args: Dict[str, Any] = {
                        "name": str(acct_name).strip(),
                        "account_type": acct_type,
                    }
                    if merged_entities.get("code") or merged_entities.get("account_code"):
                        args["code"] = str(merged_entities.get("code") or merged_entities.get("account_code")).strip()
                    if merged_entities.get("parent_account_name"):
                        args["parent_account_name"] = str(merged_entities.get("parent_account_name")).strip()
                    single_hop_call = ToolCall(tool_name="create_account", arguments=args)

            elif intent == "create_customer":
                cust_name = merged_entities.get("customer_name") or merged_entities.get("name")
                if cust_name:
                    args = {"name": str(cust_name).strip()}
                    for f in ("email", "phone", "tax_number", "strn", "sales_tax_status", "notes"):
                        if merged_entities.get(f):
                            args[f] = merged_entities[f]
                    single_hop_call = ToolCall(tool_name="create_customer", arguments=args)

            elif intent == "create_supplier":
                supp_name = merged_entities.get("supplier_name") or merged_entities.get("name")
                if supp_name:
                    args = {"name": str(supp_name).strip()}
                    for f in ("email", "phone", "tax_number", "strn", "sales_tax_status", "notes"):
                        if merged_entities.get(f):
                            args[f] = merged_entities[f]
                    single_hop_call = ToolCall(tool_name="create_supplier", arguments=args)

            elif intent == "create_product":
                p_name = merged_entities.get("product_name") or merged_entities.get("name")
                price = merged_entities.get("sales_price") or merged_entities.get("unit_price")
                if p_name:
                    single_hop_call = ToolCall(tool_name="create_product", arguments={
                        "name": str(p_name).strip(),
                        "unit_price": float(price) if price is not None else 0.0,
                    })

            elif intent == "create_service":
                s_name = merged_entities.get("service_name") or merged_entities.get("name")
                rate = merged_entities.get("standard_rate")
                if s_name:
                    single_hop_call = ToolCall(tool_name="create_service", arguments={
                        "name": str(s_name).strip(),
                        "standard_rate": float(rate) if rate is not None else 0.0,
                    })

            elif intent == "create_bank_account":
                b_acct = merged_entities.get("account_name")
                b_name = merged_entities.get("bank_name") or ""
                if b_acct:
                    single_hop_call = ToolCall(tool_name="create_bank_account", arguments={
                        "account_name": str(b_acct).strip(),
                        "bank_name": str(b_name).strip(),
                    })

            elif intent == "create_employee":
                e_name = (
                    merged_entities.get("employee_name")
                    or merged_entities.get("name")
                    or merged_entities.get("full_name")
                )
                dt = (
                    merged_entities.get("date_of_joining")
                    or merged_entities.get("joining_date")
                    or merged_entities.get("transaction_date")
                    or merged_entities.get("date")
                    or date.today().isoformat()
                )
                sal = (
                    merged_entities.get("basic_salary")
                    or merged_entities.get("salary")
                    or merged_entities.get("amount")
                )
                if not merged_entities.get("designation"):
                    req = (session or {}).get("user_request") or ""
                    m_desig = re.search(
                        r"\b(?:as|role|position|designation|title)\s+([a-zA-Z0-9\s&/-]+?)(?:\s+(?:from|on|at|with|salary|for)|\s*$|[.,;])",
                        req,
                        re.IGNORECASE,
                    )
                    if m_desig:
                        merged_entities["designation"] = m_desig.group(1).strip()

                if e_name:
                    emp_args: Dict[str, Any] = {
                        "full_name": str(e_name).strip(),
                        "date_of_joining": str(dt).strip(),
                    }
                    if sal is not None:
                        try:
                            clean_sal = str(sal).replace(",", "").strip()
                            clean_sal = re.sub(r"[^0-9.]", "", clean_sal)
                            emp_args["basic_salary"] = float(clean_sal) if clean_sal else float(sal)
                        except (ValueError, TypeError):
                            emp_args["basic_salary"] = sal
                    if merged_entities.get("designation"):
                        emp_args["designation"] = str(merged_entities["designation"]).strip()
                    if merged_entities.get("department"):
                        emp_args["department"] = str(merged_entities["department"]).strip()
                    if merged_entities.get("email"):
                        emp_args["email"] = str(merged_entities["email"]).strip()
                    if merged_entities.get("phone") or merged_entities.get("phone_number"):
                        emp_args["phone"] = str(merged_entities.get("phone") or merged_entities.get("phone_number")).strip()
                    single_hop_call = ToolCall(tool_name="create_employee", arguments=emp_args)

            elif intent == "create_project":
                proj_name = merged_entities.get("project_name") or merged_entities.get("name")
                if proj_name:
                    single_hop_call = ToolCall(tool_name="create_project", arguments={
                        "name": str(proj_name).strip(),
                    })

            elif intent in ("supplier_balance", "generate_supplier_ledger"):
                party = merged_entities.get("supplier_name") or merged_entities.get("name")
                if party:
                    single_hop_call = ToolCall(tool_name="get_supplier_ledger", arguments={"supplier_name": str(party)})

            elif intent in ("customer_balance", "generate_customer_ledger"):
                party = merged_entities.get("customer_name") or merged_entities.get("name")
                if party:
                    single_hop_call = ToolCall(tool_name="get_customer_ledger", arguments={"customer_name": str(party)})

            # ------------------------------------------------------------------
            # REQUIREMENT 3: Financial Journals (create_expense / cash_sale / receipt / payment)
            # ------------------------------------------------------------------
            elif (
                intent in ("record_expense", "expense", "create_expense")
                and merged_entities.get("intent") != "create_compound_journal"
                and merged_entities.get("transaction_nature") not in ("OWNER_DRAWING", "EQUITY_DRAWING", "OTHER_INCOME")
            ):
                amt = float(merged_entities.get("amount") or merged_entities.get("subtotal") or 0.0)
                desc = (
                    merged_entities.get("description")
                    or merged_entities.get("item_description")
                    or merged_entities.get("transaction_purpose")
                    or session.get("user_request")
                    or "Expense"
                )
                pm = str(merged_entities.get("payment_method") or merged_entities.get("payment_type") or "CASH").upper()
                dt = (
                    merged_entities.get("transaction_date")
                    or merged_entities.get("expense_date")
                    or date.today().isoformat()
                )
                args = {
                    "description": str(desc).strip(),
                    "subtotal": amt,
                    "total": amt,
                    "payment_mode": pm,
                    "expense_date": dt,
                }
                if merged_entities.get("supplier_name") or merged_entities.get("payee_name"):
                    args["payee_name"] = str(merged_entities.get("supplier_name") or merged_entities.get("payee_name")).strip()
                if merged_entities.get("account_id"):
                    args["account_id"] = merged_entities["account_id"]
                elif snapshot.get("account_hint"):
                    args["account_id"] = snapshot["account_hint"]
                single_hop_call = ToolCall(tool_name="create_expense", arguments=args)

            elif intent in ("record_cash_sale", "cash_sale"):
                amt = float(merged_entities.get("amount") or merged_entities.get("total") or 0.0)
                dt = merged_entities.get("transaction_date") or date.today().isoformat()
                item_desc = str(
                    merged_entities.get("item_description")
                    or merged_entities.get("description")
                    or "Cash sale"
                ).strip()
                cs_args: Dict[str, Any] = {
                    "amount": amt,
                    "transaction_date": dt,
                    "description": str(merged_entities.get("description") or item_desc).strip(),
                }
                if merged_entities.get("item_description"):
                    cs_args["item_description"] = str(merged_entities["item_description"]).strip()
                if merged_entities.get("quantity"):
                    cs_args["quantity"] = float(merged_entities["quantity"])
                if isinstance(merged_entities.get("line_items"), list) and merged_entities["line_items"]:
                    cs_args["items"] = merged_entities["line_items"]
                if merged_entities.get("customer_name") or merged_entities.get("name"):
                    cs_args["customer_name"] = str(merged_entities.get("customer_name") or merged_entities.get("name")).strip()
                for _tk in ("tax_amount", "tax_rate_percent", "tax_pricing_mode", "revenue_account_id"):
                    if merged_entities.get(_tk) is not None:
                        cs_args[_tk] = merged_entities[_tk]
                single_hop_call = ToolCall(tool_name="record_cash_sale", arguments=cs_args)

            elif intent in ("create_invoice", "record_sale", "invoice", "sale"):
                amt = float(merged_entities.get("amount") or merged_entities.get("total") or 0.0)
                party = merged_entities.get("customer_name") or merged_entities.get("name")
                dt = merged_entities.get("transaction_date") or merged_entities.get("invoice_date") or date.today().isoformat()
                desc = merged_entities.get("item_description") or merged_entities.get("description") or "Sales"
                raw_q = merged_entities.get("quantity")
                try:
                    qty = float(raw_q) if raw_q is not None and float(raw_q) > 0 else 1.0
                except (TypeError, ValueError):
                    qty = 1.0
                if party and amt > 0:
                    inv_items = (
                        merged_entities["line_items"]
                        if isinstance(merged_entities.get("line_items"), list) and merged_entities["line_items"]
                        else [{
                            "description": str(desc).strip(),
                            "quantity": qty,
                            "unit_price": round(amt / qty, 2),
                            "total": amt,
                        }]
                    )
                    inv_args: Dict[str, Any] = {
                        "customer_name": str(party).strip(),
                        "total": amt,
                        "subtotal": amt,
                        "invoice_date": dt,
                        "description": str(desc).strip(),
                        "items": inv_items,
                    }
                    for _tk in ("tax_amount", "tax_rate_percent", "tax_pricing_mode", "revenue_account_id"):
                        if merged_entities.get(_tk) is not None:
                            inv_args[_tk] = merged_entities[_tk]
                    single_hop_call = ToolCall(tool_name="create_invoice", arguments=inv_args)

            elif intent in ("record_customer_receipt", "record_receipt", "receipt"):
                amt = float(merged_entities.get("amount") or 0.0)
                party = merged_entities.get("customer_name") or merged_entities.get("name")
                dt = merged_entities.get("transaction_date") or date.today().isoformat()
                pm = str(merged_entities.get("payment_method") or merged_entities.get("payment_type") or "CASH").upper()
                if party and amt > 0:
                    _rcpt_args = {
                        "customer_name": str(party).strip(),
                        "amount": amt,
                        "receipt_date": dt,
                        "payment_mode": pm,
                    }
                    if merged_entities.get("invoice_id"):
                        _rcpt_args["invoice_id"] = str(merged_entities["invoice_id"])
                    if merged_entities.get("invoice_number"):
                        _rcpt_args["invoice_number"] = str(merged_entities["invoice_number"])
                    if merged_entities.get("bank_name"):
                        _rcpt_args["bank_name"] = str(merged_entities["bank_name"])
                    if merged_entities.get("bank_account_id"):
                        _rcpt_args["bank_account_id"] = str(merged_entities["bank_account_id"])
                    single_hop_call = ToolCall(tool_name="record_customer_receipt", arguments=_rcpt_args)

            elif intent in ("record_supplier_payment", "record_payment", "payment"):
                amt = float(merged_entities.get("amount") or 0.0)
                party = merged_entities.get("supplier_name") or merged_entities.get("name")
                dt = merged_entities.get("transaction_date") or date.today().isoformat()
                pm = str(merged_entities.get("payment_method") or merged_entities.get("payment_type") or "CASH").upper()
                if (party or merged_entities.get("bill_number") or merged_entities.get("bill_id")) and (amt > 0 or merged_entities.get("bill_number") or merged_entities.get("bill_id")):
                    _pmt_args = {
                        "payment_date": dt,
                        "payment_mode": pm,
                    }
                    if party:
                        _pmt_args["supplier_name"] = str(party).strip()
                    if amt > 0:
                        _pmt_args["amount"] = amt
                    if merged_entities.get("bill_id"):
                        _pmt_args["bill_id"] = str(merged_entities["bill_id"])
                    if merged_entities.get("bill_number"):
                        _pmt_args["bill_number"] = str(merged_entities["bill_number"])
                    if merged_entities.get("bank_name"):
                        _pmt_args["bank_name"] = str(merged_entities["bank_name"])
                    if merged_entities.get("bank_account_id"):
                        _pmt_args["bank_account_id"] = str(merged_entities["bank_account_id"])
                    if merged_entities.get("wht_rate_percent") is not None:
                        _pmt_args["wht_rate_percent"] = float(merged_entities["wht_rate_percent"])
                    if merged_entities.get("wht_amount") is not None:
                        _pmt_args["wht_amount"] = float(merged_entities["wht_amount"])
                    single_hop_call = ToolCall(tool_name="record_supplier_payment", arguments=_pmt_args)

            elif (
                merged_entities.get("intent") == "create_compound_journal"
                or merged_entities.get("transaction_nature") in ("OWNER_DRAWING", "EQUITY_DRAWING", "OTHER_INCOME")
                or intent in ("create_compound_journal", "split_transaction", "compound_journal")
                or (isinstance(merged_entities.get("line_items"), list) and len(merged_entities["line_items"]) > 1)
            ):
                from app.multi_item_disaggregator import (
                    build_compound_journal_from_entities,
                    resolve_compound_lines_to_org_coa,
                    sanitize_compound_journal_tool_args,
                )
                if isinstance(merged_entities.get("line_items"), list):
                    merged_entities["line_items"] = await resolve_compound_lines_to_org_coa(
                        organization_id, merged_entities["line_items"]
                    )
                comp_dict = build_compound_journal_from_entities(merged_entities)
                if comp_dict.get("lines"):
                    comp_dict["lines"] = await resolve_compound_lines_to_org_coa(
                        organization_id, comp_dict["lines"]
                    )
                if not str(comp_dict.get("description") or "").strip():
                    comp_dict["description"] = str(
                        comp_dict.get("narration")
                        or merged_entities.get("description")
                        or merged_entities.get("item_description")
                        or user_message
                        or "Compound journal entry"
                    ).strip()[:200]
                single_hop_call = ToolCall(
                    tool_name="create_compound_journal",
                    arguments=sanitize_compound_journal_tool_args(comp_dict),
                )

            elif (intent in ("register_fixed_asset", "fixed_asset", "capitalize_asset", "record_asset", "purchase_fixed_asset") or merged_entities.get("transaction_nature") == "FIXED_ASSET") and not (isinstance(merged_entities.get("line_items"), list) and len(merged_entities["line_items"]) > 1):
                intent = "register_fixed_asset"
                name = (
                    merged_entities.get("asset_name")
                    or merged_entities.get("item_description")
                    or merged_entities.get("description")
                    or merged_entities.get("name")
                    or (session.get("user_request") if session else None)
                    or "Fixed Asset"
                )
                cost = float(
                    merged_entities.get("purchase_cost")
                    or merged_entities.get("cost")
                    or merged_entities.get("amount")
                    or merged_entities.get("subtotal")
                    or merged_entities.get("total")
                    or 0.0
                )
                pm = str(merged_entities.get("payment_method") or merged_entities.get("payment_type") or "BANK").upper()
                dt = (
                    merged_entities.get("transaction_date")
                    or merged_entities.get("date")
                    or date.today().isoformat()
                )
                supp = merged_entities.get("supplier_name") or merged_entities.get("vendor_name") or merged_entities.get("payee_name")
                life_raw = merged_entities.get("useful_life_years") or merged_entities.get("useful_life") or 3
                try:
                    life = int(float(str(life_raw).split()[0]))
                except (ValueError, TypeError):
                    life = 3

                fa_args: Dict[str, Any] = {
                    "name": str(name).strip(),
                    "purchase_cost": cost,
                    "payment_method": pm,
                    "transaction_date": dt,
                    "useful_life_years": life,
                    "depreciation_method": str(merged_entities.get("depreciation_method") or "STRAIGHT_LINE").upper(),
                    "salvage_value": float(merged_entities.get("salvage_value") or 0.0),
                }
                if supp:
                    fa_args["supplier_name"] = str(supp).strip()
                if merged_entities.get("bank_name"):
                    fa_args["bank_name"] = str(merged_entities["bank_name"]).strip()
                single_hop_call = ToolCall(tool_name="register_fixed_asset", arguments=fa_args)

            elif intent == "record_loan":
                single_hop_call = _loan_tool_call_from_entities(merged_entities)

            elif intent == "record_asset_depreciation":
                _dep_asset = str(merged_entities.get("asset_name") or merged_entities.get("item_description") or "").strip()
                if _dep_asset:
                    _dep_a: Dict[str, Any] = {
                        "asset_name": _dep_asset,
                        "transaction_date": str(merged_entities.get("transaction_date") or date.today().isoformat())[:10],
                    }
                    if merged_entities.get("depreciation_amount") or merged_entities.get("amount"):
                        try:
                            _dv = float(merged_entities.get("depreciation_amount") or merged_entities.get("amount"))
                            if _dv > 0:
                                _dep_a["depreciation_amount"] = _dv
                        except (TypeError, ValueError):
                            pass
                    single_hop_call = ToolCall(tool_name="record_asset_depreciation", arguments=_dep_a)

            elif intent == "dispose_fixed_asset":
                _disp_asset = str(merged_entities.get("asset_name") or merged_entities.get("item_description") or "").strip()
                if _disp_asset:
                    _disp_amt = float(merged_entities.get("disposal_amount") or merged_entities.get("proceeds_amount") or merged_entities.get("amount") or 0.0)
                    _disp_type = str(merged_entities.get("disposal_type") or ("SALE" if _disp_amt > 0 else "DISPOSAL")).upper()
                    single_hop_call = ToolCall(tool_name="dispose_fixed_asset", arguments={
                        "asset_name": _disp_asset,
                        "transaction_date": str(merged_entities.get("transaction_date") or date.today().isoformat())[:10],
                        "disposal_type": _disp_type,
                        "disposal_amount": _disp_amt,
                    })

            elif intent in ("reverse_journal", "reversal") or merged_entities.get("is_reversal"):
                entry_id = merged_entities.get("entry_id") or merged_entities.get("journal_entry_id")
                if not entry_id and merged_entities.get("journal_number"):
                    _j = await fetch_one("journal_entries", filters={"organization_id": str(organization_id), "journal_number": str(merged_entities["journal_number"])})
                    if _j:
                        entry_id = _j["id"]
                if not entry_id:
                    _j_recent = await fetch_many("journal_entries", filters={"organization_id": str(organization_id)}, order="created_at.desc", limit=1)
                    if _j_recent:
                        entry_id = _j_recent[0]["id"]
                        merged_entities["journal_number"] = _j_recent[0].get("journal_number")
                if entry_id:
                    single_hop_call = ToolCall(tool_name="reverse_journal", arguments={
                        "entry_id": str(entry_id),
                        "reason": str(merged_entities.get("reason") or "User requested reversal"),
                    })

            elif intent in ("update_document_status", "update_purchase_order_status"):
                _doc_ref = (
                    merged_entities.get("document_reference")
                    or merged_entities.get("po_number")
                    or merged_entities.get("bill_number")
                    or merged_entities.get("invoice_number")
                )
                _ref_nums = list(merged_entities.get("reference_numbers") or [])
                _doc_type = str(merged_entities.get("document_type") or "purchase_order")
                _tgt_status = str(merged_entities.get("target_status") or "").strip().upper()
                _pm_val = str(
                    merged_entities.get("payment_method")
                    or merged_entities.get("payment_type")
                    or merged_entities.get("payment_channel")
                    or ""
                ).strip()
                if (_doc_ref or _ref_nums) and _tgt_status:
                    _status_args: Dict[str, Any] = {
                        "document_type": _doc_type,
                        "target_status": _tgt_status,
                        "reference_numbers": _ref_nums,
                        "document_reference": str(_doc_ref) if _doc_ref else None,
                    }
                    if _pm_val:
                        _status_args["payment_method"] = _pm_val
                    if merged_entities.get("bank_name"):
                        _status_args["bank_name"] = str(merged_entities["bank_name"]).strip()
                    if merged_entities.get("wht_rate_percent") is not None:
                        try:
                            _status_args["wht_rate_percent"] = float(merged_entities["wht_rate_percent"])
                        except (TypeError, ValueError):
                            pass
                    if merged_entities.get("payment_date"):
                        _status_args["payment_date"] = str(merged_entities["payment_date"])
                    if merged_entities.get("payment_reference"):
                        _status_args["payment_reference"] = str(merged_entities["payment_reference"])

                    if _doc_type.lower() == "purchase_order" and _tgt_status == "BILLED" and _pm_val:
                        _raw_pm_text = f"{answer or ''} {merged_entities.get('_raw_payment_answer') or ''} {merged_entities.get('bank_name') or ''} {_pm_val}".lower()
                        try:
                            from app.repositories import bank_repository as _sh_bank_repo
                            _sbanks = await _sh_bank_repo.list_bank_accounts(organization_id, is_active=True, limit=20) or []
                            _scash = await _sh_bank_repo.list_cash_accounts(organization_id, is_active=True, limit=20) or []
                            if "BANK" in _pm_val.upper() or "TRANSFER" in _pm_val.upper() or "BANK" in _raw_pm_text:
                                _mb = next(
                                    (
                                        b for b in _sbanks
                                        if (b.get("account_name") and b["account_name"].lower() in _raw_pm_text)
                                        or (b.get("bank_name") and b["bank_name"].lower() in _raw_pm_text)
                                    ),
                                    _sbanks[0] if len(_sbanks) == 1 else None,
                                )
                                if _mb and _mb.get("id"):
                                    _status_args["bank_account_id"] = str(_mb["id"])
                                    _status_args.setdefault("bank_name", _mb.get("bank_name") or _mb.get("account_name"))
                            elif "CASH" in _pm_val.upper() or "CASH" in _raw_pm_text:
                                _mc = next(
                                    (c for c in _scash if c.get("name") and c["name"].lower() in _raw_pm_text),
                                    _scash[0] if len(_scash) == 1 else None,
                                )
                                if _mc and _mc.get("id"):
                                    _status_args["cash_account_id"] = str(_mc["id"])
                        except Exception:
                            pass
                    single_hop_call = ToolCall(tool_name="update_document_status", arguments=_status_args)

            if single_hop_call is not None and (
                str(merged_entities.get("transaction_nature") or "").upper()
                in ("OWNER_DRAWING", "EQUITY_DRAWING")
                or single_hop_call.tool_name == "create_expense"
            ):
                # Owner drawings and expenses post directly to the GL:
                # always route through execute() so transaction_date is resolved
                # cleanly and Phase 5 enforces user confirmation before posting.
                log.info(
                    "agent.single_hop_deferred_for_confirmation",
                    session_id=str(session_id),
                    intent=intent,
                    tool=single_hop_call.tool_name,
                )
                single_hop_call = None

            if single_hop_call is not None:
                _sh_review_block = await _single_hop_treatment_review_gate(
                    organization_id=organization_id,
                    session_id=session_id,
                    intent=intent,
                    entities=merged_entities,
                    single_hop_call=single_hop_call,
                    create_clarification_fn=create_clarification,
                    update_status_fn=_update_status,
                    log_step_fn=_log_step,
                )
                if _sh_review_block is not None:
                    return _sh_review_block

                log.info(
                    "single_hop_clarification_resolution",
                    session_id=str(session_id),
                    intent=intent,
                    tool=single_hop_call.tool_name,
                )
                from app.tool_router import route_tool_call

                tool_result = await route_tool_call(
                    single_hop_call,
                    organization_id=organization_id,
                    session_id=session_id,
                    user_id=user_id,
                    auth=auth,
                )

                # Persist party tax profile if answered during clarification
                if merged_entities.get("sales_tax_status") or merged_entities.get("strn"):
                    _supp_id = merged_entities.get("supplier_id")
                    _cust_id = merged_entities.get("customer_id")
                    _st_stat = merged_entities.get("sales_tax_status")
                    _strn_v = merged_entities.get("strn")
                    if _supp_id:
                        from app.services import supplier_service
                        try:
                            await supplier_service.update_tax_profile(
                                organization_id=organization_id,
                                supplier_id=uuid.UUID(str(_supp_id)),
                                strn=_strn_v,
                                sales_tax_status=_st_stat,
                            )
                        except Exception as _t_err:
                            log.warning("agent.supp_tax_profile_update_failed", error=str(_t_err)[:160])
                    elif _cust_id:
                        from app.services import customer_service
                        try:
                            await customer_service.update_tax_profile(
                                organization_id=organization_id,
                                customer_id=uuid.UUID(str(_cust_id)),
                                strn=_strn_v,
                                sales_tax_status=_st_stat,
                            )
                        except Exception as _t_err:
                            log.warning("agent.cust_tax_profile_update_failed", error=str(_t_err)[:160])

                if is_operational_task(intent) and tool_result.success and isinstance(tool_result.data, dict):
                    result_summary = format_operational_summary(intent, tool_result.data)
                elif intent in ("create_invoice", "record_sale", "invoice", "sale") and tool_result.success:
                    inv_data = tool_result.data if isinstance(tool_result.data, dict) else {}
                    inv_num = inv_data.get("invoice_number", "INV")
                    amt = float(inv_data.get("total") or merged_entities.get("amount") or 0.0)
                    cname = merged_entities.get("customer_name") or "Customer"
                    result_summary = (
                        f"### ✅ Invoice Issued & Receivable Recorded\n\n"
                        f"* **Invoice Number:** `{inv_num}`\n"
                        f"* **Customer:** {cname}\n"
                        f"* **Amount:** **Rs. {amt:,.2f}**\n"
                        f"* **Status:** ISSUED (Journal auto-posted)\n\n"
                        f"[View Invoices in Sales →](/sales/invoices)"
                    )
                elif intent in ("record_customer_receipt", "record_receipt", "receipt") and tool_result.success:
                    rec_data = tool_result.data if isinstance(tool_result.data, dict) else {}
                    amt = float(rec_data.get("amount") or merged_entities.get("amount") or 0.0)
                    cname = merged_entities.get("customer_name") or "Customer"
                    pm = merged_entities.get("payment_method") or merged_entities.get("payment_mode") or "CASH"
                    result_summary = (
                        f"### ✅ Payment Received & Receipt Recorded\n\n"
                        f"* **Customer:** {cname}\n"
                        f"* **Amount Received:** **Rs. {amt:,.2f}**\n"
                        f"* **Payment Mode:** {pm}\n"
                        f"* **Status:** Posted to General Ledger\n\n"
                        f"[View Receipts in Sales →](/sales/receipts)"
                    )
                elif intent in ("record_supplier_payment", "payment") and tool_result.success:
                    pay_data = tool_result.data if isinstance(tool_result.data, dict) else {}
                    pay_row = pay_data.get("payment") if isinstance(pay_data.get("payment"), dict) else pay_data
                    amt = float(pay_row.get("amount") or merged_entities.get("amount") or 0.0)
                    sname = merged_entities.get("supplier_name") or "Supplier"
                    pm = merged_entities.get("payment_method") or merged_entities.get("payment_mode") or "CASH"
                    b_num = merged_entities.get("bill_number")
                    bill_str = f" for Bill `{b_num}`" if b_num else ""
                    gross_amt = float(pay_row.get("gross_amount") or 0.0)
                    wht_amt = float(pay_row.get("wht_amount") or 0.0)
                    wht_line = ""
                    if wht_amt > 0:
                        wht_line = (
                            f"\n* **Gross Payable Settled:** Rs. {gross_amt:,.2f}\n"
                            f"* **Section 153 WHT Deducted:** **Rs. {wht_amt:,.2f}** (Credited to Account 2120 WHT Payable)\n"
                            f"* **Net Paid to Vendor:** **Rs. {amt:,.2f}**"
                        )
                    elif merged_entities.get("wht_exempt"):
                        wht_line = "\n* **Tax Compliance:** 0% Withholding Tax (Section 153 Exemption Certificate verified)"

                    result_summary = (
                        f"### ✅ Supplier Payment Recorded\n\n"
                        f"* **Supplier:** {sname}\n"
                        f"* **Amount Paid:** **Rs. {amt:,.2f}**{bill_str}\n"
                        f"* **Payment Mode:** {pm}{wht_line}\n"
                        f"* **Status:** Posted to General Ledger (Settled in Full)\n\n"
                        f"[View Payments in Purchases →](/purchases/payments)"
                    )
                elif intent in ("record_expense", "expense", "create_expense") and tool_result.success:
                    amt = float(merged_entities.get("amount") or merged_entities.get("subtotal") or 0.0)
                    desc = merged_entities.get("description") or merged_entities.get("item_description") or "Expense"
                    pm = merged_entities.get("payment_method") or merged_entities.get("payment_type") or "Cash"
                    dt = merged_entities.get("transaction_date") or merged_entities.get("expense_date") or "today"
                    result_summary = (
                        f"### ✅ Expense Recorded & Journal Posted\n\n"
                        f"* **Description:** {desc}\n"
                        f"* **Amount:** **Rs. {amt:,.2f}**\n"
                        f"* **Payment Mode:** {pm}\n"
                        f"* **Date:** {dt}\n\n"
                        f"Journal entry auto-prepared and posted to general ledger. [View in Journal →](/accounting/journal)"
                    )
                elif intent in ("supplier_balance", "generate_supplier_ledger") and tool_result.success:
                    supp_name = merged_entities.get("supplier_name", "Supplier")
                    bal = 0.0
                    if isinstance(tool_result.data, list) and tool_result.data:
                        bal = float(tool_result.data[-1].get("running_balance") or 0.0)
                        supp_name = tool_result.data[-1].get("supplier_name") or supp_name
                    elif isinstance(tool_result.data, dict):
                        bal = float(tool_result.data.get("current_balance") or tool_result.data.get("balance") or 0.0)
                        supp_name = tool_result.data.get("supplier_name") or tool_result.data.get("name") or supp_name
                    result_summary = f"### 📊 Payables Summary: **{supp_name}**\n\n* **Outstanding Balance:** **Rs. {bal:,.2f}**\n* **Status:** {'Payable due' if bal > 0 else 'Settled / No pending payables'}\n\n[View Supplier Ledger in Purchases →](/purchases/bills)"
                elif intent in ("customer_balance", "generate_customer_ledger") and tool_result.success:
                    cust_name = merged_entities.get("customer_name", "Customer")
                    bal = 0.0
                    if isinstance(tool_result.data, list) and tool_result.data:
                        bal = float(tool_result.data[-1].get("running_balance") or 0.0)
                        cust_name = tool_result.data[-1].get("customer_name") or cust_name
                    elif isinstance(tool_result.data, dict):
                        bal = float(tool_result.data.get("current_balance") or tool_result.data.get("balance") or 0.0)
                        cust_name = tool_result.data.get("customer_name") or tool_result.data.get("name") or cust_name
                    result_summary = f"### 📊 Customer Balance: **{cust_name}**\n\n* **Receivable Balance:** **Rs. {bal:,.2f}**\n* **Status:** {'Receivable due' if bal > 0 else 'Settled / No pending dues'}\n\n[View Customer Invoices in Sales →](/sales/invoices)"
                elif intent in ("register_fixed_asset", "fixed_asset", "capitalize_asset") and tool_result.success:
                    result_summary = _format_fixed_asset_registered_summary(
                        tool_result.data, merged_entities
                    )
                elif intent in ("record_loan", "record_asset_depreciation", "dispose_fixed_asset") and tool_result.success:
                    result_summary = (
                        _format_tool_verified_summary([tool_result], merged_entities)
                        or f"Successfully completed {intent}."
                    )
                elif intent in ("reverse_journal", "reversal") and tool_result.success:
                    j_num = merged_entities.get("journal_number") or "Entry"
                    result_summary = (
                        f"### 🔄 Journal Entry Successfully Reversed\n\n"
                        f"* **Voucher Reversed:** `{j_num}`\n"
                        f"* **Accounting Action:** Offsetting contra lines auto-posted to General Ledger\n"
                        f"* **Status:** REVERSED in General Ledger\n\n"
                        f"[View in General Ledger →](/accounting/journal)"
                    )
                elif (
                    merged_entities.get("intent") == "create_compound_journal"
                    or merged_entities.get("transaction_nature") in ("OWNER_DRAWING", "EQUITY_DRAWING", "OTHER_INCOME")
                    or intent in ("create_compound_journal", "split_transaction", "compound_journal")
                    or (isinstance(merged_entities.get("line_items"), list) and len(merged_entities["line_items"]) > 1)
                ) and tool_result.success:
                    _sh_cap_assets, _sh_extra_assets, _sh_life, _sh_dep = await _register_compound_split_fixed_assets(
                        organization_id=organization_id,
                        user_id=user_id,
                        entities=merged_entities,
                        tool_results=[tool_result],
                        tool_calls=[single_hop_call],
                    )
                    capitalized_assets = _sh_cap_assets
                    result_summary = _format_compound_journal_summary(
                        tool_result_data=tool_result.data,
                        entities=merged_entities,
                        capitalized_assets=_sh_cap_assets,
                        useful_life_years=_sh_life,
                        depreciation_method=_sh_dep,
                    )
                elif intent in ("update_document_status", "update_purchase_order_status") and tool_result.success:
                    _sh_td = tool_result.data if isinstance(tool_result.data, dict) else {}
                    result_summary = str(_sh_td.get("summary") or "Document status updated successfully.")
                elif tool_result.success:
                    result_summary = f"Successfully completed {intent}."
                else:
                    result_summary = f"Operation failed: {tool_result.error or 'Unknown error'}"

                if tool_result.success:
                    final_status = ExecutionStatus.COMPLETED
                    await asyncio.gather(
                        _update_status(session_id, final_status),
                        _log_step(session_id, "SINGLE_HOP_EXECUTION", {
                            "intent": intent,
                            "tool": single_hop_call.tool_name,
                            "success": True,
                            "summary": result_summary,
                        }),
                    )

                    _completed_ld = None
                    try:
                        from app.living_draft import build_living_draft
                        _raw_sh_nat = str(merged_entities.get("transaction_nature") or "").upper()
                        _c_nature = (
                            _raw_sh_nat
                            if _raw_sh_nat in ("OWNER_DRAWING", "EQUITY_DRAWING")
                            else (
                                "COMPOUND"
                                if (
                                    intent in ("create_compound_journal", "split_transaction", "compound_journal")
                                    or (isinstance(merged_entities.get("line_items"), list) and len(merged_entities["line_items"]) > 1)
                                )
                                else merged_entities.get("transaction_nature")
                            )
                        )
                        _c_ents = dict(merged_entities)
                        if single_hop_call.arguments.get("transaction_date"):
                            _c_ents["transaction_date"] = str(single_hop_call.arguments["transaction_date"])[:10]
                        _c_ld_obj = build_living_draft(
                            intent=intent,
                            entities=_c_ents,
                            missing_fields=[],
                            nature=_c_nature,
                            session_phase="COMPLETED",
                        )
                        _completed_ld = _c_ld_obj.to_dict()
                    except Exception:
                        pass

                    _prog_done = None
                    try:
                        from app.conversational_manager import build_intent_progression
                        _prog_done = build_intent_progression(
                            intent=intent,
                            entities=merged_entities,
                            missing_fields=[],
                            status="completed",
                        )
                    except Exception:
                        pass

                    _aff_entities: List[AffectedEntity] = []
                    _acc_impact: List[AccountingImpactLine] = []
                    _seen_ent_ids: set = set()
                    try:
                        for _ent_d in build_affected_entities([tool_result]):
                            if isinstance(_ent_d, dict) and _ent_d.get("id") and _ent_d["id"] not in _seen_ent_ids:
                                _seen_ent_ids.add(str(_ent_d["id"]))
                                _aff_entities.append(AffectedEntity(**_ent_d))
                    except Exception:
                        pass
                    if isinstance(tool_result.data, dict) and tool_result.data.get("journal_entry_id"):
                        _je_id_s = str(tool_result.data["journal_entry_id"])
                        if _je_id_s not in _seen_ent_ids:
                            _seen_ent_ids.add(_je_id_s)
                            _aff_entities.append(AffectedEntity(
                                type="journal_entry",
                                action="posted",
                                id=_je_id_s,
                                number=tool_result.data.get("entry_number"),
                                name=tool_result.data.get("entry_number") or "Journal Entry",
                                total=float(tool_result.data.get("total_debit") or merged_entities.get("amount") or 0.0),
                            ))
                    if "_sh_extra_assets" in locals() and _sh_extra_assets:
                        _aff_entities.extend(_sh_extra_assets)
                    if single_hop_call.tool_name == "create_compound_journal":
                        for _jl in (single_hop_call.arguments.get("lines") or []):
                            if isinstance(_jl, dict):
                                _d = float(_jl.get("debit") or 0.0)
                                _c = float(_jl.get("credit") or 0.0)
                                _acc_label = f"{_jl.get('account_code') or ''} - {_jl.get('account_name') or 'Account'}".strip(" -")
                                _acc_impact.append(AccountingImpactLine(
                                    account=_acc_label,
                                    debit=_d if _d > 0 else None,
                                    credit=_c if _c > 0 else None,
                                    description=_jl.get("description"),
                                ))
                    else:
                        try:
                            for _imp_d in await build_accounting_impact(
                                [tool_result],
                                resolve_account_name=_make_account_label_resolver(organization_id),
                            ):
                                if isinstance(_imp_d, dict):
                                    _acc_impact.append(AccountingImpactLine(**_imp_d))
                        except Exception:
                            pass

                    from app.reasoning import evaluate_goal_finalisation as _eval_goal_sh
                    _cap_count = len(_sh_cap_assets) if "_sh_cap_assets" in locals() else 0
                    _sh_goal_verdict = _eval_goal_sh(
                        intent=intent,
                        entities=merged_entities,
                        successful_tools=[single_hop_call.tool_name],
                        affected_entities=_aff_entities,
                        accounting_impact=_acc_impact,
                        capitalized_assets_count=_cap_count,
                    )
                    await _log_step(session_id, "GOAL_FINALIZATION", _sh_goal_verdict)

                    _data_payload = {
                        "tool_name": single_hop_call.tool_name,
                        "tool_result": tool_result.data,
                        "transaction_date": merged_entities.get("transaction_date"),
                        "goal_finalisation": _sh_goal_verdict,
                        **({"living_draft": _completed_ld} if _completed_ld else {}),
                        **({"intent_progression": _prog_done} if _prog_done else {}),
                    }

                    return AgentResponse(
                        status=final_status,
                        execution_id=session_id,
                        summary=result_summary,
                        action=intent,
                        affected_entities=_aff_entities or None,
                        accounting_impact=_acc_impact or None,
                        data=_data_payload,
                        living_draft=_completed_ld,
                        intent_progression=_prog_done,
                        requires_user_input=False,
                        confirmation_required=False,
                        verification_status="VERIFIED",
                    )
                else:
                    # Single-hop shortcut failed — fall through to the full LLM reasoning loop
                    # so the LLM can diagnose the endpoint error and self-heal autonomously.
                    log.info(
                        "agent.single_hop_failed_fallback_to_llm",
                        intent=intent,
                        tool=single_hop_call.tool_name,
                        error=tool_result.error,
                    )

    original_request = session.get("user_request", "") or ""

    return await execute(

        user_message=original_request,

        user_id=user_id,

        organization_id=organization_id,

        auth=auth,

        conversation_id=session.get("conversation_id"),

        clarification_history=history,

        questionnaire_client=questionnaire_client,

    )





async def _idempotent_resume_response(

    session: Dict[str, Any], *, endpoint: str

) -> AgentResponse:

    """A safe response for a duplicate resume of an already-resolved session.



    ``ai_execution_results`` holds the outcome of the run that consumed this

    session — replay it verbatim when available so the user sees the SAME

    completed answer their first request produced.  Never re-execute: a

    duplicate must not create a second ledger, invoice or journal.

    """

    session_id = uuid.UUID(str(session["id"]))

    try:

        stored = await fetch_one(

            "ai_execution_results",

            filters={"execution_session_id": str(session_id)},

        )

    except Exception:  # noqa: BLE001 — a read failure must not fabricate state

        stored = None

    if stored:

        summary = str(stored.get("summary") or "")

        if summary:

            log.info(

                "mutation_idempotency_hit",

                session_id=str(session_id),

                endpoint=endpoint,

            )

            return AgentResponse(

                status=ExecutionStatus.COMPLETED,

                execution_id=session_id,

                summary=summary,

            )

    # Nothing replayable is stored: the previous run is gone (reaped, or it

    # failed before writing a result).  Be honest — do NOT pretend success.

    log.warning(

        "mutation_idempotency_hit_no_result",

        session_id=str(session_id),

        endpoint=endpoint,

    )

    return AgentResponse(

        status=ExecutionStatus.FAILED,

        execution_id=session_id,

        summary=(

            "This request was already processed and its result is no longer "

            "available. Please send the request again as a new message — "

            "it was not duplicated."

        ),

    )





async def resume_with_confirmation(

    *,

    session_id: uuid.UUID,

    approved: bool,

    user_id: uuid.UUID,

    organization_id: uuid.UUID,

    auth: Optional[AuthContext] = None,

) -> AgentResponse:

    """Resume a session after the user confirmed/rejected an action.



    Authorisation + idempotency mirror ``resume_with_clarification``: the

    session must belong to the caller and still be WAITING_FOR_USER; a

    duplicate confirm returns the stored result without re-executing.

    """

    session = await fetch_one("ai_execution_sessions", filters={"id": str(session_id)})

    _caller_role = auth.role_code if auth else (session.get("role") or "" if session else "")
    if not _session_is_owned(session, organization_id, user_id, role_code=_caller_role):

        return AgentResponse(

            status=ExecutionStatus.FAILED,

            summary="Session not found.",

        )

    if not _session_is_pending(session):

        log.info(

            "duplicate_resume_rejected",

            session_id=str(session_id),

            endpoint="confirm",

            session_status=str(session.get("status"))[:20],

        )

        return await _idempotent_resume_response(session, endpoint="confirm")



    # Read the PENDING confirmation row BEFORE resolving it: its plan

    # snapshot (migration 079) is the plan the user actually approved.

    confirmations = await fetch_many(

        "ai_confirmations",

        filters={"execution_session_id": str(session_id)},

        order="created_at.asc",

        limit=100,

    )

    pending_row = next(

        (c for c in confirmations if c.get("user_confirmed") is None), None

    )

    await resolve_confirmation(

        session_id=session_id, approved=approved, user_id=user_id

    )

    log.info(

        "confirmation_resumed",

        session_id=str(session_id),

        approved=bool(approved),

    )

    if not approved:

        await _update_status(session_id, ExecutionStatus.REJECTED)

        return AgentResponse(

            status=ExecutionStatus.REJECTED,

            execution_id=session_id,

            summary="Action was rejected by the user.",

        )

    # Reuse the APPROVED plan verbatim (migration 079): the resumed run

    # cannot re-plan into different tools or lose the approved entities

    # (e.g. the resolved revenue_account_id).

    approved_calls: Optional[List[ToolCall]] = None

    snapshot = (pending_row or {}).get("plan")

    if isinstance(snapshot, list) and snapshot:

        from app.multi_item_disaggregator import sanitize_compound_journal_tool_args

        calls = [

            ToolCall(

                tool_name=str(entry["tool_name"]),

                arguments=(
                    sanitize_compound_journal_tool_args(dict(entry.get("arguments") or {}))
                    if str(entry["tool_name"]) == "create_compound_journal"
                    else dict(entry.get("arguments") or {})
                ),

            )

            for entry in snapshot

            if isinstance(entry, dict) and entry.get("tool_name")

        ]

        if calls:

            approved_calls = calls

            log.info(

                "approved_plan_reused",

                session_id=str(session_id),

                tools=[c.tool_name for c in calls],

            )

    # If approved, continue execution — carrying any clarification history

    # from this session forward so answered questions stay answered.

    history = await get_clarification_history(session_id)

    return await execute(

        user_message=session.get("user_request", ""),

        user_id=user_id,

        organization_id=organization_id,

        auth=auth,

        conversation_id=session.get("conversation_id"),

        clarification_history=history,

        # The user just approved this action — skip the PHASE 5 gate so

        # execution proceeds instead of re-raising a new confirmation.

        confirmation_granted=True,

        approved_tool_calls=approved_calls,

        # P0-①: carry the APPROVED intent (the confirmation's action_type)

        # so verification keys on what the user confirmed — the keyword

        # planner on this turn runs without the semantic prefill and may not

        # re-derive the original intent on its own.

        confirmed_intent=str((pending_row or {}).get("action_type") or "") or None,

    )





# ---- Private helpers -------------------------------------------------------



async def _update_status(session_id: uuid.UUID, phase: ExecutionStatus) -> None:

    """Persist the execution phase and its derived session status."""

    status, completed = _PHASE_STATUS_MAP.get(phase, ("EXECUTING", False))

    await set_session_phase(

        session_id, phase=phase.value, status=status, completed=completed

    )





# ---------------------------------------------------------------------------

# Fire-and-forget step logging.

#

# Step/control-plane writes (RECEIVED, CLASSIFICATION, ... plus the

# per-tool-call audit rows) must NEVER sit in the user's critical path:

# they are scheduled onto a background task queue with a bounded backlog

# and exception swallowing. flush_step_logs() drains the queue right

# before the request returns, so audit writes still LAND - they just stop

# making the user wait.

# ---------------------------------------------------------------------------

_STEP_TASK_MAX_PENDING = 64

_pending_step_tasks: "deque[asyncio.Task]" = deque()



# P2-⑪/⑮: per-session bookkeeping — wall-clock start (elapsed_ms on every

# step row) and the last parking/terminal marker (flush policy + SQL joins).

_STEP_START: Dict[str, float] = {}

_CLOSE_MARKERS: Dict[str, str] = {}





def _spawn_step_write(coro) -> None:

    """Schedule a control-plane write on the background queue (bounded)."""

    task = asyncio.create_task(coro)

    _pending_step_tasks.append(task)

    # Bounded backlog: under a pathological burst (>64 unwritten writes)

    # the OLDEST write is awaited inline - audit rows are never dropped.

    while len(_pending_step_tasks) > _STEP_TASK_MAX_PENDING:

        oldest = _pending_step_tasks.popleft()

        if not oldest.done():

            try:

                asyncio.get_running_loop().create_task(

                    _await_and_swallow(oldest)

                )

            except Exception:  # noqa: BLE001 - never break the caller

                pass





async def _await_and_swallow(task: asyncio.Task) -> None:

    try:

        await task

    except Exception as exc:  # noqa: BLE001 - audit write failure is logged

        log.warning("agent.step_log_failed", error=str(exc))





async def flush_step_logs(cap_seconds: Optional[float] = None) -> None:

    """Drain the background step-write queue before the response returns.



    P2-⑮ (forensic report ⑮, AFTER the audit-loss review):



    * ``cap_seconds=None`` — terminal states and anything unknown — keeps

      the ORIGINAL full drain: every scheduled audit write lands;

    * a cap (0.25s, parking responses) bounds user-visible wait. Writes

      past the cap are DETACHED with a reaping callback (they still run in

      the background; no 'Task exception was never retrieved'). The

      durable AWAITING_*/FAILED rows are awaited inline in _log_step and

      can never be lost — only non-durable progress rows beyond the cap

      are at risk on a hard serverless freeze: observability, never

      correctness (the P1-⑤ memo load fails soft to a plain refetch).

    """

    deadline = None if cap_seconds is None else time.monotonic() + float(cap_seconds)



    def _detach_and_log(remaining_tasks) -> None:

        for pending in remaining_tasks:

            pending.add_done_callback(_swallow_later)

        log.warning(

            "agent.step_flush_bounded",

            cap_s=cap_seconds,

            detached=len(remaining_tasks),

        )



    while _pending_step_tasks:

        task = _pending_step_tasks.popleft()

        if task.done():

            # Surface (and swallow) any background exception now.

            exc = task.exception() if not task.cancelled() else None

            if exc is not None:

                log.warning("agent.step_log_failed", error=str(exc))

            continue

        if deadline is not None:

            remaining = deadline - time.monotonic()

            if remaining <= 0:

                _detach_and_log([task, *_pending_step_tasks])

                _pending_step_tasks.clear()

                return

            try:

                # asyncio.wait, NEVER wait_for: wait_for CANCELS the task

                # on timeout — a detached write must keep RUNNING in the

                # background, not be killed at the cap.

                done_set, _ = await asyncio.wait({task}, timeout=remaining)

            except asyncio.CancelledError:

                task.add_done_callback(_swallow_later)

                continue

            if not done_set:

                _detach_and_log([task, *_pending_step_tasks])

                _pending_step_tasks.clear()

                return

            exc = task.exception() if not task.cancelled() else None

            if exc is not None:

                log.warning("agent.step_log_failed", error=str(exc))

            continue

        try:

            await task

        except asyncio.CancelledError:

            # The write task was cancelled (shutdown) - nothing to log.

            continue

        except Exception as exc:  # noqa: BLE001 - audit write failure is logged

            log.warning("agent.step_log_failed", error=str(exc))





def _swallow_later(task: asyncio.Task) -> None:

    """Detach-callback for capped flushes (P2-⑮): reap late errors."""

    if task.cancelled():

        return

    try:

        task.exception()

    except Exception:  # noqa: BLE001 — reaping must never raise

        pass





# Step types that PARK a run or close it.  These are written DURABLY (awaited)

# rather than queued: the session status is persisted synchronously, so if the

# serverless invocation is torn down between the status write and the queue

# flush, a queued step would be lost and the dashboard would show "waiting for

# your answer" with NO question to answer.  That inconsistency is what made

# users re-send instead of answering and left orphaned WAITING_FOR_USER rows.

_DURABLE_STEP_TYPES = {
    "AWAITING_CLARIFICATION",
    "AWAITING_CONFIRMATION",
    "FAILED",
}

# ---------------------------------------------------------------------------
# IN-MEMORY REAL-TIME EVENT STREAMING (Zero DB Polling)
# ---------------------------------------------------------------------------
_LIVE_STREAM_QUEUES: Dict[str, List[asyncio.Queue]] = {}
_SESSION_TO_CID: Dict[str, str] = {}

def register_stream_queue(key: str, queue: asyncio.Queue) -> None:
    """Register an in-memory queue to receive real-time steps and chunks directly."""
    if not key:
        return
    _LIVE_STREAM_QUEUES.setdefault(str(key), []).append(queue)

def unregister_stream_queue(key: str, queue: asyncio.Queue) -> None:
    """Clean up the queue once the SSE response closes."""
    if not key:
        return
    qs = _LIVE_STREAM_QUEUES.get(str(key), [])
    if queue in qs:
        qs.remove(queue)
    if not qs and str(key) in _LIVE_STREAM_QUEUES:
        _LIVE_STREAM_QUEUES.pop(str(key), None)

def emit_stream_event(keys: Sequence[Optional[str]], event_type: str, payload: Dict[str, Any]) -> None:
    """Instantly emit an event to all in-memory stream queues."""
    for k in keys:
        if not k:
            continue
        for q in _LIVE_STREAM_QUEUES.get(str(k), []):
            try:
                q.put_nowait({"event": event_type, "data": payload})
            except Exception:
                pass





_REDACTED_SECRET_KEYS = frozenset({
    "bearer_token",
    "api_key",
    "certificate_pem",
    "certificate_base64",
    "private_key_pem",
    "secret_value",
    "p_secret_value",
})


def _redact_secret_fields(obj: Any) -> Any:
    """Recursively mask credential keys before writing execution step logs."""
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in _REDACTED_SECRET_KEYS and v else _redact_secret_fields(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact_secret_fields(v) for v in obj]
    return obj


async def _log_step(session_id: uuid.UUID, step_type: str, data: Dict[str, Any]) -> None:

    """Record an execution step.



    Fire-and-forget by default: the write is scheduled on the background queue

    and drained by flush_step_logs() before the request returns, so audit

    writes never sit in the user's critical path.



    Steps that park or close the run are the exception — see

    _DURABLE_STEP_TYPES — and are awaited here.

    """

    _sid = str(session_id)
    _cid = _SESSION_TO_CID.get(_sid)
    emit_stream_event(
        [_sid, _cid],
        "step",
        {
            "step_type": step_type,
            "phase": data.get("description") or step_type,
            "status": "completed" if step_type in ("COMPLETED", "FAILED") else "active",
            "created_at": str(time.time()),
            "execution_id": _sid,
        },
    )

    # P2-⑮: remember the last parking/terminal marker for the flush policy.

    if step_type in (

        "AWAITING_CLARIFICATION", "AWAITING_CONFIRMATION",

        "COMPLETED", "FAILED", "REJECTED", "CANCELLED",

    ):

        if len(_CLOSE_MARKERS) > 512:

            _CLOSE_MARKERS.clear()

        _CLOSE_MARKERS[_sid] = step_type

    # P2-⑪: elapsed_ms since this session's start — stamped SYNCHRONOUSLY

    # here, before any spawn, so the value can never go stale.

    t0 = _STEP_START.get(_sid)

    if t0 is not None:

        data = {**data, "elapsed_ms": int((time.monotonic() - t0) * 1000)}

    data = _redact_secret_fields(data)

    coro = create_execution_step(

        session_id=session_id,

        step_type=step_type,

        step_data=data,

    )

    if step_type in _DURABLE_STEP_TYPES:

        try:

            await coro

        except Exception as exc:  # noqa: BLE001 — never fail the run on audit

            log.warning("agent.step_log_failed", step=step_type, error=str(exc))

        return

    _spawn_step_write(coro)





# P1-⑤: step markers that PROVE the books may have changed. A memo snapshot

# is reused ONLY from the latest prior session of the conversation when it

# PARKED at a clarification (parking happens BEFORE Phase 6 — no tool ever

# ran) AND none of these markers appear. COMPLETED / FAILED are deliberately

# included: a terminal run may have mutated (FAILED can leave partial

# writes), so the memo fails TOWARD re-fetching — a miss is always safe,

# only a wrong hit would be a correctness bug.

_MUTATION_STEP_MARKERS = frozenset(

    {

        "DETERMINISTIC_EXECUTION",

        "EXECUTING",

        "EXECUTING_TOOLS",

        "REASONING_PLAN_EXECUTION",

        "APPROVED_PLAN_REUSED",

        "TOOL_FAILURE",

        "COMPLETED",

        "FAILED",

    }

)





async def _load_prior_evidence(

    *,

    conversation_id: str,

    organization_id: uuid.UUID,

    current_session_id: uuid.UUID,

) -> List[Any]:

    """P1-⑤: load the conversation's reusable evidence memo, or ``[]``.



    The carrier is the DATABASE (serverless-safe: any instance, any turn —

    an in-process cache would die between invocations). Freshness =

    the latest PRIOR session of this conversation parked at a

    clarification, carried no mutation marker, and holds a serialized

    ``evidence_full`` payload. Anything unexpected -> ``[]`` (a plain

    refetch: a miss is safe, only a wrong hit would be a correctness bug).

    """

    from app.accounting_reasoning import deserialize_evidence_memo



    try:

        sessions = await fetch_many(

            "ai_execution_sessions",

            filters={

                "conversation_id": str(conversation_id),

                "organization_id": str(organization_id),

            },

            select="id",

            order="started_at.desc",

            limit=5,

        )

        prior = next(

            (

                s

                for s in sessions or []

                if str(s.get("id")) != str(current_session_id)

            ),

            None,

        )

        if not prior:

            return []

        steps = await fetch_many(

            "ai_execution_steps",

            filters={"execution_session_id": str(prior["id"])},

            select="description,input_summary",

            order="created_at",

            limit=300,

        ) or []

        descs = [str(s.get("description") or "") for s in steps]

        if "AWAITING_CLARIFICATION" not in descs:

            return []

        if any(d in _MUTATION_STEP_MARKERS for d in descs):

            return []

        payload = next(

            (

                s.get("input_summary")

                for s in reversed(steps)

                if str(s.get("description") or "") == "ACCOUNTING_REASONING"

            ),

            None,

        )

        if not payload:

            return []

        return deserialize_evidence_memo(payload)

    except Exception as exc:  # noqa: BLE001 — the memo is best-effort only

        log.warning("agent.prior_evidence_load_failed", error=str(exc)[:200])

        return []





from app.agent_post_execution import (
    financial_mutation_failures as _financial_mutation_failures,
    intent_tool_names as _intent_tool_names,
    plan_performs_no_financial_mutation as _plan_performs_no_financial_mutation,
    primary_mutation_failed as _primary_mutation_failed,
)





#: Planned MUTATIONS and the account-gap SOURCE that is a hard prerequisite

#: for them.  Only these gaps may be auto-created at execution time; every

#: other gap keeps its ask-the-user path.  Rules are (tool/intent names,

#: gap_source); the FIRST matching rule whose gap has NO existing candidates

#: wins — a gap that lists CANDIDATES is a CHOICE among existing ledgers and

#: is never auto-created.

_PREREQUISITE_GAP_RULES: Tuple[Tuple[Tuple[str, ...], str], ...] = (

    (("register_fixed_asset",), "fixed_asset_nature"),

    # An INVENTORY-natured purchase cannot post without its valuation

    # ledger (the debit side would otherwise fall to cash/expense/PPE).

    # The gap carries the determined SHAPE ("Inventory", ASSET, 1200,

    # IFRS: inventories) and only exists when NO inventory ledger is in

    # the chart, so creating it is a prerequisite, not a choice —

    # exactly the fixed-asset precedent.  Same approval covers it: the

    # create_account call is injected BEFORE the confirmation snapshot.

    (

        (

            "record_cash_purchase",

            "record_credit_purchase",

            "record_purchase",

            "create_purchase_bill",

        ),

        "inventory_nature",

    ),

)



#: Legacy alias (single-source dict form) — kept for any importer that

#: still reads the fixed-asset mapping directly.

_PREREQUISITE_GAP_SOURCES = {

    tool: source for tools, source in _PREREQUISITE_GAP_RULES for tool in tools

}





def _prerequisite_gap_for_plan(

    *,

    gaps: Sequence[Any],

    planned: Sequence[Any],

    intent: str,

):

    """The ledger this plan cannot run without, or ``None``.



    ``register_fixed_asset`` cannot post without an unambiguous PPE ledger, so

    a ``fixed_asset_nature`` gap with NO existing candidates is a

    PREREQUISITE, not a configuration question: it is created first (dedup by

    exact name inside the ``create_account`` tool) and only then does the

    acquisition run.  The same holds for an INVENTORY-natured purchase and

    its ``inventory_nature`` gap.



    A gap that already lists CANDIDATES (the chart HAS PPE/inventory

    ledgers, but the service's keyword match is ambiguous) is a CHOICE among

    EXISTING accounts, never a missing prerequisite — auto-creating there

    would add a semantically duplicate ledger (e.g. a third PPE account

    while "Vehicle - Car" already exists), which is exactly what "no

    duplication of an already existed COA" forbids.  Those gaps keep their

    ask-the-user path with the candidates.

    """

    names = {getattr(tc, "tool_name", "") for tc in planned or ()}

    for tools, gap_source in _PREREQUISITE_GAP_RULES:

        if not any(tool in names or intent == tool for tool in tools):

            continue

        for gap in gaps or ():

            if str(getattr(gap, "source", "")) != gap_source:

                continue

            if not str(getattr(gap, "name", "") or "").strip():

                continue

            if list(getattr(gap, "candidates", None) or ()):

                return None  # existing ledgers to choose from — ask instead

            return gap

    return None





async def _prerequisite_create_args(gap: Any) -> Optional[Dict[str, Any]]:

    """Arguments for the prerequisites' ``create_account`` call, or None.



    The gap already carries the determined SHAPE (account_type, normal_balance

    and the code series), so nothing is invented here.  ``code`` is only a

    SEED: the tool resolves the next free code in that series and reuses an

    existing ledger with the same name, so an existing COA is never

    duplicated.

    """

    name = str(getattr(gap, "name", "") or "").strip()

    account_type = str(getattr(gap, "account_type", "") or "").strip()

    normal_balance = str(getattr(gap, "normal_balance", "") or "").strip()

    if not name or not account_type or not normal_balance:

        return None

    return {

        "name": name,

        "code": str(getattr(gap, "base_code", "") or ""),

        "account_type": account_type,

        "normal_balance": normal_balance,

        "description": (

            "Created automatically as a prerequisite ledger for this "

            "transaction."

        ),

    }





async def _continue_lookup_only_plan(

    *,

    client: Optional[Any],

    session_id: uuid.UUID,

    execution_plan: Any,

    planned_tool_calls: List[ToolCall],

    context: Any,

    user_message: str,

    organization_id: uuid.UUID,

    user_id: uuid.UUID,

    auth: Optional[AuthContext],

    excluded_tools: Optional[set],

    previous_calls: Optional[Sequence[ToolCall]] = None,

    escalated: bool = False,

) -> Tuple[Optional[List[ToolCall]], str, List[Dict[str, Any]]]:

    """Finish a LOOKUP-ONLY plan instead of asking the user a blind question.



    Phase 4 plans WITHOUT an executor: a cautious model therefore returns its

    read-only calls first ("search the chart for a suitable PPE ledger, check

    whether the asset already exists") and never receives the results.  The

    Phase-5 completeness gate then refused such a plan and asked the user a

    question that had nothing to do with the real blocker (production

    2026-10-01, building session 6b78909c: the org had 40+ accounts and a full

    PPE ledger, but the model saw an EMPTY context and planned

    ``search_account, search_account, search_fixed_asset`` — the run parked on

    the same life/salvage questions until the user gave up).



    Read-only calls mutate nothing, so they are safe to run BEFORE the

    confirmation gate.  Their results are attached to the context as live

    evidence and ONE bounded planning round gives the model the chance to

    finish the plan with what it found.



    Returns ``(tool_calls | None, text, evidence)``: ``None`` calls means the

    continuation could not run (deterministic plan, mixed plan, provider

    stall) and the caller keeps its behaviour.

    """

    from app.tool_execution import (

        execute_planned_tool_calls,

        is_read_only_tool,

    )



    if client is None or not planned_tool_calls:

        return None, "", []

    if any(not is_read_only_tool(tc.tool_name) for tc in planned_tool_calls):

        return None, "", []

    # BOUNDED RE-PLAN (fix 2026-10-17, production sale session 7d46349f):

    # the FIRST continuation announced "…then create the invoice" in prose

    # but proposed only create_customer, so the completeness gate bounced a

    # fully-known request into the "nothing is missing, please resend"

    # dead-end.  `escalated` is that second round: the lookups already ran

    # (their evidence is reused, never re-queried) and the directive

    # explicitly DEMANDS the financial write call.  Exactly one escalated

    # round exists; a second failure keeps the original result and the gate

    # + card behave as before.

    _pre_evidence = list(getattr(context, "pre_executed_lookups", None) or [])



    async def _read_only_executor(tool_name: str, args: dict) -> dict:

        if tool_name in (excluded_tools or set()) and not is_read_only_tool(tool_name):

            return excluded_tool_refusal(tool_name, execution_plan.intent)

        if not is_read_only_tool(tool_name):

            return {

                "success": False,

                "error": (

                    "Only read-only lookups may run before the user approves "

                    "this transaction."

                ),

            }

        result = await route_tool_call(

            ToolCall(tool_name=tool_name, arguments=args),

            organization_id=organization_id,

            user_id=user_id,

            session_id=session_id,

            auth=auth,

        )

        payload: Dict[str, Any] = {

            "success": result.success,

            "error": result.error,

        }

        if isinstance(result.data, dict):

            payload.update(result.data)

        elif result.data is not None:

            payload["data"] = result.data

        return payload



    results = (

        None

        if escalated and _pre_evidence

        else await execute_planned_tool_calls(

            list(planned_tool_calls), _read_only_executor

        )

    )



    # execute_planned_tool_calls returns PLAIN DICTS aligned by index with

    # the calls ({"success": …, "error": …, data merged in}), NEVER

    # ToolResult objects — see its contract in app/tool_execution.py.  The

    # loop below used to read result.data / r.tool_name as if they were

    # ToolResults; the real executor therefore crashed every lookup-only

    # continuation with AttributeError ('dict' object has no attribute

    # 'data') and the run closed FAILED before a single lookup was reported

    # (production 2026-10-01, plant session b64467c0: "We Buy a Plant for

    # 6,700,000 on cash" planned search_account x2 + get_chart_of_accounts,

    # then died at this line with no LOOKUP_PREP step ever written).

    evidence: List[Dict[str, Any]] = []

    succeeded: List[str] = []

    if results is None:

        # Escalated retry: the first round already ran these lookups — its

        # evidence (context.pre_executed_lookups) is reused verbatim; no

        # query is ever repeated on the retry path.

        for item in _pre_evidence:

            evidence.append(

                {

                    "kind": str(item.get("tool") or ""),

                    "records": item.get("records"),

                    "error": item.get("error"),

                }

            )

        succeeded = [e["kind"] for e in evidence if not e.get("error")]

    else:

        for call, result in zip(planned_tool_calls, results):

            payload: Dict[str, Any] = result if isinstance(result, dict) else {

                "success": bool(getattr(result, "success", False)),

                "error": getattr(result, "error", None),

                "data": getattr(result, "data", None),

            }

            ok = bool(payload.get("success", True))

            if "data" in payload:

                records = payload.get("data")

            else:

                # the executor merges a dict result's keys into the payload

                records = {

                    k: v for k, v in payload.items() if k not in ("success", "error")

                }

            if isinstance(records, dict):

                records = records.get("records") or records.get("rows") or records

            if isinstance(records, list):

                records = records[:25]

            if ok:

                succeeded.append(call.tool_name)

            evidence.append(

                {

                    "kind": call.tool_name,

                    "records": records if ok else [],

                    "error": None if ok else (payload.get("error") or "lookup failed"),

                }

            )

        await _log_step(session_id, "LOOKUP_PREP", {

            "intent": execution_plan.intent,

            "tools": [tc.tool_name for tc in planned_tool_calls],

            "succeeded": succeeded,

        })



    try:

        if not escalated:

            context.live_evidence = (

                list(getattr(context, "live_evidence", None) or []) + evidence

            )

        # The model must be TOLD these calls already ran: this is a PLANNING

        # call (no executor), and the planner's own rules ("search before

        # creating", "search → create → document") otherwise make it re-plan

        # the SAME read-only calls.  Production 2026-10-02 (plant purchase):

        # the continuation returned search_account x3 + get_chart_of_accounts

        # again — no write was ever proposed, so the gate parked the run on a

        # question even though nothing was missing.

        context.pre_executed_lookups = [

            {

                "tool": call.tool_name,

                "records": item.get("records"),

                "error": item.get("error"),

            }

            for call, item in zip(planned_tool_calls, evidence)

        ]

    except Exception:  # noqa: BLE001 — evidence is best-effort

        log.warning("agent.lookup_evidence_attach_failed", session_id=str(session_id))



    # EXECUTION DIRECTIVE (2026-10-14, session ae043ec3): even with the

    # evidence attached, a cautious model re-planned the SAME lookups ("I'll

    # start by checking the live records…") and the run dead-ended at the

    # completeness gate.  When every required value is known, this bounded

    # round is told exactly that — the lookups already ran, the facts are

    # final, and the WRITE call (from the planner's own tool set) is the

    # only acceptable proposal.  Intents WITHOUT a deterministic builder

    # (quotation, credit note, …) depend on this round to land on execution;

    # with a builder the promotion floor above already succeeded and this

    # function was never entered.

    _msg = user_message

    _ents = dict(getattr(execution_plan, "extracted_entities", None) or {})

    _still_missing = [

        f

        for f in (getattr(execution_plan, "missing_fields", None) or [])

        if _ents.get(f) in (None, "", [], {})

    ]

    if not _still_missing:

        _write_tools = [

            t

            for t in (getattr(execution_plan, "potential_tools", None) or [])

            if t in FINANCIAL_WRITE_TOOLS and t not in (excluded_tools or set())

        ]

        if _write_tools:

            _facts = {

                k: _ents.get(k)

                for k in (

                    "customer_name", "supplier_name", "item_description",

                    "quantity", "amount", "transaction_date",

                    "transaction_nature", "payment_method",

                    # FAITHFUL-CARRY FIX (2026-10-19, stage-0 CN/DN lanes):

                    # the reference numbers, the line items and the reason

                    # were MISSING from this whitelist, so the directive

                    # told the model to build args from facts that excluded

                    # the very fields it then dropped (credit note without

                    # invoice_id, items without unit_price).

                    "invoice_number", "bill_number", "receipt_number",

                    "line_items", "reason", "description",

                )

                if _ents.get(k) not in (None, "", [], {})

            }

            if escalated:

                # Escalated round (fix 2026-10-17, sale 7d46349f): the first

                # continuation announced the invoice in prose but proposed

                # only create_customer — this directive names its calls and

                # DEMANDS the write (or an honest "value X is missing" reply,

                # which the card renders as a real question instead of

                # executing a hollow plan).

                _prev = (

                    ", ".join(tc.tool_name for tc in (previous_calls or []))

                    or "no tool calls"

                )

                _msg = (

                    f"{user_message}\n\n"

                    "[INTERNAL DIRECTIVE — not words from the user] Your "

                    f"previous proposal ({_prev}) contained NO financial "

                    f"write, so it cannot record this {execution_plan.intent}. "

                    f"Propose the WRITE call now — {' or '.join(_write_tools)} "

                    f"— with arguments built from these known facts ({_facts}). "

                    "Do NOT propose any search or get tool. If a required party "
                    "(customer or supplier) is missing and you call create_customer "
                    "or create_supplier, ALWAYS pair it in the same plan with the "
                    "downstream write tool (create_invoice or create_purchase_bill) "
                    "rather than returning party creation alone. If a required "
                    "argument is genuinely unknown, return NO tool calls and "
                    "name the missing value in your reply."

                )

            else:

                _msg = (

                    f"{user_message}\n\n"

                    "[INTERNAL DIRECTIVE — not words from the user] "

                    f"Everything required to record this {execution_plan.intent} "

                    f"is already known ({_facts}) and every lookup has already "

                    f"run (see pre_executed_lookups). Do NOT propose any search "

                    f"or get tool again. Propose the write call now — "

                    f"{' or '.join(_write_tools)} — with arguments built from "

                    "those facts. If a required party (customer or supplier) is "
                    "missing and you call create_customer or create_supplier, "
                    "ALWAYS pair it in the same plan with the downstream write "
                    "tool (create_invoice or create_purchase_bill) rather than "
                    "returning party creation alone."

                )



    # PER-BUSINESS CONTEXT (2026-10-19): the turn's live profile rides the

    # bounded continuation round as clearly-labelled internal context (the

    # directive above already distinguishes internal text from user words).

    _org_profile = str(getattr(context, "org_profile_text", "") or "")

    if _org_profile:

        _msg = f"{_msg}\n\n[CONTEXT — not words from the user]{_org_profile}"



    _light = execution_plan.intent in _LIGHT_BUDGET_INTENTS

    result, stall = await _bounded_provider_call(

        client.generate_with_tools(

            user_message=_msg,

            context=context,

            executor=None,

            excluded_tools=excluded_tools or set(),

            light_budget=_light,

            thinking_off=True,

        ),

        budget=_LLM_PLANNING_BUDGET_SECONDS,

        stage="lookup_continuation",

    )

    if result is None:

        await _log_step(session_id, "FAILED", {

            "reason": stall,

            "stage": "lookup_continuation",

            "controlled": True,

        })

        return None, "", evidence



    calls = list(result.get("tool_calls", []) or [])

    text = str(result.get("text", "") or "")

    await _log_step(session_id, "PLANNING", {

        "source": (

            "lookup_continuation_retry_result"

            if escalated else "lookup_continuation_result"

        ),

        "intent": execution_plan.intent,

        "tools": [c.tool_name for c in calls],

        "text": text[:400],

    })

    # FAITHFUL CARRY (2026-10-19): the continuation may REWORD a write call,

    # never SHRINK it — every reference number, priced line and reason the

    # plan already held is re-injected when the model omitted it.

    calls = _carry_forward_write_args(

        calls, entities=_ents, original=planned_tool_calls,

    )

    return calls, text, evidence





#: Fields of the plan's entities that MUST ride into a return-document call

#: when the model omitted them (the normalizer in app.tools consumes them —

#: they never reach the database as raw columns).

from app.agent_post_execution import (
    CARRY_ENTITY_ARGS as _CARRY_ENTITY_ARGS,
    RECORDED_DATE_KEYS as _RECORDED_DATE_KEYS,
    REQUIRED_VALUE_ERROR_RE as _REQUIRED_VALUE_ERROR_RE,
    build_batch_breakdown as _build_batch_breakdown,
    carry_forward_write_args as _carry_forward_write_args,
    document_integrity_violations as _document_integrity_violations,
    execution_failure_summary as _execution_failure_summary,
    extract_recorded_date as _extract_recorded_date,
    mutation_date as _mutation_date,
    strip_contract_grounding as _strip_contract_grounding,
    user_input_required_question as _user_input_required_question,
)


_NON_RECOVERABLE_BLOCK_RE = re.compile(
    r"already been posted|nothing to depreciate|pick a later date|choose a later date|"
    r"already disposed|already written off|period is closed|closed accounting period",
    re.IGNORECASE,
)

_AMBIGUOUS_ASSET_SPEND_RE = re.compile(
    r"\b(?:spent|paid|put)\b.{0,45}?\bon\s+(?:the|my|our)\s+"
    r"(generator|machine|machinery|van|truck|car|vehicle|laptop|computer|printer|"
    r"ac|air\s*conditioner|equipment|building|office|warehouse)\b",
    re.IGNORECASE,
)
_EXPLICIT_ASSET_TREATMENT_RE = re.compile(
    r"\b(?:buy|bought|purchase|purchased|acquire|acquired|new|repair|repairs|repaired|"
    r"maintenance|service|serviced|servicing|overhaul|overhauled|upgrade|upgraded|"
    r"fix|fixed|replace|replaced|rent|lease|insur(?:e|ance))\b",
    re.IGNORECASE,
)


def _ambiguous_asset_spend_question(
    user_message: str,
    *,
    entities: Dict[str, Any],
    prior_qa: Sequence[Dict[str, Any]],
) -> Optional[str]:
    """Ask repair vs overhaul vs new purchase for vague 'Spent X on the <asset>' prompts."""
    if prior_qa:
        return None
    msg = str(user_message or "").strip()
    m = _AMBIGUOUS_ASSET_SPEND_RE.search(msg)
    if not m:
        return None
    if _EXPLICIT_ASSET_TREATMENT_RE.search(msg):
        return None
    if str(entities.get("transaction_purpose") or "").upper() == "REPAIRS_MAINTENANCE":
        return None
    asset_word = m.group(1).strip()
    raw_amt = entities.get("amount")
    amt_str = ""
    try:
        if raw_amt is not None and float(raw_amt) > 0:
            amt_str = f"PKR {float(raw_amt):,.0f} "
    except (TypeError, ValueError):
        amt_str = ""
    return (
        f"Before I record this {amt_str}spend on the {asset_word}, what kind of spend was it?\n"
        "1. Repair or routine maintenance (recorded as an operating expense)\n"
        "2. Major overhaul / upgrade extending useful life (capitalized as a fixed asset)\n"
        "3. Purchased a new asset (capitalized as a fixed asset)"
    )


def _is_non_recoverable_block(rows: Sequence[Any]) -> bool:
    """True when every failure is a deterministic business/period rule guard."""
    return bool(rows) and all(
        _NON_RECOVERABLE_BLOCK_RE.search(str(getattr(rf, "error", "") or ""))
        for rf in rows
    )