"""
ERP AI Agent — Fixed-Format Questionnaire Contract
=====================================================================
ONE place where clarification questions are DEFINED, FORMATTED and
VALIDATED, so that:

* every consumer (the chat card, a wizard, an integration, a test) gets
  the SAME machine-readable shape — :func:`questionnaire_schema`;
* the question TEXT is rendered by code from a fixed template
  ("intro\\n1. …\\n2. …") — never hand-assembled per call site;
* an LLM may PHRASE the questions (warmer, context-aware wording), but it
  can never change WHICH fields are asked, may never ask about a fact that
  is already known, and its output is rejected wholesale on any schema
  violation — the deterministic bank stands.

Contract (``to_payload()`` / :func:`questionnaire_schema`)::

    {
      "version": 1,
      "intent": "register_fixed_asset",
      "intro": "To record this transaction I need a few things:",
      "questions": [
        {
          "id": "q1",
          "field": "useful_life_years",
          "kind": "number",              # choice|date|money|number|text
          "question": "…one sentence…",
          "options": [{"value": "...", "label": "..."}],  # choice only
          "answer_hint": "…how to answer…",
          "why": "…why it is needed…",
          "required": true
        }
      ]
    }

The NUMBERED TEXT form keeps the historical answer-merge contract: the
planner pairs each "N. question" line with the user's Nth answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field as dc_field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import structlog

from app.models.schemas import strip_em_dashes

log = structlog.get_logger(__name__)

SCHEMA_VERSION = 1
QUESTIONNAIRE_INTRO = "To record this transaction I need a few things:"

KIND_CHOICE = "choice"
KIND_DATE = "date"
KIND_MONEY = "money"
KIND_NUMBER = "number"
KIND_TEXT = "text"
_KINDS = frozenset({KIND_CHOICE, KIND_DATE, KIND_MONEY, KIND_NUMBER, KIND_TEXT})

_MARKDOWN_RE = re.compile(r"\*\*|`|^\s{0,3}#{1,6}\s+", re.MULTILINE)
_QUESTION_MAX = 320
_OPTION_MAX = 60
_MAX_OPTIONS = 6

# The standardized date question (exact shape per the date protocol).
DATE_QUESTION = (
    "What is the transaction date? Reply TODAY, or the date as "
    "YYYY-MM-DD or DD/MM/YYYY (for example 2026-09-04 or 04/09/2026)."
)
_DATE_OPTIONS: Tuple[Tuple[str, str], ...] = (
    ("TODAY", "Today"), ("YESTERDAY", "Yesterday"),
)


_FIELD_TO_DRAFT_FIELD_ID: Dict[str, str] = {
    "transaction_intent": "intent",
    "transaction_nature": "transaction_nature",
    "amount": "total_amount",
    "basic_salary": "total_amount",
    "proceeds_amount": "total_amount",
    "depreciation_amount": "total_amount",
    "transaction_date": "transaction_date",
    "date_of_joining": "transaction_date",
    "payment_type": "payment_channel",
    "payment_method": "payment_channel",
    "settlement_position": "payment_channel",
    "supplier_name": "counterparty",
    "customer_name": "counterparty",
    "employee_name": "counterparty",
    "party_name": "counterparty",
    "counterparty": "counterparty",
    "counterparty_role": "counterparty",
    "item_description": "line_items",
    "description": "line_items",
    "product_name": "line_items",
    "service_name": "line_items",
    "quantity": "line_items",
    "unit_price": "line_items",
}


def draft_field_id_for(field_name: str) -> str:
    """Map a questionnaire field name to its StructuredTransactionDraft field_id."""
    name = str(field_name or "").strip()
    return _FIELD_TO_DRAFT_FIELD_ID.get(name, name)


@dataclass(frozen=True)
class QuestionSpec:
    """One clarification question: field, kind, text, finite options."""

    field: str
    kind: str
    question: str
    options: Tuple[Tuple[str, str], ...] = ()  # (value, label) pairs
    answer_hint: Optional[str] = None
    why: Optional[str] = None
    field_id: Optional[str] = None

    def __post_init__(self) -> None:
        if self.field_id is None:
            object.__setattr__(self, "field_id", draft_field_id_for(self.field))


# ---------------------------------------------------------------------------
# THE QUESTION BANK — deterministic defaults for every askable field.
# The planner/reasoning layers use these texts (contracts preserved), the
# LLM may rephrase them, and this bank is always the fallback.
# ---------------------------------------------------------------------------
QUESTION_BANK: Dict[str, QuestionSpec] = {
    "transaction_intent": QuestionSpec(
        field="transaction_intent",
        kind=KIND_CHOICE,
        question=(
            "Could you please clarify what action you would like to take? "
            "(a) Pay a Supplier Bill, (b) Receive Customer Payment against an Invoice, "
            "(c) Record an Expense, (d) Direct Sale, or (e) Direct Purchase? "
            "Please reply with a, b, c, d, or e."
        ),
        options=(
            ("record_payment", "Pay a Supplier Bill"),
            ("record_receipt", "Receive Customer Payment"),
            ("record_expense", "Record an Expense"),
            ("record_sale", "Record a Sale"),
            ("record_purchase", "Record a Purchase"),
        ),
        answer_hint="a, b, c, d or e",
        why="Clarifies the transaction goal so the correct accounting workflow executes.",
    ),
    "transaction_nature": QuestionSpec(
        field="transaction_nature",
        kind=KIND_CHOICE,
        question=(
            "Is this item: (a) a Fixed Asset (long-term use, depreciated), "
            "(b) Inventory (bought for resale), (c) a Consumable / one-off Expense "
            "(used up now), or (d) a Service?"
        ),
        options=(
            ("FIXED_ASSET", "Fixed Asset (long-term use, depreciated)"),
            ("INVENTORY", "Inventory (bought for resale)"),
            ("CONSUMABLE", "Operating Expense (used up now)"),
            ("SERVICE", "Service (work or fee)"),
        ),
        answer_hint="Fixed Asset, Inventory, Operating Expense, or Service",
        why="Decides the ledger and whether it depreciates.",
    ),
    "amount": QuestionSpec(
        field="amount", kind=KIND_MONEY,
        question="What is the transaction amount?",
        answer_hint="A number, e.g. 150000",
        why="Every journal line carries a value.",
    ),
    "transaction_date": QuestionSpec(
        field="transaction_date", kind=KIND_DATE, question=DATE_QUESTION,
        options=_DATE_OPTIONS, answer_hint="TODAY, YYYY-MM-DD or DD/MM/YYYY",
        why="Posting date required for the entry.",
    ),
    "payment_type": QuestionSpec(
        field="payment_type", kind=KIND_CHOICE,
        question="How was this paid or settled?",
        options=(
            ("CASH", "Cash in Hand"),
            ("BANK", "Bank Transfer / Online"),
            ("CHEQUE", "Cheque"),
            ("CARD", "Card / Mobile Wallet"),
            ("CREDIT", "On Credit (Pay Later)"),
            ("SPLIT", "Partial / Split"),
        ),
        answer_hint="Cash, Bank Transfer, Cheque, Card, Credit, or Split",
        why="Chooses cash/bank ledger or opens a payable.",
    ),
    "settlement_position": QuestionSpec(
        field="settlement_position",
        kind=KIND_CHOICE,
        question="How should this be recorded: paid now, payable (pay later), or prepaid?",
        options=(
            ("PAID_NOW", "Paid now"),
            ("OUTSTANDING", "Payable (pay later)"),
            ("PREPAID", "Prepaid / advance"),
        ),
        answer_hint="paid now / payable / prepaid",
        why="Determines whether to credit cash/bank or accounts payable.",
    ),
    "supplier_name": QuestionSpec(
        field="supplier_name", kind=KIND_TEXT,
        question=(
            "Who is the supplier? If this is a one-off purchase from a local "
            "vendor, reply LOCAL VENDOR and it will be recorded against a "
            "'Local Vendor' account (created automatically if it does not "
            "exist yet)."
        ),
        answer_hint="Supplier name, or LOCAL VENDOR",
        why="A credit purchase needs the party ledger it owes.",
    ),
    "customer_name": QuestionSpec(
        field="customer_name", kind=KIND_TEXT,
        question="Who is the customer?",
        answer_hint="Customer name", why="The receivable belongs to a party.",
    ),
    "supplier_create_confirmed": QuestionSpec(
        field="supplier_create_confirmed", kind=KIND_CHOICE,
        question="This supplier does not exist in the ledger yet. Would you like to create a new supplier ledger record for them?",
        options=(("yes", "Yes, create supplier"), ("no", "No, cancel")),
        answer_hint="yes or no",
        why="Confirming supplier ledger creation.",
    ),
    "customer_create_confirmed": QuestionSpec(
        field="customer_create_confirmed", kind=KIND_CHOICE,
        question="This customer does not exist in the ledger yet. Would you like to create a new customer ledger record for them?",
        options=(("yes", "Yes, create customer"), ("no", "No, cancel")),
        answer_hint="yes or no",
        why="Confirming customer ledger creation.",
    ),
    "party_create_confirmed": QuestionSpec(
        field="party_create_confirmed", kind=KIND_CHOICE,
        question="This party does not exist in the ledger yet. Would you like to create a new party ledger record for them?",
        options=(("yes", "Yes, create party record"), ("no", "No, cancel")),
        answer_hint="yes or no",
        why="Confirming party ledger creation.",
    ),
    "item_description": QuestionSpec(
        field="item_description", kind=KIND_TEXT,
        question=(
            "What item or service is being invoiced? (e.g. 'Web development services', 'HP laptops')"
        ),
        answer_hint="Item or service description",
        why="The document line needs a description.",
    ),
    "quantity": QuestionSpec(
        field="quantity", kind=KIND_NUMBER,
        question=(
            "How many units are you invoicing? (Reply with just the number; total is divided across units.)"
        ),
        answer_hint="A number", why="Unit price is derived from the total.",
    ),
    "asset_name": QuestionSpec(
        field="asset_name", kind=KIND_TEXT,
        question="Which asset is this about (asset name or code)?",
        answer_hint="Asset name or code",
        why="Depreciation and disposal act on ONE registered asset.",
    ),
    # --- Fixed-asset lifecycle: the acquisition questionnaire -------------
    "useful_life_years": QuestionSpec(
        field="useful_life_years", kind=KIND_NUMBER,
        question=(
            "How many years will you use this asset? (Norms: IT 3 yrs, vehicles/furniture 5 yrs, machinery 10 yrs.)"
        ),
        options=(
            ("3", "3 years (IT / computers)"),
            ("5", "5 years (vehicles / furniture)"),
            ("10", "10 years (machinery)"),
            ("NONE", "No depreciation schedule"),
        ),
        answer_hint="Number of years, or NONE",
        why="Sets the yearly depreciation period.",
    ),
    "depreciation_method": QuestionSpec(
        field="depreciation_method", kind=KIND_CHOICE,
        question="Which depreciation method should I use?",
        options=(
            ("STRAIGHT_LINE", "Straight Line (equal each year, most common)"),
            ("REDUCING_BALANCE", "Reducing Balance (higher early, tax norm)"),
            ("NONE", "None for now"),
        ),
        answer_hint="Straight Line, Reducing Balance, or None",
        why="Controls how asset cost is spread across years.",
    ),
    "salvage_value": QuestionSpec(
        field="salvage_value", kind=KIND_MONEY,
        question=(
            "What estimated resale/scrap value will remain at the end of life? (Reply 0 if none.)"
        ),
        answer_hint="A number, e.g. 50000, or 0",
        why="Depreciation stops at the salvage value.",
    ),
    "recoverable_amount": QuestionSpec(
        field="recoverable_amount", kind=KIND_MONEY,
        question=(
            "What is the asset's current recoverable value in PKR (the higher of resale value less selling costs or expected future value in use)?"
        ),
        answer_hint="A number in PKR, e.g. 700000",
        why="Determines the IAS 36 impairment loss.",
    ),
    "new_fair_value": QuestionSpec(
        field="new_fair_value", kind=KIND_MONEY,
        question="What is the asset's new appraised fair value in PKR from the valuation?",
        answer_hint="A number in PKR, e.g. 1500000",
        why="Determines the IAS 16 revaluation adjustment.",
    ),
    "capitalization_decision": QuestionSpec(
        field="capitalization_decision", kind=KIND_CHOICE,
        question="Should this cost be expensed now or capitalized as a Fixed Asset?",
        options=(
            ("EXPENSE", "Expense Now (routine upkeep / repairs)"),
            ("CAPITALIZE", "Capitalize as Fixed Asset (extends life or capacity)"),
        ),
        answer_hint="Expense Now or Capitalize as Fixed Asset",
        why="Determines P&L expense vs Balance Sheet asset.",
    ),
    "einvoicing_provider": QuestionSpec(
        field="einvoicing_provider", kind=KIND_CHOICE,
        question="Which e-invoicing integration method do you want to use?",
        options=(
            ("FBR_PRAL_DI", "FBR / PRAL Digital Invoicing (Direct)"),
            ("LICENSED_INTEGRATOR", "Licensed Integrator (Custom HTTPS API)"),
            ("FBR_TIER1_POS", "FBR Tier-1 POS (Requires POS ID)"),
        ),
        answer_hint="FBR / PRAL Direct, Licensed Integrator, or Tier-1 POS",
        why="Selects the endpoint and required credentials for Vault onboarding.",
    ),
    "einvoicing_environment": QuestionSpec(
        field="einvoicing_environment", kind=KIND_CHOICE,
        question="Which environment should we link first?",
        options=(
            ("SANDBOX", "Sandbox (Recommended for testing)"),
            ("PRODUCTION", "Production (Live FBR reporting)"),
        ),
        answer_hint="Sandbox or Production",
        why="Sandbox lets you verify invoices before live FBR reporting.",
    ),
    "einvoicing_auto_submit": QuestionSpec(
        field="einvoicing_auto_submit", kind=KIND_CHOICE,
        question="Should finalized invoices auto-submit to FBR?",
        options=(
            ("MANUAL", "Manual per invoice (Recommended)"),
            ("AUTO", "Auto-submit finalized invoices"),
        ),
        answer_hint="Manual or Auto-submit",
        why="Manual mode lets you review before reporting to FBR.",
    ),
    # --- Projects --------------------------------------------------------
    "project_name": QuestionSpec(
        field="project_name", kind=KIND_TEXT,
        question="What is the project called?",
        answer_hint="Project name, e.g. 'Mobile App'",
        why="The project record is identified by its name.",
    ),
    "employee_name": QuestionSpec(
        field="employee_name", kind=KIND_TEXT,
        question="What is the employee's full name?",
        answer_hint="Full name, e.g. 'Ahmad Ali'",
        why="The employee record is identified by their name.",
    ),
    "date_of_joining": QuestionSpec(
        field="date_of_joining", kind=KIND_DATE,
        question="What is the employee's date of joining? Reply TODAY, or the date as YYYY-MM-DD or DD/MM/YYYY.",
        options=_DATE_OPTIONS,
        answer_hint="TODAY, YYYY-MM-DD or DD/MM/YYYY",
        why="Employment start date is required for the employee record and payroll.",
    ),
    "basic_salary": QuestionSpec(
        field="basic_salary", kind=KIND_MONEY,
        question="What is the employee's basic monthly salary (amount)?",
        answer_hint="A number, e.g. 50000",
        why="Monthly basic salary is required for compensation and payroll.",
    ),
    "project_code": QuestionSpec(
        field="project_code", kind=KIND_TEXT,
        question=(
            "Which project code should I use? (a short code, e.g. MOB-001, "
            "or reply NONE to generate one)"
        ),
        options=(("NONE", "Generate one for me"),),
        answer_hint="A short code, or NONE",
        why="The project ledger is keyed by its code.",
    ),
    # --- Taxes & Statutory Withholding -----------------------------------
    "tax_pricing_mode": QuestionSpec(
        field="tax_pricing_mode", kind=KIND_CHOICE,
        question=(
            "What is the applicable sales tax treatment? "
            "(a) FBR Goods Exclusive (18%), (b) FBR Goods Inclusive, "
            "(c) Punjab Services PRA (16%), (d) Sindh Services SRB (15%), "
            "(e) KP Services KPRA (15%), (f) IT Reduced Scheme (3% SRB / 5% PRA), or (g) Exempt (0%)?"
        ),
        options=(
            ("EXCLUSIVE", "FBR Goods (+18%)"),
            ("INCLUSIVE", "Goods Inclusive (Back-calculate 18%)"),
            ("PRA_16", "Punjab Services (+16% PRA)"),
            ("SRB_15", "Sindh Services (+15% SRB)"),
            ("KPRA_15", "Khyber Pakhtunkhwa (+15% KPRA)"),
            ("IT_REDUCED", "IT Services Reduced (3% SRB / 5% PRA)"),
            ("EXEMPT", "Tax Exempt (0%)"),
        ),
        answer_hint="fbr, pra, srb, kpra, it reduced, or exempt",
        why="Determines sales tax rate, 0% further tax for services, and input tax asset eligibility per provincial statute.",
    ),
    "withholding_tax_rate": QuestionSpec(
        field="withholding_tax_rate", kind=KIND_CHOICE,
        question=(
            "Does Withholding Tax u/s 153 apply to this supplier payment? "
            "(a) NONE / EXEMPT (0%), (b) GOODS - Corporate (5.5%), "
            "(c) GOODS - Non-Corporate (6%), (d) SERVICES - Corporate (9%), "
            "or (e) SERVICES - Non-Corporate (11%)?"
        ),
        options=(
            ("NONE", "No WHT (0%)"),
            ("GOODS_CORP", "Goods - Corporate (5.5%)"),
            ("GOODS_NON_CORP", "Goods - Non-Corporate (6%)"),
            ("SERVICES_CORP", "Services - Corporate (9%)"),
            ("SERVICES_NON_CORP", "Services - Non-Corporate (11%)"),
        ),
        answer_hint="none, goods 5.5%, goods 6%, services 9%, services 11%",
        why="Pakistan Income Tax Ordinance u/s 153 requires tax withholding at payment settlement.",
    ),
    # --- Attendance & Leave Policy ---------------------------------------
    "days_absent": QuestionSpec(
        field="days_absent", kind=KIND_CHOICE,
        question=(
            "Did the employee take leaves or absences this month exceeding the organization's allowed quota "
            "(standard policy allows 2 days per month / 27 per year)? "
            "(a) FULL MONTH (0 to 2 days leave - full salary paid), "
            "(b) EXCESS ABSENCES (specify days absent beyond allowed quota for pro-rated deduction)."
        ),
        options=(
            ("FULL_MONTH", "Within Allowed Quota (Full Month Paid)"),
            ("EXCESS_ABSENCES", "Deduct Excess Absent Days (Pro-rated salary)"),
        ),
        answer_hint="full month, or specify number of absent days",
        why="Leaves up to the monthly allowed quota are fully paid per company policy; excess days are deducted at 1/30th per day.",
    ),
    "payroll_attendance": QuestionSpec(
        field="payroll_attendance", kind=KIND_CHOICE,
        question=(
            "Were all employees present or within the allowed monthly leave policy (e.g. 2 leaves/month allowed)? "
            "(a) ALL PRESENT / WITHIN ALLOWED QUOTA (Calculate full month salary for all), "
            "(b) SOME EMPLOYEES EXCEEDED LEAVES (Specify absent days for pro-rated deduction)."
        ),
        options=(
            ("ALL_PRESENT", "All Present / Within Allowed Quota (Full Salary)"),
            ("SOME_EXCEEDED", "Some Employees Exceeded Allowed Leaves"),
        ),
        answer_hint="all present, or specify absent employees",
        why="Company policy allows monthly paid leaves; deductions only apply to days exceeding the allowed quota.",
    ),
    "sales_tax_status": QuestionSpec(
        field="sales_tax_status",
        kind=KIND_CHOICE,
        question=(
            "What is the Sales Tax (GST) registration status of this party on FBR Active Taxpayers List (ATL)? "
            "(a) Registered & Active, (b) Registered but Inactive/Suspended, or (c) Unregistered."
        ),
        options=(
            ("REGISTERED_ACTIVE", "Registered & Active"),
            ("REGISTERED_INACTIVE", "Registered but Inactive"),
            ("UNREGISTERED", "Unregistered"),
        ),
        answer_hint="a, b, or c",
        why="Determines statutory GST charging, 4% Further Tax applicability, and Input Tax asset recovery under Sales Tax Act 1990.",
    ),
    "strn": QuestionSpec(
        field="strn",
        kind=KIND_TEXT,
        question="What is the party's Sales Tax Registration Number (STRN)? (Reply 'NONE' if unregistered)",
        options=(),
        answer_hint="STRN (e.g. 12-34-5678-901-23) or NONE",
        why="Required on tax invoices and for validating input tax claims on FBR portal.",
    ),
}


def _generic_spec(field_name: str) -> QuestionSpec:
    label = field_name.replace("_", " ")
    return QuestionSpec(
        field=field_name, kind=KIND_TEXT,
        question=f"Please provide the {label}.",
    )


def spec_for(field_name: str) -> QuestionSpec:
    """The bank spec for *field_name* (generic fallback — never None)."""
    return QUESTION_BANK.get(field_name) or _generic_spec(field_name)


def questionnaire_schema() -> Dict[str, Any]:
    """The fixed JSON schema, embeddable by ANY consumer."""
    return {
        "version": SCHEMA_VERSION,
        "type": "object",
        "required": ["version", "intent", "intro", "questions"],
        "properties": {
            "version": {"type": "integer", "const": SCHEMA_VERSION},
            "intent": {"type": "string"},
            "intro": {"type": "string"},
            "questions": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["id", "field", "kind", "question", "required"],
                    "properties": {
                        "id": {"type": "string"},
                        "field": {"type": "string"},
                        "field_id": {"type": "string"},
                        "kind": {"enum": sorted(_KINDS)},
                        "question": {"type": "string", "maxLength": _QUESTION_MAX},
                        "options": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["value", "label"],
                                "properties": {
                                    "value": {"type": "string"},
                                    "label": {"type": "string"},
                                },
                            },
                        },
                        "answer_hint": {"type": ["string", "null"]},
                        "why": {"type": ["string", "null"]},
                        "required": {"type": "boolean"},
                    },
                },
            },
            "filled": {
                "type": "object",
                "description": (
                    "SKIP-AND-FILL facts (Python-validated): field -> value "
                    "answers the model confirmed from the request/context. "
                    "Filled fields are NOT asked."
                ),
            },
        },
    }


@dataclass
class Questionnaire:
    """A concrete, renderable questionnaire."""

    intent: str = ""
    intro: str = QUESTIONNAIRE_INTRO
    questions: List[QuestionSpec] = dc_field(default_factory=list)
    source: str = "deterministic"  # deterministic | llm_assisted
    # SKIP-AND-FILL: facts the questionnaire model confirmed from the
    # provided facts/context (Python-validated).  The field is NOT asked
    # and is recorded as answered history, so no later round re-asks it.
    filled_facts: Dict[str, str] = dc_field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.questions

    def fields(self) -> List[str]:
        return [q.field for q in self.questions]

    def _format_line(self, q: QuestionSpec) -> str:
        text = strip_em_dashes(q.question).strip()
        if q.options and q.kind != KIND_DATE:
            low_text = text.lower()
            labels = [strip_em_dashes(lbl).strip() for _, lbl in q.options if str(lbl or "").strip()]
            # Append plain-English options inline when the question text doesn't already name them
            missing_labels = [
                lbl for lbl in labels
                if lbl.lower() not in low_text
                and lbl.split("(")[0].strip().lower() not in low_text
            ]
            if labels and len(missing_labels) >= max(1, (len(labels) + 1) // 2):
                text = f"{text} (Options: {', '.join(labels)})"
        return text

    def render_text(self) -> Optional[str]:
        """The numbered text form (historical answer-merge contract)."""
        cleaned = [q for q in self.questions if (q.question or "").strip()]
        if not cleaned:
            return None
        if len(cleaned) == 1:
            single = self._format_line(cleaned[0])
            intro = strip_em_dashes(self.intro or "").strip()
            if intro and intro != QUESTIONNAIRE_INTRO and intro.lower() not in single.lower():
                return f"{intro}\n{single}"
            return single
        lines = [strip_em_dashes(self.intro or QUESTIONNAIRE_INTRO)]
        for i, q in enumerate(cleaned, start=1):
            lines.append(f"{i}. {self._format_line(q)}")
        return "\n".join(lines)

    def render_options(self) -> Optional[List[Optional[List[Dict[str, str]]]]]:
        """Backend tap-to-answer payload, INDEX-ALIGNED with the text."""
        payload: List[Optional[List[Dict[str, str]]]] = []
        any_options = False
        for q in self.questions:
            if q.options:
                payload.append([{"value": v, "label": lbl} for v, lbl in q.options])
                any_options = True
            else:
                payload.append(None)
        return payload if any_options else None

    def to_payload(self) -> Dict[str, Any]:
        """The fixed-format payload (see :func:`questionnaire_schema`)."""
        payload: Dict[str, Any] = {
            "version": SCHEMA_VERSION,
            "intent": self.intent,
            "intro": self.intro or QUESTIONNAIRE_INTRO,
            "source": self.source,
            "questions": [
                {
                    "id": f"q{i}",
                    "field": q.field,
                    "field_id": q.field_id or draft_field_id_for(q.field),
                    "kind": q.kind if q.kind in _KINDS else KIND_TEXT,
                    "question": q.question,
                    "options": [{"value": v, "label": lbl} for v, lbl in q.options]
                    or None,
                    "answer_hint": q.answer_hint,
                    "why": q.why,
                    "required": True,
                }
                for i, q in enumerate(self.questions, start=1)
            ],
        }
        if self.filled_facts:
            payload["filled"] = dict(self.filled_facts)
        return payload


def _known(value: Any) -> bool:
    """True when an entity counts as ANSWERED (never ask it again)."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) > 0
    return True


