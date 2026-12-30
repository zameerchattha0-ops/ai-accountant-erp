"""Living Draft State Accumulator (DOC-ACC-2026-V1 Decision 2 Option A).

Constructs and maintains a real-time voucher card preview:
{
    document_type: str,
    voucher_preview: List[VoucherLinePreview],
    counterparty: Optional[LivingDraftCounterparty],
    line_items: List[LivingDraftLineItem],
    total_amount: Optional[float],
    payment_channel: Optional[str],
    bank_name: Optional[str],
    depreciation_schedule: Optional[DepreciationSchedulePreview],
    compliance_notes: List[str],
    status: str,
    missing_fields: List[str],
}

The chat thread remains 100% natural, warm, and conversational while this
living draft state object rides along in the response payload to drive the
interactive UI sidebar/preview pane in real time.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Union
from pydantic import BaseModel, Field

import structlog

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class VoucherLinePreview(BaseModel):
    """A single debit or credit line in the provisional journal voucher preview."""

    account_name: str
    account_code: Optional[str] = None
    debit: float = 0.0
    credit: float = 0.0
    description: Optional[str] = None


class DepreciationSchedulePreview(BaseModel):
    """Depreciation schedule preview for capitalized fixed assets (IAS 16)."""

    useful_life_years: int = Field(default=3, ge=1)
    method: str = "STRAIGHT_LINE"  # STRAIGHT_LINE | REDUCING_BALANCE | NONE
    cost: float = 0.0
    salvage_value: float = 0.0
    depreciable_amount: float = 0.0
    annual_depreciation: float = 0.0
    monthly_depreciation: float = 0.0


class LivingDraftCounterparty(BaseModel):
    """Vendor, customer, or employee entity in the living draft."""

    name: Optional[str] = None
    role: Optional[str] = None  # "supplier" | "customer" | "employee" | "party"
    tax_status: Optional[str] = None  # "REGISTERED_ACTIVE" | "UNREGISTERED" | etc.
    strn: Optional[str] = None
    ntn: Optional[str] = None


class LivingDraftLineItem(BaseModel):
    """Line item within the living draft voucher."""

    description: str
    quantity: float = 1.0
    unit_price: float = 0.0
    total_amount: float = 0.0
    account_name: Optional[str] = None


class FinalizedFact(BaseModel):
    """Fact explicitly established and verified from user input."""
    label: str
    value: str
    verified: bool = True


class ReasoningStep(BaseModel):
    """Accounting standard or policy principle being evaluated."""
    title: str
    description: str
    status: str = "analyzing"  # analyzing | completed | compliant | monitoring


class LivingDraft(BaseModel):
    """Authoritative real-time living draft voucher card preview."""

    document_type: str = "Transaction Draft Voucher"
    voucher_preview: List[VoucherLinePreview] = Field(default_factory=list)
    counterparty: Optional[LivingDraftCounterparty] = None
    line_items: List[LivingDraftLineItem] = Field(default_factory=list)
    total_amount: Optional[float] = None
    currency: str = "PKR"
    payment_channel: Optional[str] = None  # cash | bank_transfer | credit | cheque
    bank_name: Optional[str] = None
    transaction_date: Optional[str] = None
    depreciation_schedule: Optional[DepreciationSchedulePreview] = None
    compliance_notes: List[str] = Field(default_factory=list)
    status: str = "drafting"  # drafting | awaiting_input | ready_for_confirmation | posted
    missing_fields: List[str] = Field(default_factory=list)
    progression_stage: str = "fact_gathering"  # fact_gathering | reasoning | ready_for_execution | posted
    finalized_facts: List[FinalizedFact] = Field(default_factory=list)
    reasoning_steps: List[ReasoningStep] = Field(default_factory=list)
    pending_requirements: List[str] = Field(default_factory=list)
    interactive_artifact: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert living draft model to standard dictionary for JSON responses."""
        return self.model_dump()

    def attach_interactive_artifact(self) -> LivingDraft:
        """Construct and attach interactive in-chat artifact controls."""
        try:
            from app.interactive_artifacts import build_interactive_artifact
            art = build_interactive_artifact(self)
            self.interactive_artifact = art.model_dump()
        except Exception:
            pass
        return self


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def _extract_amount(entities: Dict[str, Any]) -> Optional[float]:
    """Extract numeric transaction amount from various entity aliases."""
    for key in ("amount", "total_amount", "subtotal", "total", "basic_salary", "sales_price"):
        val = entities.get(key)
        if val is not None:
            try:
                num = float(str(val).replace(",", "").strip())
                if num > 0:
                    return num
            except (ValueError, TypeError):
                continue
    return None


