"""
Purchase Order Service — business logic & lifecycle management for RFQs, POs, GRNs, Bills, and Payments.
Pipeline:
  RFQ / Draft Quotation
  -> ORDERED (Vendor Confirmed PO / In Transit)
  -> RECEIVED (GRN: Catalogue Stock Inward + Accrued OPEN Purchase Bill PUR-# + Posted Accrual JE)
  -> BILLED (Mandatory Payment Decision: Reuses Accrued PUR-# without double-posting; settles PAY-# if paid or stays OPEN on credit)
  -> CANCELLED (Safely reverses unpromoted GRN stock receipt, accrual JE, and unpaid accrual bill)
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import structlog

from app.database import fetch_many, fetch_one, update_one
from app.repositories import purchase_order_repository as po_repo
from app.services import supplier_service

log = structlog.get_logger(__name__)

_NON_STOCK_SERVICE_HINTS = (
    "service", "consulting", "consultancy", "fee", "subscription", "saas",
    "license", "hosting", "maintenance", "repair", "cleaning", "security",
    "audit", "legal", "freight", "shipping", "delivery", "courier", "training",
    "rent", "utility", "utilities", "internet", "marketing", "advertising",
)

_FIXED_ASSET_HINTS = (
    "machinery", "machine", "vehicle", "truck", "car", "van", "forklift",
    "generator", "solar", "air conditioner", "hvac", "server rack",
    "building", "leasehold", "renovation", "equipment", "printer", "scanner",
)


def _normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def format_items_summary(items: Optional[List[Dict[str, Any]]], *, max_items: int = 2) -> Optional[str]:
    """Render a crisp, human-readable item summary (e.g. '2 × Switch, 5 × Cable (+1 more)')."""
    if not items:
        return None
    parts: List[str] = []
    valid_count = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        desc = str(it.get("description") or "").strip()
        if not desc:
            continue
        valid_count += 1
        if len(parts) < max_items:
            try:
                qty_raw = float(it.get("quantity") or 0)
            except (TypeError, ValueError):
                qty_raw = 0.0
            if qty_raw > 0:
                qty_str = str(int(qty_raw)) if qty_raw == int(qty_raw) else f"{qty_raw:g}"
                parts.append(f"{qty_str} × {desc}")
            else:
                parts.append(desc)
    if not parts:
        return None
    summary = ", ".join(parts)
    remaining = valid_count - len(parts)
    if remaining > 0:
        summary = f"{summary} (+{remaining} more)"
    return summary


_format_items_summary = format_items_summary


def _singularize_phrase(text: str) -> str:
    words = []
    for tok in _normalize_text(text).split():
        if len(tok) > 4 and tok.endswith("es") and tok[:-2].endswith(("sh", "ch", "x", "z", "s")):
            words.append(tok[:-2])
        elif len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            words.append(tok[:-1])
        else:
            words.append(tok)
    return " ".join(words)


def normalize_po_payment_method(method: Optional[str]) -> str:
    """Normalize procurement payment selection to BANK_TRANSFER, CASH, CHEQUE, CARD, or CREDIT."""
    m = str(method or "").strip().upper()
    if not m:
        return ""
    if m in ("CREDIT", "ON_CREDIT", "ON CREDIT", "UNPAID", "PAY_LATER", "PAY LATER", "LATER", "OPEN"):
        return "CREDIT"
    if m in ("BANK", "BANK_TRANSFER", "BANK TRANSFER", "TRANSFER", "WIRE", "ONLINE"):
        return "BANK_TRANSFER"
    if m in ("CASH", "PETTY_CASH", "PETTY CASH"):
        return "CASH"
    if m in ("CHEQUE", "CHECK"):
        return "CHEQUE"
    if m in ("CARD", "CREDIT_CARD", "DEBIT_CARD"):
        return "CARD"
    return m


def _looks_like_service(text: str) -> bool:
    low = _normalize_text(text)
    return any(re.search(rf"\b{re.escape(k)}\b", low) for k in _NON_STOCK_SERVICE_HINTS)


def _looks_like_fixed_asset(text: str) -> bool:
    low = _normalize_text(text)
    return any(re.search(rf"\b{re.escape(k)}\b", low) for k in _FIXED_ASSET_HINTS)


async def _load_org_products_safe(organization_id: uuid.UUID) -> List[Dict[str, Any]]:
    try:
        rows = await fetch_many(
            "products",
            filters={"organization_id": str(organization_id)},
            select="id,product_code,name,unit,is_stock_tracked,unit_price,cost_price,revenue_account_id,is_active",
            limit=500,
        )
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def _match_catalogue_product_for_line(
    item: Dict[str, Any],
    org_products: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Match a PO/GRN item against `/catalogue` products deterministically without creating duplicates."""
    if not org_products:
        return None

    active_first = sorted(
        org_products,
        key=lambda p: (0 if p.get("is_active", True) is not False else 1, str(p.get("created_at") or "")),
    )

    pid = item.get("product_id")
    if pid:
        pid_str = str(pid)
        for p in active_first:
            if str(p.get("id")) == pid_str:
                return p

    raw_sku = _normalize_text(item.get("sku") or item.get("product_code"))
    if raw_sku:
        for p in active_first:
            if _normalize_text(p.get("product_code")) == raw_sku or _normalize_text(p.get("sku")) == raw_sku:
                return p

    desc = str(item.get("description") or "").strip()
    if not desc:
        return None

    code_m = re.search(r"\b(PRD[-_]?\d+)\b", desc, re.IGNORECASE)
    if code_m:
        want_code = re.sub(r"[-_]", "", code_m.group(1)).lower()
        for p in active_first:
            p_code = re.sub(r"[-_]", "", str(p.get("product_code") or "")).lower()
            if p_code and p_code == want_code:
                return p

    desc_norm = _normalize_text(desc)
    desc_sing = _singularize_phrase(desc)
    for p in active_first:
        p_norm = _normalize_text(p.get("name"))
        if p_norm and p_norm == desc_norm:
            return p
    for p in active_first:
        p_sing = _singularize_phrase(p.get("name") or "")
        if p_sing and p_sing == desc_sing:
            return p
    return None


async def _classify_non_stock_line_account(
    organization_id: uuid.UUID,
    description: str,
) -> Optional[Dict[str, Any]]:
    """Resolve an appropriate Fixed Asset, Expense, or Inventory fallback GL for a non-catalogue line."""
    from app.repositories import account_repository as a_repo
    from app import accounting_engine as engine

    try:
        coa = await a_repo.get_chart_of_accounts(organization_id, limit=500) or []
        group_ids = await engine._grouping_account_ids(organization_id)
    except Exception:
        coa = []
        group_ids = set()

    postable = [a for a in coa if a.get("id") not in group_ids and a.get("is_active") is not False]
    desc_low = _normalize_text(description)
    tokens = [t for t in re.findall(r"[a-z0-9]{3,}", desc_low) if t not in ("and", "for", "with", "the", "from")]

    # 1. Fixed Assets (Machinery, Vehicles, Equipment, Generators) when not explicitly stock-tracked
    if _looks_like_fixed_asset(desc_low):
        asset_candidates = [
            a for a in postable
            if str(a.get("account_type") or "").upper() == "ASSET"
            and not any(
                excl in str(a.get("name") or "").lower()
                for excl in ("accumulated", "bank", "cash", "receivable", "inventory", "tax", "advance")
            )
        ]
        for acc in asset_candidates:
            name_low = str(acc.get("name") or "").lower()
            if any(tok in name_low for tok in tokens):
                return acc
        for acc in asset_candidates:
            name_low = str(acc.get("name") or "").lower()
            if any(k in name_low for k in ("equipment", "machinery", "fixed asset", "property", "plant", "asset")):
                return acc

    # 2. Expenses (Services, Subscriptions, Freight, Utilities, Office Supplies, etc.)
    expense_candidates = [
        a for a in postable
        if str(a.get("account_type") or "").upper() == "EXPENSE"
        and "accumulated" not in str(a.get("name") or "").lower()
        and "depreciation" not in str(a.get("name") or "").lower()
    ]
    if _looks_like_service(desc_low) or expense_candidates:
        for acc in expense_candidates:
            name_low = str(acc.get("name") or "").lower()
            if any(tok in name_low for tok in tokens):
                return acc
        for kw in ("purchase", "supplies", "operating", "general", "administrative", "other", "misc", "cost of"):
            for acc in expense_candidates:
                if kw in str(acc.get("name") or "").lower():
                    return acc
        if expense_candidates and _looks_like_service(desc_low):
            return expense_candidates[0]

    # 3. Last resort: Inventory valuation account for unlinked physical goods
    try:
        return await engine.ensure_inventory_account(organization_id)
    except Exception:
        return expense_candidates[0] if expense_candidates else None