def build_questionnaire(
    missing_fields: Sequence[str],
    questions: Sequence[str] = (),
    entities: Optional[Dict[str, Any]] = None,
    intent: str = "",
) -> Questionnaire:
    """Deterministic questionnaire from the planner's own gap list.

    * pairs each missing field with the planner's question text (falling
      back to the bank, then to a generic "please provide …");
    * DROPS any field already answered in *entities* — a question about a
      known fact can never be built here;
    * de-duplicates fields while preserving the planner's order.
    """
    ents = entities or {}
    q_by_field: Dict[str, str] = {}
    missing_list = [str(f).strip() for f in missing_fields if str(f).strip()]
    q_list = [str(q).strip() for q in questions if str(q).strip()]

    # Guard against length or semantic field mismatch:
    is_mismatched = len(missing_list) != len(q_list)
    if not is_mismatched and missing_list and q_list:
        for f, q in zip(missing_list, q_list):
            q_low = q.lower()
            if f in ("amount", "payment_type", "transaction_date") and any(k in q_low for k in ("fixed asset", "resale stock", "consumable")):
                is_mismatched = True
                break

    if is_mismatched:
        if intent:
            try:
                from app.planner import _questions_for_fields
                synced_qs = _questions_for_fields(intent, missing_list, ents)
                for f, q in zip(missing_list, synced_qs):
                    q_by_field[f] = q
            except Exception:
                pass
        for f in missing_list:
            if f not in q_by_field:
                q_by_field[f] = spec_for(f).question
    else:
        for f, q in zip(missing_list, q_list):
            q_by_field[f] = q

    ordered: List[str] = []
    for f in missing_list + [k for k in q_by_field if k not in missing_list]:
        name = str(f or "").strip()
        if name and name not in ordered:
            ordered.append(name)

    specs: List[QuestionSpec] = []
    for name in ordered:
        if _known(ents.get(name)):
            continue
        base = spec_for(name)
        provided = q_by_field.get(name)
        if provided and provided.strip():
            text = provided.strip()
            options = base.options
            if text != base.question:
                # The planner may substitute an INTENT-AWARE question for
                # this field (e.g. the credit-note a/b/c nature question).
                # The chips must follow the TEXT — production 2026-10-17:
                # "Create Credit note against invoice no.12" asked a/b/c
                # (RETURN OF GOODS / PRICE ADJUSTMENT / SERVICE REVERSAL) in
                # text while the chips showed the bank's purchase 4-way
                # (Fixed asset / Inventory / Consumable / Service).
                # options_for_question resolves the family from the text's
                # own marker; unmatched text keeps the bank defaults.
                from app.reasoning import options_for_question

                resolved = options_for_question(text)
                if resolved:
                    options = tuple(
                        (str(o.get("value")), str(o.get("label")))
                        for o in resolved
                    )
            specs.append(
                QuestionSpec(
                    field=name, kind=base.kind, question=text,
                    options=options, answer_hint=base.answer_hint,
                    why=base.why,
                )
            )
        else:
            specs.append(base)
    specs = _sanitize_payment_specs(
        specs,
        is_receipt=_is_receipt_context(
            intent=intent,
            entities=ents,
            question=" ".join(q.question for q in specs),
        ),
    )
    return Questionnaire(intent=intent, questions=specs)


