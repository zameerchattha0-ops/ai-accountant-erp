"""Retail POS terminals, webhook authentication, cashier checkout & Z-report."""
from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

import structlog

from app.database import fetch_many, fetch_one, insert_one, update_one
from app.services import accounting_service

log = structlog.get_logger(__name__)


def _dec(val: Any, default: str = "0.00") -> Decimal:
    try:
        return Decimal(str(val if val is not None else default).replace(",", "").strip()).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, ValueError):
        return Decimal(default)


def _hash_pos_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()


async def create_pos_terminal(
    organization_id: uuid.UUID,
    *,
    terminal_name: str,
    terminal_code: str,
    fbr_pos_id: Optional[str] = None,
    warehouse_id: Optional[uuid.UUID] = None,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Create a POS terminal and return its raw webhook API key ONCE."""
    name = (terminal_name or "").strip()
    code = (terminal_code or "").strip().upper()
    if not name or not code:
        raise ValueError("terminal_name and terminal_code are required.")

    raw_key = f"pos_live_{secrets.token_urlsafe(24)}"
    row = await insert_one(
        "pos_terminals",
        data={
            "organization_id": str(organization_id),
            "terminal_name": name,
            "terminal_code": code,
            "fbr_pos_id": (fbr_pos_id or "").strip() or None,
            "warehouse_id": str(warehouse_id) if warehouse_id else None,
            "api_key_hash": _hash_pos_key(raw_key),
            "api_key_last4": raw_key[-4:],
            "is_active": True,
            "created_by": str(user_id) if user_id else None,
        },
    )
    return {
        "terminal": {k: v for k, v in row.items() if k != "api_key_hash"},
        "api_key": raw_key,
    }


async def list_pos_terminals(organization_id: uuid.UUID) -> List[Dict[str, Any]]:
    rows = await fetch_many(
        "pos_terminals",
        filters={"organization_id": str(organization_id)},
        select="id, organization_id, terminal_name, terminal_code, fbr_pos_id, warehouse_id, api_key_last4, is_active, last_used_at, created_at",
        limit=100,
    )
    return list(rows or [])


async def resolve_terminal_by_api_key(raw_key: str) -> Optional[Dict[str, Any]]:
    cleaned = (raw_key or "").strip()
    if not cleaned:
        return None
    row = await fetch_one(
        "pos_terminals",
        filters={"api_key_hash": _hash_pos_key(cleaned), "is_active": True},
    )
    return row


async def _pick_gl_account(
    organization_id: uuid.UUID,
    *,
    preferred_codes: tuple[str, ...],
    account_type: str,
    name_keywords: tuple[str, ...] = (),
    default_create: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    accts = await fetch_many(
        "accounts",
        filters={"organization_id": str(organization_id), "is_active": True},
        select="id, code, name, account_type, is_control_account, parent_account_id, chart_of_accounts_id",
        limit=500,
    )
    parent_ids = {
        str(a.get("parent_account_id"))
        for a in (accts or [])
        if a.get("parent_account_id")
    }
    leafs = [
        a
        for a in (accts or [])
        if not a.get("is_control_account") and str(a.get("id")) not in parent_ids
    ]
    for kw in name_keywords:
        kw_l = kw.lower()
        for a in leafs:
            if (
                str(a.get("account_type") or "").upper() == account_type.upper()
                and kw_l in str(a.get("name") or "").lower()
            ):
                return a
    for code in preferred_codes:
        for a in leafs:
            if str(a.get("code") or "").strip() == code:
                return a
    if default_create:
        existing_codes = {str(a.get("code") or "").strip() for a in (accts or [])}
        parent_row = next(
            (a for a in (accts or []) if str(a.get("code") or "").strip() == default_create.get("parent_code", "")),
            None,
        )
        coa_id = next((a.get("chart_of_accounts_id") for a in (accts or []) if a.get("chart_of_accounts_id")), None)
        if not coa_id:
            coas = await fetch_many("chart_of_accounts", filters={"organization_id": str(organization_id)}, limit=1)
            coa_id = coas[0]["id"] if coas else None
        candidate_code = default_create["code"]
        if candidate_code in existing_codes:
            base_num = int(candidate_code) if candidate_code.isdigit() else 2110
            for offset in range(1, 50):
                alt = str(base_num + offset)
                if alt not in existing_codes:
                    candidate_code = alt
                    break
        return await insert_one(
            "accounts",
            data={
                "organization_id": str(organization_id),
                "chart_of_accounts_id": coa_id,
                "parent_account_id": str(parent_row["id"]) if parent_row else None,
                "code": candidate_code,
                "name": default_create["name"],
                "account_type": default_create["account_type"],
                "normal_balance": default_create["normal_balance"],
                "is_control_account": False,
                "is_active": True,
            },
        )
    for a in leafs:
        if str(a.get("account_type") or "").upper() == account_type.upper():
            return a
    raise ValueError(f"No active {account_type} GL account found for POS posting.")


async def record_pos_sale(
    organization_id: uuid.UUID,
    *,
    payload: Dict[str, Any],
    terminal_id: Optional[uuid.UUID] = None,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Record an idempotent POS sale (from cashier UI or external POS webhook)."""
    ext_id = str(payload.get("external_receipt_id") or "").strip() or f"POS-{uuid.uuid4().hex[:10].upper()}"
    existing = await fetch_one(
        "pos_sales",
        filters={"organization_id": str(organization_id), "external_receipt_id": ext_id},
    )
    if existing:
        return {"already_recorded": True, "sale": existing}

    raw_items = list(payload.get("items") or [])
    if not raw_items:
        raise ValueError("POS sale must contain at least one item.")

    pm = str(payload.get("payment_method") or "CASH").strip().upper()
    if pm not in ("CASH", "CARD", "SPLIT", "MOBILE"):
        pm = "CASH"

    sale_date = str(payload.get("sale_date") or datetime.now(timezone.utc).date().isoformat())[:10]
    sub_d, disc_d, tax_d = Decimal("0.00"), Decimal("0.00"), Decimal("0.00")
    clean_items: List[Dict[str, Any]] = []
    for it in raw_items:
        qty = _dec(it.get("quantity"), "1.00")
        up = _dec(it.get("unit_price"), "0.00")
        dc = _dec(it.get("discount_amount"), "0.00")
        tx = _dec(it.get("tax_amount"), "0.00")
        if qty <= 0 or up < 0:
            raise ValueError("Each POS item needs quantity > 0 and unit_price >= 0.")
        line_sub = (qty * up).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        sub_d += line_sub
        disc_d += dc
        tax_d += tx
        clean_items.append({
            "product_id": it.get("product_id"),
            "name": str(it.get("name") or it.get("description") or "POS Item")[:200],
            "quantity": float(qty),
            "unit_price": float(up),
            "discount_amount": float(dc),
            "tax_amount": float(tx),
            "line_total": float((line_sub - dc + tx).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        })

    net_sales = (sub_d - disc_d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_d = (net_sales + tax_d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if total_d <= 0:
        raise ValueError("POS sale total must be greater than 0.")

    receipt_no = f"RCP-{datetime.now(timezone.utc).strftime('%y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
    from app.services import llm_coa_reviewer

    roles_req: List[Dict[str, Any]] = [
        {
            "role": "tender",
            "account_type": "ASSET",
            "description": f"Retail POS tender settlement via {pm} ({'physical cash drawer' if pm == 'CASH' else 'bank/card/mobile merchant settlement'})",
            "preferred_codes": ("1020", "1021") if pm == "CASH" else ("1010", "1011"),
            "name_keywords": ("cash in hand", "petty cash", "cash") if pm == "CASH" else ("bank", "card", "merchant"),
            "default_create": (
                {"code": "1020", "name": "Cash", "account_type": "ASSET", "normal_balance": "DEBIT", "parent_code": "1000"}
                if pm == "CASH"
                else {"code": "1010", "name": "Bank", "account_type": "ASSET", "normal_balance": "DEBIT", "parent_code": "1000"}
            ),
        },
        {
            "role": "revenue",
            "account_type": "REVENUE",
            "description": f"Retail POS product sales revenue for {', '.join(i['name'] for i in clean_items[:3])}",
            "preferred_codes": ("4120", "4100", "4010"),
            "name_keywords": ("sales revenue", "retail sales", "sales"),
            "default_create": {"code": "4120", "name": "Sales Revenue", "account_type": "REVENUE", "normal_balance": "CREDIT", "parent_code": "4000"},
        },
    ]
    if tax_d > 0:
        roles_req.append({
            "role": "output_tax",
            "account_type": "LIABILITY",
            "description": "Output Sales Tax / GST Payable collected on retail POS sale",
            "preferred_codes": ("2110", "2115", "2130"),
            "name_keywords": ("output - sales tax", "sales tax output", "output tax", "sales tax payable"),
            "default_create": {"code": "2110", "name": "Output - Sales Tax Payable", "account_type": "LIABILITY", "normal_balance": "CREDIT", "parent_code": "2100"},
        })

    acct_map = await llm_coa_reviewer.review_and_resolve_accounts(
        organization_id,
        context=f"POS Retail Sale {receipt_no} | method={pm} | net={float(net_sales)} | tax={float(tax_d)} | items={[i['name'] for i in clean_items]}",
        roles=roles_req,
    )
    tender_acct = acct_map["tender"]
    rev_acct = acct_map["revenue"]

    j_lines: List[Dict[str, Any]] = [
        {
            "account_id": tender_acct["id"],
            "description": f"POS {pm} receipt {receipt_no}",
            "debit": float(total_d),
            "credit": 0.0,
        },
        {
            "account_id": rev_acct["id"],
            "description": f"POS retail sales {receipt_no}",
            "debit": 0.0,
            "credit": float(net_sales),
        },
    ]
    if tax_d > 0:
        tax_acct = acct_map["output_tax"]
        j_lines.append({
            "account_id": tax_acct["id"],
            "description": f"POS sales tax {receipt_no}",
            "debit": 0.0,
            "credit": float(tax_d),
        })

    entry = await accounting_service.prepare_journal(
        organization_id=organization_id,
        transaction_date=sale_date,
        description=f"POS Sale {receipt_no}",
        lines=j_lines,
        source_type="POS_SALE",
    )
    entry_id_str = str((entry.get("entry") or entry)["id"])
    await accounting_service.validate_journal(entry_id=uuid.UUID(entry_id_str))
    await accounting_service.post_journal(entry_id=uuid.UUID(entry_id_str))

    # Resolve warehouse_id from payload, terminal, or org default warehouse
    resolved_wh_id: Optional[uuid.UUID] = None
    if payload.get("warehouse_id"):
        resolved_wh_id = uuid.UUID(str(payload["warehouse_id"]))
    elif terminal_id:
        term = await fetch_one("pos_terminals", filters={"id": str(terminal_id), "organization_id": str(organization_id)})
        if term and term.get("warehouse_id"):
            resolved_wh_id = uuid.UUID(str(term["warehouse_id"]))
    if not resolved_wh_id:
        default_wh = await fetch_one(
            "warehouses",
            filters={"organization_id": str(organization_id), "is_default": True, "is_active": True},
        )
        if default_wh:
            resolved_wh_id = uuid.UUID(str(default_wh["id"]))

    if resolved_wh_id:
        from app.services import warehouse_service

        for it in clean_items:
            if it.get("product_id"):
                await warehouse_service.adjust_warehouse_stock(
                    organization_id,
                    warehouse_id=resolved_wh_id,
                    product_id=uuid.UUID(str(it["product_id"])),
                    delta_quantity=-Decimal(str(it["quantity"])),
                )
                await insert_one(
                    "inventory_movements",
                    data={
                        "organization_id": str(organization_id),
                        "product_id": str(it["product_id"]),
                        "direction": "ISSUE",
                        "quantity": float(it["quantity"]),
                        "unit_cost": 0.0,
                        "source_type": "POS_SALE",
                        "movement_date": sale_date,
                        "description": f"POS Sale {receipt_no}",
                    },
                )

    # FBR Tier-1 POS fiscalization metadata when taxable or fiscalize requested
    fbr_invoice_no: Optional[str] = None
    fbr_qr_payload: Optional[str] = None
    fbr_status: Optional[str] = None
    if tax_d > 0 or bool(payload.get("fiscalize")):
        try:
            einv = await fetch_one("organization_einvoicing_configs", filters={"organization_id": str(organization_id)})
        except Exception:
            einv = None
        pos_id = (einv or {}).get("fbr_pos_id") or "POS-DEFAULT"
        fbr_invoice_no = f"FBR-{pos_id}-{receipt_no}"
        fbr_status = "FISCALIZED" if (einv and einv.get("is_enabled")) else "LOCAL_QR_READY"
        fbr_qr_payload = f"FBR|{pos_id}|{fbr_invoice_no}|{sale_date}|{float(total_d):.2f}|{float(tax_d):.2f}"

    sale = await insert_one(
        "pos_sales",
        data={
            "organization_id": str(organization_id),
            "terminal_id": str(terminal_id) if terminal_id else None,
            "warehouse_id": str(resolved_wh_id) if resolved_wh_id else None,
            "external_receipt_id": ext_id,
            "receipt_number": receipt_no,
            "sale_date": sale_date,
            "payment_method": pm,
            "subtotal": float(sub_d),
            "tax_total": float(tax_d),
            "discount_total": float(disc_d),
            "total": float(total_d),
            "items": clean_items,
            "journal_entry_id": entry_id_str,
            "fbr_invoice_number": fbr_invoice_no,
            "fbr_qr_payload": fbr_qr_payload,
            "fbr_status": fbr_status,
            "created_by": str(user_id) if user_id else None,
        },
    )

    if terminal_id:
        await update_one(
            "pos_terminals",
            row_id=terminal_id,
            organization_id=organization_id,
            data={"last_used_at": datetime.now(timezone.utc).isoformat()},
        )

    return {"already_recorded": False, "sale": sale}


async def get_shift_z_report(
    organization_id: uuid.UUID,
    *,
    sale_date: Optional[str] = None,
) -> Dict[str, Any]:
    target_date = (sale_date or datetime.now(timezone.utc).date().isoformat())[:10]
    rows = await fetch_many(
        "pos_sales",
        filters={"organization_id": str(organization_id), "sale_date": target_date},
        limit=1000,
    )
    by_method: Dict[str, Dict[str, Any]] = {}
    gross, tax, total = Decimal("0.00"), Decimal("0.00"), Decimal("0.00")
    for r in (rows or []):
        pm = str(r.get("payment_method") or "CASH")
        amt = _dec(r.get("total"))
        gross += _dec(r.get("subtotal")) - _dec(r.get("discount_total"))
        tax += _dec(r.get("tax_total"))
        total += amt
        bucket = by_method.setdefault(pm, {"count": 0, "total": 0.0})
        bucket["count"] += 1
        bucket["total"] = round(bucket["total"] + float(amt), 2)

    return {
        "sale_date": target_date,
        "receipt_count": len(rows or []),
        "net_sales": float(gross),
        "tax_total": float(tax),
        "total_collected": float(total),
        "by_payment_method": by_method,
        "recent_sales": list((rows or [])[-10:])[::-1],
    }
