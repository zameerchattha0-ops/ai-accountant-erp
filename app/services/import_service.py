"""Local-first, batched, zero-hallucination ERP CSV / Excel import service.

Design invariants:
  - AI ONLY proposes column-to-field header mappings from headers + 5 sample
    rows; every mapped key and target field is strictly whitelisted against
    Pydantic schemas (the LLM never sees full files and never invents numbers).
  - Numeric parsing uses Decimal (2dp) so Trial Balance checks are exact to
    the paisa.
  - Every row has a deterministic idempotency_key = sha256(org:job:row:type),
    and commit_batch processes each transaction individually so retrying a
    partial batch never double-posts already-imported rows.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

import structlog
from pydantic import BaseModel, Field, ValidationError

from app.database import fetch_many, fetch_one, get_service_client, insert_one, update_one

log = structlog.get_logger(__name__)

VALID_ENTITY_TYPES = (
    "CHART_OF_ACCOUNTS",
    "CUSTOMERS",
    "SUPPLIERS",
    "PRODUCTS",
    "OPENING_BALANCES",
    "FIXED_ASSETS",
    "INVOICES",
    "PURCHASE_BILLS",
    "JOURNAL_ENTRIES",
)

MAX_BATCH_SIZE = 100

ENTITY_FIELDS: Dict[str, Tuple[str, ...]] = {
    "CHART_OF_ACCOUNTS": ("code", "name", "account_type", "normal_balance", "parent_code"),
    "CUSTOMERS": (
        "name", "legal_name", "email", "phone", "tax_number", "strn",
        "province", "address", "sales_tax_status", "currency_code", "payment_terms_days",
    ),
    "SUPPLIERS": (
        "name", "legal_name", "email", "phone", "tax_number", "strn",
        "sales_tax_status", "currency_code", "payment_terms_days",
    ),
    "PRODUCTS": (
        "name", "product_code", "description", "unit", "unit_price",
        "cost_price", "is_inventory", "is_stock_tracked", "hs_code", "fbr_uom", "default_sale_type",
    ),
    "OPENING_BALANCES": (
        "account_code", "account_name", "debit", "credit", "description", "transaction_date",
    ),
    "FIXED_ASSETS": (
        "name", "purchase_cost", "transaction_date", "useful_life_years",
        "depreciation_method", "salvage_value", "payment_method",
        "asset_account_name", "supplier_name", "description",
    ),
    "INVOICES": (
        "invoice_ref", "customer_name", "invoice_date", "due_date",
        "description", "quantity", "unit_price", "tax_amount",
        "discount_amount", "currency_code", "notes",
    ),
    "PURCHASE_BILLS": (
        "bill_ref", "supplier_name", "bill_date", "due_date",
        "description", "quantity", "unit_price", "tax_amount",
        "discount_amount", "currency_code", "notes",
    ),
    "JOURNAL_ENTRIES": (
        "voucher_no", "transaction_date", "account_code",
        "description", "debit", "credit", "currency_code",
    ),
}

REQUIRED_FIELDS: Dict[str, Tuple[str, ...]] = {
    "CHART_OF_ACCOUNTS": ("code", "name", "account_type"),
    "CUSTOMERS": ("name",),
    "SUPPLIERS": ("name",),
    "PRODUCTS": ("name",),
    "OPENING_BALANCES": ("account_code",),
    "FIXED_ASSETS": ("name", "purchase_cost"),
    "INVOICES": ("invoice_ref", "customer_name", "description", "unit_price"),
    "PURCHASE_BILLS": ("bill_ref", "supplier_name", "description", "unit_price"),
    "JOURNAL_ENTRIES": ("voucher_no", "account_code"),
}

# Deterministic header alias lookup (covers Tally, QuickBooks, Xero, Odoo, Excel).
_HEADER_ALIASES: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "CHART_OF_ACCOUNTS": {
        "code": ("code", "account code", "acct code", "gl code", "account_code", "number", "acct no"),
        "name": ("name", "account name", "account", "ledger name", "description", "title"),
        "account_type": ("type", "account type", "account_type", "category", "class", "classification"),
        "normal_balance": ("normal balance", "normal_balance", "dr/cr", "balance side"),
        "parent_code": ("parent", "parent code", "parent_code", "group", "parent account"),
    },
    "CUSTOMERS": {
        "name": ("name", "customer", "customer name", "display name", "company", "party name", "client"),
        "legal_name": ("legal name", "legal_name", "registered name", "business name"),
        "email": ("email", "e-mail", "email address"),
        "phone": ("phone", "mobile", "contact", "telephone", "phone number"),
        "tax_number": ("ntn", "tax id", "tax number", "tax_number", "cnic", "ntn/cnic"),
        "strn": ("strn", "gst no", "sales tax reg", "gst number"),
        "province": ("province", "state", "region"),
        "address": ("address", "street", "billing address", "city"),
        "sales_tax_status": ("gst status", "tax status", "sales_tax_status", "registration type"),
        "currency_code": ("currency", "currency_code"),
        "payment_terms_days": ("terms", "payment terms", "credit days", "payment_terms_days"),
    },
    "SUPPLIERS": {
        "name": ("name", "supplier", "supplier name", "vendor", "vendor name", "display name", "party name"),
        "legal_name": ("legal name", "legal_name", "registered name", "business name"),
        "email": ("email", "e-mail", "email address"),
        "phone": ("phone", "mobile", "contact", "telephone", "phone number"),
        "tax_number": ("ntn", "tax id", "tax number", "tax_number", "cnic"),
        "strn": ("strn", "gst no", "sales tax reg", "gst number"),
        "sales_tax_status": ("gst status", "tax status", "sales_tax_status", "filer status"),
        "currency_code": ("currency", "currency_code"),
        "payment_terms_days": ("terms", "payment terms", "credit days", "payment_terms_days"),
    },
    "PRODUCTS": {
        "name": ("name", "product", "product name", "item", "item name", "title"),
        "product_code": ("sku", "code", "product code", "product_code", "item code", "barcode"),
        "description": ("description", "details", "sales description"),
        "unit": ("unit", "uom", "unit of measure"),
        "unit_price": ("price", "unit price", "unit_price", "sale price", "selling price", "rate"),
        "cost_price": ("cost", "cost price", "cost_price", "purchase price", "buying price"),
        "is_inventory": ("is inventory", "track inventory", "is_inventory", "inventory item"),
        "is_stock_tracked": ("track stock", "is_stock_tracked", "stock tracked"),
        "hs_code": ("hs code", "hs_code", "pct code", "hsn"),
        "fbr_uom": ("fbr uom", "fbr_uom"),
        "default_sale_type": ("sale type", "default_sale_type", "fbr sale type"),
    },
    "OPENING_BALANCES": {
        "account_code": ("code", "account code", "account_code", "gl code", "acct code"),
        "account_name": ("account", "account name", "account_name", "ledger", "name"),
        "debit": ("debit", "dr", "opening debit", "debit amount"),
        "credit": ("credit", "cr", "opening credit", "credit amount"),
        "description": ("description", "narration", "memo", "notes"),
        "transaction_date": ("date", "as of", "opening date", "transaction_date", "cutover date"),
    },
    "FIXED_ASSETS": {
        "name": ("name", "asset", "asset name", "equipment", "item"),
        "purchase_cost": ("cost", "purchase cost", "purchase_cost", "amount", "value", "price"),
        "transaction_date": ("date", "purchase date", "acquisition date", "transaction_date"),
        "useful_life_years": ("useful life", "life", "years", "useful_life_years"),
        "depreciation_method": ("method", "depreciation method", "depreciation_method"),
        "salvage_value": ("salvage", "residual", "salvage value", "salvage_value"),
        "payment_method": ("payment", "payment method", "payment_method", "paid via"),
        "asset_account_name": ("account", "asset account", "category", "asset_account_name"),
        "supplier_name": ("supplier", "vendor", "supplier_name"),
        "description": ("description", "notes", "memo"),
    },
    "INVOICES": {
        "invoice_ref": ("invoice no", "invoice number", "invoice_ref", "inv no", "ref", "reference"),
        "customer_name": ("customer", "customer name", "customer_name", "client", "buyer"),
        "invoice_date": ("date", "invoice date", "invoice_date"),
        "due_date": ("due date", "due_date"),
        "description": ("item", "description", "product", "service", "line description"),
        "quantity": ("qty", "quantity"),
        "unit_price": ("unit price", "unit_price", "price", "rate", "amount"),
        "tax_amount": ("tax", "gst", "sales tax", "tax_amount", "vat"),
        "discount_amount": ("discount", "discount_amount"),
        "currency_code": ("currency", "currency_code"),
        "notes": ("notes", "memo"),
    },
    "PURCHASE_BILLS": {
        "bill_ref": ("bill no", "bill number", "bill_ref", "ref", "reference", "vendor invoice"),
        "supplier_name": ("supplier", "supplier name", "supplier_name", "vendor", "vendor name"),
        "bill_date": ("date", "bill date", "bill_date"),
        "due_date": ("due date", "due_date"),
        "description": ("item", "description", "product", "expense", "line description"),
        "quantity": ("qty", "quantity"),
        "unit_price": ("unit price", "unit_price", "price", "rate", "amount"),
        "tax_amount": ("tax", "gst", "sales tax", "tax_amount", "vat"),
        "discount_amount": ("discount", "discount_amount"),
        "currency_code": ("currency", "currency_code"),
        "notes": ("notes", "memo"),
    },
    "JOURNAL_ENTRIES": {
        "voucher_no": ("voucher", "voucher no", "voucher_no", "jv", "journal no", "entry no", "ref"),
        "transaction_date": ("date", "transaction date", "transaction_date", "posting date"),
        "account_code": ("code", "account code", "account_code", "gl code", "acct code"),
        "description": ("description", "narration", "memo", "particulars"),
        "debit": ("debit", "dr", "debit amount"),
        "credit": ("credit", "cr", "credit amount"),
        "currency_code": ("currency", "currency_code"),
    },
}


def _to_decimal(val: Any, default: str = "0.00") -> Decimal:
    if val is None or str(val).strip() == "":
        return Decimal(default)
    cleaned = re.sub(r"[,\s]", "", str(val).strip())
    # Handle accounting parentheses e.g. "(1,200.00)" -> "-1200.00"
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    try:
        return Decimal(cleaned).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValueError(f"Invalid numeric value: {val!r}")


def _to_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None or str(val).strip() == "":
        return default
    s = str(val).strip().lower()
    if s in ("true", "yes", "y", "1"):
        return True
    if s in ("false", "no", "n", "0"):
        return False
    return default


class ChartAccountRow(BaseModel):
    code: str = Field(..., min_length=1, max_length=40)
    name: str = Field(..., min_length=1, max_length=200)
    account_type: str
    normal_balance: Optional[str] = None
    parent_code: Optional[str] = None


class CustomerRow(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    legal_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    tax_number: Optional[str] = None
    strn: Optional[str] = None
    province: Optional[str] = None
    address: Optional[str] = None
    sales_tax_status: Optional[str] = None
    currency_code: str = "PKR"
    payment_terms_days: int = 30


class SupplierRow(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    legal_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    tax_number: Optional[str] = None
    strn: Optional[str] = None
    sales_tax_status: Optional[str] = None
    currency_code: str = "PKR"
    payment_terms_days: int = 30


class ProductRow(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    product_code: Optional[str] = None
    description: Optional[str] = None
    unit: Optional[str] = "pcs"
    unit_price: Decimal = Decimal("0.00")
    cost_price: Optional[Decimal] = None
    is_inventory: bool = True
    is_stock_tracked: bool = True
    hs_code: Optional[str] = None
    fbr_uom: Optional[str] = None
    default_sale_type: Optional[str] = None


class OpeningBalanceRow(BaseModel):
    account_code: str = Field(..., min_length=1, max_length=40)
    account_name: Optional[str] = None
    debit: Decimal = Decimal("0.00")
    credit: Decimal = Decimal("0.00")
    description: Optional[str] = "Opening Balance Cutover"
    transaction_date: Optional[str] = None


class FixedAssetImportRow(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    purchase_cost: Decimal
    transaction_date: Optional[str] = None
    useful_life_years: Optional[int] = None
    depreciation_method: str = "STRAIGHT_LINE"
    salvage_value: Decimal = Decimal("0.00")
    payment_method: str = "CASH"
    asset_account_name: Optional[str] = None
    supplier_name: Optional[str] = None
    description: Optional[str] = None


class InvoiceLineImportRow(BaseModel):
    invoice_ref: str = Field(..., min_length=1, max_length=80)
    customer_name: str = Field(..., min_length=1, max_length=200)
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    description: str = Field(..., min_length=1, max_length=300)
    quantity: Decimal = Decimal("1.00")
    unit_price: Decimal = Decimal("0.00")
    tax_amount: Decimal = Decimal("0.00")
    discount_amount: Decimal = Decimal("0.00")
    currency_code: str = "PKR"
    notes: Optional[str] = None


class PurchaseBillLineImportRow(BaseModel):
    bill_ref: str = Field(..., min_length=1, max_length=80)
    supplier_name: str = Field(..., min_length=1, max_length=200)
    bill_date: Optional[str] = None
    due_date: Optional[str] = None
    description: str = Field(..., min_length=1, max_length=300)
    quantity: Decimal = Decimal("1.00")
    unit_price: Decimal = Decimal("0.00")
    tax_amount: Decimal = Decimal("0.00")
    discount_amount: Decimal = Decimal("0.00")
    currency_code: str = "PKR"
    notes: Optional[str] = None


class JournalLineImportRow(BaseModel):
    voucher_no: str = Field(..., min_length=1, max_length=80)
    transaction_date: Optional[str] = None
    account_code: str = Field(..., min_length=1, max_length=40)
    description: Optional[str] = "Historical Journal Import"
    debit: Decimal = Decimal("0.00")
    credit: Decimal = Decimal("0.00")
    currency_code: str = "PKR"


def deterministic_header_mapping(
    *,
    entity_type: str,
    headers: List[str],
) -> Dict[str, str]:
    """Map source CSV/Excel headers to whitelisted target fields deterministically."""
    if entity_type not in ENTITY_FIELDS:
        raise ValueError(f"Unsupported entity_type: {entity_type}")
    aliases = _HEADER_ALIASES[entity_type]
    mapping: Dict[str, str] = {}
    used_targets: set[str] = set()

    for raw_col in headers:
        norm = re.sub(r"\s+", " ", str(raw_col or "").strip().lower())
        if not norm:
            continue
        # 1. Exact alias match
        matched: Optional[str] = None
        for target, words in aliases.items():
            if target in used_targets:
                continue
            if norm in words:
                matched = target
                break
        # 2. Substring fallback when unambiguous
        if not matched:
            for target, words in aliases.items():
                if target in used_targets:
                    continue
                if any(w in norm for w in words if len(w) >= 4):
                    matched = target
                    break
        if matched:
            mapping[raw_col] = matched
            used_targets.add(matched)
    return mapping


async def analyze_headers(
    *,
    entity_type: str,
    headers: List[str],
    sample_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Propose a strict, whitelisted column mapping from headers + up to 5 sample rows."""
    et = str(entity_type or "").strip().upper()
    if et not in ENTITY_FIELDS:
        raise ValueError(f"Unsupported entity_type. Choose from: {', '.join(VALID_ENTITY_TYPES)}.")

    clean_headers = [str(h) for h in headers if str(h or "").strip()]
    if not clean_headers:
        raise ValueError("Uploaded file has no readable column headers.")

    proposed = deterministic_header_mapping(entity_type=et, headers=clean_headers)
    method = "deterministic"

    # Optional LLM refinement ONLY for unmapped headers (strictly whitelisted).
    allowed_targets = set(ENTITY_FIELDS[et])
    unmapped = [h for h in clean_headers if h not in proposed]
    if unmapped:
        try:
            from app.ai_orchestrator import get_client

            orch = get_client()
            samples = (sample_rows or [])[:5]
            prompt = (
                f"Map legacy ERP columns for entity_type={et}.\n"
                f"Allowed target fields: {sorted(allowed_targets)}.\n"
                f"Source headers: {clean_headers}.\n"
                f"Sample rows: {json.dumps(samples, default=str)[:1500]}\n"
                "Return ONLY JSON: {\"mapping\": {\"<source_header>\": \"<allowed_target_field>\"}}. "
                "Omit any column that does not clearly match."
            )
            raw_txt = (await orch.generate_text_light(prompt=prompt) or "").strip()
            m = re.search(r"\{.*\}", raw_txt, re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
                llm_map = parsed.get("mapping") if isinstance(parsed, dict) else None
                if isinstance(llm_map, dict):
                    used = set(proposed.values())
                    for src_k, tgt_v in llm_map.items():
                        if (
                            src_k in clean_headers
                            and src_k not in proposed
                            and tgt_v in allowed_targets
                            and tgt_v not in used
                        ):
                            proposed[src_k] = tgt_v
                            used.add(tgt_v)
                            method = "ai_assisted"
        except Exception as exc:
            log.info("import.llm_header_map_skipped", error=str(exc)[:140])

    missing_required = [f for f in REQUIRED_FIELDS[et] if f not in proposed.values()]
    return {
        "entity_type": et,
        "headers": clean_headers,
        "allowed_fields": list(ENTITY_FIELDS[et]),
        "required_fields": list(REQUIRED_FIELDS[et]),
        "proposed_mapping": proposed,
        "missing_required_fields": missing_required,
        "mapping_source": method,
    }


def _row_idempotency_key(
    organization_id: uuid.UUID,
    job_id: uuid.UUID,
    row_index: int,
    entity_type: str,
) -> str:
    raw = f"{organization_id}:{job_id}:{row_index}:{entity_type}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _apply_mapping(raw_row: Dict[str, Any], mapping: Dict[str, str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for src, target in mapping.items():
        if src in raw_row and raw_row[src] is not None:
            val = raw_row[src]
            out[target] = val.strip() if isinstance(val, str) else val
    return out


def _validate_mapped_row(entity_type: str, mapped: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate one mapped row strictly with Pydantic + Decimal. Never invents data."""
    try:
        if entity_type == "CHART_OF_ACCOUNTS":
            at = str(mapped.get("account_type") or "").strip().upper()
            if at not in ("ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"):
                return None, f"Invalid account_type '{at}'. Must be ASSET, LIABILITY, EQUITY, REVENUE, or EXPENSE."
            nb = str(mapped.get("normal_balance") or "").strip().upper()
            if not nb:
                nb = "DEBIT" if at in ("ASSET", "EXPENSE") else "CREDIT"
            obj = ChartAccountRow(
                code=str(mapped.get("code") or "").strip(),
                name=str(mapped.get("name") or "").strip(),
                account_type=at,
                normal_balance=nb,
                parent_code=str(mapped.get("parent_code") or "").strip() or None,
            )
            return obj.model_dump(mode="json"), None

        if entity_type == "CUSTOMERS":
            terms = int(Decimal(str(mapped.get("payment_terms_days") or 30)))
            obj = CustomerRow(
                **{k: v for k, v in mapped.items() if k != "payment_terms_days" and v != ""},
                payment_terms_days=max(0, terms),
            )
            return obj.model_dump(mode="json"), None

        if entity_type == "SUPPLIERS":
            terms = int(Decimal(str(mapped.get("payment_terms_days") or 30)))
            obj = SupplierRow(
                **{k: v for k, v in mapped.items() if k != "payment_terms_days" and v != ""},
                payment_terms_days=max(0, terms),
            )
            return obj.model_dump(mode="json"), None

        if entity_type == "PRODUCTS":
            up = _to_decimal(mapped.get("unit_price"), "0.00")
            cp = _to_decimal(mapped.get("cost_price"), "0.00") if mapped.get("cost_price") not in (None, "") else None
            obj = ProductRow(
                name=str(mapped.get("name") or "").strip(),
                product_code=str(mapped.get("product_code") or "").strip() or None,
                description=str(mapped.get("description") or "").strip() or None,
                unit=str(mapped.get("unit") or "pcs").strip() or "pcs",
                unit_price=up,
                cost_price=cp,
                is_inventory=_to_bool(mapped.get("is_inventory"), True),
                is_stock_tracked=_to_bool(mapped.get("is_stock_tracked"), True),
                hs_code=str(mapped.get("hs_code") or "").strip() or None,
                fbr_uom=str(mapped.get("fbr_uom") or "").strip() or None,
                default_sale_type=str(mapped.get("default_sale_type") or "").strip() or None,
            )
            data = obj.model_dump(mode="json")
            data["unit_price"] = str(obj.unit_price)
            if obj.cost_price is not None:
                data["cost_price"] = str(obj.cost_price)
            return data, None

        if entity_type == "OPENING_BALANCES":
            dr = _to_decimal(mapped.get("debit"), "0.00")
            cr = _to_decimal(mapped.get("credit"), "0.00")
            if dr < 0 or cr < 0:
                return None, "Debit and credit cannot be negative."
            if dr > 0 and cr > 0:
                return None, "A single opening balance row cannot have both debit and credit > 0."
            if dr == 0 and cr == 0:
                return None, "Either debit or credit must be > 0."
            obj = OpeningBalanceRow(
                account_code=str(mapped.get("account_code") or "").strip(),
                account_name=str(mapped.get("account_name") or "").strip() or None,
                debit=dr,
                credit=cr,
                description=str(mapped.get("description") or "Opening Balance Cutover").strip(),
                transaction_date=str(mapped.get("transaction_date") or "").strip() or None,
            )
            data = obj.model_dump(mode="json")
            data["debit"] = str(obj.debit)
            data["credit"] = str(obj.credit)
            return data, None

        if entity_type == "FIXED_ASSETS":
            cost = _to_decimal(mapped.get("purchase_cost"), "0.00")
            if cost <= 0:
                return None, "purchase_cost must be greater than 0."
            salvage = _to_decimal(mapped.get("salvage_value"), "0.00")
            if salvage < 0 or salvage >= cost:
                return None, "salvage_value must be >= 0 and less than purchase_cost."
            life_raw = mapped.get("useful_life_years")
            life = int(Decimal(str(life_raw))) if life_raw not in (None, "") else None
            method = str(mapped.get("depreciation_method") or "STRAIGHT_LINE").strip().upper()
            if method not in ("STRAIGHT_LINE", "REDUCING_BALANCE", "NONE"):
                method = "STRAIGHT_LINE"
            pm = str(mapped.get("payment_method") or "CASH").strip().upper()
            obj = FixedAssetImportRow(
                name=str(mapped.get("name") or "").strip(),
                purchase_cost=cost,
                transaction_date=str(mapped.get("transaction_date") or "").strip() or None,
                useful_life_years=life,
                depreciation_method=method,
                salvage_value=salvage,
                payment_method=pm,
                asset_account_name=str(mapped.get("asset_account_name") or "").strip() or None,
                supplier_name=str(mapped.get("supplier_name") or "").strip() or None,
                description=str(mapped.get("description") or "").strip() or None,
            )
            data = obj.model_dump(mode="json")
            data["purchase_cost"] = str(obj.purchase_cost)
            data["salvage_value"] = str(obj.salvage_value)
            return data, None

        if entity_type == "INVOICES":
            qty = _to_decimal(mapped.get("quantity"), "1.00")
            up = _to_decimal(mapped.get("unit_price"), "0.00")
            tax = _to_decimal(mapped.get("tax_amount"), "0.00")
            disc = _to_decimal(mapped.get("discount_amount"), "0.00")
            if qty <= 0 or up < 0 or tax < 0 or disc < 0:
                return None, "quantity must be > 0 and unit_price/tax_amount/discount_amount cannot be negative."
            obj = InvoiceLineImportRow(
                invoice_ref=str(mapped.get("invoice_ref") or "").strip(),
                customer_name=str(mapped.get("customer_name") or "").strip(),
                invoice_date=str(mapped.get("invoice_date") or "").strip() or None,
                due_date=str(mapped.get("due_date") or "").strip() or None,
                description=str(mapped.get("description") or "").strip(),
                quantity=qty,
                unit_price=up,
                tax_amount=tax,
                discount_amount=disc,
                currency_code=(str(mapped.get("currency_code") or "PKR").strip().upper() or "PKR")[:3],
                notes=str(mapped.get("notes") or "").strip() or None,
            )
            data = obj.model_dump(mode="json")
            for k in ("quantity", "unit_price", "tax_amount", "discount_amount"):
                data[k] = str(getattr(obj, k))
            return data, None

        if entity_type == "PURCHASE_BILLS":
            qty = _to_decimal(mapped.get("quantity"), "1.00")
            up = _to_decimal(mapped.get("unit_price"), "0.00")
            tax = _to_decimal(mapped.get("tax_amount"), "0.00")
            disc = _to_decimal(mapped.get("discount_amount"), "0.00")
            if qty <= 0 or up < 0 or tax < 0 or disc < 0:
                return None, "quantity must be > 0 and unit_price/tax_amount/discount_amount cannot be negative."
            obj = PurchaseBillLineImportRow(
                bill_ref=str(mapped.get("bill_ref") or "").strip(),
                supplier_name=str(mapped.get("supplier_name") or "").strip(),
                bill_date=str(mapped.get("bill_date") or "").strip() or None,
                due_date=str(mapped.get("due_date") or "").strip() or None,
                description=str(mapped.get("description") or "").strip(),
                quantity=qty,
                unit_price=up,
                tax_amount=tax,
                discount_amount=disc,
                currency_code=(str(mapped.get("currency_code") or "PKR").strip().upper() or "PKR")[:3],
                notes=str(mapped.get("notes") or "").strip() or None,
            )
            data = obj.model_dump(mode="json")
            for k in ("quantity", "unit_price", "tax_amount", "discount_amount"):
                data[k] = str(getattr(obj, k))
            return data, None

        if entity_type == "JOURNAL_ENTRIES":
            dr = _to_decimal(mapped.get("debit"), "0.00")
            cr = _to_decimal(mapped.get("credit"), "0.00")
            if dr < 0 or cr < 0 or (dr > 0 and cr > 0) or (dr == 0 and cr == 0):
                return None, "Each journal line must have either debit > 0 or credit > 0 (never both or negative)."
            obj = JournalLineImportRow(
                voucher_no=str(mapped.get("voucher_no") or "").strip(),
                transaction_date=str(mapped.get("transaction_date") or "").strip() or None,
                account_code=str(mapped.get("account_code") or "").strip(),
                description=str(mapped.get("description") or "Historical Journal Import").strip(),
                debit=dr,
                credit=cr,
                currency_code=(str(mapped.get("currency_code") or "PKR").strip().upper() or "PKR")[:3],
            )
            data = obj.model_dump(mode="json")
            data["debit"] = str(obj.debit)
            data["credit"] = str(obj.credit)
            return data, None

        return None, f"Unsupported entity_type: {entity_type}"
    except (ValidationError, ValueError) as exc:
        return None, str(exc)[:300]


async def create_import_job(
    organization_id: uuid.UUID,
    *,
    entity_type: str,
    filename: str,
    file_sha256: str,
    column_mapping: Dict[str, str],
    total_rows: int,
    source_system: Optional[str] = None,
    user_id: Optional[uuid.UUID] = None,
    allow_duplicate: bool = False,
) -> Dict[str, Any]:
    """Create an import_jobs header row with strict whitelist + duplicate-file check."""
    et = str(entity_type or "").strip().upper()
    if et not in ENTITY_FIELDS:
        raise ValueError(f"Unsupported entity_type: {et}")
    if total_rows <= 0:
        raise ValueError("total_rows must be greater than 0.")
    if not file_sha256.strip():
        raise ValueError("file_sha256 is required.")

    allowed = set(ENTITY_FIELDS[et])
    clean_map: Dict[str, str] = {}
    for src, tgt in (column_mapping or {}).items():
        if str(tgt) in allowed:
            clean_map[str(src)] = str(tgt)
    missing_req = [f for f in REQUIRED_FIELDS[et] if f not in clean_map.values()]
    if missing_req:
        raise ValueError(f"Missing required column mappings: {', '.join(missing_req)}.")

    if not allow_duplicate:
        dup = await fetch_one(
            "import_jobs",
            filters={
                "organization_id": str(organization_id),
                "file_sha256": file_sha256.strip(),
                "entity_type": et,
            },
        )
        if dup and dup.get("status") == "COMPLETED":
            raise ValueError(
                f"This exact file ({dup.get('filename')}) was already imported into {et}."
            )

    job = await insert_one(
        "import_jobs",
        data={
            "organization_id": str(organization_id),
            "entity_type": et,
            "source_system": (source_system or "").strip().upper() or None,
            "filename": filename[:200],
            "file_sha256": file_sha256.strip(),
            "column_mapping": clean_map,
            "total_rows": int(total_rows),
            "status": "VALIDATING",
            "created_by": str(user_id) if user_id else None,
        },
    )
    return job


async def validate_batch(
    organization_id: uuid.UUID,
    *,
    job_id: uuid.UUID,
    rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Validate 1..100 raw rows against the job's column_mapping and persist per-row state."""
    if not rows or len(rows) > MAX_BATCH_SIZE:
        raise ValueError(f"Batch size must be between 1 and {MAX_BATCH_SIZE} rows.")

    job = await fetch_one(
        "import_jobs",
        filters={"id": str(job_id), "organization_id": str(organization_id)},
    )
    if not job:
        raise ValueError("Import job not found.")

    et = str(job["entity_type"])
    mapping: Dict[str, str] = dict(job.get("column_mapping") or {})

    # Pre-load reference masters so missing COA/party codes fail cleanly in dry-run.
    known_codes: Optional[set[str]] = None
    known_customers: Optional[set[str]] = None
    known_suppliers: Optional[set[str]] = None
    if et in ("OPENING_BALANCES", "JOURNAL_ENTRIES"):
        accts = await fetch_many(
            "accounts",
            filters={"organization_id": str(organization_id), "is_active": True},
            select="code",
            limit=2000,
        )
        known_codes = {str(a.get("code") or "").strip() for a in (accts or [])}
    if et == "INVOICES":
        custs = await fetch_many(
            "customers",
            filters={"organization_id": str(organization_id)},
            select="name",
            limit=2000,
        )
        known_customers = {str(c.get("name") or "").strip().lower() for c in (custs or [])}
    if et == "PURCHASE_BILLS":
        sups = await fetch_many(
            "suppliers",
            filters={"organization_id": str(organization_id)},
            select="name",
            limit=2000,
        )
        known_suppliers = {str(s.get("name") or "").strip().lower() for s in (sups or [])}

    upsert_rows: List[Dict[str, Any]] = []
    results: List[Dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for item in rows:
        idx = int(item["row_index"])
        raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
        mapped = _apply_mapping(raw, mapping)
        clean_payload, err = _validate_mapped_row(et, mapped)
        if not err and clean_payload:
            if known_codes is not None:
                code = str(clean_payload.get("account_code") or "").strip()
                if code not in known_codes:
                    clean_payload = None
                    err = f"Account code '{code}' does not exist in Chart of Accounts."
            elif known_customers is not None:
                cname = str(clean_payload.get("customer_name") or "").strip()
                if cname.lower() not in known_customers:
                    clean_payload = None
                    err = f"Customer '{cname}' not found. Import Customers first."
            elif known_suppliers is not None:
                sname = str(clean_payload.get("supplier_name") or "").strip()
                if sname.lower() not in known_suppliers:
                    clean_payload = None
                    err = f"Supplier '{sname}' not found. Import Suppliers first."

        status = "VALID" if clean_payload is not None and not err else "INVALID"
        upsert_rows.append({
            "organization_id": str(organization_id),
            "job_id": str(job_id),
            "row_index": idx,
            "idempotency_key": _row_idempotency_key(organization_id, job_id, idx, et),
            "payload": clean_payload if clean_payload is not None else mapped,
            "status": status,
            "error_code": None if status == "VALID" else "VALIDATION_ERROR",
            "error_message": err,
            "updated_at": now_iso,
        })
        results.append({"row_index": idx, "status": status, "error": err})

    client = get_service_client()
    client.table("import_job_rows").upsert(
        upsert_rows,
        on_conflict="job_id,row_index",
    ).execute()

    # Recompute job counters and Trial Balance diff for OPENING_BALANCES.
    all_rows = await fetch_many(
        "import_job_rows",
        filters={"job_id": str(job_id), "organization_id": str(organization_id)},
        select="status, payload",
        limit=10000,
    )
    valid_cnt = sum(1 for r in (all_rows or []) if r.get("status") in ("VALID", "IMPORTED"))
    invalid_cnt = sum(1 for r in (all_rows or []) if r.get("status") in ("INVALID", "FAILED"))

    tb_diff: Optional[float] = None
    if et == "OPENING_BALANCES":
        dr_tot = sum(
            _to_decimal((r.get("payload") or {}).get("debit"), "0.00")
            for r in (all_rows or [])
            if r.get("status") in ("VALID", "IMPORTED")
        )
        cr_tot = sum(
            _to_decimal((r.get("payload") or {}).get("credit"), "0.00")
            for r in (all_rows or [])
            if r.get("status") in ("VALID", "IMPORTED")
        )
        tb_diff = float((dr_tot - cr_tot).quantize(Decimal("0.01")))

    total_validated_seen = len(all_rows or [])
    new_status = "READY" if total_validated_seen >= int(job["total_rows"]) and valid_cnt > 0 else "VALIDATING"
    await update_one(
        "import_jobs",
        row_id=job_id,
        organization_id=organization_id,
        data={
            "validated_rows": valid_cnt,
            "failed_rows": invalid_cnt,
            "trial_balance_diff": tb_diff,
            "status": new_status,
            "updated_at": now_iso,
        },
    )

    return {
        "job_id": str(job_id),
        "batch_valid": sum(1 for r in results if r["status"] == "VALID"),
        "batch_invalid": sum(1 for r in results if r["status"] == "INVALID"),
        "total_valid": valid_cnt,
        "total_invalid": invalid_cnt,
        "trial_balance_diff": tb_diff,
        "results": results,
    }


async def commit_batch(
    organization_id: uuid.UUID,
    *,
    job_id: uuid.UUID,
    row_indices: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Commit VALID rows individually (each with idempotency protection)."""
    from app.repositories import account_repository as acct_repo
    from app.services import (
        accounting_service,
        customer_service,
        fixed_asset_service,
        invoice_service,
        product_service,
        purchase_service,
        supplier_service,
    )

    job = await fetch_one(
        "import_jobs",
        filters={"id": str(job_id), "organization_id": str(organization_id)},
    )
    if not job:
        raise ValueError("Import job not found.")

    et = str(job["entity_type"])
    rows = await fetch_many(
        "import_job_rows",
        filters={"job_id": str(job_id), "organization_id": str(organization_id)},
        limit=10000,
    )
    target_set = set(row_indices) if row_indices is not None else None
    candidates = [
        r for r in (rows or [])
        if r.get("status") == "VALID" and (target_set is None or int(r["row_index"]) in target_set)
    ]

    now_iso = datetime.now(timezone.utc).isoformat()
    committed = 0
    failed = 0
    batch_results: List[Dict[str, Any]] = []

    if et == "OPENING_BALANCES":
        if not candidates:
            return {"committed": 0, "failed": 0, "results": []}
        dr_tot = sum(_to_decimal((r.get("payload") or {}).get("debit"), "0.00") for r in candidates)
        cr_tot = sum(_to_decimal((r.get("payload") or {}).get("credit"), "0.00") for r in candidates)
        if abs(dr_tot - cr_tot) != Decimal("0.00"):
            raise ValueError(
                f"Opening balances do not balance (debit={dr_tot}, credit={cr_tot}, diff={dr_tot - cr_tot})."
            )
        accts = await fetch_many(
            "accounts",
            filters={"organization_id": str(organization_id), "is_active": True},
            select="id, code, name",
            limit=2000,
        )
        by_code = {str(a["code"]).strip(): a for a in (accts or [])}
        j_lines: List[Dict[str, Any]] = []
        tx_date = datetime.now(timezone.utc).date().isoformat()
        for r in candidates:
            p = r.get("payload") or {}
            if p.get("transaction_date"):
                tx_date = str(p["transaction_date"])[:10]
            acct = by_code.get(str(p.get("account_code") or "").strip())
            if not acct:
                raise ValueError(f"Account code {p.get('account_code')} not found.")
            j_lines.append({
                "account_id": acct["id"],
                "description": str(p.get("description") or "Opening Balance Cutover"),
                "debit": float(_to_decimal(p.get("debit"), "0.00")),
                "credit": float(_to_decimal(p.get("credit"), "0.00")),
            })

        entry = await accounting_service.prepare_journal(
            organization_id=organization_id,
            transaction_date=tx_date,
            description=f"Opening Balance Import ({job.get('filename')})",
            lines=j_lines,
            source_type="OPENING_BALANCE_IMPORT",
            source_id=job_id,
        )
        await accounting_service.validate_journal(entry_id=uuid.UUID(str(entry["id"])))
        await accounting_service.post_journal(entry_id=uuid.UUID(str(entry["id"])))
        for r in candidates:
            await update_one(
                "import_job_rows",
                row_id=uuid.UUID(str(r["id"])),
                organization_id=organization_id,
                data={
                    "status": "IMPORTED",
                    "target_record_id": str(entry["id"]),
                    "error_code": None,
                    "error_message": None,
                    "attempts": int(r.get("attempts") or 0) + 1,
                    "updated_at": now_iso,
                },
            )
            committed += 1
            batch_results.append({"row_index": r["row_index"], "status": "IMPORTED", "record_id": str(entry["id"])})
    else:
        if et in ("INVOICES", "PURCHASE_BILLS", "JOURNAL_ENTRIES"):
            group_key = "invoice_ref" if et == "INVOICES" else ("bill_ref" if et == "PURCHASE_BILLS" else "voucher_no")
            groups: Dict[str, List[Dict[str, Any]]] = {}
            for r in candidates:
                gk = str((r.get("payload") or {}).get(group_key) or r["row_index"])
                groups.setdefault(gk, []).append(r)

            accts_by_code: Dict[str, Dict[str, Any]] = {}
            cust_by_name: Dict[str, Dict[str, Any]] = {}
            sup_by_name: Dict[str, Dict[str, Any]] = {}
            if et == "JOURNAL_ENTRIES":
                accts = await fetch_many("accounts", filters={"organization_id": str(organization_id), "is_active": True}, select="id, code, name", limit=2000)
                accts_by_code = {str(a["code"]).strip(): a for a in (accts or [])}
            elif et == "INVOICES":
                custs = await fetch_many("customers", filters={"organization_id": str(organization_id)}, select="id, name", limit=2000)
                cust_by_name = {str(c["name"]).strip().lower(): c for c in (custs or [])}
            elif et == "PURCHASE_BILLS":
                sups = await fetch_many("suppliers", filters={"organization_id": str(organization_id)}, select="id, name", limit=2000)
                sup_by_name = {str(s["name"]).strip().lower(): s for s in (sups or [])}

            for gk, grp_rows in list(groups.items())[:25]:
                attempts_base = [int(r.get("attempts") or 0) + 1 for r in grp_rows]
                try:
                    rec_id: Optional[str] = None
                    if et == "INVOICES":
                        first_p = grp_rows[0]["payload"]
                        cname = str(first_p.get("customer_name") or "").strip().lower()
                        cust = cust_by_name.get(cname)
                        if not cust:
                            raise ValueError(f"Customer '{first_p.get('customer_name')}' not found.")
                        inv_items: List[Dict[str, Any]] = []
                        sub_d, tax_d, disc_d = Decimal("0.00"), Decimal("0.00"), Decimal("0.00")
                        for r in grp_rows:
                            lp = r["payload"]
                            qty = _to_decimal(lp.get("quantity"), "1.00")
                            up = _to_decimal(lp.get("unit_price"), "0.00")
                            tx = _to_decimal(lp.get("tax_amount"), "0.00")
                            dc = _to_decimal(lp.get("discount_amount"), "0.00")
                            line_sub = (qty * up).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                            line_tot = (line_sub - dc + tx).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                            sub_d += line_sub
                            tax_d += tx
                            disc_d += dc
                            inv_items.append({
                                "description": lp["description"],
                                "quantity": float(qty),
                                "unit_price": float(up),
                                "discount_amount": float(dc),
                                "tax_amount": float(tx),
                                "line_total": float(line_tot),
                            })
                        tot_d = (sub_d - disc_d + tax_d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        created_inv = await invoice_service.create_invoice(
                            organization_id=organization_id,
                            customer_id=uuid.UUID(str(cust["id"])),
                            invoice_date=first_p.get("invoice_date"),
                            due_date=first_p.get("due_date"),
                            currency_code=first_p.get("currency_code") or "PKR",
                            subtotal=float(sub_d),
                            tax_total=float(tax_d),
                            discount_total=float(disc_d),
                            total=float(tot_d),
                            notes=first_p.get("notes") or f"Imported ref {gk}",
                            items=inv_items,
                        )
                        rec_id = str(created_inv["id"])
                    elif et == "PURCHASE_BILLS":
                        first_p = grp_rows[0]["payload"]
                        sname = str(first_p.get("supplier_name") or "").strip().lower()
                        sup = sup_by_name.get(sname)
                        if not sup:
                            raise ValueError(f"Supplier '{first_p.get('supplier_name')}' not found.")
                        bill_items: List[Dict[str, Any]] = []
                        sub_d, tax_d, disc_d = Decimal("0.00"), Decimal("0.00"), Decimal("0.00")
                        for r in grp_rows:
                            lp = r["payload"]
                            qty = _to_decimal(lp.get("quantity"), "1.00")
                            up = _to_decimal(lp.get("unit_price"), "0.00")
                            tx = _to_decimal(lp.get("tax_amount"), "0.00")
                            dc = _to_decimal(lp.get("discount_amount"), "0.00")
                            line_sub = (qty * up).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                            line_tot = (line_sub - dc + tx).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                            sub_d += line_sub
                            tax_d += tx
                            disc_d += dc
                            bill_items.append({
                                "description": lp["description"],
                                "quantity": float(qty),
                                "unit_price": float(up),
                                "discount_amount": float(dc),
                                "tax_amount": float(tx),
                                "line_total": float(line_tot),
                            })
                        tot_d = (sub_d - disc_d + tax_d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        created_bill = await purchase_service.create_purchase_bill(
                            organization_id=organization_id,
                            supplier_id=uuid.UUID(str(sup["id"])),
                            bill_date=first_p.get("bill_date"),
                            due_date=first_p.get("due_date"),
                            currency_code=first_p.get("currency_code") or "PKR",
                            subtotal=float(sub_d),
                            tax_total=float(tax_d),
                            discount_total=float(disc_d),
                            total=float(tot_d),
                            supplier_invoice_ref=gk,
                            notes=first_p.get("notes") or f"Imported ref {gk}",
                            items=bill_items,
                        )
                        rec_id = str(created_bill["id"])
                    elif et == "JOURNAL_ENTRIES":
                        dr_tot = sum(_to_decimal(r["payload"].get("debit"), "0.00") for r in grp_rows)
                        cr_tot = sum(_to_decimal(r["payload"].get("credit"), "0.00") for r in grp_rows)
                        if abs(dr_tot - cr_tot) != Decimal("0.00"):
                            raise ValueError(
                                f"Voucher '{gk}' is unbalanced (debit={dr_tot}, credit={cr_tot})."
                            )
                        j_lines: List[Dict[str, Any]] = []
                        first_p = grp_rows[0]["payload"]
                        tx_date = str(first_p.get("transaction_date") or datetime.now(timezone.utc).date().isoformat())[:10]
                        for r in grp_rows:
                            lp = r["payload"]
                            acct = accts_by_code.get(str(lp["account_code"]).strip())
                            if not acct:
                                raise ValueError(f"Account code '{lp['account_code']}' not found.")
                            j_lines.append({
                                "account_id": acct["id"],
                                "description": str(lp.get("description") or f"Imported voucher {gk}"),
                                "debit": float(_to_decimal(lp.get("debit"), "0.00")),
                                "credit": float(_to_decimal(lp.get("credit"), "0.00")),
                            })
                        entry = await accounting_service.prepare_journal(
                            organization_id=organization_id,
                            transaction_date=tx_date,
                            description=f"Imported JV {gk} ({job.get('filename')})",
                            lines=j_lines,
                            source_type="HISTORICAL_JOURNAL_IMPORT",
                            source_id=job_id,
                            currency_code=first_p.get("currency_code") or "PKR",
                        )
                        await accounting_service.validate_journal(entry_id=uuid.UUID(str(entry["id"])))
                        await accounting_service.post_journal(entry_id=uuid.UUID(str(entry["id"])))
                        rec_id = str(entry["id"])

                    for idx_in_grp, r in enumerate(grp_rows):
                        await update_one(
                            "import_job_rows",
                            row_id=uuid.UUID(str(r["id"])),
                            organization_id=organization_id,
                            data={
                                "status": "IMPORTED",
                                "target_record_id": rec_id,
                                "error_code": None,
                                "error_message": None,
                                "attempts": attempts_base[idx_in_grp],
                                "updated_at": now_iso,
                            },
                        )
                        committed += 1
                        batch_results.append({"row_index": r["row_index"], "status": "IMPORTED", "record_id": rec_id})
                except Exception as exc:
                    err_msg = str(exc)[:300]
                    for idx_in_grp, r in enumerate(grp_rows):
                        failed += 1
                        await update_one(
                            "import_job_rows",
                            row_id=uuid.UUID(str(r["id"])),
                            organization_id=organization_id,
                            data={
                                "status": "FAILED",
                                "error_code": "COMMIT_ERROR",
                                "error_message": err_msg,
                                "attempts": attempts_base[idx_in_grp],
                                "updated_at": now_iso,
                            },
                        )
                        batch_results.append({"row_index": r["row_index"], "status": "FAILED", "error": err_msg})
        else:
            for r in candidates[:MAX_BATCH_SIZE]:
                p = dict(r.get("payload") or {})
                row_uuid = uuid.UUID(str(r["id"]))
                attempts = int(r.get("attempts") or 0) + 1
                try:
                    rec_id: Optional[str] = None
                    if et == "CHART_OF_ACCOUNTS":
                        existing = await acct_repo.get_account_by_code(organization_id, code=str(p["code"]))
                        if existing:
                            rec_id = str(existing["id"])
                        else:
                            parent_id = None
                            if p.get("parent_code"):
                                par = await acct_repo.get_account_by_code(organization_id, code=str(p["parent_code"]))
                                if par:
                                    parent_id = uuid.UUID(str(par["id"]))
                            created = await acct_repo.create_account(
                                organization_id=organization_id,
                                code=str(p["code"]),
                                name=str(p["name"]),
                                account_type=str(p["account_type"]),
                                normal_balance=str(p.get("normal_balance") or "DEBIT"),
                                parent_account_id=parent_id,
                            )
                            rec_id = str(created["id"])
                    elif et == "CUSTOMERS":
                        _PARTY_KEYS = (
                            "name", "email", "phone", "legal_name", "tax_number",
                            "strn", "sales_tax_status", "currency_code", "payment_terms_days", "notes",
                        )
                        cust_kw = {k: p[k] for k in _PARTY_KEYS if k in p and p[k] is not None}
                        created = await customer_service.create(organization_id, **cust_kw)
                        rec_id = str(created["id"])
                        if p.get("province"):
                            await update_one(
                                "customers",
                                row_id=uuid.UUID(rec_id),
                                organization_id=organization_id,
                                data={"province": str(p["province"]).strip()},
                            )
                    elif et == "SUPPLIERS":
                        _PARTY_KEYS = (
                            "name", "email", "phone", "legal_name", "tax_number",
                            "strn", "sales_tax_status", "currency_code", "payment_terms_days", "notes",
                        )
                        sup_kw = {k: p[k] for k in _PARTY_KEYS if k in p and p[k] is not None}
                        created = await supplier_service.create(organization_id, **sup_kw)
                        rec_id = str(created["id"])
                    elif et == "PRODUCTS":
                        created = await product_service.create(
                            organization_id,
                            name=str(p["name"]),
                            product_code=p.get("product_code"),
                            description=p.get("description"),
                            unit=p.get("unit"),
                            is_stock_tracked=bool(p.get("is_stock_tracked", True)),
                            is_inventory=bool(p.get("is_inventory", True)),
                            unit_price=float(_to_decimal(p.get("unit_price"), "0.00")),
                            cost_price=float(_to_decimal(p["cost_price"], "0.00")) if p.get("cost_price") is not None else None,
                        )
                        rec_id = str(created["id"])
                    elif et == "FIXED_ASSETS":
                        created_fa = await fixed_asset_service.register_asset(
                            organization_id,
                            name=str(p["name"]),
                            purchase_cost=float(_to_decimal(p["purchase_cost"], "0.00")),
                            transaction_date=p.get("transaction_date"),
                            payment_method=str(p.get("payment_method") or "CASH"),
                            supplier_name=p.get("supplier_name"),
                            asset_account_name=p.get("asset_account_name"),
                            useful_life_years=p.get("useful_life_years"),
                            depreciation_method=str(p.get("depreciation_method") or "STRAIGHT_LINE"),
                            salvage_value=float(_to_decimal(p.get("salvage_value"), "0.00")),
                            description=p.get("description"),
                        )
                        asset_obj = created_fa.get("asset") if isinstance(created_fa, dict) and isinstance(created_fa.get("asset"), dict) else created_fa
                        rec_id = str(asset_obj["id"]) if isinstance(asset_obj, dict) and asset_obj.get("id") else None

                    await update_one(
                        "import_job_rows",
                        row_id=row_uuid,
                        organization_id=organization_id,
                        data={
                            "status": "IMPORTED",
                            "target_record_id": rec_id,
                            "error_code": None,
                            "error_message": None,
                            "attempts": attempts,
                            "updated_at": now_iso,
                        },
                    )
                    committed += 1
                    batch_results.append({"row_index": r["row_index"], "status": "IMPORTED", "record_id": rec_id})
                except Exception as exc:
                    failed += 1
                    err_msg = str(exc)[:300]
                    await update_one(
                        "import_job_rows",
                        row_id=row_uuid,
                        organization_id=organization_id,
                        data={
                            "status": "FAILED",
                            "error_code": "COMMIT_ERROR",
                            "error_message": err_msg,
                            "attempts": attempts,
                            "updated_at": now_iso,
                        },
                    )
                    batch_results.append({"row_index": r["row_index"], "status": "FAILED", "error": err_msg})

    # Refresh totals on job header
    refreshed = await fetch_many(
        "import_job_rows",
        filters={"job_id": str(job_id), "organization_id": str(organization_id)},
        select="status",
        limit=10000,
    )
    imp_cnt = sum(1 for x in (refreshed or []) if x.get("status") == "IMPORTED")
    fail_cnt = sum(1 for x in (refreshed or []) if x.get("status") in ("INVALID", "FAILED"))
    rem_valid = sum(1 for x in (refreshed or []) if x.get("status") == "VALID")
    if rem_valid > 0:
        j_status = "IMPORTING"
    elif fail_cnt > 0:
        j_status = "PARTIAL"
    else:
        j_status = "COMPLETED"

    await update_one(
        "import_jobs",
        row_id=job_id,
        organization_id=organization_id,
        data={
            "imported_rows": imp_cnt,
            "failed_rows": fail_cnt,
            "status": j_status,
            "updated_at": now_iso,
        },
    )

    return {
        "job_id": str(job_id),
        "status": j_status,
        "committed": committed,
        "failed": failed,
        "imported_rows": imp_cnt,
        "failed_rows": fail_cnt,
        "results": batch_results,
    }


async def retry_failed_rows(organization_id: uuid.UUID, *, job_id: uuid.UUID) -> Dict[str, Any]:
    """Reset FAILED rows back to VALID and immediately re-commit them."""
    rows = await fetch_many(
        "import_job_rows",
        filters={"job_id": str(job_id), "organization_id": str(organization_id)},
        select="id, row_index, status",
        limit=10000,
    )
    failed_indices: List[int] = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for r in (rows or []):
        if r.get("status") == "FAILED":
            await update_one(
                "import_job_rows",
                row_id=uuid.UUID(str(r["id"])),
                organization_id=organization_id,
                data={"status": "VALID", "error_code": None, "error_message": None, "updated_at": now_iso},
            )
            failed_indices.append(int(r["row_index"]))
    if not failed_indices:
        return {"job_id": str(job_id), "committed": 0, "failed": 0, "results": []}
    return await commit_batch(organization_id, job_id=job_id, row_indices=failed_indices)


async def get_import_job(organization_id: uuid.UUID, *, job_id: uuid.UUID) -> Dict[str, Any]:
    job = await fetch_one(
        "import_jobs",
        filters={"id": str(job_id), "organization_id": str(organization_id)},
    )
    if not job:
        raise ValueError("Import job not found.")
    errors = await fetch_many(
        "import_job_rows",
        filters={"job_id": str(job_id), "organization_id": str(organization_id)},
        select="row_index, status, error_code, error_message, payload",
        limit=500,
    )
    failed_rows = [r for r in (errors or []) if r.get("status") in ("INVALID", "FAILED")]
    return {
        "job": job,
        "failed_sample": failed_rows[:100],
    }


def format_error_csv(rows: List[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["row_index", "status", "error_code", "error_message", "payload_json"])
    for r in rows:
        writer.writerow([
            r.get("row_index"),
            r.get("status"),
            r.get("error_code") or "",
            r.get("error_message") or "",
            json.dumps(r.get("payload") or {}),
        ])
    return buf.getvalue()