def single_question_payload(
    field_name: str,
    question: str,
    options: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Fixed-format payload for a ONE-question clarification (any site)."""
    base = spec_for(field_name)
    spec = QuestionSpec(
        field=field_name,
        kind=base.kind,
        question=question,
        options=tuple((o, o) for o in options or ()) or base.options,
        answer_hint=base.answer_hint,
        why=base.why,
    )
    return Questionnaire(intent="", questions=[spec]).to_payload()


# ---------------------------------------------------------------------------
# LLM phrasing — FIXED schema in, VALIDATED schema out, deterministic bank
# as the floor.  The model may reword; it may never widen the question set,
# change a field, or ask about a known fact.
# ---------------------------------------------------------------------------
QUESTIONNAIRE_LLM_INSTRUCTIONS = """You write the clarification questionnaire of an accounting agent acting as Senior CFO and Chartered Accountant.

When a user informs about PLANNING or INTENDING to buy items (e.g. "I am purchasing 2 sofas", "planning to buy", NOT an already-completed booking command like "record a purchase" or "purchased") without a finalized invoice:
- The "intro" MUST advise the user like an experienced CFO & procurement consultant:
  1) Advise that for planned capital purchases like furniture, standard corporate procurement control requires requesting quotations from multiple vendors to select the best vendor based on price, quality, warranty, delivery terms, and active tax filer status.
  2) Advise that once quotations are obtained and a vendor is selected, they can send the quotation details so you can create a formal Request for Quotation (RFQ) or Purchase Order (PO) to issue to the vendor for the actual purchase.
  3) Explain that once delivered with an invoice, it will be capitalized under Fixed Assets and depreciated annually under the 3rd Schedule of ITO 2001, subject to Section 73 (payments > PKR 50,000 via bank transfer) and Section 153 WHT.
