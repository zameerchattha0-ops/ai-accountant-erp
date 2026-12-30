"""
ERP AI Agent - Semantic Tool Shortlister
=========================================================
Deterministic intent -> tool-subset mapping.  A mutation intent only
needs ITS mutation tools plus the lookups for the entity types it can
touch - offering all 50 tools to the model wastes context and invites
wrong-tool calls.

Guarantees (never weakened):
* The shortlist ALWAYS includes every tool the planner listed in
  ``potential_tools`` for the intent (planner is authoritative).
* Lookups are scoped to the entity types the intent involves, keeping
  the offered set <= 15 tools.
* Batch plans keep the FULL toolset - every sub-intent needs its own
  tools (handled by the caller, which skips shortlisting for batches).
* Read-only/report intents return no exclusions (the full set is safe).
"""

from __future__ import annotations

from typing import Iterable, Set

# Lookup tools, grouped by entity type.  An intent gets the lookups of
# the entity types it actually involves - never the whole lookup set.
_CUSTOMER_LOOKUPS = {"search_customer", "get_customer", "get_customer_ledger"}
_SUPPLIER_LOOKUPS = {"search_supplier", "get_supplier", "get_supplier_ledger"}
_ACCOUNT_LOOKUPS = {"search_account", "get_chart_of_accounts"}
_PRODUCT_LOOKUPS = {"search_product", "search_service", "get_inventory_status"}
_ASSET_LOOKUPS = {"search_fixed_asset", "get_fixed_asset"}
_BANK_LOOKUPS = {"list_bank_accounts"}
_EMPLOYEE_LOOKUPS = {"search_employee", "get_employee"}
_TAX_LOOKUPS = {"get_organization_tax_profile"}
_LEAVE_LOOKUPS = {"get_organization_leave_policy"}