async def _resolve_supplier_ap_account(
    organization_id: uuid.UUID,
    supplier_id: uuid.UUID,
) -> Optional[Dict[str, Any]]:
    """Resolve supplier sub-ledger AP account, creating it under 2010 AP if needed, or falling back safely."""
    from app.services import party_ledger_service
    from app.repositories import account_repository as a_repo
    from app import accounting_engine as engine

    try:
        acc = await party_ledger_service.resolve_supplier_payable_account(organization_id, supplier_id)
        if acc and acc.get("id"):
            return acc
        sup = await supplier_service.get(organization_id, supplier_id=supplier_id)
        if sup:
            ensured, _ = await party_ledger_service.ensure_supplier_payable_account(organization_id, sup)
            if ensured and ensured.get("id"):
                if not sup.get("payable_account_id"):
                    try:
                        await update_one(
                            "suppliers",
                            row_id=supplier_id,
                            data={"payable_account_id": str(ensured["id"])},
                            organization_id=organization_id,
                        )
                    except Exception:
                        pass
                return ensured
    except Exception as exc:
        log.warning("po.resolve_supplier_ap_warning", supplier_id=str(supplier_id), error=str(exc)[:160])

    try:
        cat = await fetch_one("account_categories", filters={"code": "PAYABLE"})
        coa = await a_repo.get_chart_of_accounts(organization_id, account_type="LIABILITY", limit=100) or []
        group_ids = await engine._grouping_account_ids(organization_id)
        postable = [a for a in coa if a.get("id") not in group_ids and a.get("is_active") is not False]
        if cat:
            for a in postable:
                if a.get("account_category_id") == cat.get("id"):
                    return a
        for a in postable:
            if any(k in str(a.get("name") or "").lower() for k in ("payable", "creditor")):
                return a
    except Exception:
        pass
    return None


async def _resolve_tax_claimability(
    organization_id: uuid.UUID,
    supplier_id: Optional[uuid.UUID],
    total_tax: float,
) -> bool:
    """Return True if positive GRN sales tax should be booked to 1310 Sales Tax Input Claimable."""
    if round(float(total_tax or 0.0), 2) <= 0:
        return False
    try:
        from app.services import tax_service
        profile = await tax_service.get_organization_tax_profile(organization_id)
        if profile and profile.get("is_sales_tax_registered") is False:
            return False
        if supplier_id:
            sup = await supplier_service.get(organization_id, supplier_id=supplier_id) or {}
            s_st = str(sup.get("sales_tax_status") or "").upper()
            if s_st in ("REGISTERED_INACTIVE", "SUSPENDED", "BLACKLISTED", "NON_RECOVERABLE"):
                return False
    except Exception:
        return True
    return True