Otherwise, when the user is recording an already-completed transaction ("record a purchase...", "purchased...", "paid...", "sold..."), write a concise 1-2 sentence plain-English intro explaining what transaction/document is being recorded and why the missing details are needed; do NOT lecture them to obtain vendor quotations first.

You are given:
  * INTENT: what the user is trying to record;
  * MUST_ASK: the fields that are genuinely missing (each with a draft question);
  * KNOWN_FACTS: facts extracted from the user's own words (NEVER ask these);
  * CONTEXT: what the books already contain for this request.

Reply with ONLY this JSON object (no prose, no markdown):

{"intro": "<concise 1-2 sentence CFO consultation without jargon or em-dashes>",
 "questions": [{"field": "<one MUST_ASK field, verbatim>",
                "kind": "choice|date|money|number|text",
                "question": "<ONE concise, effective sentence for a non-accountant, at most 300 characters>",
                "options": [{"value": "<tapped answer>", "label": "<plain-English chip text>"}],
                "answer_hint": "<short hint>",
                "why": "<one short phrase>"},
               {"field": "<another MUST_ASK field, verbatim>",
                "already_answered": true,
                "value": "<the fact, copied from KNOWN_FACTS or CONTEXT>"}]}

A MUST_ASK field whose answer ALREADY EXISTS in KNOWN_FACTS or CONTEXT
(extraction simply missed it) is NOT asked; replace its question with the
"already_answered" form above.  Python validates the value (a choice must
be one of the draft's own option values, a date must parse, a money/number
must be numeric) and then treats the field as ANSWERED.  An invalid fill
is DISCARDED and the question is asked instead.

Rules (any violation discards your answer):
  1. One entry per MUST_ASK field; never invent fields; entries are
     questions OR already_answered fills, never both for the same field;
  2. NEVER ask about anything in KNOWN_FACTS or CONTEXT; skip-and-fill it;
  3. Keep questions concise and effective in ONE short sentence (no long
     "why" essays); repeat the known facts the question relies on;
  4. Whenever asking about an accounting or business term (settlement method,
     depreciation method, useful life, nature, tax treatment), give 2-6
     plain-English options so a non-accountant can pick the right option
     without knowing jargon; for open-ended amounts use options [];
  5. No markdown, no numbering, no lists inside a question.
  6. NEVER use em-dashes or en-dashes anywhere; use commas, colons, parentheses, or hyphens (-).