def _extract_channel(entities: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """Extract payment channel (cash/bank_transfer/credit/cheque) and bank name."""
    raw_pm = entities.get("payment_method") or entities.get("payment_type") or entities.get("payment_channel")
    channel: Optional[str] = None
    bank_name: Optional[str] = entities.get("bank_name")

    if raw_pm:
        raw_str = str(raw_pm).strip().upper()
        if "CASH" in raw_str:
            channel = "cash"
        elif any(k in raw_str for k in ("BANK", "TRANSFER", "ONLINE", "WIRE")):
            channel = "bank_transfer"
        elif any(k in raw_str for k in ("CREDIT", "PAYABLE", "LATER", "UDHAAR")):
            channel = "credit"
        elif "CHEQUE" in raw_str or "CHECK" in raw_str:
            channel = "cheque"
        else:
            channel = str(raw_pm).lower()

        # Check for known Pakistani banks if not already extracted
        if not bank_name:
            for b_keyword in (
                "Meezan Bank", "Meezan", "HBL", "Habib Bank", "MCB", "UBL",
                "Bank Alfalah", "Alfalah", "Standard Chartered", "Allied Bank",
                "Askari Bank", "Faysal Bank", "Bank Islami", "Soneri Bank"
            ):
                if b_keyword.upper() in raw_str:
                    bank_name = b_keyword
                    channel = "bank_transfer"
                    break

    return channel, bank_name


def _extract_counterparty(intent: str, entities: Dict[str, Any]) -> Optional[LivingDraftCounterparty]:
    """Build counterparty info from entities."""
    name: Optional[str] = None
    role: Optional[str] = None

    c_raw = entities.get("counterparty")
    if isinstance(c_raw, dict):
        name = c_raw.get("name")
        role = c_raw.get("role")
    elif isinstance(c_raw, str) and c_raw.strip():
        name = c_raw.strip()

    if not name:
        for k in ("supplier_name", "vendor_name", "customer_name", "employee_name", "party_name", "name"):
            val = entities.get(k)
            if val and str(val).strip():
                name = str(val).strip()
                if "supplier" in k or "vendor" in k:
                    role = "supplier"
                elif "customer" in k:
                    role = "customer"
                elif "employee" in k:
                    role = "employee"
                break

    if not role:
        low_intent = (intent or "").lower()
        if any(w in low_intent for w in ("sale", "invoice", "receipt", "customer")):
            role = "customer"
        elif any(w in low_intent for w in ("payroll", "employee", "salary")):
            role = "employee"
        else:
            role = "supplier"

    if name:
        return LivingDraftCounterparty(
            name=name,
            role=role,
            tax_status=entities.get("sales_tax_status"),
            strn=entities.get("strn"),
            ntn=entities.get("tax_number"),
        )
    return None


def _extract_line_items(entities: Dict[str, Any], default_amount: Optional[float] = None) -> List[LivingDraftLineItem]:
    """Build line items list from extracted entities."""
    raw_items = entities.get("line_items")
    items: List[LivingDraftLineItem] = []

    if isinstance(raw_items, list) and raw_items:
        for item in raw_items:
            if isinstance(item, dict):
                desc = str(item.get("description") or item.get("name") or "Item").strip()
                qty = float(item.get("quantity") or 1.0)
                unit_price = float(item.get("unit_price") or 0.0)
                tot = float(item.get("amount") or item.get("total_amount") or item.get("line_total") or (qty * unit_price))
                if unit_price == 0.0 and tot > 0 and qty > 0:
                    unit_price = round(tot / qty, 2)
                if tot == 0.0 and default_amount and len(raw_items) == 1:
                    tot = default_amount
                    unit_price = tot / qty if qty else tot
                items.append(LivingDraftLineItem(
                    description=desc,
                    quantity=qty,
                    unit_price=unit_price,
                    total_amount=tot,
                    account_name=item.get("account_name"),
                ))
    if not items:
        desc = (
            entities.get("item_description")
            or entities.get("description")
            or entities.get("asset_name")
            or entities.get("product_name")
            or entities.get("transaction_purpose")
            or entities.get("notes")
        )
        if desc:
            tot = default_amount or 0.0
            qty = float(entities.get("quantity") or 1.0)
            up = tot / qty if qty else tot
            items.append(LivingDraftLineItem(
                description=str(desc).strip(),
                quantity=qty,
                unit_price=up,
                total_amount=tot,
            ))

    return items


def _is_client_advance_receipt(
    intent: str,
    nature: Optional[str],
    entities: Optional[Dict[str, Any]] = None,
) -> bool:
    """True when money is received upfront from a client/customer (IFRS 15 Contract Liability)."""
    intent_low = (intent or "").lower()
    ents = entities or {}
    text = " ".join(
        str(x or "")
        for x in (
            intent,
            nature,
            ents.get("description"),
            ents.get("item_description"),
            ents.get("account_name"),
            ents.get("raw_text"),
            ents.get("notes"),
        )
    ).lower()
    raw_lines = ents.get("line_items") or []
    if isinstance(raw_lines, list):
        text += " " + " ".join(
            f"{li.get('description', '')} {li.get('account_name', '')} {li.get('category', '')}"
            for li in raw_lines
            if isinstance(li, dict)
        ).lower()
    has_deferred = any(
        k in text
        for k in ("deferred revenue", "contract liability", "unearned revenue", "customer advance", "advance from customer", "client paid")
    )
    has_upfront_receipt = any(
        k in text for k in ("upfront", "advance deposit", "retainer received", "before we start")
    ) and any(k in text for k in ("client", "customer", "buyer", "received", "paid"))
    if any(w in intent_low for w in ("purchase", "bill", "vendor", "supplier_payment", "expense")):
        return has_deferred and ("client" in text or "customer" in text)
    return has_deferred or has_upfront_receipt


def _determine_document_type(
    intent: str,
    nature: Optional[str],
    channel: Optional[str],
    entities: Optional[Dict[str, Any]] = None,
) -> str:
    """Determine the standard accounting document voucher title."""
    intent_low = (intent or "").lower()
    nature_up = (nature or "").upper()

    if "impair" in intent_low:
        return "IAS 36 Asset Impairment Voucher"
    if "revalu" in intent_low:
        return "IAS 16 Asset Revaluation Voucher"

    if nature_up in ("OWNER_DRAWING", "EQUITY_DRAWING"):
        if channel == "cash":
            return "Cash Withdrawal Voucher (Owner's Drawing)"
        elif channel in ("bank_transfer", "bank", "cheque"):
            return "Bank Payment Voucher (Owner's Drawing)"
        return "Owner's Drawing Voucher"

    if _is_client_advance_receipt(intent, nature, entities):
        if channel == "cash":
            return "Cash Receipt Voucher (Contract Liability / Advance)"
        elif channel in ("bank_transfer", "bank", "cheque"):
            return "Bank Receipt Voucher (Contract Liability / Advance)"
        return "Customer Advance Receipt (Contract Liability)"

    if "compound" in intent_low or "split" in intent_low or nature_up == "COMPOUND":
        if channel == "cash":
            return "Cash Payment Voucher (Compound Split Journal)"
        elif channel in ("bank_transfer", "bank", "cheque"):
            return "Bank Payment Voucher (Compound Split Journal)"
        return "Compound Split Payment Voucher"

    if "purchase_order" in intent_low:
        return "Purchase Order (Non-Posting Draft)"

    if "quotation" in intent_low or "sales_order" in intent_low:
        return "Sales Quotation / Order (Non-Posting Draft)"

    if nature_up == "FIXED_ASSET" or any(w in intent_low for w in ("fixed_asset", "capital_asset", "depreciation")):
        if channel == "cash":
            return "Cash Payment Voucher (Fixed Asset Capitalization)"
        elif channel in ("bank_transfer", "bank", "cheque"):
            return "Bank Payment Voucher (Fixed Asset Capitalization)"
        elif channel == "credit":
            return "Vendor Bill (Fixed Asset Acquisition on Credit)"
        return "Fixed Asset Capitalization Voucher"

    if any(w in intent_low for w in ("expense", "record_expense")):
        if channel == "cash":
            return "Cash Payment Voucher (Operating Expense)"
        elif channel in ("bank_transfer", "bank"):
            return "Bank Payment Voucher (Operating Expense)"
        elif channel == "credit":
            return "Vendor Bill / Accrued Expense"
        return "Expense Voucher"

    if any(w in intent_low for w in ("purchase", "bill", "vendor")):
        if channel == "cash":
            return "Cash Purchase Voucher"
        elif channel in ("bank_transfer", "bank"):
            return "Bank Payment Voucher (Purchase)"
        elif channel == "credit":
            return "Vendor Bill (Credit Purchase)"
        if "bill" in intent_low:
            return "Vendor Purchase Bill"
        return "Purchase Voucher"

    if any(w in intent_low for w in ("sale", "invoice")):
        if channel == "cash":
            return "Cash Receipt / Direct Sale Voucher"
        elif channel == "credit":
            return "Customer Sales Invoice"
        return "Sales Invoice"

    if any(w in intent_low for w in ("payment", "pay_supplier")):
        return "Supplier Payment Voucher"

    if any(w in intent_low for w in ("receipt", "receive_payment")):
        return "Customer Receipt Voucher"

    if any(w in intent_low for w in ("payroll", "salary")):
        return "Payroll Disbursement Voucher"

    return "Transaction Draft Voucher"


def _generate_voucher_preview(
    *,
    document_type: str,
    nature: Optional[str],
    total_amount: Optional[float],
    channel: Optional[str],
    bank_name: Optional[str],
    counterparty: Optional[LivingDraftCounterparty],
    line_items: List[LivingDraftLineItem],
    entities: Dict[str, Any],
) -> List[VoucherLinePreview]:
    """Synthesize debit/credit double-entry lines for the voucher card preview."""
    _is_non_cash_doc = any(k in document_type.lower() for k in ("impairment voucher", "revaluation voucher"))
    if "Non-Posting" in document_type or (not _is_non_cash_doc and (not total_amount or total_amount <= 0)):
        return []

    lines: List[VoucherLinePreview] = []
    nature_up = (nature or "").upper()
    c_name = counterparty.name if counterparty else None

    # Settlement Account (Credit side for expenses/purchases, Debit side for sales/receipts)
    if channel == "cash":
        settlement_account = "1000 - Cash on Hand"
    elif channel in ("bank_transfer", "cheque", "bank"):
        settlement_account = f"1010 - {bank_name or 'Bank Account'} (Current)"
    elif channel == "credit" or (not channel and ("invoice" in document_type.lower() or "credit sale" in document_type.lower())):
        if "sale" in document_type.lower() or "invoice" in document_type.lower():
            settlement_account = (
                f"1100 - {c_name} (Accounts Receivable)"
                if c_name
                else "1100 - Accounts Receivable"
            )
        else:
            settlement_account = (
                f"2010 - {c_name} (Accounts Payable)"
                if c_name
                else "2010 - Accounts Payable"
            )
    elif not channel and ("purchase bill" in document_type.lower() or "credit purchase" in document_type.lower()):
        settlement_account = (
            f"2010 - {c_name} (Accounts Payable)"
            if c_name
            else "2010 - Accounts Payable"
        )
    else:
        settlement_account = "[Pending Settlement Method]"

    item_desc = line_items[0].description if line_items else "Transaction item"
    raw_splits = entities.get("line_items") or entities.get("disaggregated_items")

    # 0a. OWNER DRAWING / EQUITY WITHDRAWAL
    if nature_up in ("OWNER_DRAWING", "EQUITY_DRAWING") and not (isinstance(raw_splits, list) and len(raw_splits) > 1):
        draw_code = str(entities.get("account_code") or "3010").strip()
        draw_name = str(entities.get("account_name") or "Owner Capital").strip()
        draw_account = (
            f"{draw_code} - {draw_name}"
            if draw_code and not draw_name.startswith(draw_code)
            else draw_name
        )
        settlement_code = (
            "1000"
            if channel == "cash"
            else "1010"
            if channel in ("bank_transfer", "cheque", "bank")
            else None
        )
        lines.append(VoucherLinePreview(
            account_name=draw_account,
            account_code=draw_code or None,
            debit=total_amount,
            credit=0.0,
            description=f"Owner drawing: {item_desc}",
        ))
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            account_code=settlement_code,
            debit=0.0,
            credit=total_amount,
            description=f"Withdrawal via {channel or 'pending channel'}",
        ))
        return lines

    # -0.75. NON-CASH ASSET IMPAIRMENT (IAS 36) / REVALUATION (IAS 16)
    if "impairment voucher" in document_type.lower():
        _carrying = entities.get("carrying_amount") or entities.get("book_value")
        _rec = entities.get("recoverable_amount")
        if _carrying is not None and _rec is not None:
            try:
                _loss = round(max(0.0, float(_carrying) - float(_rec)), 2)
            except (TypeError, ValueError):
                _loss = float(total_amount or 0.0)
        elif entities.get("impairment_loss") is not None:
            try:
                _loss = round(max(0.0, float(entities["impairment_loss"])), 2)
            except (TypeError, ValueError):
                _loss = float(total_amount or 0.0)
        else:
            _loss = float(total_amount or 0.0)

        if _loss > 0:
            _prior_surplus = float(entities.get("revaluation_surplus_balance") or 0.0)
            _oci_used = round(min(_loss, max(0.0, _prior_surplus)), 2)
            _pnl_loss = round(_loss - _oci_used, 2)
            if _oci_used > 0:
                lines.append(VoucherLinePreview(
                    account_name="3300 - Revaluation Surplus (OCI)",
                    account_code="3300",
                    debit=_oci_used,
                    credit=0.0,
                    description=f"OCI surplus offset: {item_desc}",
                ))
            if _pnl_loss > 0:
                lines.append(VoucherLinePreview(
                    account_name="6820 - Impairment Loss on Assets (OCI first if revalued)",
                    account_code="6820",
                    debit=_pnl_loss,
                    credit=0.0,
                    description=f"IAS 36 impairment: {item_desc}",
                ))
            lines.append(VoucherLinePreview(
                account_name="1590 - Accumulated Impairment - PPE",
                account_code="1590",
                debit=0.0,
                credit=_loss,
                description=f"Reduce carrying value: {item_desc}",
            ))
        return lines

    if "revaluation voucher" in document_type.lower():
        _carrying = entities.get("carrying_amount") or entities.get("book_value")
        _fv = entities.get("new_fair_value")
        if _carrying is not None and _fv is not None:
            try:
                _delta = round(float(_fv) - float(_carrying), 2)
            except (TypeError, ValueError):
                _delta = float(total_amount or 0.0)
        elif entities.get("revaluation_delta") is not None:
            try:
                _delta = round(float(entities["revaluation_delta"]), 2)
            except (TypeError, ValueError):
                _delta = float(total_amount or 0.0)
        else:
            _delta = float(total_amount or 0.0)

        if _delta > 0:
            lines.append(VoucherLinePreview(
                account_name="1500 - Property, Plant & Equipment",
                account_code="1500",
                debit=_delta,
                credit=0.0,
                description=f"IAS 16 revaluation adjustment: {item_desc}",
            ))
            lines.append(VoucherLinePreview(
                account_name="3300 - Revaluation Surplus (OCI)",
                account_code="3300",
                debit=0.0,
                credit=_delta,
                description=f"Revaluation surplus (Equity / OCI): {item_desc}",
            ))
        elif _delta < 0:
            _down = round(abs(_delta), 2)
            _prior_surplus = float(entities.get("revaluation_surplus_balance") or 0.0)
            _oci_used = round(min(_down, max(0.0, _prior_surplus)), 2)
            _pnl_loss = round(_down - _oci_used, 2)
            if _oci_used > 0:
                lines.append(VoucherLinePreview(
                    account_name="3300 - Revaluation Surplus (OCI)",
                    account_code="3300",
                    debit=_oci_used,
                    credit=0.0,
                    description=f"OCI surplus reversal: {item_desc}",
                ))
            if _pnl_loss > 0:
                lines.append(VoucherLinePreview(
                    account_name="6820 - Impairment Loss on Assets (P&L)",
                    account_code="6820",
                    debit=_pnl_loss,
                    credit=0.0,
                    description=f"Downward revaluation deficit: {item_desc}",
                ))
            lines.append(VoucherLinePreview(
                account_name="1500 - Property, Plant & Equipment",
                account_code="1500",
                debit=0.0,
                credit=_down,
                description=f"IAS 16 downward revaluation: {item_desc}",
            ))
        return lines

    # -0.5. CUSTOMER ADVANCE / CONTRACT LIABILITY RECEIPT (IFRS 15)
    # Cash/Bank MUST be DEBITED (money in) and Contract Liability CREDITED.
    if "contract liability" in document_type.lower() or "customer advance receipt" in document_type.lower():
        settlement_code = (
            "1000"
            if channel == "cash"
            else "1010"
            if channel in ("bank_transfer", "cheque", "bank")
            else None
        )
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            account_code=settlement_code,
            debit=total_amount,
            credit=0.0,
            description=f"Upfront receipt via {channel or 'pending channel'}",
        ))
        lines.append(VoucherLinePreview(
            account_name="2210 - Contract Liabilities (Deferred Revenue)",
            account_code="2210",
            debit=0.0,
            credit=total_amount,
            description=f"Deferred revenue (IFRS 15): {item_desc}",
        ))
        return lines

    # 0. MULTI-ITEM COMPOUND SPLIT VOUCHER (Phase 4)
    if (isinstance(raw_splits, list) and len(raw_splits) > 1) or "compound" in document_type.lower():
        from app.multi_item_disaggregator import (
            extract_line_item_amount,
            format_item_with_quantity,
        )

        if isinstance(raw_splits, list) and len(raw_splits) > 1:
            _parsed_splits = []
            for item in raw_splits:
                if isinstance(item, dict):
                    i_desc = format_item_with_quantity(
                        str(item.get("description") or "Item").strip(),
                        item.get("quantity"),
                    )
                    i_amt = extract_line_item_amount(item)
                    code = str(item.get("account_code") or "").strip()
                    name = str(item.get("account_name") or item.get("category") or "Expense").strip()
                    low_i = f"{i_desc} {name}".lower()
                    if not code or code in ("6000", "6100", "6200"):
                        if "rent" in low_i:
                            code, name = "6151", "Rent Expense"
                        elif any(k in low_i for k in ("utilit", "electric", "power", "water", "gas", "internet", "broadband", "wifi", "telecom")):
                            code, name = "6140", "Utilities"
                        elif any(k in low_i for k in ("repair", "paint", "clean", "maintenance", "overhaul", "plumb")):
                            code, name = "6170", "Repairs & Maintenance"
                        elif any(k in low_i for k in ("laptop", "computer")):
                            code, name = "1500", "Computer Equipment"
                        else:
                            code, name = "6130", "Office Supplies"
                    _parsed_splits.append((i_desc, i_amt, code, name))

            if _parsed_splits and sum(a for _, a, _, _ in _parsed_splits) <= 0 and total_amount > 0:
                combined_desc = " + ".join(d for d, _, _, _ in _parsed_splits)
                first_code, first_name = _parsed_splits[0][2], _parsed_splits[0][3]
                lines.append(VoucherLinePreview(
                    account_name=f"{first_code} - {first_name}",
                    account_code=first_code,
                    debit=total_amount,
                    credit=0.0,
                    description=f"{combined_desc}: Rs. {total_amount:,.2f}",
                ))
            else:
                for i_desc, i_amt, code, name in _parsed_splits:
                    account_title = f"{code} - {name}"
                    lines.append(VoucherLinePreview(
                        account_name=account_title,
                        account_code=code,
                        debit=i_amt,
                        credit=0.0,
                        description=f"{i_desc}: Rs. {i_amt:,.2f}",
                    ))
            lines.append(VoucherLinePreview(
                account_name=settlement_account,
                debit=0.0,
                credit=total_amount,
                description=f"Compound settlement via {channel or 'bank_transfer'}",
            ))
            return lines

    # 1. FIXED ASSET ACQUISITION
    if nature_up == "FIXED_ASSET" or "Asset" in document_type:
        asset_account = "1500 - Office Equipment / Fixed Assets"
        import re as _re
        for itm in line_items:
            low = itm.description.lower()
            if any(w in low for w in ("mango", "orchard", "bearer plant", "plantation", "vine", "citrus", "olive", "palm", "fruit tree")) or _re.search(r"\btrees?\b", low):
                asset_account = "1580 - Bearer Plants (IAS 16)"
                break
            elif any(w in low for w in ("laptop", "computer", "pc", "server", "macbook")) or _re.search(r"\bit\b", low):
                asset_account = "1510 - Computer & IT Equipment"
                break
            elif any(w in low for w in ("chair", "table", "desk", "furniture", "sofa")):
                asset_account = "1520 - Furniture & Fixtures"
                break
            elif any(w in low for w in ("car", "van", "vehicle", "truck", "bike")):
                asset_account = "1530 - Motor Vehicles"
                break
            elif any(w in low for w in ("machinery", "plant", "generator", "equipment")):
                asset_account = "1540 - Plant & Machinery"
                break

        lines.append(VoucherLinePreview(
            account_name=asset_account,
            debit=total_amount,
            credit=0.0,
            description=f"Capitalization: {item_desc}",
        ))
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            debit=0.0,
            credit=total_amount,
            description=f"Settlement via {channel or 'pending channel'}",
        ))

    # 2. OPERATING EXPENSE
    elif "Expense" in document_type:
        exp_account = entities.get("account_name") or "5000 - General Operating Expenses"
        low = item_desc.lower()
        if any(w in low for w in ("rent", "office rent")):
            exp_account = "5100 - Rent Expense"
        elif any(w in low for w in ("utility", "electricity", "k-electric", "lesco", "internet", "ptcl")):
            exp_account = "5200 - Utilities & Internet Expense"
        elif any(w in low for w in ("stationery", "paper", "supplies", "tea", "refreshment")):
            exp_account = "5300 - Office Supplies & Refreshments"
        elif any(w in low for w in ("travel", "fuel", "fare", "uber", "careem")):
            exp_account = "5400 - Travelling & Conveyance"
        elif any(w in low for w in ("legal", "audit", "consultant", "advisory")):
            exp_account = "5500 - Professional & Legal Fees"
        elif any(w in low for w in ("repair", "paint", "clean", "maintenance", "overhaul", "plumb")):
            exp_account = "5600 - Repairs & Maintenance"

        lines.append(VoucherLinePreview(
            account_name=exp_account,
            debit=total_amount,
            credit=0.0,
            description=f"Expense: {item_desc}",
        ))
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            debit=0.0,
            credit=total_amount,
            description=f"Settlement: {channel or 'pending channel'}",
        ))

    # 3. PURCHASES / INVENTORY
    elif "Purchase" in document_type or "Vendor Bill" in document_type:
        purchase_account = "1200 - Merchandise Inventory" if nature_up == "INVENTORY" else "5010 - Cost of Goods Sold / Purchases"
        lines.append(VoucherLinePreview(
            account_name=purchase_account,
            debit=total_amount,
            credit=0.0,
            description=f"Purchase: {item_desc}",
        ))
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            debit=0.0,
            credit=total_amount,
            description=f"Settlement to {c_name or 'Vendor'}",
        ))

    # 4. SALES / REVENUE
    elif "Sale" in document_type or "Invoice" in document_type:
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            debit=total_amount,
            credit=0.0,
            description=f"Receivable from {c_name or 'Customer'}",
        ))
        lines.append(VoucherLinePreview(
            account_name="4000 - Sales & Services Revenue",
            debit=0.0,
            credit=total_amount,
            description=f"Revenue: {item_desc}",
        ))

    # 5. PAYROLL
    elif "Payroll" in document_type:
        lines.append(VoucherLinePreview(
            account_name="5050 - Salaries & Wages Expense",
            debit=total_amount,
            credit=0.0,
            description=f"Salary for {c_name or 'Employee'}",
        ))
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            debit=0.0,
            credit=total_amount,
            description=f"Salary disbursement via {channel or 'bank transfer'}",
        ))

    # 5b. SUPPLIER PAYMENT (Trade Payables settlement + optional Section 153 WHT)
    elif "supplier payment" in document_type.lower():
        ap_label = (
            f"2010 - {c_name} (Accounts Payable)"
            if c_name
            else "2010 - Accounts Payable"
        )
        settlement_code = (
            "1000"
            if channel == "cash"
            else "1010"
            if channel in ("bank_transfer", "cheque", "bank")
            else None
        )
        lines.append(VoucherLinePreview(
            account_name=ap_label,
            account_code="2010",
            debit=total_amount,
            credit=0.0,
            description=f"Settle payable to {c_name or 'Supplier'}",
        ))
        wht_status_up = str(entities.get("wht_decision") or entities.get("wht_status") or "").upper()
        wht_exempt = entities.get("wht_exempt")
        wht_rate_raw = entities.get("wht_rate_percent")
        try:
            wht_rate = float(wht_rate_raw) if wht_rate_raw is not None else 0.0
        except (TypeError, ValueError):
            wht_rate = 0.0
        if (wht_status_up == "DEDUCT" or wht_exempt is False) and wht_rate > 0:
            wht_amt = round(total_amount * (wht_rate / 100.0), 2)
            net_amt = round(total_amount - wht_amt, 2)
            lines.append(VoucherLinePreview(
                account_name=f"2120 - Withholding Tax Payable u/s 153 ({wht_rate:g}%)",
                account_code="2120",
                debit=0.0,
                credit=wht_amt,
                description=f"Section 153 WHT @ {wht_rate:g}%",
            ))
            lines.append(VoucherLinePreview(
                account_name=settlement_account,
                account_code=settlement_code,
                debit=0.0,
                credit=net_amt,
                description=f"Net payment via {channel or 'pending channel'}",
            ))
        else:
            lines.append(VoucherLinePreview(
                account_name=settlement_account,
                account_code=settlement_code,
                debit=0.0,
                credit=total_amount,
                description=f"Payment via {channel or 'pending channel'}",
            ))

    # Default fallback
    else:
        lines.append(VoucherLinePreview(
            account_name="General Ledger Debits",
            debit=total_amount,
            credit=0.0,
            description=item_desc,
        ))
        lines.append(VoucherLinePreview(
            account_name=settlement_account,
            debit=0.0,
            credit=total_amount,
            description="Offsetting Credit Entry",
        ))

    return lines