async def _create_accrual_bill_and_post_je(
    organization_id: uuid.UUID,
    *,
    supplier_id: uuid.UUID,
    source_order_id: uuid.UUID,
    source_rfq_id: Optional[uuid.UUID],
    source_po_id: Optional[uuid.UUID],
    source_grn_id: Optional[uuid.UUID],
    ref_number: str,
    bill_date: str,
    currency_code: str,
    notes: str,
    prepared_lines: List[Dict[str, Any]],
    claim_input_tax: bool,
    created_by: Optional[uuid.UUID] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Atomically create an OPEN Purchase Bill (PUR-#) and validate+post its balanced accrual JE."""
    from app.services import purchase_service, accounting_service
    from app import accounting_engine as engine

    if not prepared_lines:
        return None, None

    supplier = await supplier_service.get(organization_id, supplier_id=supplier_id) or {}
    supplier_name = str(supplier.get("name") or "Supplier")
    ap_acc = await _resolve_supplier_ap_account(organization_id, supplier_id)
    inv_acc = None
    try:
        inv_acc = await engine.ensure_inventory_account(organization_id)
    except Exception:
        inv_acc = None

    net_subtotal = round(sum(float(l.get("quantity") or 1.0) * float(l.get("unit_price") or 0.0) for l in prepared_lines), 2)
    tax_total = round(sum(float(l.get("tax_amount") or 0.0) for l in prepared_lines), 2)
    gross_total = round(net_subtotal + tax_total, 2)

    claimable_tax = tax_total if claim_input_tax else 0.0
    tax_acc = None
    if claimable_tax > 0:
        try:
            tax_acc = await engine.ensure_tax_receivable_account(organization_id)
        except Exception:
            tax_acc = None
        if not tax_acc or not tax_acc.get("id"):
            claimable_tax = 0.0

    # Group debit amounts by GL account cleanly
    debit_buckets: Dict[str, Dict[str, Any]] = {}
    bill_items: List[Dict[str, Any]] = []

    for l in prepared_lines:
        qty = float(l.get("quantity") or 1.0)
        price = float(l.get("unit_price") or 0.0)
        line_tax = float(l.get("tax_amount") or 0.0)
        line_net = round(qty * price, 2)
        debit_amt = line_net if claimable_tax > 0 else round(line_net + line_tax, 2)

        exp_acc_id = l.get("expense_account_id")
        if not exp_acc_id:
            if l.get("is_stock_line") and inv_acc and inv_acc.get("id"):
                exp_acc_id = str(inv_acc["id"])
                acc_label = str(inv_acc.get("name") or "Inventory")
            else:
                non_stock_acc = await _classify_non_stock_line_account(organization_id, str(l.get("description") or "Purchase"))
                if non_stock_acc and non_stock_acc.get("id"):
                    exp_acc_id = str(non_stock_acc["id"])
                    acc_label = str(non_stock_acc.get("name") or "Purchases")
                elif inv_acc and inv_acc.get("id"):
                    exp_acc_id = str(inv_acc["id"])
                    acc_label = str(inv_acc.get("name") or "Inventory")
                else:
                    acc_label = "Purchases"
        else:
            acc_label = str(l.get("_account_name") or "Purchases")

        if exp_acc_id and debit_amt > 0:
            bucket = debit_buckets.setdefault(
                exp_acc_id,
                {"account_id": exp_acc_id, "label": acc_label, "amount": 0.0, "items": []},
            )
            bucket["amount"] = round(bucket["amount"] + debit_amt, 2)
            bucket["items"].append({
                "description": l.get("description") or "Item",
                "quantity": qty,
            })

        bill_items.append({
            "description": l.get("description") or "Item",
            "product_id": l.get("product_id"),
            "expense_account_id": exp_acc_id if not l.get("is_stock_line") else None,
            "quantity": qty,
            "unit_price": price,
            "tax_rate_id": l.get("tax_rate_id"),
            "tax_amount": line_tax,
        })

    all_items_summary = format_items_summary(prepared_lines)
    doc_verb = "GRN Receipt" if str(ref_number or "").upper().startswith("GRN-") else "Purchase Bill"

    journal_payload: Optional[Dict[str, Any]] = None
    if ap_acc and ap_acc.get("id") and debit_buckets and gross_total > 0:
        je_lines: List[Dict[str, Any]] = []
        debit_sum = 0.0
        for acc_id, info in debit_buckets.items():
            amt = round(info["amount"], 2)
            if amt <= 0:
                continue
            debit_sum = round(debit_sum + amt, 2)
            bucket_summary = format_items_summary(info.get("items"))
            line_desc = (
                f"{info['label']}: {bucket_summary} — {supplier_name} ({ref_number})"
                if bucket_summary
                else f"{info['label']} — {ref_number} ({supplier_name})"
            )
            je_lines.append({
                "account_id": acc_id,
                "description": line_desc,
                "debit": amt,
                "credit": 0,
                "supplier_id": str(supplier_id),
            })

        if claimable_tax > 0 and tax_acc and tax_acc.get("id"):
            debit_sum = round(debit_sum + claimable_tax, 2)
            tax_subject = all_items_summary or ref_number
            je_lines.append({
                "account_id": str(tax_acc["id"]),
                "description": f"Input Sales Tax Claimable on {tax_subject} — {supplier_name} ({ref_number})",
                "debit": claimable_tax,
                "credit": 0,
                "supplier_id": str(supplier_id),
            })

        # Ensure exact cent-level debit == credit balance before atomic RPC insert
        rounding_diff = round(gross_total - debit_sum, 2)
        if abs(rounding_diff) > 0 and abs(rounding_diff) <= 0.05 and je_lines:
            je_lines[0]["debit"] = round(float(je_lines[0]["debit"]) + rounding_diff, 2)
            debit_sum = gross_total

        if abs(debit_sum - gross_total) <= 0.01:
            je_lines.append({
                "account_id": str(ap_acc["id"]),
                "description": f"Accounts Payable to {supplier_name} ({all_items_summary or ref_number}) — {ref_number}",
                "debit": 0,
                "credit": gross_total,
                "supplier_id": str(supplier_id),
            })
            je_header_desc = (
                f"{doc_verb}: {all_items_summary} — {supplier_name} ({ref_number})"
                if all_items_summary
                else f"GRN Accrual — {ref_number} ({supplier_name})"
            )
            journal_payload = {
                "transaction_date": bill_date,
                "description": je_header_desc,
                "reference": ref_number,
                "currency_code": currency_code,
                "lines": je_lines,
            }

    bill = await purchase_service.create_purchase_bill(
        organization_id=organization_id,
        supplier_id=supplier_id,
        bill_date=bill_date,
        currency_code=currency_code,
        supplier_invoice_ref=ref_number,
        notes=notes,
        items=bill_items,
        source_order_id=source_order_id,
        source_rfq_id=source_rfq_id,
        source_po_id=source_po_id,
        source_grn_id=source_grn_id,
        status="OPEN",
        journal=journal_payload,
        created_by=created_by,
    )

    je_id_str = str(bill.get("journal_entry_id") or "") or None
    if je_id_str:
        try:
            je_uuid = uuid.UUID(je_id_str)
            await accounting_service.validate_journal(entry_id=je_uuid)
            await accounting_service.post_journal(entry_id=je_uuid)
        except Exception as err:
            log.warning("po.post_accrual_journal_warning", bill_id=str(bill.get("id")), error=str(err)[:200])

    return bill, je_id_str


async def _load_chain_context(organization_id: uuid.UUID) -> Dict[str, Any]:
    """Load org procurement documents, linked bills, and linked payments once (fail-open for mocked tests)."""
    all_orders: List[Dict[str, Any]] = []
    all_bills: List[Dict[str, Any]] = []
    all_payments: List[Dict[str, Any]] = []
    all_allocs: List[Dict[str, Any]] = []
    all_order_items: List[Dict[str, Any]] = []
    all_bill_items: List[Dict[str, Any]] = []
    suppliers_map: Dict[str, Dict[str, Any]] = {}
    try:
        all_orders = await fetch_many(
            "purchase_orders",
            filters={"organization_id": str(organization_id)},
            order="created_at.asc",
            limit=500,
        )
    except Exception:
        all_orders = []
    try:
        all_bills = await fetch_many(
            "purchase_bills",
            filters={"organization_id": str(organization_id)},
            select=(
                "id,bill_number,supplier_id,status,bill_date,due_date,total,subtotal,tax_total,"
                "amount_paid,journal_entry_id,currency_code,notes,supplier_invoice_ref,"
                "source_order_id,source_rfq_id,source_po_id,source_grn_id,created_at,updated_at"
            ),
            order="created_at.desc",
            limit=500,
        )
    except Exception:
        all_bills = []
    try:
        all_payments = await fetch_many(
            "payments",
            filters={"organization_id": str(organization_id)},
            select=(
                "id,payment_number,supplier_id,payment_date,amount,payment_method,"
                "bank_account_id,cash_account_id,reference,status,journal_entry_id,created_at"
            ),
            order="created_at.desc",
            limit=500,
        )
    except Exception:
        all_payments = []
    try:
        all_allocs = await fetch_many(
            "payment_allocations",
            filters={"organization_id": str(organization_id)},
            select="id,payment_id,bill_id,amount_allocated",
            limit=500,
        )
    except Exception:
        all_allocs = []
    try:
        sup_rows = await fetch_many(
            "suppliers",
            filters={"organization_id": str(organization_id)},
            select="id,name,email,phone",
            limit=200,
        )
        suppliers_map = {str(s["id"]): s for s in sup_rows}
    except Exception:
        suppliers_map = {}

    if all_orders:
        try:
            all_order_items = await fetch_many(
                "purchase_order_items",
                filters={"organization_id": str(organization_id)},
                select="id,purchase_order_id,product_id,description,quantity,unit_price,tax_amount,line_total,line_number",
                order="line_number.asc",
                limit=1500,
            )
        except Exception:
            all_order_items = []
    if all_bills:
        try:
            all_bill_items = await fetch_many(
                "purchase_bill_items",
                filters={"organization_id": str(organization_id)},
                select="id,bill_id,product_id,description,quantity,unit_price,tax_amount,line_total,line_number",
                order="line_number.asc",
                limit=1500,
            )
        except Exception:
            all_bill_items = []

    order_items_by_order_id: Dict[str, List[Dict[str, Any]]] = {}
    for it in all_order_items:
        poid = str(it.get("purchase_order_id") or "")
        if poid:
            order_items_by_order_id.setdefault(poid, []).append(it)

    bill_items_by_bill_id: Dict[str, List[Dict[str, Any]]] = {}
    for bit in all_bill_items:
        bid_k = str(bit.get("bill_id") or "")
        if bid_k:
            bill_items_by_bill_id.setdefault(bid_k, []).append(bit)

    orders_by_id = {str(o["id"]): o for o in all_orders if o.get("id")}
    bills_by_id = {str(b["id"]): b for b in all_bills if b.get("id")}
    bills_by_order_id: Dict[str, Dict[str, Any]] = {}
    for b in all_bills:
        for fk in ("source_order_id", "source_grn_id"):
            if b.get(fk):
                bills_by_order_id[str(b[fk])] = b

    payments_by_id = {str(p["id"]): p for p in all_payments if p.get("id")}
    payments_by_bill_id: Dict[str, Dict[str, Any]] = {}
    for alloc in all_allocs:
        bid = str(alloc.get("bill_id") or "")
        pid = str(alloc.get("payment_id") or "")
        if not bid or not pid:
            continue
        p = payments_by_id.get(pid)
        if p and str(p.get("status") or "").upper() not in ("CANCELLED", "REVERSED"):
            payments_by_bill_id.setdefault(bid, p)

    return {
        "orders": all_orders,
        "orders_by_id": orders_by_id,
        "order_items_by_order_id": order_items_by_order_id,
        "bills": all_bills,
        "bills_by_id": bills_by_id,
        "bills_by_order_id": bills_by_order_id,
        "bill_items_by_bill_id": bill_items_by_bill_id,
        "payments": all_payments,
        "payments_by_id": payments_by_id,
        "payments_by_bill_id": payments_by_bill_id,
        "suppliers_map": suppliers_map,
    }


def _build_chain_nodes(
    *,
    current_id: str,
    orders_by_id: Dict[str, Dict[str, Any]],
    bills_by_id: Dict[str, Dict[str, Any]],
    bills_by_order_id: Dict[str, Dict[str, Any]],
    payments_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    payments_by_bill_id: Optional[Dict[str, Dict[str, Any]]] = None,
    start_order: Optional[Dict[str, Any]] = None,
    start_bill: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Build chronological traceability chain [RFQ -> ORDERED -> RECEIVED -> BILLED -> PAID]."""
    p_by_id = payments_by_id or {}
    p_by_bill = payments_by_bill_id or {}

    rfq_node: Optional[Dict[str, Any]] = None
    po_node: Optional[Dict[str, Any]] = None
    grn_node: Optional[Dict[str, Any]] = None
    bill_node: Optional[Dict[str, Any]] = start_bill
    payment_node: Optional[Dict[str, Any]] = None

    if start_bill:
        for fk_col, slot in (("source_rfq_id", "rfq"), ("source_po_id", "po"), ("source_grn_id", "grn")):
            ref = start_bill.get(fk_col)
            if ref and str(ref) in orders_by_id:
                if slot == "rfq":
                    rfq_node = orders_by_id[str(ref)]
                elif slot == "po":
                    po_node = orders_by_id[str(ref)]
                else:
                    grn_node = orders_by_id[str(ref)]
        if not (rfq_node or po_node or grn_node) and start_bill.get("source_order_id"):
            src = orders_by_id.get(str(start_bill["source_order_id"]))
            if src:
                start_order = src

    if start_order:
        st = str(start_order.get("status") or "").upper()
        if st == "RFQ":
            rfq_node = start_order
        elif st == "ORDERED":
            po_node = start_order
        elif st == "RECEIVED":
            grn_node = start_order

        # Walk backward
        if not rfq_node and start_order.get("source_rfq_id"):
            rfq_node = orders_by_id.get(str(start_order["source_rfq_id"]))
        if not po_node and start_order.get("source_po_id"):
            po_node = orders_by_id.get(str(start_order["source_po_id"]))
        if start_order.get("parent_order_id"):
            parent = orders_by_id.get(str(start_order["parent_order_id"]))
            if parent:
                pst = str(parent.get("status") or "").upper()
                if pst == "RFQ" and not rfq_node:
                    rfq_node = parent
                elif pst == "ORDERED" and not po_node:
                    po_node = parent
                if parent.get("parent_order_id") and not rfq_node:
                    gp = orders_by_id.get(str(parent["parent_order_id"]))
                    if gp and str(gp.get("status") or "").upper() == "RFQ":
                        rfq_node = gp

        # Walk forward along promoted_to_order_id / promoted_to_bill_id
        cursor = start_order
        for _ in range(4):
            nxt_id = cursor.get("promoted_to_order_id")
            if not nxt_id or str(nxt_id) not in orders_by_id:
                break
            nxt = orders_by_id[str(nxt_id)]
            nst = str(nxt.get("status") or "").upper()
            if nst == "ORDERED" and not po_node:
                po_node = nxt
            elif nst == "RECEIVED" and not grn_node:
                grn_node = nxt
            cursor = nxt

        # Include BILLED node ONLY once promoted (or legacy direct source_order link without unpromoted accrual)
        for node in (grn_node, po_node, rfq_node, start_order):
            if node and not bill_node:
                b_id = node.get("promoted_to_bill_id")
                if b_id and str(b_id) in bills_by_id:
                    bill_node = bills_by_id[str(b_id)]
                elif not node.get("accrual_bill_id") and str(node.get("id")) in bills_by_order_id:
                    legacy_b = bills_by_order_id[str(node["id"])]
                    if str(legacy_b.get("status") or "").upper() != "VOIDED":
                        bill_node = legacy_b

    # Resolve settlement Payment node if bill/order was paid
    for node in (grn_node, po_node, start_order):
        if node and not payment_node and node.get("payment_id"):
            payment_node = p_by_id.get(str(node["payment_id"]))
    if not payment_node and bill_node and bill_node.get("id"):
        payment_node = p_by_bill.get(str(bill_node["id"]))

    nodes: List[Dict[str, Any]] = []
    seen_ids = set()
    for stage_name, item, rec_type in (
        ("RFQ", rfq_node, "ORDER"),
        ("ORDERED", po_node, "ORDER"),
        ("RECEIVED", grn_node, "ORDER"),
        ("BILLED", bill_node, "BILL"),
        ("PAID", payment_node, "PAYMENT"),
    ):
        if not item or not item.get("id"):
            continue
        item_id = str(item["id"])
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        if rec_type == "BILL":
            doc_num = item.get("bill_number") or stage_name
            doc_date = item.get("bill_date")
        elif rec_type == "PAYMENT":
            doc_num = item.get("payment_number") or item.get("reference") or "PAY"
            doc_date = item.get("payment_date")
        else:
            doc_num = item.get("po_number") or stage_name
            doc_date = item.get("order_date")
        nodes.append({
            "id": item_id,
            "doc_number": doc_num,
            "stage": stage_name,
            "status": str(item.get("status") or stage_name),
            "record_type": rec_type,
            "order_date": doc_date,
            "total": float(item.get("total") or item.get("amount") or 0.0),
            "is_current": item_id == str(current_id),
        })
    return nodes


def _enrich_order_row(
    o: Dict[str, Any],
    *,
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    orders_by_id = ctx["orders_by_id"]
    bills_by_id = ctx["bills_by_id"]
    bills_by_order_id = ctx["bills_by_order_id"]
    payments_by_id = ctx.get("payments_by_id") or {}
    payments_by_bill_id = ctx.get("payments_by_bill_id") or {}
    suppliers_map = ctx["suppliers_map"]

    enriched = dict(o)
    oid = str(enriched.get("id") or "")
    s_id = str(enriched.get("supplier_id") or "")
    sup = suppliers_map.get(s_id, {})
    enriched["record_type"] = "ORDER"
    enriched["supplier_name"] = sup.get("name") or enriched.get("supplier_name") or "—"
    enriched["supplier_email"] = sup.get("email") or ""
    enriched["supplier_phone"] = sup.get("phone") or ""

    if oid and oid not in orders_by_id:
        orders_by_id[oid] = enriched

    parent = orders_by_id.get(str(enriched.get("parent_order_id") or ""))
    src_rfq = orders_by_id.get(str(enriched.get("source_rfq_id") or ""))
    src_po = orders_by_id.get(str(enriched.get("source_po_id") or ""))
    nxt_ord = orders_by_id.get(str(enriched.get("promoted_to_order_id") or ""))

    accrual_bill_id_str = str(enriched.get("accrual_bill_id") or "")
    promoted_bill_id_str = str(enriched.get("promoted_to_bill_id") or "")
    accrual_bill = bills_by_id.get(accrual_bill_id_str) if accrual_bill_id_str else None
    nxt_bill = bills_by_id.get(promoted_bill_id_str) if promoted_bill_id_str else None
    if not nxt_bill and not accrual_bill:
        legacy_bill = bills_by_order_id.get(oid)
        if legacy_bill and str(legacy_bill.get("status") or "").upper() != "VOIDED":
            nxt_bill = legacy_bill

    enriched["parent_po_number"] = parent.get("po_number") if parent else None
    enriched["source_rfq_number"] = src_rfq.get("po_number") if src_rfq else None
    enriched["source_po_number"] = src_po.get("po_number") if src_po else None
    enriched["promoted_to_po_number"] = nxt_ord.get("po_number") if nxt_ord else None
    enriched["promoted_to_status"] = nxt_ord.get("status") if nxt_ord else None

    if accrual_bill:
        enriched["accrual_bill_id"] = accrual_bill.get("id")
        enriched["accrual_bill_number"] = accrual_bill.get("bill_number")
        enriched["accrual_bill_status"] = accrual_bill.get("status")
        enriched["accrual_journal_entry_id"] = (
            enriched.get("accrual_journal_entry_id") or accrual_bill.get("journal_entry_id")
        )
    else:
        enriched["accrual_bill_number"] = None
        enriched["accrual_bill_status"] = None

    if nxt_bill:
        enriched["promoted_to_bill_id"] = enriched.get("promoted_to_bill_id") or nxt_bill.get("id")
        enriched["promoted_to_bill_number"] = nxt_bill.get("bill_number")
        enriched["promoted_to_bill_status"] = nxt_bill.get("status")
    else:
        enriched["promoted_to_bill_number"] = None
        enriched["promoted_to_bill_status"] = None

    pay_row = None
    if enriched.get("payment_id"):
        pay_row = payments_by_id.get(str(enriched["payment_id"]))
    elif nxt_bill and nxt_bill.get("id"):
        pay_row = payments_by_bill_id.get(str(nxt_bill["id"]))
    if pay_row:
        enriched["payment_id"] = enriched.get("payment_id") or pay_row.get("id")
        enriched["payment_number"] = pay_row.get("payment_number")
        enriched["payment_method"] = enriched.get("payment_method") or pay_row.get("payment_method")
    else:
        enriched["payment_number"] = None

    enriched["is_promoted"] = bool(enriched.get("promoted_to_order_id") or enriched.get("promoted_to_bill_id"))
    order_items_map = ctx.get("order_items_by_order_id") or {}
    row_items = (
        order_items_map.get(oid)
        or enriched.get("items")
        or (order_items_map.get(str(enriched.get("parent_order_id") or "")))
        or (order_items_map.get(str(enriched.get("source_po_id") or "")))
        or (order_items_map.get(str(enriched.get("source_rfq_id") or "")))
        or []
    )
    summary_text = format_items_summary(row_items) or enriched.get("item_summary")
    enriched["item_summary"] = summary_text
    enriched["description"] = summary_text or enriched.get("notes")
    enriched["chain"] = _build_chain_nodes(
        current_id=oid,
        orders_by_id=orders_by_id,
        bills_by_id=bills_by_id,
        bills_by_order_id=bills_by_order_id,
        payments_by_id=payments_by_id,
        payments_by_bill_id=payments_by_bill_id,
        start_order=enriched,
    )
    return enriched


async def list_orders(
    organization_id: uuid.UUID,
    *,
    status: Optional[str] = None,
    query: str = "",
    limit: int = 100,
) -> List[Dict[str, Any]]:
    ctx = await _load_chain_context(organization_id)
    raw_orders = await po_repo.search_purchase_orders(
        organization_id, status=None, query=query, limit=limit
    )

    enriched_orders = [_enrich_order_row(o, ctx=ctx) for o in raw_orders]

    # Project promoted Purchase Bills derived from procurement chain into the BILLED stage view
    billed_projections: List[Dict[str, Any]] = []
    suppliers_map = ctx["suppliers_map"]
    orders_by_id = ctx["orders_by_id"]
    bills_by_id = ctx["bills_by_id"]
    bills_by_order_id = ctx["bills_by_order_id"]
    payments_by_id = ctx.get("payments_by_id") or {}
    payments_by_bill_id = ctx.get("payments_by_bill_id") or {}

    for b in ctx["bills"]:
        has_link = any(b.get(k) for k in ("source_order_id", "source_grn_id", "source_po_id", "source_rfq_id"))
        if not has_link:
            continue
        if str(b.get("status") or "").upper() == "VOIDED":
            continue

        bid = str(b["id"])
        grn = orders_by_id.get(str(b.get("source_grn_id") or ""))
        po = orders_by_id.get(str(b.get("source_po_id") or ""))
        rfq = orders_by_id.get(str(b.get("source_rfq_id") or ""))
        src_ord = orders_by_id.get(str(b.get("source_order_id") or ""))

        # GRN creates an OPEN accrual bill at RECEIVED stage — keep it out of BILLED tab until promoted
        linked_grn = grn or (src_ord if src_ord and str(src_ord.get("status") or "").upper() == "RECEIVED" else None)
        if linked_grn and str(linked_grn.get("accrual_bill_id") or "") == bid and not linked_grn.get("promoted_to_bill_id"):
            continue

        s_id = str(b.get("supplier_id") or "")
        sup = suppliers_map.get(s_id, {})
        pay_row = (
            payments_by_id.get(str((linked_grn or {}).get("payment_id") or ""))
            or payments_by_bill_id.get(bid)
        )
        chain = _build_chain_nodes(
            current_id=bid,
            orders_by_id=orders_by_id,
            bills_by_id=bills_by_id,
            bills_by_order_id=bills_by_order_id,
            payments_by_id=payments_by_id,
            payments_by_bill_id=payments_by_bill_id,
            start_bill=b,
        )
        bill_items_map = ctx.get("bill_items_by_bill_id") or {}
        order_items_map = ctx.get("order_items_by_order_id") or {}
        proj_items = (
            bill_items_map.get(bid)
            or order_items_map.get(str(b.get("source_grn_id") or ""))
            or order_items_map.get(str(b.get("source_po_id") or ""))
            or order_items_map.get(str(b.get("source_rfq_id") or ""))
            or order_items_map.get(str(b.get("source_order_id") or ""))
            or []
        )
        proj_item_summary = format_items_summary(proj_items)
        proj = {
            "id": bid,
            "organization_id": str(organization_id),
            "po_number": b.get("bill_number") or "PUR",
            "record_type": "BILL",
            "bill_id": bid,
            "bill_status": b.get("status") or "OPEN",
            "accrual_bill_id": bid,
            "accrual_bill_number": b.get("bill_number"),
            "accrual_bill_status": b.get("status"),
            "accrual_journal_entry_id": b.get("journal_entry_id"),
            "payment_id": (pay_row or {}).get("id") or (linked_grn or {}).get("payment_id"),
            "payment_number": (pay_row or {}).get("payment_number"),
            "payment_method": (linked_grn or {}).get("payment_method") or (pay_row or {}).get("payment_method") or ("CREDIT" if str(b.get("status") or "").upper() == "OPEN" else None),
            "supplier_id": b.get("supplier_id"),
            "supplier_name": sup.get("name") or "—",
            "supplier_email": sup.get("email") or "",
            "supplier_phone": sup.get("phone") or "",
            "status": "BILLED",
            "order_date": b.get("bill_date"),
            "expected_delivery_date": None,
            "currency_code": b.get("currency_code") or "PKR",
            "subtotal": float(b.get("subtotal") or 0.0),
            "tax_total": float(b.get("tax_total") or 0.0),
            "total": float(b.get("total") or 0.0),
            "notes": b.get("notes"),
            "terms": None,
            "item_summary": proj_item_summary,
            "description": proj_item_summary or b.get("notes"),
            "source_order_id": b.get("source_order_id"),
            "source_grn_id": b.get("source_grn_id"),
            "source_po_id": b.get("source_po_id"),
            "source_rfq_id": b.get("source_rfq_id"),
            "source_grn_number": (linked_grn or {}).get("po_number"),
            "source_po_number": (po or {}).get("po_number"),
            "source_rfq_number": (rfq or {}).get("po_number"),
            "is_promoted": False,
            "chain": chain,
            "created_at": b.get("created_at") or b.get("bill_date") or "",
            "updated_at": b.get("updated_at") or b.get("bill_date") or "",
        }
        if query:
            q_low = query.lower()
            haystack = " ".join(
                str(x or "") for x in (
                    proj["po_number"], proj["supplier_name"], proj.get("item_summary"),
                    proj.get("notes"), proj.get("payment_number"),
                    proj.get("source_grn_number"), proj.get("source_po_number"), proj.get("source_rfq_number"),
                )
            ).lower()
            if q_low not in haystack:
                continue
        billed_projections.append(proj)

    combined = billed_projections + enriched_orders
    combined.sort(key=lambda r: str(r.get("created_at") or r.get("order_date") or ""), reverse=True)

    status_upper = str(status or "ALL").upper()
    if status_upper != "ALL":
        combined = [r for r in combined if str(r.get("status") or "").upper() == status_upper]

    return combined[:limit]


async def get_order_with_items(
    organization_id: uuid.UUID, *, order_id: uuid.UUID
) -> Optional[Dict[str, Any]]:
    ctx = await _load_chain_context(organization_id)
    order = await po_repo.get_purchase_order(organization_id, order_id=order_id)
    if not order:
        bill = ctx["bills_by_id"].get(str(order_id))
        if not bill:
            bill = await fetch_one(
                "purchase_bills",
                filters={"id": str(order_id), "organization_id": str(organization_id)},
            )
        if not bill:
            return None
        bill_items = await fetch_many(
            "purchase_bill_items",
            filters={"bill_id": str(order_id), "organization_id": str(organization_id)},
            order="line_number.asc",
        )
        sup = None
        if bill.get("supplier_id"):
            sup = await supplier_service.get(organization_id, supplier_id=uuid.UUID(str(bill["supplier_id"])))
        pay_row = (ctx.get("payments_by_bill_id") or {}).get(str(order_id))
        linked_grn = ctx["orders_by_id"].get(str(bill.get("source_grn_id") or ""))
        chain = _build_chain_nodes(
            current_id=str(order_id),
            orders_by_id=ctx["orders_by_id"],
            bills_by_id=ctx["bills_by_id"],
            bills_by_order_id=ctx["bills_by_order_id"],
            payments_by_id=ctx.get("payments_by_id"),
            payments_by_bill_id=ctx.get("payments_by_bill_id"),
            start_bill=bill,
        )
        bill_summary = format_items_summary(bill_items)
        return {
            **bill,
            "po_number": bill.get("bill_number") or "PUR",
            "record_type": "BILL",
            "bill_id": str(order_id),
            "bill_status": bill.get("status"),
            "accrual_bill_id": str(order_id),
            "accrual_bill_number": bill.get("bill_number"),
            "accrual_bill_status": bill.get("status"),
            "accrual_journal_entry_id": bill.get("journal_entry_id"),
            "payment_id": (pay_row or {}).get("id") or (linked_grn or {}).get("payment_id"),
            "payment_number": (pay_row or {}).get("payment_number"),
            "payment_method": (linked_grn or {}).get("payment_method") or (pay_row or {}).get("payment_method") or ("CREDIT" if str(bill.get("status") or "").upper() == "OPEN" else None),
            "status": "BILLED",
            "order_date": bill.get("bill_date"),
            "items": bill_items,
            "item_summary": bill_summary,
            "description": bill_summary or bill.get("notes"),
            "supplier": sup,
            "supplier_name": (sup or {}).get("name") or "—",
            "chain": chain,
        }

    items = await po_repo.get_purchase_order_items(organization_id, order_id=order_id)
    enriched = _enrich_order_row(order, ctx=ctx)
    enriched["items"] = items
    order_summary = enriched.get("item_summary") or format_items_summary(items)
    enriched["item_summary"] = order_summary
    enriched["description"] = order_summary or enriched.get("notes")

    if enriched.get("supplier_id"):
        sup = await supplier_service.get(organization_id, supplier_id=uuid.UUID(str(enriched["supplier_id"])))
        enriched["supplier"] = sup
        enriched["supplier_name"] = (sup or {}).get("name") or "—"
    else:
        enriched["supplier"] = None
        enriched["supplier_name"] = "—"

    return enriched


async def create_order(
    organization_id: uuid.UUID,
    *,
    supplier_id: Optional[uuid.UUID] = None,
    items: List[Dict[str, Any]],
    status: str = "RFQ",
    order_date: Optional[str] = None,
    expected_delivery_date: Optional[str] = None,
    notes: Optional[str] = None,
    terms: Optional[str] = None,
    parent_order_id: Optional[uuid.UUID] = None,
    source_rfq_id: Optional[uuid.UUID] = None,
    source_po_id: Optional[uuid.UUID] = None,
    created_by: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    if supplier_id:
        sup = await supplier_service.get(organization_id, supplier_id=supplier_id)
        if not sup:
            raise ValueError(f"Supplier {supplier_id} not found")

    if not items:
        raise ValueError("Purchase order must contain at least one line item.")

    return await po_repo.create_purchase_order(
        organization_id=organization_id,
        supplier_id=supplier_id,
        items=items,
        status=status,
        order_date=order_date,
        expected_delivery_date=expected_delivery_date,
        notes=notes,
        terms=terms,
        parent_order_id=parent_order_id,
        source_rfq_id=source_rfq_id,
        source_po_id=source_po_id,
        created_by=created_by,
    )


async def _post_grn_stock_and_accrual(
    organization_id: uuid.UUID,
    *,
    po_order: Dict[str, Any],
    grn_order: Dict[str, Any],
    supp_uuid: Optional[uuid.UUID],
    source_rfq_uuid: Optional[uuid.UUID],
    source_po_uuid: Optional[uuid.UUID],
    auto_receive_stock: bool,
    created_by: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Match GRN items to catalogue, post idempotent stock receipts, and accrue OPEN Purchase Bill + JE."""
    from app.services import inventory_service

    grn_id = uuid.UUID(str(grn_order["id"]))
    grn_number = str(grn_order.get("po_number") or "GRN")
    po_number = str(po_order.get("po_number") or "PO")
    grn_date = str(grn_order.get("order_date") or date.today().isoformat())
    raw_items = list(grn_order.get("items") or po_order.get("items") or [])

    total_tax = round(sum(float(it.get("tax_amount") or 0.0) for it in raw_items), 2)
    claim_input_tax = await _resolve_tax_claimability(organization_id, supp_uuid, total_tax)

    org_products = await _load_org_products_safe(organization_id)
    try:
        existing_movs = await fetch_many(
            "inventory_movements",
            filters={
                "organization_id": str(organization_id),
                "source_type": "purchase_order",
                "source_id": str(grn_id),
            },
            limit=200,
        ) or []
    except Exception:
        existing_movs = []
    already_received_pids = {
        str(m.get("product_id"))
        for m in existing_movs
        if str(m.get("direction") or "").upper() == "RECEIPT" and m.get("product_id")
    }

    prepared_lines: List[Dict[str, Any]] = []
    stock_updates: List[Dict[str, Any]] = []

    for it in raw_items:
        qty = float(it.get("quantity") or 0.0)
        unit_price = float(it.get("unit_price") or 0.0)
        line_tax = float(it.get("tax_amount") or 0.0)
        desc = str(it.get("description") or "Item")

        matched_product = _match_catalogue_product_for_line(it, org_products)
        resolved_pid = str(matched_product["id"]) if matched_product and matched_product.get("id") else (str(it["product_id"]) if it.get("product_id") else None)

        # Backfill resolved product_id onto GRN item row so future views retain the link
        if matched_product and not it.get("product_id") and it.get("id"):
            try:
                await update_one(
                    "purchase_order_items",
                    row_id=uuid.UUID(str(it["id"])),
                    data={"product_id": resolved_pid},
                    organization_id=organization_id,
                )
            except Exception:
                pass

        is_service_line = _looks_like_service(desc) or _looks_like_fixed_asset(desc)
        is_stock_line = bool(resolved_pid and (matched_product is None or not _looks_like_service(str(matched_product.get("name") or desc))))

        # IAS 2: Exclude claimable GST from inventory valuation cost; capitalize non-recoverable tax
        eff_unit_cost = (
            unit_price
            if (claim_input_tax or line_tax <= 0 or qty <= 0)
            else round(((qty * unit_price) + line_tax) / qty, 4)
        )

        if is_stock_line and auto_receive_stock and resolved_pid and qty > 0:
            p_uuid = uuid.UUID(resolved_pid)
            if resolved_pid not in already_received_pids:
                try:
                    await inventory_service.receive_stock(
                        organization_id,
                        product_id=p_uuid,
                        quantity=qty,
                        unit_cost=eff_unit_cost,
                        source_type="purchase_order",
                        source_id=grn_id,
                        movement_date=grn_date,
                        description=f"Received on {grn_number} (PO {po_number}) - {desc}",
                    )
                    already_received_pids.add(resolved_pid)
                    stock_updates.append({
                        "product_id": resolved_pid,
                        "product_code": (matched_product or {}).get("product_code"),
                        "product_name": (matched_product or {}).get("name") or desc,
                        "quantity": qty,
                        "unit_cost": eff_unit_cost,
                    })
                except Exception as err:
                    log.warning("po.receive_stock_error", order_id=str(grn_id), error=str(err))

            if matched_product:
                prod_patch: Dict[str, Any] = {}
                if not matched_product.get("is_stock_tracked") and not is_service_line:
                    prod_patch["is_stock_tracked"] = True
                prev_cost = matched_product.get("cost_price")
                if eff_unit_cost > 0 and (prev_cost is None or abs(float(prev_cost) - eff_unit_cost) > 0.001):
                    prod_patch["cost_price"] = round(eff_unit_cost, 2)
                if prod_patch:
                    try:
                        await update_one(
                            "products",
                            row_id=p_uuid,
                            data=prod_patch,
                            organization_id=organization_id,
                        )
                    except Exception:
                        pass

        prepared_lines.append({
            "product_id": resolved_pid,
            "description": desc,
            "quantity": qty if qty > 0 else 1.0,
            "unit_price": unit_price,
            "tax_rate_id": it.get("tax_rate_id"),
            "tax_amount": line_tax,
            "is_stock_line": is_stock_line,
        })

    accrual_bill: Optional[Dict[str, Any]] = None
    accrual_je_id: Optional[str] = None
    if supp_uuid and not grn_order.get("accrual_bill_id"):
        chain_refs = [
            ref for ref in (
                grn_number,
                po_number if po_number != grn_number else None,
                po_order.get("source_rfq_number"),
            ) if ref
        ]
        bill_notes = f"GRN Accrual from {' <- '.join(chain_refs)}" if chain_refs else f"GRN Accrual from {grn_number}"
        accrual_bill, accrual_je_id = await _create_accrual_bill_and_post_je(
            organization_id,
            supplier_id=supp_uuid,
            source_order_id=grn_id,
            source_rfq_id=source_rfq_uuid,
            source_po_id=source_po_uuid,
            source_grn_id=grn_id,
            ref_number=grn_number,
            bill_date=grn_date,
            currency_code=str(grn_order.get("currency_code") or po_order.get("currency_code") or "PKR"),
            notes=bill_notes,
            prepared_lines=prepared_lines,
            claim_input_tax=claim_input_tax,
            created_by=created_by,
        )
        if accrual_bill and accrual_bill.get("id"):
            await po_repo.mark_purchase_order_promoted(
                organization_id,
                order_id=grn_id,
                accrual_bill_id=uuid.UUID(str(accrual_bill["id"])),
                accrual_journal_entry_id=uuid.UUID(accrual_je_id) if accrual_je_id else None,
            )

    return {
        "stock_updates": stock_updates,
        "accrual_bill": accrual_bill,
        "accrual_journal_entry_id": accrual_je_id,
    }


async def _reverse_grn_stock_and_accrual(
    organization_id: uuid.UUID,
    *,
    grn_order: Dict[str, Any],
) -> None:
    """Safely reverse unpromoted GRN stock receipts, posted accrual JE, and unpaid accrual bill on cancellation."""
    from app.services import inventory_service, accounting_service, purchase_service

    grn_id = uuid.UUID(str(grn_order["id"]))
    grn_number = str(grn_order.get("po_number") or "GRN")

    if grn_order.get("accrual_journal_entry_id"):
        try:
            je_uuid = uuid.UUID(str(grn_order["accrual_journal_entry_id"]))
            je = await accounting_service.get_entry(organization_id, entry_id=je_uuid)
            if je and str(je.get("status") or "").upper() == "POSTED":
                await accounting_service.reverse_journal(
                    entry_id=je_uuid,
                    reason=f"Cancelled GRN {grn_number}",
                )
        except Exception as err:
            log.warning("po.cancel_reverse_je_warning", grn_id=str(grn_id), error=str(err)[:160])

    if grn_order.get("accrual_bill_id"):
        try:
            bill_uuid = uuid.UUID(str(grn_order["accrual_bill_id"]))
            bill = await purchase_service.get_purchase_bill(organization_id, bill_id=bill_uuid)
            if bill and str(bill.get("status") or "").upper() in ("OPEN", "DRAFT") and float(bill.get("amount_paid") or 0.0) <= 0.01:
                await update_one(
                    "purchase_bills",
                    row_id=bill_uuid,
                    data={
                        "status": "VOIDED",
                        "voided_at": datetime.now(timezone.utc).isoformat(),
                    },
                    organization_id=organization_id,
                )
        except Exception as err:
            log.warning("po.cancel_void_bill_warning", grn_id=str(grn_id), error=str(err)[:160])

    try:
        movs = await fetch_many(
            "inventory_movements",
            filters={
                "organization_id": str(organization_id),
                "source_type": "purchase_order",
                "source_id": str(grn_id),
            },
            limit=200,
        ) or []
        for m in movs:
            if str(m.get("direction") or "").upper() != "RECEIPT" or not m.get("product_id"):
                continue
            p_uuid = uuid.UUID(str(m["product_id"]))
            qty = float(m.get("quantity") or 0.0)
            ucost = float(m.get("unit_cost") or 0.0)
            if qty <= 0:
                continue
            pos = await inventory_service.stock_position(organization_id, product_id=p_uuid)
            on_hand = float((pos or {}).get("quantity_on_hand") or 0.0)
            issue_qty = min(qty, on_hand)
            if issue_qty > 0:
                await inventory_service.issue_stock(
                    organization_id,
                    product_id=p_uuid,
                    quantity=issue_qty,
                    unit_cost=ucost,
                    source_type="purchase_order_reversal",
                    source_id=grn_id,
                    movement_date=date.today().isoformat(),
                    description=f"Reversed stock receipt on cancelled {grn_number}",
                )
    except Exception as err:
        log.warning("po.cancel_reverse_stock_warning", grn_id=str(grn_id), error=str(err)[:160])


async def transition_order_status(
    organization_id: uuid.UUID,
    *,
    order_id: uuid.UUID,
    new_status: str,
    auto_receive_stock: bool = True,
    auto_create_bill: bool = False,
    payment_method: Optional[str] = None,
    bank_account_id: Optional[uuid.UUID] = None,
    cash_account_id: Optional[uuid.UUID] = None,
    bank_name: Optional[str] = None,
    payment_date: Optional[str] = None,
    payment_reference: Optional[str] = None,
    wht_rate_percent: Optional[float] = None,
    wht_amount: Optional[float] = None,
    require_payment_choice: bool = False,
    created_by: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Advance procurement along an immutable linked stage chain:
    - RFQ -> ORDERED: preserves RFQ row & creates new PO-0000xx row linked back to RFQ
    - ORDERED -> RECEIVED: preserves PO row, creates GRN-0000xx row, updates catalogue stock, & creates OPEN PUR-# + posted accrual JE
    - RECEIVED -> BILLED: enforces payment decision (Bank/Cash/Credit), reuses accrued PUR-# with zero double-posting, & records PAY-# if paid
    - * -> CANCELLED: marks un-promoted stage row CANCELLED in place (and reverses GRN stock/accrual if RECEIVED)
    """
    order = await get_order_with_items(organization_id, order_id=order_id)
    if not order:
        raise ValueError(f"Purchase order {order_id} not found")

    current_status = str(order.get("status") or "").upper()
    target_status = str(new_status or "").upper()
    norm_pm_top = normalize_po_payment_method(payment_method)

    # Support settling an existing OPEN credit bill directly from the Orders / Billed view
    if (
        order.get("record_type") == "BILL"
        and current_status == "BILLED"
        and target_status in ("BILLED", "PAID")
    ):
        bill_stat = str(order.get("bill_status") or "").upper()
        if bill_stat == "PAID" or order.get("payment_id"):
            return order
        if norm_pm_top not in ("BANK_TRANSFER", "CASH", "CHEQUE", "CARD"):
            raise ValueError("Specify Bank or Cash payment method to record payment against this Open bill.")
        from app.services import payment_service

        supp_id_raw = order.get("supplier_id")
        if not supp_id_raw:
            raise ValueError("A supplier is required before settling a Purchase Bill.")
        bill_tot = float(order.get("total") or 0.0)
        bill_paid = float(order.get("amount_paid") or 0.0)
        due_amount = round(max(0.0, bill_tot - bill_paid), 2)
        if due_amount <= 0.01:
            return order
        bill_summary = format_items_summary(order.get("items"))
        note_suffix = f" ({bill_summary})" if bill_summary else ""
        created_payment = await payment_service.record_supplier_payment(
            organization_id=organization_id,
            supplier_id=uuid.UUID(str(supp_id_raw)),
            amount=due_amount,
            payment_date=payment_date or date.today().isoformat(),
            payment_method=norm_pm_top,
            currency_code=str(order.get("currency_code") or "PKR"),
            bank_account_id=bank_account_id,
            cash_account_id=cash_account_id,
            bank_name=bank_name,
            reference=payment_reference or order.get("po_number"),
            notes=f"Settlement for {order.get('po_number')}{note_suffix}",
            bill_id=order_id,
            wht_rate_percent=wht_rate_percent,
            wht_amount=wht_amount,
            created_by=created_by,
        )
        pay_uuid = uuid.UUID(str(created_payment["id"])) if created_payment and created_payment.get("id") else None
        resolved_bank_id = bank_account_id or (
            uuid.UUID(str(created_payment["bank_account_id"]))
            if created_payment and created_payment.get("bank_account_id")
            else None
        )
        resolved_cash_id = cash_account_id or (
            uuid.UUID(str(created_payment["cash_account_id"]))
            if created_payment and created_payment.get("cash_account_id")
            else None
        )
        linked_ord_id = order.get("source_grn_id") or order.get("source_order_id") or order.get("source_po_id")
        if linked_ord_id and pay_uuid:
            try:
                await po_repo.mark_purchase_order_promoted(
                    organization_id,
                    order_id=uuid.UUID(str(linked_ord_id)),
                    payment_id=pay_uuid,
                    payment_method=norm_pm_top,
                    bank_account_id=resolved_bank_id,
                    cash_account_id=resolved_cash_id,
                )
            except Exception:
                pass
        result = await get_order_with_items(organization_id, order_id=order_id) or {}
        if created_payment:
            result["created_payment"] = created_payment
        result["payment_method"] = norm_pm_top
        return result

    if current_status == target_status:
        return order

    if current_status in ("CANCELLED", "BILLED"):
        raise ValueError(f"Purchase order is in locked status '{current_status}' and cannot be transitioned.")

    if order.get("promoted_to_order_id") or order.get("promoted_to_bill_id"):
        if target_status != "CANCELLED":
            nxt_ref = order.get("promoted_to_po_number") or order.get("promoted_to_bill_number") or "next stage"
            raise ValueError(f"Document {order.get('po_number')} was already promoted to {nxt_ref}.")

    if target_status == "CANCELLED":
        if current_status == "RECEIVED":
            if order.get("promoted_to_bill_id") or order.get("payment_id"):
                raise ValueError("Cannot cancel a GRN that has already been billed/settled.")
            await _reverse_grn_stock_and_accrual(organization_id, grn_order=order)
        updated = await po_repo.update_purchase_order_status(
            organization_id, order_id=order_id, new_status="CANCELLED"
        )
        return await get_order_with_items(organization_id, order_id=order_id) or updated

    order_items = [
        {
            "product_id": it.get("product_id"),
            "description": it.get("description") or "Item",
            "quantity": float(it.get("quantity") or 1.0),
            "unit_price": float(it.get("unit_price") or 0.0),
            "tax_rate_id": it.get("tax_rate_id"),
            "tax_amount": float(it.get("tax_amount") or 0.0),
        }
        for it in (order.get("items") or [])
    ]

    source_rfq_uuid: Optional[uuid.UUID] = (
        order_id
        if current_status == "RFQ"
        else (uuid.UUID(str(order["source_rfq_id"])) if order.get("source_rfq_id") else None)
    )
    source_po_uuid: Optional[uuid.UUID] = (
        order_id
        if current_status == "ORDERED"
        else (uuid.UUID(str(order["source_po_id"])) if order.get("source_po_id") else None)
    )
    supp_uuid = uuid.UUID(str(order["supplier_id"])) if order.get("supplier_id") else None

    if target_status in ("ORDERED", "RECEIVED"):
        promoted = await po_repo.create_purchase_order(
            organization_id=organization_id,
            supplier_id=supp_uuid,
            items=order_items or [{"description": order.get("po_number") or "Procurement item", "quantity": 1.0, "unit_price": float(order.get("total") or 0.0)}],
            status=target_status,
            order_date=date.today().isoformat(),
            expected_delivery_date=order.get("expected_delivery_date"),
            currency_code=order.get("currency_code") or "PKR",
            notes=order.get("notes"),
            terms=order.get("terms"),
            parent_order_id=order_id,
            source_rfq_id=source_rfq_uuid,
            source_po_id=source_po_uuid,
            created_by=created_by,
        )
        promoted_id = uuid.UUID(str(promoted["id"]))
        await po_repo.mark_purchase_order_promoted(
            organization_id,
            order_id=order_id,
            promoted_to_order_id=promoted_id,
        )

        grn_side_effects: Dict[str, Any] = {}
        if target_status == "RECEIVED":
            grn_side_effects = await _post_grn_stock_and_accrual(
                organization_id,
                po_order=order,
                grn_order=promoted,
                supp_uuid=supp_uuid,
                source_rfq_uuid=source_rfq_uuid,
                source_po_uuid=source_po_uuid or promoted_id if current_status == "RFQ" else source_po_uuid,
                auto_receive_stock=auto_receive_stock,
                created_by=created_by,
            )

        enriched_promoted = await get_order_with_items(organization_id, order_id=promoted_id) or promoted
        enriched_promoted["promoted_from"] = {
            "id": str(order_id),
            "po_number": order.get("po_number"),
            "status": current_status,
        }
        if grn_side_effects.get("stock_updates"):
            enriched_promoted["stock_updates"] = grn_side_effects["stock_updates"]
        if grn_side_effects.get("accrual_bill"):
            enriched_promoted["accrual_bill"] = grn_side_effects["accrual_bill"]
        if grn_side_effects.get("accrual_journal_entry_id"):
            enriched_promoted["accrual_journal_entry_id"] = grn_side_effects["accrual_journal_entry_id"]
        return enriched_promoted

    # Stage 4: BILLED
    norm_pm = normalize_po_payment_method(payment_method)
    if auto_create_bill and require_payment_choice and not norm_pm:
        raise ValueError(
            "Payment method is required when converting to Bill. Please specify Bank, Cash, or On Credit."
        )

    created_bill = None
    created_payment = None
    reused_accrual = False
    if auto_create_bill:
        if not supp_uuid:
            raise ValueError("A supplier is required before converting to a Purchase Bill.")
        from app.services import purchase_service, payment_service

        source_grn_uuid = order_id if current_status == "RECEIVED" else None

        # 1. Reuse GRN accrued OPEN bill if already generated (zero double-posting)
        existing_accrual_id = order.get("accrual_bill_id")
        if existing_accrual_id:
            try:
                existing_bill = await fetch_one(
                    "purchase_bills",
                    filters={
                        "id": str(existing_accrual_id),
                        "organization_id": str(organization_id),
                    },
                )
                if not existing_bill:
                    existing_bill = await purchase_service.get_purchase_bill(
                        organization_id, bill_id=uuid.UUID(str(existing_accrual_id))
                    )
                if existing_bill and str(existing_bill.get("status") or "").upper() != "VOIDED":
                    created_bill = existing_bill
                    reused_accrual = True
            except Exception:
                created_bill = None

        # 2. Otherwise create accrual bill + JE (e.g. legacy GRN or direct PO -> BILLED)
        if not created_bill:
            chain_refs = [
                ref for ref in (
                    order.get("po_number"),
                    order.get("source_po_number"),
                    order.get("source_rfq_number"),
                ) if ref
            ]
            bill_notes = f"Generated from {' <- '.join(chain_refs)}" if chain_refs else f"Generated from {order.get('po_number')}"
            org_products = await _load_org_products_safe(organization_id)
            total_tax = round(sum(float(it.get("tax_amount") or 0.0) for it in (order.get("items") or [])), 2)
            claim_input_tax = await _resolve_tax_claimability(organization_id, supp_uuid, total_tax)
            prep_lines: List[Dict[str, Any]] = []
            for it in (order.get("items") or []):
                matched_p = _match_catalogue_product_for_line(it, org_products)
                rpid = str(matched_p["id"]) if matched_p and matched_p.get("id") else (str(it["product_id"]) if it.get("product_id") else None)
                desc = str(it.get("description") or "Item")
                prep_lines.append({
                    "product_id": rpid,
                    "description": desc,
                    "quantity": float(it.get("quantity") or 1.0),
                    "unit_price": float(it.get("unit_price") or 0.0),
                    "tax_rate_id": it.get("tax_rate_id"),
                    "tax_amount": float(it.get("tax_amount") or 0.0),
                    "is_stock_line": bool(rpid and not _looks_like_service(desc)),
                })
            created_bill, je_id_str = await _create_accrual_bill_and_post_je(
                organization_id,
                supplier_id=supp_uuid,
                source_order_id=order_id,
                source_rfq_id=source_rfq_uuid,
                source_po_id=source_po_uuid,
                source_grn_id=source_grn_uuid,
                ref_number=str(order.get("po_number") or "PO"),
                bill_date=date.today().isoformat(),
                currency_code=str(order.get("currency_code") or "PKR"),
                notes=bill_notes,
                prepared_lines=prep_lines,
                claim_input_tax=claim_input_tax,
                created_by=created_by,
            )

        bill_id = uuid.UUID(str(created_bill["id"]))
        if str(created_bill.get("status") or "").upper() == "DRAFT":
            try:
                await update_one(
                    "purchase_bills",
                    row_id=bill_id,
                    data={"status": "OPEN"},
                    organization_id=organization_id,
                )
                created_bill["status"] = "OPEN"
            except Exception:
                pass
        bill_je_id_str = str(created_bill.get("journal_entry_id") or order.get("accrual_journal_entry_id") or "")

        # 3. Record automatic Supplier Settlement (PAY-#) when Paid via Bank / Cash / Cheque / Card
        if norm_pm in ("BANK_TRANSFER", "CASH", "CHEQUE", "CARD") and not order.get("payment_id"):
            bill_tot = float(created_bill.get("total") or order.get("total") or 0.0)
            bill_paid = float(created_bill.get("amount_paid") or 0.0)
            due_amount = round(max(0.0, bill_tot - bill_paid), 2)
            if due_amount > 0.01:
                order_item_summary = format_items_summary(order.get("items"))
                pmt_notes = f"Settlement for {created_bill.get('bill_number')} ({order.get('po_number')})"
                if order_item_summary:
                    pmt_notes = f"{pmt_notes} — {order_item_summary}"
                try:
                    created_payment = await payment_service.record_supplier_payment(
                        organization_id=organization_id,
                        supplier_id=supp_uuid,
                        amount=due_amount,
                        payment_date=payment_date or date.today().isoformat(),
                        payment_method=norm_pm,
                        currency_code=str(created_bill.get("currency_code") or order.get("currency_code") or "PKR"),
                        bank_account_id=bank_account_id,
                        cash_account_id=cash_account_id,
                        bank_name=bank_name,
                        reference=payment_reference or created_bill.get("bill_number") or order.get("po_number"),
                        notes=pmt_notes,
                        bill_id=bill_id,
                        wht_rate_percent=wht_rate_percent,
                        wht_amount=wht_amount,
                        created_by=created_by,
                    )
                except Exception:
                    # Roll back newly created direct bill + JE if settlement fails so no orphan stays behind
                    if not reused_accrual:
                        try:
                            if bill_je_id_str:
                                from app.services import accounting_service
                                je_u = uuid.UUID(bill_je_id_str)
                                je_row = await accounting_service.get_entry(organization_id, entry_id=je_u)
                                if je_row and str(je_row.get("status") or "").upper() == "POSTED":
                                    await accounting_service.reverse_journal(entry_id=je_u, reason="Payment settlement failed")
                            await update_one(
                                "purchase_bills",
                                row_id=bill_id,
                                data={"status": "VOIDED", "voided_at": datetime.now(timezone.utc).isoformat()},
                                organization_id=organization_id,
                            )
                        except Exception:
                            pass
                    raise
                try:
                    created_bill = await purchase_service.get_purchase_bill(organization_id, bill_id=bill_id) or created_bill
                except Exception:
                    created_bill["status"] = "PAID"
                    created_bill["amount_paid"] = bill_tot

        pay_uuid = uuid.UUID(str(created_payment["id"])) if created_payment and created_payment.get("id") else None
        resolved_bank_id = bank_account_id or (
            uuid.UUID(str(created_payment["bank_account_id"]))
            if created_payment and created_payment.get("bank_account_id")
            else None
        )
        resolved_cash_id = cash_account_id or (
            uuid.UUID(str(created_payment["cash_account_id"]))
            if created_payment and created_payment.get("cash_account_id")
            else None
        )

        await po_repo.mark_purchase_order_promoted(
            organization_id,
            order_id=order_id,
            promoted_to_bill_id=bill_id,
            accrual_bill_id=bill_id,
            accrual_journal_entry_id=uuid.UUID(bill_je_id_str) if bill_je_id_str else None,
            payment_id=pay_uuid,
            payment_method=norm_pm or None,
            bank_account_id=resolved_bank_id,
            cash_account_id=resolved_cash_id,
        )

        result = await get_order_with_items(organization_id, order_id=bill_id) or await get_order_with_items(organization_id, order_id=order_id) or {}
        if created_bill:
            result["created_bill"] = created_bill
        if created_payment:
            result["created_payment"] = created_payment
        result["reused_accrual_bill"] = reused_accrual
        if norm_pm:
            result["payment_method"] = norm_pm
        return result

    updated = await po_repo.update_purchase_order_status(
        organization_id, order_id=order_id, new_status=target_status
    )
    return await get_order_with_items(organization_id, order_id=order_id) or updated