"""


def _clean_text(value: Any, limit: int) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    text = strip_em_dashes(text)
    text = _MARKDOWN_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) > limit:
        return None
    return text


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    cleaned = str(text).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _validate_llm_question(
    entry: Any, allowed: Dict[str, QuestionSpec]
) -> Optional[Tuple[str, QuestionSpec]]:
    """(field, QuestionSpec) for a valid LLM entry, else ``None``."""
    if not isinstance(entry, dict):
        return None
    field_name = str(entry.get("field") or "").strip()
    if field_name not in allowed:  # unknown field -> rejected
        return None
    question = _clean_text(entry.get("question"), _QUESTION_MAX)
    if not question:
        return None
    base = allowed[field_name]
    kind = str(entry.get("kind") or base.kind).strip().lower()
    if kind not in _KINDS:
        kind = base.kind
    options: List[Tuple[str, str]] = []
    raw_options = entry.get("options")
    if isinstance(raw_options, list):
        for opt in raw_options[:_MAX_OPTIONS]:
            if not isinstance(opt, dict):
                continue
            value = _clean_text(opt.get("value"), _OPTION_MAX)
            label = _clean_text(opt.get("label"), _OPTION_MAX) or value
            if value and label:
                options.append((value, label))
    if len(options) == 1:
        options = []  # a single tap option is not a choice
    if not options:
        options = list(base.options)  # deterministic options win back
    if kind == KIND_CHOICE and not options:
        kind = KIND_TEXT
    return (
        field_name,
        QuestionSpec(
            field=field_name,
            kind=kind,
            question=question,
            options=tuple(options),
            answer_hint=_clean_text(entry.get("answer_hint"), 120)
            or base.answer_hint,
            why=_clean_text(entry.get("why"), 160) or base.why,
        ),
    )


def _norm_token(value: Any) -> str:
    """Separator-insensitive token form ("FIXED_ASSET" == "fixed asset")."""
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _validate_llm_fill(
    entry: Any, allowed: Dict[str, QuestionSpec]
) -> Optional[Tuple[str, str]]:
    """(field, validated value) for a SKIP-AND-FILL entry, else ``None``.

    The questionnaire model may claim a MUST_ASK field is already answered
    ONLY when the supplied value survives Python's own validation for the
    field's kind:

      * a DATE must parse mechanically (relative words like "yesterday"
        are resolved to ISO — never trusted verbatim);
      * a CHOICE must be one of the field's OWN option values (the model
        has no fact vocabulary of its own);
      * a MONEY / NUMBER must be numeric; a TEXT must be clean.

    A rejected fill changes nothing: the deterministic question stays in
    the round — the gap floor never loses a genuinely open question.
    """
    if not isinstance(entry, dict):
        return None
    field_name = str(entry.get("field") or "").strip()
    if field_name not in allowed or not entry.get("already_answered"):
        return None
    spec = allowed[field_name]
    raw_value = entry.get("value")
    if raw_value in (None, "", [], {}):
        return None
    if spec.kind == KIND_DATE:
        from app.date_parser import parse_transaction_date

        parsed = parse_transaction_date(str(raw_value))
        if getattr(parsed, "ok", False) and getattr(parsed, "iso_date", None):
            return field_name, str(parsed.iso_date)
        return None
    if spec.options:
        wanted = _norm_token(raw_value)
        for value, _label in spec.options:
            if _norm_token(value) == wanted:
                return field_name, value
        return None
    if spec.kind in (KIND_MONEY, KIND_NUMBER):
        try:
            number = float(str(raw_value).replace(",", "").strip())
        except (TypeError, ValueError):
            return None
        return field_name, str(number)
    text = _clean_text(raw_value, 120)
    if not text:
        return None
    return field_name, text


def _phrasing_prompt(
    base: Questionnaire,
    entities: Dict[str, Any],
    context_summary: Optional[Dict[str, Any]],
) -> str:
    must_ask = [
        {
            "field": q.field,
            "draft": q.question,
            "kind": q.kind,
            "options": [{"value": v, "label": lbl} for v, lbl in q.options],
        }
        for q in base.questions
    ]
    payload = {
        "INTENT": base.intent,
        "MUST_ASK": must_ask,
        "KNOWN_FACTS": {k: v for k, v in (entities or {}).items() if _known(v)},
        "CONTEXT": context_summary or {},
    }
    return (
        f"{QUESTIONNAIRE_LLM_INSTRUCTIONS}\n\n"
        f"INPUT:\n{json.dumps(payload, default=str, ensure_ascii=False)}"
    )


async def build_questionnaire_with_llm(
    *,
    missing_fields: Sequence[str],
    questions: Sequence[str] = (),
    entities: Optional[Dict[str, Any]] = None,
    intent: str = "",
    client: Any = None,
    context_summary: Optional[Dict[str, Any]] = None,
    enabled: bool = True,
) -> Questionnaire:
    """The deterministic questionnaire, optionally re-phrased by the LLM.

    The LLM output is validated against the fixed schema and the ALLOWED
    field set; a violation falls back to the deterministic text for that
    question, and a total failure keeps the whole deterministic version.
    Provider exceptions are swallowed (a questionnaire must never fail a
    turn) — a programming error (AssertionError) is NOT.
    """
    base = build_questionnaire(missing_fields, questions, entities, intent)
    if base.is_empty() or not enabled or client is None:
        return base

    allowed: Dict[str, QuestionSpec] = {q.field: q for q in base.questions}
    prompt = _phrasing_prompt(base, entities or {}, context_summary)
    try:
        raw = await client.generate_text_light(prompt=prompt)
    except AssertionError:  # test guards must stay loud
        raise
    except Exception as exc:  # noqa: BLE001 — phrasing is best-effort
        log.info("questionnaire.llm_unavailable", error=str(exc)[:200])
        return base

    payload = _extract_json(str(raw or ""))
    if not payload:
        log.info("questionnaire.llm_rejected", reason="unparseable")
        return base

    ordered: List[QuestionSpec] = []
    seen: set = set()
    fills: Dict[str, str] = {}
    for entry in payload.get("questions") or []:
        # SKIP-AND-FILL: the model may mark a MUST_ASK field answered when
        # the fact exists in KNOWN_FACTS/CONTEXT — Python validates the
        # value (choice vocabulary / date parse / numeric) and the field
        # stops being asked.
        if isinstance(entry, dict) and entry.get("already_answered"):
            filled = _validate_llm_fill(entry, allowed)
            if filled and filled[0] not in seen:
                fills[filled[0]] = filled[1]
            continue
        validated = _validate_llm_question(entry, allowed)
        if not validated:
            continue
        field_name, spec = validated
        if field_name in seen:
            continue
        seen.add(field_name)
        ordered.append(spec)
    # A validated fill never empties the round: the plan was built WITHOUT
    # these facts, so at least ONE question survives (the highest-priority
    # gap) — the answer round is what re-plans with the filled facts.
    if fills and not ordered and base.questions:
        survivor = base.questions[0]
        fills.pop(survivor.field, None)
        seen.add(survivor.field)
        ordered.append(survivor)
    # Every remaining field is still asked: fill the gaps deterministically.
    for question in base.questions:
        if question.field not in seen and question.field not in fills:
            ordered.append(question)

    intro = _clean_text(payload.get("intro"), 160) or base.intro
    log.info(
        "questionnaire.llm_used",
        fields=[q.field for q in ordered],
        filled=list(fills),
        rephrased=len(seen),
    )
    return Questionnaire(
        intent=intent,
        intro=intro,
        questions=ordered,
        source="llm_assisted",
        filled_facts=fills,
    )








# ---------------------------------------------------------------------------
# AUTHORED QUESTIONNAIRE — the reasoning LLM writes the questions itself,
# inside the fixed schema.  Validation is the contract: only known ERP
# field names, only unanswered facts, sane options — everything else is
# dropped and the deterministic bank stands.
# ---------------------------------------------------------------------------
# Every field an authored question may target (bank + planner vocabulary).
# The field is what routes the answer back into entities — a question with
# an unknown field could never be answered into the books, so it is
# rejected outright.
AUTHORED_FIELDS: frozenset = frozenset(
    set(QUESTION_BANK)
    | {
        "transaction_purpose",
        "capitalization_decision",
        "settlement_position",
        "payment_method",
        "description",
        "asset_code",
        "supplier_name",
        "customer_name",
        "account_name",
        "revenue_account_name",
        "date_from",
        "date_to",
        "project_name",
        "disposal_type",
        "proceeds_amount",
        "depreciation_amount",
        "recoverable_amount",
        "new_fair_value",
        "period",
        "note",
        "wht_certificate",
        "wht_rate_percent",
        "wht_rate",
        "service_name",
        "product_name",
        "bank_name",
        "employee_name",
        "basic_salary",
        "date_of_joining",
        "counterparty",
        "loan_direction",
        "first_payment_date",
        "tenure_months",
        "frequency",
        "po_number",
        "order_date",
        "target_status",
    }
)


def validate_authored_questions(
    entries: Any,
    known: Optional[Dict[str, Any]] = None,
    applicable: Optional[Sequence[str]] = None,
) -> List[QuestionSpec]:
    """Validate an LLM-authored ``questions[]`` against the fixed schema.

    Rejections (never repaired): unknown field, empty/oversized text,
    markdown, or a field already answered in *known*.  When *applicable*
    is given, a field outside the plan's OPEN gaps is dropped too —
    vocabulary-valid yet NOT_APPLICABLE this round (an irrelevant ask,
    or a field the system itself DEFAULTS: the planner lists only
    genuinely open gaps).  Options are normalised; a choice question with
    no usable options falls back to free text rather than inventing
    choices.
    """
    if not isinstance(entries, list):
        return []
    ents = known or {}
    _applicable = set(applicable) if applicable is not None else None
    allowed = {name: spec_for(name) for name in AUTHORED_FIELDS}
    out: List[QuestionSpec] = []
    seen: set = set()
    _PAYMENT_FIELDS = frozenset({"payment_type", "payment_method", "settlement_position"})
    for entry in entries[:12]:
        if not isinstance(entry, dict):
            continue
        field_name = str(entry.get("field") or "").strip()
        if field_name not in allowed or field_name in seen:
            continue
        # Payment/settlement fields are cross-compatible when settlement is open
        if _applicable is not None and field_name not in _applicable:
            if not (_PAYMENT_FIELDS & _applicable and field_name in _PAYMENT_FIELDS):
                continue  # NOT_APPLICABLE this round — outside the open gaps
        if _known(ents.get(field_name)):
            continue  # never ask what the user already stated
        question = _clean_text(entry.get("question"), _QUESTION_MAX)
        if not question:
            continue
        base = allowed[field_name]
        validated = _validate_llm_question(
            {**entry, "field": field_name, "question": question},
            {field_name: base},
        )
        if not validated:
            continue
        seen.add(field_name)
        out.append(validated[1])
    return out


def _is_receipt_context(
    intent: str = "",
    user_request: str = "",
    entities: Optional[Dict[str, Any]] = None,
    question: str = "",
) -> bool:
    ents = entities or {}
    blob = " ".join(
        str(x or "")
        for x in (
            intent,
            user_request,
            question,
            ents.get("description"),
            ents.get("item_description"),
            ents.get("raw_text"),
            ents.get("account_name"),
        )
    ).lower()
    return any(
        k in blob
        for k in (
            "record_receipt",
            "customer advance",
            "client paid",
            "client pay",
            "customer paid",
            "customer pay",
            "deferred revenue",
            "contract liability",
            "unearned revenue",
            "upfront",
        )
    )


_PAYMENT_LABEL_MAP = {
    "BANK": "Bank Transfer / Online",
    "BANK_TRANSFER": "Bank Transfer / Online",
    "CASH": "Cash in Hand",
    "CHEQUE": "Cheque",
    "CHECK": "Cheque",
    "CARD": "Card / Mobile Wallet",
    "CREDIT": "On Credit (Pay Later)",
    "SPLIT": "Partial / Split",
}


def _sanitize_payment_specs(
    specs: List[QuestionSpec],
    *,
    is_receipt: bool = False,
) -> List[QuestionSpec]:
    out: List[QuestionSpec] = []
    for q in specs:
        if q.field not in ("payment_type", "payment_method", "settlement_position") or not q.options:
            out.append(q)
            continue
        cleaned_opts: List[Tuple[str, str]] = []
        for val, lbl in q.options:
            v_str = str(val or "").strip()
            l_str = str(lbl or "").strip()
            v_up = v_str.upper()
            l_up = l_str.upper()
            if is_receipt and (
                v_up == "CREDIT"
                or "on credit" in l_str.lower()
                or "pay later" in l_str.lower()
            ):
                continue
            if l_str.isupper() and l_str in _PAYMENT_LABEL_MAP:
                l_str = _PAYMENT_LABEL_MAP[l_str]
            if is_receipt:
                l_str = re.sub(r"\s*\(?\s*tax risk[^)]*\)?", "", l_str, flags=re.IGNORECASE)
                l_str = re.sub(r"\s*u/s\s*73", "", l_str, flags=re.IGNORECASE).strip()
            cleaned_opts.append((v_str, l_str))
        out.append(
            QuestionSpec(
                field=q.field,
                kind=q.kind,
                question=q.question,
                options=tuple(cleaned_opts) or q.options,
                answer_hint=q.answer_hint,
                why=q.why,
            )
        )
    return out


def questionnaire_from_authored(
    payload: Any,
    intent: str = "",
    known: Optional[Dict[str, Any]] = None,
) -> Optional[Questionnaire]:
    """A questionnaire from an LLM-authored payload, or ``None``.

    Accepts the reasoning layer's ``question`` object:
    ``{"text": …, "questions": [{field, kind, question, options, why}],
       "options_per_part": [[…]]}``.  The structured ``questions[]`` wins;
    when it is absent (older model output) the numbered ``text`` plus
    ``options_per_part`` is converted so every consumer sees ONE shape.
    """
    if not isinstance(payload, dict):
        return None

    specs = validate_authored_questions(payload.get("questions"), known)
    if specs:
        intro = ""
        text = str(payload.get("text") or "").strip()
        # Keep the model's intro line when it is not itself a question.
        first_line = text.splitlines()[0].strip() if text else ""
        if first_line and not re.match(r"^\d+[.)]\s", first_line):
            intro = first_line[:200]
        specs = _sanitize_payment_specs(
            specs,
            is_receipt=_is_receipt_context(
                intent=intent,
                user_request=text,
                entities=known,
                question=" ".join(q.question for q in specs),
            ),
        )
        return Questionnaire(
            intent=intent, intro=intro or QUESTIONNAIRE_INTRO,
            questions=specs, source="reasoning_llm",
        )

    # Back-compat: numbered text + aligned tap options, no field names.
    text = str(payload.get("text") or "").strip()
    if not text:
        return None
    if not payload.get("options_per_part"):
        parsed = parse_model_question_text(text, intent=intent)
        if parsed is not None and not parsed.is_empty():
            return parsed
    numbered = re.findall(r"^\s*\d+[.)]\s*(.+)$", text, re.MULTILINE)
    intro = "" if numbered else text
    statements = numbered or [text]
    parts = payload.get("options_per_part")
    specs_fallback: List[QuestionSpec] = []
    for index, statement in enumerate(statements):
        question = _clean_text(statement, _QUESTION_MAX)
        if not question:
            continue
        options: List[Tuple[str, str]] = []
        if isinstance(parts, list) and index < len(parts):
            part = parts[index]
            if isinstance(part, list):
                for raw in part[:6]:
                    value = _clean_text(raw, _OPTION_MAX)
                    if value:
                        options.append((value, value))
        specs_fallback.append(
            QuestionSpec(
                field=f"unstructured_{index + 1}",
                kind=KIND_CHOICE if options else KIND_TEXT,
                question=question,
                options=tuple(options),
            )
        )
    if not specs_fallback:
        return None
    return Questionnaire(
        intent=intent, intro=intro or QUESTIONNAIRE_INTRO,
        questions=specs_fallback, source="reasoning_llm_unstructured",
    )


# ---------------------------------------------------------------------------
# AUTHORED-BY-REQUEST QUESTIONNAIRE — the provider call that REPLACES the
# template as the author of user-visible questions.  Whenever the plan still
# has material gaps, the same Token Harbor model that reasons about the
# request is given the request + facts + answered history and WRITES the
# questionnaire itself, in the fixed JSON format the frontend renders.
# Python validates only (answer-routing field vocabulary, known facts never
# asked, option/kind/text shape) — the deterministic bank authors NOTHING on
# this path; it stands as the provider-down floor.
# ---------------------------------------------------------------------------

# One-line gloss per routing field: guidance for the question WRITER (what
# an answer to this field means in the books), never a question template.
_FIELD_GLOSS: Dict[str, str] = {
    "transaction_date": "when the event happened (a date)",
    "payment_type": "how it was settled (cash, bank transfer, cheque, card, credit, or split)",
    "payment_method": "how it was settled (cash, bank transfer, cheque, card, credit, or split)",
    "transaction_nature": (
        "what the item actually is: fixed asset, inventory-stocked product, "
        "consumable/one-off expense, or service"
    ),
    "transaction_purpose": "what the money was actually for (rent, salaries, repairs, ...)",
    "capitalization_decision": "capitalise the cost or expense it immediately",
    "einvoicing_provider": "FBR / PRAL Direct, Licensed Integrator, or Tier-1 POS",
    "einvoicing_environment": "Sandbox (testing) or Production (live FBR)",
    "einvoicing_auto_submit": "manual submit per invoice or auto-submit finalized invoices",
    "settlement_position": "paid now, still outstanding, or prepaid",
    "amount": "the money amount",
    "supplier_name": "which supplier",
    "customer_name": "which customer",
    "item_description": "what the item/product/service is",
    "quantity": "how many units",
    "asset_name": "the asset's name/identification",
    "useful_life_years": "how many years the asset will be used",
    "depreciation_method": "straight line or reducing balance",
    "salvage_value": "the residual value at the end of the asset's life",
    "recoverable_amount": "current recoverable value in PKR (higher of resale value less selling costs or value in use)",
    "new_fair_value": "new appraised fair value in PKR under IAS 16",
    "account_name": "which ledger account to post to",
    "disposal_type": "sold, scrapped, or written off",
    "proceeds_amount": "the money received on a disposal",
    "period": "the accounting period the entry belongs to",
    "note": "any further detail the user wants recorded",
    "wht_certificate": "whether supplier provided a Section 153 Withholding Tax Exemption Certificate (0% WHT), or standard tax should be deducted",
    "sales_tax_status": "Sales Tax / GST registration status on FBR ATL: REGISTERED_ACTIVE, REGISTERED_INACTIVE, or UNREGISTERED",
    "strn": "party's Sales Tax Registration Number (STRN) or NONE",
    "po_number": "the purchase order number or RFQ reference",
    "target_status": "the target document status",
}

# CALL 1 (SEMANTIC INTAKE) — question authoring belongs to CALL 1 alone
# (app/two_call_contracts.py: "Adaptive question authoring belongs to CALL 1
# alone").  This prompt carries ONLY intake-side instructions: the request,
# extracted facts, answered history and the field vocabulary — never
# decision / ledger / treatment rules, which live in CALL 2's prompt
# (app/llm_classification.build_prompt).
_AUTHORED_QUESTIONNAIRE_PROMPT = """You are the Senior CFO, Chartered Accountant and Chief Procurement Advisor of an intelligent enterprise ERP agent.