def _build_depreciation_schedule(
    nature: Optional[str],
    total_amount: Optional[float],
    entities: Dict[str, Any],
) -> Optional[DepreciationSchedulePreview]:
    """Construct depreciation schedule preview if transaction contains a fixed asset."""
    nature_up = (nature or "").upper()
    fa_cost: Optional[float] = None
    raw_splits = entities.get("line_items") or entities.get("disaggregated_items") or []
    if isinstance(raw_splits, list) and len(raw_splits) > 1:
        from app.multi_item_disaggregator import extract_line_item_amount
        from app.conversational_manager import _match_asset_category

        fa_sum = 0.0
        for ri in raw_splits:
            if isinstance(ri, dict):
                desc = str(ri.get("description") or "")
                is_fa = (
                    str(ri.get("nature") or "").upper() == "FIXED_ASSET"
                    or "IAS 16" in str(ri.get("ifrs_standard") or "").upper()
                    or bool(ri.get("is_fixed_asset"))
                    or _match_asset_category(desc) in ("IT_EQUIPMENT", "FURNITURE", "VEHICLE", "MACHINERY")
                    or str(ri.get("account_code") or "").startswith("15")
                )
                if is_fa:
                    fa_sum += extract_line_item_amount(ri)
        if fa_sum > 0:
            fa_cost = round(fa_sum, 2)

    if nature_up != "FIXED_ASSET" and not fa_cost:
        return None

    cost = fa_cost or total_amount or 0.0
    if cost <= 0:
        return None

    # Useful life
    life_raw = entities.get("useful_life_years") or entities.get("useful_life")
    life_years: int = 3  # standard default
    if life_raw is not None:
        try:
            life_clean = str(life_raw).upper().replace("YEARS", "").replace("YRS", "").strip()
            if life_clean in ("NONE", "0"):
                return None
            life_years = max(1, int(float(life_clean)))
        except (ValueError, TypeError):
            life_years = 3

    # Method
    method_raw = str(entities.get("depreciation_method") or "STRAIGHT_LINE").upper().strip()
    if "REDUCING" in method_raw:
        method = "REDUCING_BALANCE"
    elif "NONE" in method_raw:
        return None
    else:
        method = "STRAIGHT_LINE"

    # Salvage value
    salvage_raw = entities.get("salvage_value") or 0.0
    try:
        salvage = float(str(salvage_raw).replace(",", "").strip())
    except (ValueError, TypeError):
        salvage = 0.0

    depreciable = max(0.0, cost - salvage)
    annual = round(depreciable / life_years, 2)
    monthly = round(annual / 12.0, 2)

    return DepreciationSchedulePreview(
        useful_life_years=life_years,
        method=method,
        cost=cost,
        salvage_value=salvage,
        depreciable_amount=depreciable,
        annual_depreciation=annual,
        monthly_depreciation=monthly,
    )