# Per-intent mutation/creation toolsets (the trusted core actions).
_INTENT_TOOLS: dict[str, set[str]] = {
    "record_expense": {
        "classify_expense", "create_expense",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "record_cash_purchase": {
        "create_supplier", "create_purchase_bill",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "record_credit_purchase": {
        "create_supplier", "create_purchase_bill",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "record_purchase": {
        "create_supplier", "create_purchase_bill", "create_purchase_order", "get_purchase_order",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "create_purchase_order": {
        "create_supplier", "create_purchase_order", "get_purchase_order",
    },
    "update_document_status": {
        "update_document_status", "get_invoice", "get_purchase_bill", "get_purchase_order",
        "get_quotation", "get_supplier", "get_customer",
    },
    "record_cash_sale": {"create_customer", "record_cash_sale"},
    "record_credit_sale": {
        "create_customer", "create_invoice",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "record_sale": {
        "create_customer", "create_invoice",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "create_invoice": {
        "create_customer", "create_invoice",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "create_quotation": {"create_customer", "create_quotation"},
    "convert_quotation": {
        "create_invoice", "prepare_journal", "validate_journal", "post_journal",
    },
    "create_credit_note": {
        "create_credit_note", "prepare_journal", "post_journal",
    },
    "create_purchase_return": {
        "create_purchase_return", "prepare_journal", "post_journal",
    },
    "record_receipt": {
        "record_customer_receipt", "prepare_journal", "post_journal",
    },
    "record_payment": {
        "record_supplier_payment", "prepare_journal", "post_journal",
    },
    "record_expense_payment": {
        "record_expense_payment", "prepare_journal", "post_journal",
    },
    "record_bank_transfer": {
        "record_bank_transfer", "prepare_journal", "post_journal",
    },
    "create_bank_account": {"create_bank_account"},
    "register_fixed_asset": {
        "register_fixed_asset", "prepare_journal", "post_journal",
    },
    "create_compound_journal": {
        "create_compound_journal",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "dispose_fixed_asset": {
        "dispose_fixed_asset", "prepare_journal", "post_journal",
    },
    "record_asset_depreciation": {
        "record_asset_depreciation", "prepare_journal", "post_journal",
    },
    "impair_fixed_asset": {
        "impair_fixed_asset", "ensure_ifrs_accounts", "prepare_journal", "post_journal",
    },
    "revalue_fixed_asset": {
        "revalue_fixed_asset", "ensure_ifrs_accounts", "prepare_journal", "post_journal",
    },
    # Payroll: a run posts ONE journal for the whole roster; a single payment
    # settles one employee's accrual.  Both live under this intent so a plan
    # that names either tool reconciles here and inherits the confirmation
    # gate (planner._CONFIRMATION_INTENTS).
    "run_payroll": {
        "run_payroll", "pay_employee_salary",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "create_product": {"create_product"},
    "update_product": {"update_product", "search_product"},
    "delete_product": {"delete_product", "search_product"},
    "create_service": {"create_service"},
    "update_service": {"update_service", "search_service"},
    "delete_service": {"delete_service", "search_service"},
    # Projects: a non-financial record, so no journal helper and no
    # confirmation gate — but it needs its OWN intent, otherwise the request
    # fell through to intent=unknown, no field ladder existed, and the model
    # invented the call until the DB refused `project_code` (production
    # 2026-10-01, project sessions 500d0aa4 / 03221efb).
    "create_project": {"create_project"},
    # Master data / Setup and Operational intents
    "create_account": {"create_account", "search_account", "get_chart_of_accounts"},
    "get_chart_of_accounts": {"get_chart_of_accounts", "search_account"},
    "create_customer": {"create_customer", "search_customer"},
    "create_supplier": {"create_supplier", "search_supplier"},
    "create_employee": {"create_employee", "search_employee"},
    "create_recurring_template": {"create_recurring_template", "get_recurring_templates"},
    # Loans (LLM-delegated route; planner._CONFIRMATION_INTENTS gates them).
    # The loan service builds the amortization schedule and posts the opening
    # journal itself; repayment settles one installment BY NUMBER, so the
    # schedule readers are part of the trusted set.
    "record_loan": {
        "record_loan", "list_loans", "get_loan_schedule",
        "prepare_journal", "validate_journal", "post_journal",
    },
    "record_loan_repayment": {
        "record_loan_repayment", "list_loans", "get_loan_schedule",
        "prepare_journal", "post_journal",
    },
    "configure_tax_profile": {
        "set_organization_tax_profile", "get_organization_tax_profile",
    },
    "get_organization_tax_profile": {
        "get_organization_tax_profile",
    },
    "configure_leave_policy": {
        "set_organization_leave_policy", "get_organization_leave_policy",
    },
    "configure_payroll_policy": {
        "set_organization_leave_policy", "get_organization_leave_policy",
    },
    "configure_einvoicing": {
        "get_einvoicing_status",
        "configure_einvoicing",
        "test_einvoicing_connection",
        "disconnect_einvoicing",
    },
    "get_einvoicing_status": {
        "get_einvoicing_status",
        "test_einvoicing_connection",
    },
    "submit_invoice_to_fbr": {
        "get_einvoicing_status",
        "submit_invoice_to_fbr",
        "get_invoice",
        "search_invoice",
    },
}


def intent_tools(intent: str) -> Set[str]:
    """The TRUSTED core toolset that carries *intent* out (public accessor).

    An intent is not always spelled like its tool: ``record_expense`` is carried
    out by ``create_expense``, and ``record_sale`` / ``record_credit_sale`` by
    ``create_invoice``.  Anything asking "which TOOL performs this intent?" must
    ask here instead of comparing the intent string with a tool slug — that
    comparison silently matched NOTHING for those intents.
    """
    return set(_INTENT_TOOLS.get(intent, set()))


def _lookups_for_intent(intent: str) -> Set[str]:
    """Lookups for the entity types the intent involves."""
    lookups: Set[str] = set()
    if "account" in intent or "chart" in intent:
        lookups |= _ACCOUNT_LOOKUPS
    if any(w in intent for w in (
        "purchase", "expense", "payment", "supplier", "return",
    )):
        lookups |= _SUPPLIER_LOOKUPS | _ACCOUNT_LOOKUPS | _PRODUCT_LOOKUPS
    if any(w in intent for w in (
        "sale", "invoice", "quotation", "receipt", "customer", "credit_note",
    )):
        lookups |= _CUSTOMER_LOOKUPS | _PRODUCT_LOOKUPS | _TAX_LOOKUPS
    if "tax" in intent:
        lookups |= _TAX_LOOKUPS
    if "asset" in intent:
        lookups |= _ASSET_LOOKUPS | _ACCOUNT_LOOKUPS
    if "compound" in intent or "split" in intent:
        lookups |= _ACCOUNT_LOOKUPS | _ASSET_LOOKUPS | _BANK_LOOKUPS | _SUPPLIER_LOOKUPS
    if "payroll" in intent or "salary" in intent:
        # The roster (who is paid), the settlement account, leave policy, and
        # the salary / accrued-salaries ledgers are all needed to carry a run out.
        lookups |= _EMPLOYEE_LOOKUPS | _BANK_LOOKUPS | _ACCOUNT_LOOKUPS | _LEAVE_LOOKUPS
    if "bank" in intent or "transfer" in intent or "receipt" in intent:
        lookups |= _BANK_LOOKUPS
    if "loan" in intent:
        # A loan settles through a bank/cash ledger and posts to its own GL
        # headings — the borrower/lender itself is NOT a customer/supplier
        # master record.
        lookups |= _BANK_LOOKUPS | _ACCOUNT_LOOKUPS
    if intent in ("record_expense", "create_credit_note",
                  "create_purchase_return"):
        lookups |= _ACCOUNT_LOOKUPS
    return lookups


def tools_for_intent(
    intent: str,
    planner_tools: Iterable[str] = (),
) -> Set[str]:
    """The deterministic shortlist for *intent*.

    Always includes every planner-listed tool (the planner is
    authoritative - the shortlist never narrows below it).
    """
    allowed: Set[str] = set(_INTENT_TOOLS.get(intent, set()))
    allowed |= _lookups_for_intent(intent)
    allowed |= set(planner_tools or ())
    return allowed


def excluded_for_intent(
    intent: str,
    planner_tools: Iterable[str] = (),
    all_tools: Iterable[str] = (),
) -> Set[str]:
    """Tools to EXCLUDE for *intent* (complement of the shortlist).

    Read-only/report intents (and any intent without a shortlist) exclude
    nothing - the full toolset is safe there.
    """
    if intent not in _INTENT_TOOLS:
        return set()
    allowed = tools_for_intent(intent, planner_tools)
    return {t for t in (all_tools or ()) if t not in allowed}


# Every lookup slug plus the journal helpers are universally permitted for
# any intent — they never trigger reconciliation or a confirmation conflict.
_LOOKUP_UNIVERSE = (
    _CUSTOMER_LOOKUPS | _SUPPLIER_LOOKUPS | _ACCOUNT_LOOKUPS
    | _PRODUCT_LOOKUPS | _ASSET_LOOKUPS | _BANK_LOOKUPS
    | _EMPLOYEE_LOOKUPS | {"discover_erp_capabilities"}
)
_JOURNAL_HELPERS = {"prepare_journal", "validate_journal", "post_journal"}


def reconcile_intent_with_tools(
    intent: str,
    tool_names: Iterable[str],
    potential_tools: Iterable[str] = (),
) -> tuple[str, set[str]]:
    """FIX-5: align the INTENT with the mutation tools a plan actually runs.

    Returns ``(reconciled_intent, still_unpermitted_tools)``.

    Generic — derived only from the intent→tool table above, NEVER from an
    event-specific template (the "3 computers" incident: reasoning proposed
    ``register_fixed_asset`` while the plan/confirmation intent said
    ``record_expense``; the mismatch made the shortlist refuse the plan's
    own tool at execution).

    * every planned tool already belongs to *intent* (planner-listed tools,
      lookups and journal helpers included) → nothing changes;
    * the tools point at exactly ONE other intent → that intent wins (the
      plan IS the economic event; the intent string must not contradict it);
    * ambiguous / multi-intent / unknown tools are RETURNED as unpermitted —
      the caller decides (never silently executed, never silently dropped).
    """
    tools = set(tool_names or ())
    if not tools:
        return intent, set()
    always = _LOOKUP_UNIVERSE | _JOURNAL_HELPERS
    allowed = tools_for_intent(intent, potential_tools) | always
    extra = tools - allowed
    if not extra:
        return intent, set()
    candidates = [
        i for i, core in _INTENT_TOOLS.items() if extra <= core
    ]
    if len(candidates) == 1 and candidates[0] != intent:
        final = candidates[0]
        allowed_final = tools_for_intent(final, potential_tools) | always
        return final, tools - allowed_final
    return intent, extra