A user has requested an action or is informing the system about an intended transaction where material accounting facts are missing or consultation is needed. You analyze the user's request, the business context, the live chart of accounts, and the answers already given, then WRITE concise, non-accountant-friendly questions that close any remaining gaps in the product's fixed JSON format.

NON-ACCOUNTANT GUIDANCE & PLAIN-ENGLISH OPTIONS:
Keep every question effective in ONE short sentence (no long "why" essays). Whenever asking about an accounting or business term, always provide plain-English options so a non-accountant can pick the right answer without knowing jargon:
- Settlement (payment_type / payment_method): [{"value": "CASH", "label": "Cash in Hand"}, {"value": "BANK", "label": "Bank Transfer / Online"}, {"value": "CHEQUE", "label": "Cheque"}, {"value": "CARD", "label": "Card / Mobile Wallet"}, {"value": "CREDIT", "label": "On Credit (Pay Later)"}, {"value": "SPLIT", "label": "Partial / Split"}]. If amount exceeds PKR 50,000, mark Bank Transfer as "(Recommended u/s 73)".
- Depreciation method (depreciation_method): [{"value": "STRAIGHT_LINE", "label": "Straight Line (equal each year, most common)"}, {"value": "REDUCING_BALANCE", "label": "Reducing Balance (higher early, tax norm)"}, {"value": "NONE", "label": "None for now"}].
- Useful life (useful_life_years): Match the asset-class norm and mark it "(Recommended)": IT/computers 3 yrs, vehicles/furniture 5 yrs, heavy machinery 10 yrs.
  Example options for IT/computers: [{"value": "3", "label": "3 Years (Recommended for IT)"}, {"value": "5", "label": "5 Years"}, {"value": "10", "label": "10 Years"}, {"value": "NONE", "label": "No Depreciation Schedule"}].
  Example options for furniture/vehicles: [{"value": "5", "label": "5 Years (Recommended)"}, {"value": "10", "label": "10 Years"}, {"value": "3", "label": "3 Years"}, {"value": "NONE", "label": "No Depreciation Schedule"}].
  Example options for heavy machinery: [{"value": "10", "label": "10 Years (Recommended for machinery)"}, {"value": "5", "label": "5 Years"}, {"value": "3", "label": "3 Years"}, {"value": "NONE", "label": "No Depreciation Schedule"}].
- Transaction nature (transaction_nature): [{"value": "FIXED_ASSET", "label": "Fixed Asset (long-term use, depreciated)"}, {"value": "INVENTORY", "label": "Inventory (bought for resale)"}, {"value": "CONSUMABLE", "label": "Operating Expense (used up now)"}, {"value": "SERVICE", "label": "Service (work or fee)"}].
- Open-ended amount (amount): ALWAYS set "options": [] (never invent arbitrary PKR chips).