def _generate_compliance_notes(
    *,
    nature: Optional[str],
    total_amount: Optional[float],
    channel: Optional[str],
    bank_name: Optional[str],
    counterparty: Optional[LivingDraftCounterparty],
    entities: Dict[str, Any],
    document_type: str = "",
) -> List[Dict[str, str]]:
    """Synthesize Pakistan statutory & IFRS compliance notes for the voucher card."""
    notes: List[str] = []
    nature_up = (nature or "").upper()
    doc_low = (document_type or "").lower()
    amt = total_amount or 0.0

    # -1. Non-cash asset impairment (IAS 36) / revaluation (IAS 16)
    if "impairment voucher" in doc_low:
        notes.append(
            "ℹ️ IAS 36 Impairment: Non-cash remeasurement reducing carrying amount to recoverable value (higher of FVLCD and VIU). Consumes any existing OCI revaluation surplus first, excess to P&L."
        )
        return notes
    if "revaluation voucher" in doc_low:
        notes.append(
            "ℹ️ IAS 16 Revaluation: Non-cash adjustment to appraised fair value. Upward surplus goes to Equity (Revaluation Surplus / OCI), not operating revenue."
        )
        return notes

    # 0. Equity withdrawal (Owner's Drawing) - not a business expense or supplier payment
    if nature_up in ("OWNER_DRAWING", "EQUITY_DRAWING"):
        notes.append(
            "ℹ️ Equity Withdrawal (Owner Drawing): Reduces Owner Capital directly - not a P&L expense, so Section 73 / 21(l) expense disallowance and Section 153 WHT do not apply."
        )
        return notes

    # 0b. Customer advance receipt (IFRS 15 Contract Liability) - money IN, not an expense!
    if _is_client_advance_receipt("", nature, entities):
        notes.append(
            "ℹ️ IFRS 15 Contract Liability: Cash received before delivery is Deferred Revenue (not immediate income). Section 73 expense disallowance and supplier WHT do not apply to customer receipts."
        )
        return notes

    # 1. Section 73 & Section 21(l) Cash Limits
    if channel == "cash":
        if nature_up == "FIXED_ASSET" and amt > 250000.0:
            notes.append(
                f"⚠️ Section 73(2)/(3) Alert: Cash payment of PKR {amt:,.0f} exceeds the statutory capital asset limit of PKR 250,000. Depreciation deductions will be entirely disallowed under Income Tax Ordinance 2001 unless paid via crossed cheque or bank transfer."
            )
        elif nature_up == "FIXED_ASSET" and amt > 0:
            notes.append("✓ Section 73 Notice: Cash payment within statutory capital asset limit (up to PKR 250,000).")
        elif nature_up != "FIXED_ASSET" and amt > 50000.0:
            notes.append(
                f"⚠️ Section 73 / 21(l) Warning: Cash expenditure of PKR {amt:,.0f} exceeds the statutory business limit of PKR 50,000. Risk of complete disallowance in tax assessment. Banking channel recommended."
            )
        elif amt == 50000.0:
            notes.append("✓ Section 73 Notice: Cash payment at statutory limit (up to PKR 50,000).")
        elif amt > 0:
            notes.append("✓ Section 73 Notice: Cash payment within statutory limit (under PKR 50,000).")
    elif channel in ("bank_transfer", "cheque"):
        b_label = f" via {bank_name}" if bank_name else ""
        notes.append(f"✓ Section 73 Compliance: Settled through authorized banking channel{b_label} (deductible).")

    # 2. Section 153 Withholding Tax (WHT)
    wht_exempt = entities.get("wht_exempt")
    if wht_exempt is True:
        notes.append("✓ Section 153 Exemption: Valid tax exemption certificate acknowledged (0% withholding).")
    elif amt >= 75000.0 and nature_up != "FIXED_ASSET":
        notes.append("ℹ️ Section 153 WHT: Standard withholding tax applies upon payment settlement to supplier.")

    # 3. IAS 16 Capitalization
    if nature_up == "FIXED_ASSET":
        notes.append("ℹ️ IAS 16 Accounting Policy: Long-term economic benefits verified (> 1 year useful life).")

    return notes