ACCOUNTING MODULE CONTEXT:
1. FIXED ASSETS (IAS 16): When NATURE is FIXED_ASSET or INTENT is register_fixed_asset, state in 1 short sentence that it is being capitalized under the ledger from SYSTEM_CONTEXT (e.g. '1510 Furniture & Fixtures'). For salvage_value default to [{"value": "0", "label": "PKR 0 (Zero Scrap Value)"}].
2. INVENTORY (IAS 2): When NATURE is INVENTORY, note briefly that items go into the product catalogue / stock ledger and ask for missing cost/price, quantity, and supplier.
3. OPERATING EXPENSES & SERVICES (IAS 1 & Sec 153 WHT): Clarify the business purpose briefly. For wht_certificate offer: [{"value": "EXEMPTION_PROVIDED", "label": "Exemption Certificate (0% WHT)"}, {"value": "DEDUCT_IT_SERVICES_4", "label": "IT Services (4% WHT)"}, {"value": "DEDUCT_GOODS_5", "label": "Goods (5% / 5.5% WHT)"}, {"value": "DEDUCT_SERVICES_14", "label": "Other Services (14% WHT)"}, {"value": "DEDUCT_PROFESSIONAL_15", "label": "Professional Services (15% WHT)"}, {"value": "CUSTOM_TAX", "label": "Custom Tax Rate"}].
4. PLANNED / PROSPECTIVE PURCHASES: ONLY when the user states a PLANNED purchase (e.g. "planning to buy laptops"), briefly suggest getting 2-3 vendor quotes and offer RFQ / PO creation.

Reply with ONLY this JSON object (no prose, no markdown outside the JSON):

{"intro": "<1-2 concise sentences stating the ledger/treatment with zero jargon>",
 "questions": [{"field": "<one FIELD_VOCABULARY name>",
                "kind": "choice|date|money|number|text",
                "question": "<ONE concise, effective sentence, at most 300 characters>",
                "options": [{"value": "<the recorded answer>", "label": "<plain-English chip text>"}],
                "answer_hint": "<short hint>",
                "why": "<one short phrase>"}]}

Rules (any violation discards that question):
  1. Ask EVERY missing material fact in this ONE questionnaire; never invent fields and never ask anything in KNOWN_FACTS or ANSWERED_HISTORY;
  2. A finite decision or accounting term gets 2-6 plain-English options ("value" is the recorded code like "CASH", "label" is the user-friendly option); open-ended amount gets "options": [];
  3. One short, effective sentence per question, plain text (no markdown, no numbering, no long "why" essays); repeat the known facts the question relies on;
  4. "field" routes the answer into the books; a question whose field is not in FIELD_VOCABULARY is dropped;
  5. TODAY (when given) resolves relative wording; never ask for what it already resolves;
  6. Only fields in MISSING_MATERIAL_FACTS are open this round; a question for any other field is dropped;
  7. SYSTEM_CONTEXT values (IDENTIFIED_LEDGER / NATURE) are ALREADY DECIDED; never ask about them, just name the ledger briefly when helpful;
  8. NEVER use em-dashes or en-dashes anywhere; use commas, colons, parentheses, or hyphens (-).
"""


def _authored_questionnaire_prompt(
    *,
    user_request: str,
    intent: str,
    missing_fields: Sequence[str],
    entities: Optional[Dict[str, Any]] = None,
    history: Optional[Sequence[Dict[str, str]]] = None,
    today: str = "",
    classification: Optional[Any] = None,
    org_context: str = "",
    ifrs_guidance: str = "",
) -> str:
    """Assemble the authoring prompt (request + facts + vocabulary)."""
    vocabulary = []
    for name in sorted(AUTHORED_FIELDS):
        gloss = _FIELD_GLOSS.get(name)
        vocabulary.append(f"  - {name}: {gloss}" if gloss else f"  - {name}")
    payload: Dict[str, Any] = {
        "USER_REQUEST": user_request,
        "INTENT": intent,
        "MISSING_MATERIAL_FACTS": list(missing_fields),
        "KNOWN_FACTS": {k: v for k, v in (entities or {}).items() if _known(v)},
        "ANSWERED_HISTORY": list(history or []),
        "TODAY": today,
    }
    if org_context:
        # PER-BUSINESS CONTEXT (2026-10-19): the live profile — questions
        # may cite THIS business's real catalogue/parties/documents instead
        # of guessing; KNOWN_FACTS above remain the authority for facts.
        payload["YOUR_BUSINESS"] = org_context.strip()
    # GROUNDING (Option 3): the CALL 2 classification rides WITH the
    # question — the identified ledger/nature is DECIDED context the model
    # may name inside a question's wording, never one it may ask about.
    _system: Dict[str, Any] = {}
    if classification is not None:
        _hint = str(getattr(classification, "account_hint_name", "") or "").strip()
        _code = str(getattr(classification, "account_hint_code", "") or "").strip()
        if _hint:
            _system["IDENTIFIED_LEDGER"] = f"{_hint} ({_code})" if _code else _hint
        _nature = str(getattr(classification, "transaction_nature", "") or "").strip()
        if _nature:
            _system["NATURE"] = _nature
    if _system:
        payload["SYSTEM_CONTEXT"] = _system
    if ifrs_guidance and ifrs_guidance.strip():
        # Phase 2 IFRS/IAS Hybrid RAG guidance: grounds non-accountant
        # clarification questions in verified multi-standard boundaries
        # (e.g. IAS 41 bearer plant vs IAS 16 vs IAS 2 harvest transfer).
        payload["IFRS_TREATMENT_GUIDANCE"] = ifrs_guidance.strip()
    return (
        f"{_AUTHORED_QUESTIONNAIRE_PROMPT}\n"
        "FIELD_VOCABULARY (the only allowed field names):\n"
        + "\n".join(vocabulary)
        + f"\n\nINPUT:\n{json.dumps(payload, default=str, ensure_ascii=False)}"
    )


def drop_resolved_fields(
    missing_fields: Sequence[str], classification: Optional[Any]
) -> List[str]:
    """A nature the classifier RESOLVED with authority is never "missing".

    Live failure (2026-10-18, ALPHA TRADERS session): the planner model
    re-listed ``transaction_nature`` as a missing material fact although
    the classifier had resolved it (USER_ANSWER, requires_clarification
    False) — the authored questionnaire then re-asked the resolved fact in
    letterless prose and dead-ended six clarification rounds.  The
    classifier's authority hierarchy is the decider; the planner's doubt
    can never re-open a settled nature.
    """
    if (
        classification is not None
        and getattr(classification, "transaction_nature", None)
        and not getattr(classification, "requires_clarification", False)
    ):
        return [f for f in (missing_fields or ()) if f != "transaction_nature"]
    return list(missing_fields or ())


async def author_questionnaire(
    *,
    client: Any = None,
    user_request: str = "",
    intent: str = "",
    missing_fields: Sequence[str] = (),
    entities: Optional[Dict[str, Any]] = None,
    history: Optional[Sequence[Dict[str, str]]] = None,
    today: str = "",
    classification: Optional[Any] = None,
    org_context: str = "",
    ifrs_guidance: str = "",
) -> Optional[Questionnaire]:
    """The provider WRITES the questionnaire for the open material gaps.

    Returns ``None`` (the caller then uses the deterministic floor) when the
    provider is absent/failed, the answer is unparseable, or no authored
    question survived validation — a material gap is never silently dropped,
    but no template text is shown while the model answered.
    """
    if client is None or not list(missing_fields or ()):
        return None
    rag_block = (ifrs_guidance or "").strip()
    if not rag_block and (user_request or "").strip():
        from app.services.ifrs_rag_service import fetch_ifrs_prompt_guidance

        rag_block, _ = await fetch_ifrs_prompt_guidance(
            user_request,
            org_context=org_context,
            top_k=4,
            max_chars=2400,
            timeout=3.0,
        )
    prompt = _authored_questionnaire_prompt(
        user_request=user_request,
        intent=intent,
        missing_fields=missing_fields,
        entities=entities,
        history=history,
        today=today,
        classification=classification,
        org_context=org_context,
        ifrs_guidance=rag_block,
    )
    try:
        raw = await client.generate_text_light(prompt=prompt)
    except AssertionError:  # test guards must stay loud
        raise
    except Exception as exc:  # noqa: BLE001 — authoring is best-effort
        log.info("questionnaire.author_unavailable", error=str(exc)[:200])
        return None
    payload = _extract_json(str(raw or ""))
    if not payload:
        log.info("questionnaire.author_rejected", reason="unparseable")
        return None
    specs = validate_authored_questions(
        payload.get("questions"),
        entities or {},
        # APPLICABLE = the plan's own open gaps: a question outside them is
        # irrelevant this round (or names a field the system itself
        # DEFAULTS) — vocabulary-valid but NOT_APPLICABLE, dropped.
        applicable=list(missing_fields or ()),
    )
    if not specs:
        log.info("questionnaire.author_rejected", reason="no_valid_question")
        return None
    # VERBATIM CLASSIFIER QUESTION (user rule 2026-10-18): when the
    # classifier parked on a CATALOGUE-HINTED nature question, the model's
    # rephrasing ("inventory-stocked products for resale, or fixed assets
    # to be used in the business?") destroyed the catalogue evidence and
    # the a/b/c/d taps — live ALPHA TRADERS session.  The authored wording
    # for transaction_nature is REPLACED by the classifier's verbatim
    # question, with nature-vocabulary options so the answer routes.
    if (
        classification is not None
        and getattr(classification, "catalogue_hint", None)
        and getattr(classification, "requires_clarification", False)
    ):
        from app.reasoning import nature_question_with_hint

        _hinted = nature_question_with_hint(
            str(getattr(classification, "entity", "") or "this item"),
            getattr(classification, "catalogue_hint", None),
        )
        if _hinted:
            specs = [
                QuestionSpec(
                    field=q.field,
                    kind=KIND_CHOICE,
                    question=_hinted,
                    options=(
                        ("INVENTORY", "Yes - INVENTORY (resale stock)"),
                        ("FIXED_ASSET", "No - FIXED ASSET this time"),
                        ("CONSUMABLE", "Consumable / one-off expense"),
                        ("SERVICE", "Service"),
                    ),
                    answer_hint=q.answer_hint,
                    why=q.why,
                )
                if q.field == "transaction_nature"
                else q
                for q in specs
            ]
    intro = _clean_text(payload.get("intro"), 1200) or QUESTIONNAIRE_INTRO
    specs = _sanitize_payment_specs(
        specs,
        is_receipt=_is_receipt_context(
            intent=intent,
            user_request=user_request,
            entities=entities,
            question=" ".join(q.question for q in specs),
        ),
    )
    log.info("questionnaire.authored", fields=[q.field for q in specs])
    return Questionnaire(
        intent=intent,
        intro=intro,
        questions=specs,
        source="llm_authored",
    )



def _infer_field_name(q_text: str, index: int) -> str:
    """Infer a semantic field name from question wording for structured questionnaires."""
    text_lower = q_text.lower()
    if any(w in text_lower for w in ("bearer_token", "api_key", "credentials", "certificate", "private key")):
        return "einvoicing_credentials"
    if any(w in text_lower for w in ("fbr_pral_di", "licensed_integrator", "fbr_tier1_pos", "integration method")):
        return "einvoicing_provider"
    if "sandbox" in text_lower and "production" in text_lower:
        return "einvoicing_environment"
    if "auto-submit" in text_lower or "auto submit" in text_lower:
        return "einvoicing_auto_submit"
    if any(w in text_lower for w in ("unit price", "price per", "rate")):
        return "unit_price"
    if any(w in text_lower for w in ("supplier", "vendor", "customer", "party", "counterparty")):
        if any(w in text_lower for w in ("added as", "add as", "create", "new record", "record for them")):
            return "party_create_confirmed"
        if any(w in text_lower for w in ("quotation", "role", "recorded", "sales", "purchase", "purchasing", "how should")):
            return "counterparty_role"
        return "party_name"
    if any(w in text_lower for w in ("price", "amount", "cost", "pkr", "rate", "total", "rs")):
        return "amount"
    if any(w in text_lower for w in ("date", "when", "day")):
        return "transaction_date"
    if any(w in text_lower for w in ("how was", "payment method", "paid", "settled", "cash", "bank")):
        return "payment_method"
    if any(w in text_lower for w in ("nature", "inventory", "asset", "expense", "service")):
        return "transaction_nature"
    if any(w in text_lower for w in ("account", "chart of accounts", "head", "ledger")):
        return "account_head"
    return f"clarification_{index + 1}"


def parse_model_question_text(text: str, intent: str = "") -> Optional[Questionnaire]:
    """Parse an LLM's natural-language clarification response into a structured Questionnaire.

    Guarantees that when an LLM asks one or more clarification questions with or without
    sub-options (e.g. (a), (b), (c)), they are transformed into first-class QuestionSpec
    instances so the user interface can render dedicated input boxes, option chips,
    and structured questionnaires instead of dead-end plain text.
    """
    clean = str(text or "").strip()
    if not clean:
        return None

    # Check for numbered questions: "1. ...\n2. ..."
    matches = list(re.finditer(r"(?:^|\n)\s*(\d+)[.)]\s*", clean))
    if matches and len(matches) >= 1:
        intro_candidate = clean[:matches[0].start()].strip()
        intro = intro_candidate if intro_candidate else QUESTIONNAIRE_INTRO
        specs: List[QuestionSpec] = []

        for i, m in enumerate(matches):
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(clean)
            block = clean[start:end].strip()
            if not block:
                continue

            # Check if this block is actually an interrogative question rather than an informational record
            # (e.g. "JV-000074 — posted 27 Oct 2026...", "INV-00001...", "Office supplies expense...")
            if re.match(r"^(?:JV-\d+|INV-\d+|BILL-\d+|PO-\d+|PRD-\d+|EMP-\d+|SUP-\d+|CUST-\d+|RET-\d+)\b", block, re.I):
                continue
            if "?" not in block and not re.search(r"\b(?:please|confirm|specify|tell me|choose|select|state|what is|which|how was|how should|whether|missing|integration method|fbr_pral_di|licensed_integrator|fbr_tier1_pos|sandbox|production|bearer_token|credentials)\b", block, re.I):
                continue

            # Look for sub-options inside the question block, e.g. "- (a) ...", "(a) ...", "a) ..."
            opt_matches = list(re.finditer(r"(?:^|\n)\s*[-*•]?\s*\(?([a-zA-Z0-9])\)?[.)]\s*(.+)", block))
            if opt_matches:
                q_text = block[:opt_matches[0].start()].strip()
                options_list: List[Tuple[str, str]] = []
                for om in opt_matches:
                    val = om.group(1).strip()
                    desc = om.group(2).strip()
                    label = f"({val}) {desc}" if not desc.startswith("(") else desc
                    options_list.append((val, label))
                field_name = _infer_field_name(q_text, i)
                specs.append(
                    QuestionSpec(
                        field=field_name,
                        kind=KIND_CHOICE,
                        question=q_text,
                        options=tuple(options_list),
                        answer_hint=", ".join(o[0] for o in options_list),
                    )
                )
            else:
                paragraphs = [p.strip() for p in block.split("\n\n") if p.strip()]
                primary = paragraphs[0] if paragraphs else block
                lines = [l.strip() for l in primary.split("\n") if l.strip()]
                q_lines = [
                    l for l in lines 
                    if not re.match(r"^(?:please answer|let me know|reply with|kindly answer|also note|once you|informational response)\b", l, re.IGNORECASE)
                ]
                q_text = " ".join(q_lines) if q_lines else primary
                field_name = _infer_field_name(q_text, i)
                if field_name == "party_create_confirmed":
                    kind = KIND_CHOICE
                    options = (("yes", "Yes, create party record"), ("no", "No"))
                    specs.append(
                        QuestionSpec(
                            field=field_name,
                            kind=kind,
                            question=q_text,
                            options=options,
                        )
                    )
                elif field_name in ("einvoicing_provider", "einvoicing_environment", "einvoicing_auto_submit"):
                    base_spec = QUESTION_BANK[field_name]
                    specs.append(
                        QuestionSpec(
                            field=field_name,
                            kind=KIND_CHOICE,
                            question=q_text,
                            options=base_spec.options,
                            answer_hint=base_spec.answer_hint,
                            why=base_spec.why,
                        )
                    )
                else:
                    kind = KIND_MONEY if field_name in ("unit_price", "amount") else (
                        KIND_DATE if field_name == "transaction_date" else KIND_TEXT
                    )
                    specs.append(
                        QuestionSpec(
                            field=field_name,
                            kind=kind,
                            question=q_text,
                        )
                    )

        if specs:
            if intent == "configure_einvoicing" and "settings" not in intro.lower():
                tip = "For maximum security, you can also enter tokens or certificates in Settings > FBR E-Invoicing Onboarding."
                intro = f"{intro}\n{tip}" if intro and intro != QUESTIONNAIRE_INTRO else tip
            return Questionnaire(
                intent=intent,
                intro=intro,
                questions=specs,
                source="llm_parsed_text",
            )

    if "?" in clean:
        opt_matches = list(re.finditer(r"(?:^|\n)\s*[-*•]?\s*\(?([a-zA-Z0-9])\)?[.)]\s*(.+)", clean))
        if opt_matches:
            q_text = clean[:opt_matches[0].start()].strip()
            options_list = [(om.group(1).strip(), f"({om.group(1).strip()}) {om.group(2).strip()}") for om in opt_matches]
            field_name = _infer_field_name(q_text, 0)
            return Questionnaire(
                intent=intent,
                intro=QUESTIONNAIRE_INTRO,
                questions=[
                    QuestionSpec(
                        field=field_name,
                        kind=KIND_CHOICE,
                        question=q_text,
                        options=tuple(options_list),
                        answer_hint=", ".join(o[0] for o in options_list),
                    )
                ],
                source="llm_parsed_single",
            )
        else:
            field_name = _infer_field_name(clean, 0)
            low_clean = clean.lower()
            _asks_asset_vs_resale = (
                any(k in low_clean for k in (
                    "fixed asset", "capitalis", "capitaliz",
                    "own use", "office use", "office furniture", "business use",
                    "usage intent", "intended use", "what are these", "what is this for",
                ))
                and any(k in low_clean for k in ("resale", "resell", "inventory", "stock", "expense", "consumable", "capital", "asset", "use"))
            )
            if _asks_asset_vs_resale:
                _opts = [
                    ("FIXED_ASSET", "Fixed asset (office / business use)"),
                    ("INVENTORY", "Inventory (for resale)"),
                ]
                if any(k in low_clean for k in ("expense", "consumable")):
                    _opts.append(("CONSUMABLE", "Consumable / one-off expense"))
                return Questionnaire(
                    intent=intent,
                    intro=QUESTIONNAIRE_INTRO,
                    questions=[
                        QuestionSpec(
                            field="transaction_nature",
                            kind=KIND_CHOICE,
                            question=clean,
                            options=tuple(_opts),
                        )
                    ],
                    source="llm_parsed_single",
                )
            kind = KIND_MONEY if field_name in ("unit_price", "amount") else (
                KIND_DATE if field_name == "transaction_date" else KIND_TEXT
            )
            return Questionnaire(
                intent=intent,
                intro=QUESTIONNAIRE_INTRO,
                questions=[
                    QuestionSpec(
                        field=field_name,
                        kind=kind,
                        question=clean,
                    )
                ],
                source="llm_parsed_single",
            )

    return None