# ---------------------------------------------------------------------------
# Core Entry Point: build_living_draft
# ---------------------------------------------------------------------------

def build_living_draft(
    *,
    intent: str,
    entities: Dict[str, Any],
    missing_fields: Sequence[str] = (),
    nature: Optional[str] = None,
    classification: Optional[Any] = None,
    session_phase: Optional[str] = None,
) -> LivingDraft:
    """Accumulate known facts and construct the real-time living draft voucher card."""
    ents = dict(entities or {})
    total_amount = _extract_amount(ents)
    channel, bank_name = _extract_channel(ents)

    # Nature resolution
    resolved_nature = (
        nature
        or ents.get("transaction_nature")
        or getattr(classification, "transaction_nature", None)
        or ""
    )

    counterparty = _extract_counterparty(intent, ents)
    line_items = _extract_line_items(ents, default_amount=total_amount)
    if len(line_items) > 1 and resolved_nature.upper() not in ("COMPOUND",) and not _is_client_advance_receipt(intent, resolved_nature, ents):
        document_type = _determine_document_type("create_compound_journal", "COMPOUND", channel, ents)
    else:
        document_type = _determine_document_type(intent, resolved_nature, channel, ents)

    voucher_preview = _generate_voucher_preview(
        document_type=document_type,
        nature=resolved_nature,
        total_amount=total_amount,
        channel=channel,
        bank_name=bank_name,
        counterparty=counterparty,
        line_items=line_items,
        entities=ents,
    )

    _is_non_posting_order = any(
        k in (intent or "").lower()
        for k in ("purchase_order", "sales_order", "quotation", "update_purchase_order_status")
    )
    _is_non_cash_remeasure = any(
        k in document_type.lower() for k in ("impairment voucher", "revaluation voucher")
    )
    if _is_non_cash_remeasure and voucher_preview:
        _vp_total = round(sum(float(v.debit or 0.0) for v in voucher_preview), 2)
        if _vp_total > 0:
            total_amount = _vp_total

    depreciation_schedule = (
        None
        if (_is_non_posting_order or _is_non_cash_remeasure)
        else _build_depreciation_schedule(
            nature=resolved_nature,
            total_amount=total_amount,
            entities=ents,
        )
    )

    compliance_notes = _generate_compliance_notes(
        nature="" if _is_non_posting_order else resolved_nature,
        total_amount=total_amount,
        channel=channel,
        bank_name=bank_name,
        counterparty=counterparty,
        entities=ents,
        document_type=document_type,
    )

    cleaned_missing = [str(f).strip() for f in missing_fields if str(f).strip()]

    # Status calculation
    if session_phase == "COMPLETED" or session_phase == "EXECUTING":
        status = "posted"
    elif not cleaned_missing and total_amount and total_amount > 0:
        status = "ready_for_confirmation"
    elif cleaned_missing:
        status = "awaiting_input"
    else:
        status = "drafting"

    tx_date = ents.get("transaction_date") or ents.get("date") or ents.get("expense_date")

    # 1. Finalized facts (strictly only facts confirmed from user inputs)
    finalized_facts: List[FinalizedFact] = []
    if total_amount and total_amount > 0:
        curr = ents.get("currency", "PKR")
        finalized_facts.append(FinalizedFact(
            label="Transaction Amount",
            value=f"{curr} {total_amount:,.2f}",
        ))
    if counterparty and counterparty.name:
        role_label = f" ({counterparty.role.title()})" if counterparty.role else ""
        finalized_facts.append(FinalizedFact(
            label=f"Counterparty{role_label}",
            value=counterparty.name,
        ))
    if channel:
        b_label = f" via {bank_name}" if bank_name else ""
        finalized_facts.append(FinalizedFact(
            label="Settlement Method",
            value=f"{channel.replace('_', ' ').title()}{b_label}",
        ))
    if tx_date:
        finalized_facts.append(FinalizedFact(
            label="Transaction Date",
            value=str(tx_date),
        ))
    if line_items:
        first_desc = line_items[0].description
        if len(line_items) == 1:
            finalized_facts.append(FinalizedFact(
                label="Scope / Item",
                value=f"{line_items[0].quantity:g}x {first_desc}",
            ))
        else:
            finalized_facts.append(FinalizedFact(
                label="Line Items",
                value=f"{len(line_items)} items ({first_desc}, etc.)",
            ))

    # 2. Accounting reasoning steps
    reasoning_steps: List[ReasoningStep] = []
    if _is_non_posting_order:
        reasoning_steps.append(ReasoningStep(
            title="Procurement / Order Workflow (Non-Posting)",
            description="Preparing draft commercial order/quotation - no General Ledger journal or Fixed Asset depreciation is recorded at this stage.",
            status="completed" if not cleaned_missing else "analyzing",
        ))
    elif resolved_nature == "FIXED_ASSET" or "Asset" in document_type:
        reasoning_steps.append(ReasoningStep(
            title="IAS 16 Property, Plant & Equipment",
            description="Evaluating capitalization criteria and useful life depreciation allocation.",
            status="completed" if depreciation_schedule else "analyzing",
        ))
    elif any(w in (intent or "").lower() for w in ("sale", "invoice")):
        reasoning_steps.append(ReasoningStep(
            title="IFRS 15 Revenue Recognition",
            description="Evaluating performance obligations and receivable recognition.",
            status="completed" if not cleaned_missing else "analyzing",
        ))
    else:
        reasoning_steps.append(ReasoningStep(
            title="Double-Entry Accounting Treatment",
            description="Analyzing period matching, expense recognition, and debit/credit ledger impact.",
            status="completed" if not cleaned_missing else "analyzing",
        ))

    if not _is_non_posting_order and total_amount and total_amount > 50000:
        reasoning_steps.append(ReasoningStep(
            title="Section 73 Statutory Cash Limit",
            description="Statutory rule: transactions > PKR 50,000 must settle via banking channel to claim tax deduction.",
            status="compliant" if channel in ("bank_transfer", "bank", "cheque") else ("analyzing" if not channel else "monitoring"),
        ))

    if not _is_non_posting_order and resolved_nature in ("FIXED_ASSET", "OPERATING_EXPENSE") and total_amount and total_amount > 0:
        reasoning_steps.append(ReasoningStep(
            title="Section 153 Withholding Tax",
            description="Evaluating statutory tax deduction applicability on vendor disbursement.",
            status="completed" if ents.get("wht_status") else "analyzing",
        ))

    # 3. Pending requirements
    pending_requirements: List[str] = []
    if not channel and not _is_non_posting_order and not _is_non_cash_remeasure:
        credit_head = (
            "Accounts Receivable"
            if any(w in (intent or "").lower() for w in ("sale", "invoice", "receipt", "quotation"))
            else "Accounts Payable"
        )
        pending_requirements.append(f"Payment settlement method (Cash, Bank Transfer, or On Credit / {credit_head})")
    if not counterparty or not counterparty.name:
        if _is_non_cash_remeasure:
            pass
        elif "sale" in (intent or "").lower() or "invoice" in (intent or "").lower():
            pending_requirements.append("Customer / Client identity")
        elif ("expense" not in (intent or "").lower() and "compound" not in (intent or "").lower() and "split" not in (intent or "").lower() and not bool(ents.get("line_items"))) or channel == "credit":
            pending_requirements.append("Vendor / Supplier identity")
    if not _is_non_posting_order and not _is_non_cash_remeasure and resolved_nature == "FIXED_ASSET" and not ents.get("useful_life_years") and not ents.get("useful_life"):
        pending_requirements.append("Intended useful life (years) for depreciation (norms: IT 3 yrs, vehicles/furniture 5 yrs, machinery 10 yrs)")

    for field_name in cleaned_missing:
        clean_field = field_name.replace("_", " ").title()
        if not any(clean_field.lower() in p.lower() for p in pending_requirements):
            pending_requirements.append(clean_field)

    # 4. Progression stage
    if session_phase in ("COMPLETED", "EXECUTING") or status == "posted":
        progression_stage = "posted"
    elif not pending_requirements and total_amount and total_amount > 0:
        progression_stage = "ready_for_execution"
    elif pending_requirements:
        progression_stage = "fact_gathering"
    else:
        progression_stage = "reasoning"

    draft = LivingDraft(
        document_type=document_type,
        voucher_preview=voucher_preview,
        counterparty=counterparty,
        line_items=line_items,
        total_amount=total_amount,
        currency=ents.get("currency", "PKR"),
        payment_channel=channel,
        bank_name=bank_name,
        transaction_date=str(tx_date) if tx_date else None,
        depreciation_schedule=depreciation_schedule,
        compliance_notes=compliance_notes,
        status=status,
        missing_fields=cleaned_missing,
        progression_stage=progression_stage,
        finalized_facts=finalized_facts,
        reasoning_steps=reasoning_steps,
        pending_requirements=pending_requirements,
    )
    draft.attach_interactive_artifact()
    return draft
