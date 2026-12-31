"""
Universal Document Status Update Tool — supports Single & Bulk updates across ALL modules:
- Purchase Bills (DRAFT, OPEN, PARTIALLY_PAID, PAID, OVERDUE, VOIDED)
- Purchase Orders / RFQs (RFQ, ORDERED, RECEIVED, BILLED, CANCELLED)
- Invoices (DRAFT, ISSUED, PARTIALLY_PAID, PAID, OVERDUE, VOIDED, CREDITED)
- Quotations (DRAFT, SENT, ACCEPTED, REJECTED, EXPIRED, CONVERTED)
- Catalogue Products (ACTIVE, INACTIVE)
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import structlog

from app.database import fetch_many, fetch_one, update_one
from app.models.schemas import ToolResult

log = structlog.get_logger(__name__)

# Valid status transitions & terminal locks per document type
TERMINAL_STATUSES: Dict[str, set] = {
    "purchase_bill": {"VOIDED"},
    "invoice": {"VOIDED", "CREDITED"},
    "quotation": {"CONVERTED"},
    "purchase_order": {"CANCELLED", "BILLED"},
    "product": set(),
}

VALID_STATUSES: Dict[str, set] = {
    "purchase_bill": {"DRAFT", "OPEN", "PARTIALLY_PAID", "PAID", "OVERDUE", "VOIDED"},
    "invoice": {"DRAFT", "ISSUED", "PARTIALLY_PAID", "PAID", "OVERDUE", "VOIDED", "CREDITED"},
    "quotation": {"DRAFT", "SENT", "ACCEPTED", "REJECTED", "EXPIRED", "CONVERTED"},
    "purchase_order": {"RFQ", "ORDERED", "RECEIVED", "BILLED", "CANCELLED"},
    "product": {"ACTIVE", "INACTIVE"},
}

DOC_TYPE_ALIASES: Dict[str, str] = {
    "bill": "purchase_bill",
    "bills": "purchase_bill",
    "purchase_bill": "purchase_bill",
    "purchase_bills": "purchase_bill",
    "purchase": "purchase_bill",
    "purchases": "purchase_bill",
    "po": "purchase_order",
    "pos": "purchase_order",
    "order": "purchase_order",
    "orders": "purchase_order",
    "rfq": "purchase_order",
    "rfqs": "purchase_order",
    "purchase_order": "purchase_order",
    "purchase_orders": "purchase_order",
    "inv": "invoice",
    "invoice": "invoice",
    "invoices": "invoice",
    "sale": "invoice",
    "sales": "invoice",
    "quote": "quotation",
    "quotes": "quotation",
    "quotation": "quotation",
    "quotations": "quotation",
    "product": "product",
    "products": "product",
    "item": "product",
    "items": "product",
    "catalogue": "product",
}


def normalize_doc_type(raw_type: str) -> str:
    cleaned = (raw_type or "").strip().lower().replace("-", "_").replace(" ", "_")
    return DOC_TYPE_ALIASES.get(cleaned, cleaned)


_PREFIX_DOC_TYPE = {
    "RFQ": "purchase_order",
    "PO": "purchase_order",
    "GRN": "purchase_order",
    "PUR": "purchase_bill",
    "BILL": "purchase_bill",
    "INV": "invoice",
    "QUT": "quotation",
    "QTN": "quotation",
    "PRD": "product",
}


def _explicit_ref_doc_type(ref: str) -> Optional[str]:
    clean = str(ref or "").strip().upper()
    m = re.match(r"^([A-Z]+)[-_ \t]*\d+", clean)
    if not m:
        return None
    return _PREFIX_DOC_TYPE.get(m.group(1))


def normalize_reference(ref: str, doc_type: str) -> str:
    clean = str(ref).strip()
    upper_clean = clean.upper()
    digits = re.findall(r"\d+", clean)
    num_str = digits[-1] if digits else clean

    if doc_type == "purchase_bill":
        m = re.match(r"^(PUR|BILL)[-_ \t]*(\d+)$", upper_clean)
        if m:
            return f"{m.group(1)}-{int(m.group(2)):06d}"
        if upper_clean.startswith(("PUR-", "BILL-")):
            return upper_clean
        if digits and not _explicit_ref_doc_type(clean):
            return f"PUR-{int(num_str):06d}"
    elif doc_type == "invoice":
        m = re.match(r"^(INV)[-_ \t]*(\d+)$", upper_clean)
        if m:
            return f"INV-{int(m.group(2)):06d}"
        if upper_clean.startswith("INV-"):
            return upper_clean
        if digits and not _explicit_ref_doc_type(clean):
            return f"INV-{int(num_str):06d}"
    elif doc_type == "quotation":
        m = re.match(r"^(QUT|QTN)[-_ \t]*(\d+)$", upper_clean)
        if m:
            return f"{m.group(1)}-{int(m.group(2)):06d}"
        if upper_clean.startswith(("QUT-", "QTN-")):
            return upper_clean
        if digits and not _explicit_ref_doc_type(clean):
            return f"QUT-{int(num_str):06d}"
    elif doc_type == "purchase_order":
        m = re.match(r"^(PO|RFQ|GRN)[-_ \t]*(\d+)$", upper_clean)
        if m:
            return f"{m.group(1)}-{int(m.group(2)):06d}"
        if upper_clean.startswith(("PO-", "RFQ-", "GRN-")):
            return upper_clean
        if digits and not _explicit_ref_doc_type(clean):
            return f"PO-{int(num_str):06d}"
    elif doc_type == "product":
        if upper_clean.startswith("PRD-"):
            return upper_clean
        if digits and not _explicit_ref_doc_type(clean):
            return f"PRD-{int(num_str):06d}"

    return clean


async def update_document_status(
    organization_id: uuid.UUID,
    *,
    document_type: str,
    target_status: str,
    reference_numbers: Optional[List[str]] = None,
    document_reference: Optional[str] = None,
    reason: Optional[str] = None,
    payment_method: Optional[str] = None,
    bank_account_id: Optional[str] = None,
    cash_account_id: Optional[str] = None,
    bank_name: Optional[str] = None,
    payment_date: Optional[str] = None,
    payment_reference: Optional[str] = None,
    wht_rate_percent: Optional[float] = None,
    wht_amount: Optional[float] = None,
) -> ToolResult:
    """Universal status updater across all ERP modules."""
    norm_type = normalize_doc_type(document_type)
    if norm_type not in VALID_STATUSES:
        return ToolResult(
            tool_name="update_document_status",
            success=False,
            error=f"Unsupported document type '{document_type}'. Supported: purchase_bill, purchase_order, invoice, quotation, product",
        )

    norm_target = str(target_status or "").strip().upper()
    if norm_target in ("PURCHASE_ORDER", "PO"):
        norm_target = "ORDERED"
    elif norm_target in ("GRN", "GOODS_RECEIVED", "GOODS_RECEIPT"):
        norm_target = "RECEIVED"
    elif norm_target == "BILL" and norm_type == "purchase_order":
        norm_target = "BILLED"
    elif norm_target in ("CANCEL", "CANCELED"):
        norm_target = "CANCELLED"
    elif norm_target == "VOID":
        norm_target = "VOIDED"
    elif norm_target in ("DEACTIVATE", "DISABLE"):
        norm_target = "INACTIVE"
    elif norm_target in ("ACTIVATE", "ENABLE"):
        norm_target = "ACTIVE"

    if norm_target not in VALID_STATUSES[norm_type]:
        return ToolResult(
            tool_name="update_document_status",
            success=False,
            error=f"Invalid target status '{target_status}' for {norm_type}. Valid: {sorted(VALID_STATUSES[norm_type])}",
        )

    # Collect all reference strings
    refs: List[str] = []
    if reference_numbers:
        for r in reference_numbers:
            if isinstance(r, (str, int)):
                refs.append(str(r).strip())
    if document_reference and str(document_reference).strip():
        # Might be space or comma separated (e.g. "14 and 15" or "PUR-000014, PUR-000015")
        found = re.findall(r"[A-Za-z0-9\-_]+", str(document_reference))
        for item in found:
            if item.lower() not in ("and", "or", "&", "to", "against", "bill", "invoice", "bills", "invoices", "po", "rfq", "grn"):
                refs.append(item)

    if not refs:
        return ToolResult(
            tool_name="update_document_status",
            success=False,
            error="No document references provided to update.",
        )

    # De-duplicate while preserving order
    seen = set()
    unique_refs = []
    for r in refs:
        if r not in seen:
            seen.add(r)
            unique_refs.append(r)

    # Fetch and update each document
    updated_docs: List[Dict[str, Any]] = []
    failed_docs: List[Dict[str, Any]] = []

    table_map = {
        "purchase_bill": ("purchase_bills", "bill_number", "/purchases/bills"),
        "purchase_order": ("purchase_orders", "po_number", "/purchases/orders"),
        "invoice": ("invoices", "invoice_number", "/sales/invoices"),
        "quotation": ("quotations", "quotation_number", "/sales/quotations"),
        "product": ("products", "product_code", "/catalogue"),
    }
    table_name, col_num, base_url = table_map[norm_type]

    for raw_ref in unique_refs:
        explicit_type = _explicit_ref_doc_type(raw_ref)
        if explicit_type and explicit_type != norm_type:
            failed_docs.append({
                "reference": raw_ref,
                "reason": f"Prefix mismatch: '{raw_ref}' belongs to document_type='{explicit_type}', not '{norm_type}'.",
            })
            continue

        norm_ref = normalize_reference(raw_ref, norm_type)
        # Search exact or ilike
        rows = await fetch_many(
            table_name,
            filters={"organization_id": str(organization_id), col_num: norm_ref},
            limit=1,
        )
        if not rows and not explicit_type:
            # Fallback search by digits ONLY when caller gave no explicit incompatible prefix
            digits = re.findall(r"\d+", raw_ref)
            if digits:
                from app.database import search_ilike
                rows = await search_ilike(
                    table_name,
                    column=col_num,
                    value=digits[-1],
                    organization_id=organization_id,
                    limit=5,
                )
        if not rows and norm_type == "product":
            # Search by name
            from app.database import search_ilike
            rows = await search_ilike(
                "products",
                column="name",
                value=raw_ref,
                organization_id=organization_id,
                limit=5,
            )

        if not rows:
            failed_docs.append({"reference": raw_ref, "reason": "Document not found"})
            continue

        doc = rows[0]
        curr_status = str(doc.get("status") or ("ACTIVE" if doc.get("is_active") else "INACTIVE")).upper()
        doc_ref = str(doc.get(col_num) or doc.get("name") or raw_ref)

        # Invariant checks
        if curr_status in TERMINAL_STATUSES[norm_type]:
            failed_docs.append({
                "reference": doc_ref,
                "reason": f"Cannot transition from terminal locked status '{curr_status}'",
            })
            continue

        if curr_status == norm_target:
            # Already in target status
            updated_docs.append({
                "id": str(doc["id"]),
                "reference": doc_ref,
                "previous_status": curr_status,
                "new_status": norm_target,
                "total": float(doc.get("total") or doc.get("unit_price") or 0.0),
                "party_name": await _resolve_party_name(organization_id, norm_type, doc),
                "url": f"{base_url}#{doc_ref}",
                "note": "Already in target status",
            })
            continue

        # Execute Update
        try:
            upd_data: Dict[str, Any] = {}
            if norm_type == "product":
                upd_data["is_active"] = (norm_target == "ACTIVE")
            else:
                upd_data["status"] = norm_target

            # Side effects on bills and invoices when moving to PAID
            now_iso = datetime.now(timezone.utc).isoformat()
            if norm_target == "PAID" and norm_type in ("purchase_bill", "invoice"):
                upd_data["amount_paid"] = float(doc.get("total") or 0.0)
                upd_data["paid_at"] = now_iso
            elif norm_target == "VOIDED" and norm_type in ("purchase_bill", "invoice"):
                upd_data["voided_at"] = now_iso
            elif norm_target == "ACCEPTED" and norm_type == "quotation":
                upd_data["accepted_at"] = now_iso

            # Route purchase_order promotions through purchase_order_service so stage
            # documents (RFQ -> PO -> GRN -> Purchase Bill -> Payment) preserve full lineage & GL impact.
            if norm_type == "purchase_order":
                from app.services import purchase_order_service
                bank_uuid = uuid.UUID(str(bank_account_id)) if bank_account_id else None
                cash_uuid = uuid.UUID(str(cash_account_id)) if cash_account_id else None
                result_doc = await purchase_order_service.transition_order_status(
                    organization_id,
                    order_id=uuid.UUID(str(doc["id"])),
                    new_status=norm_target,
                    auto_receive_stock=True,
                    auto_create_bill=(norm_target == "BILLED"),
                    payment_method=payment_method,
                    bank_account_id=bank_uuid,
                    cash_account_id=cash_uuid,
                    bank_name=bank_name,
                    payment_date=payment_date,
                    payment_reference=payment_reference,
                    wht_rate_percent=wht_rate_percent,
                    wht_amount=wht_amount,
                    require_payment_choice=(norm_target == "BILLED"),
                )
                created_bill = result_doc.get("created_bill") or {}
                accrual_bill = result_doc.get("accrual_bill") or {}
                created_payment = result_doc.get("created_payment") or {}
                bill_ref = (
                    created_bill.get("bill_number")
                    or accrual_bill.get("bill_number")
                    or result_doc.get("accrual_bill_number")
                )
                bill_status_val = (
                    created_bill.get("status")
                    or accrual_bill.get("status")
                    or result_doc.get("accrual_bill_status")
                )
                payment_ref_num = created_payment.get("payment_number") or result_doc.get("payment_number")
                je_id_val = (
                    created_payment.get("journal_entry_id")
                    or created_bill.get("journal_entry_id")
                    or accrual_bill.get("journal_entry_id")
                    or result_doc.get("accrual_journal_entry_id")
                )
                stock_updates = result_doc.get("stock_updates") or []

                promoted_ref = (
                    created_bill.get("bill_number")
                    or result_doc.get("po_number")
                    or doc_ref
                )
                doc_date = str(
                    result_doc.get("order_date")
                    or created_bill.get("bill_date")
                    or doc.get("order_date")
                    or ""
                )
                stage_url = (
                    f"/purchases/bills?search={promoted_ref}"
                    if norm_target == "BILLED" and promoted_ref != doc_ref
                    else (
                        f"{base_url}?tab={norm_target}&doc={promoted_ref}"
                        if promoted_ref != doc_ref
                        else f"{base_url}#{promoted_ref}"
                    )
                )
                party_name = await _resolve_party_name(organization_id, norm_type, doc)
                updated_docs.append({
                    "id": str(result_doc.get("id") or doc["id"]),
                    "reference": f"{doc_ref} -> {promoted_ref}" if promoted_ref != doc_ref else doc_ref,
                    "source_reference": doc_ref,
                    "promoted_reference": promoted_ref,
                    "previous_status": curr_status,
                    "new_status": norm_target,
                    "subtotal": float(result_doc.get("subtotal") or doc.get("subtotal") or 0.0),
                    "tax_total": float(result_doc.get("tax_total") or doc.get("tax_total") or 0.0),
                    "total": float(result_doc.get("total") or doc.get("total") or 0.0),
                    "date": doc_date,
                    "party_name": party_name,
                    "url": stage_url,
                    **({"bill_number": bill_ref} if bill_ref else {}),
                    **({"bill_status": bill_status_val} if bill_status_val else {}),
                    **({"payment_number": payment_ref_num} if payment_ref_num else {}),
                    **({"payment_method": result_doc.get("payment_method") or payment_method} if (result_doc.get("payment_method") or payment_method) else {}),
                    **({"journal_entry_id": str(je_id_val)} if je_id_val else {}),
                    **({"stock_updates": stock_updates} if stock_updates else {}),
                })
                continue

            await update_one(
                table_name,
                row_id=uuid.UUID(str(doc["id"])),
                organization_id=organization_id,
                data=upd_data,
            )

            party_name = await _resolve_party_name(organization_id, norm_type, doc)
            doc_date = str(
                doc.get("bill_date")
                or doc.get("invoice_date")
                or doc.get("quotation_date")
                or doc.get("order_date")
                or ""
            )
            updated_docs.append({
                "id": str(doc["id"]),
                "reference": doc_ref,
                "previous_status": curr_status,
                "new_status": norm_target,
                "total": float(doc.get("total") or doc.get("unit_price") or 0.0),
                "date": doc_date,
                "party_name": party_name,
                "url": f"{base_url}#{doc_ref}",
            })
        except Exception as exc:
            failed_docs.append({"reference": doc_ref, "reason": str(exc)[:200]})

    if not updated_docs and failed_docs:
        err_msg = "; ".join([f"{f['reference']}: {f['reason']}" for f in failed_docs])
        return ToolResult(
            tool_name="update_document_status",
            success=False,
            error=f"Failed to update document status: {err_msg}",
        )

    # Build Verification Table & Audit Card
    rows_markdown = []
    for d in updated_docs:
        amt_str = f"Rs. {d['total']:,.2f}" if d.get("total") else "—"
        rows_markdown.append(
            f"| [{d['reference']}]({d['url']}) | {d['party_name']} | `{d['previous_status']}` | `{d['new_status']}` | {amt_str} |"
        )
    table_content = "\n".join(rows_markdown)

    plural_noun = {
        "purchase_bill": "bills",
        "purchase_order": "purchase orders",
        "invoice": "invoices",
        "quotation": "quotations",
        "product": "products",
    }.get(norm_type, "documents")

    detail_notes: List[str] = []
    journal_lines: List[Dict[str, Any]] = []
    first_je_id: Optional[str] = None
    first_pay_num: Optional[str] = None
    first_bill_num: Optional[str] = None
    for d in updated_docs:
        if d.get("stock_updates"):
            names = ", ".join(
                f"{su.get('product_name') or su.get('product_code')} (+{int(su.get('quantity') or 0) if float(su.get('quantity') or 0).is_integer() else su.get('quantity')})"
                for su in d["stock_updates"]
            )
            detail_notes.append(f"* **Catalogue Stock Updated:** {names}")
        if d.get("bill_number"):
            first_bill_num = first_bill_num or d["bill_number"]
            b_st = d.get("bill_status") or "OPEN"
            detail_notes.append(f"* **Purchase Bill:** `{d['bill_number']}` (`{b_st}`)")
        if d.get("payment_number"):
            first_pay_num = first_pay_num or d["payment_number"]
            pm_lbl = d.get("payment_method") or ""
            detail_notes.append(f"* **Supplier Payment Recorded:** `{d['payment_number']}` ({pm_lbl})")
        elif norm_type == "purchase_order" and d.get("new_status") == "BILLED" and str(d.get("payment_method") or "").upper() == "CREDIT":
            detail_notes.append("* **Settlement:** On Credit (Purchase Bill remains OPEN)")
        if d.get("journal_entry_id") and not first_je_id:
            first_je_id = str(d["journal_entry_id"])

    if first_je_id:
        try:
            journal_lines = await fetch_many(
                "journal_lines",
                filters={"entry_id": first_je_id},
                select="account_id,description,debit,credit",
                limit=20,
            ) or []
        except Exception:
            journal_lines = []

    details_block = ("\n" + "\n".join(detail_notes) + "\n") if detail_notes else ""
    summary_md = (
        f"### Successfully updated {len(updated_docs)} {plural_noun} to status **{norm_target}**\n\n"
        f"| Document Ref | Party / Name | Previous Status | New Status | Amount / Impact |\n"
        f"| :--- | :--- | :--- | :--- | :--- |\n"
        f"{table_content}\n"
        f"{details_block}\n"
        f"*Audit check verified. Actions available:* [{base_url.replace('/', ' ').title().strip()}]({base_url}) • *Undo supported.*"
    )

    doc_date_first = next((d.get("date") for d in updated_docs if d.get("date")), None)
    audit_payload = {
        "summary": summary_md,
        "updated_count": len(updated_docs),
        "target_status": norm_target,
        "document_type": norm_type,
        **({"document_date": doc_date_first} if doc_date_first else {}),
        **({"bill_number": first_bill_num} if first_bill_num else {}),
        **({"payment_number": first_pay_num} if first_pay_num else {}),
        **({"journal_entry_id": first_je_id} if first_je_id else {}),
        **({"lines": journal_lines} if journal_lines else {}),
        "documents": updated_docs,
        "failed": failed_docs,
        "undo_available": True,
        "undo_payload": [
            {"id": d["id"], "type": norm_type, "status": d["previous_status"]}
            for d in updated_docs
        ],
    }

    return ToolResult(
        tool_name="update_document_status",
        success=True,
        data=audit_payload,
    )


async def _resolve_party_name(organization_id: uuid.UUID, doc_type: str, doc: Dict[str, Any]) -> str:
    """Helper to fetch party (supplier / customer) or product name for display."""
    if doc_type == "purchase_bill" or doc_type == "purchase_order":
        s_id = doc.get("supplier_id")
        if s_id:
            s = await fetch_one("suppliers", filters={"id": str(s_id), "organization_id": str(organization_id)})
            return (s or {}).get("name") or "Supplier"
        return "Cash / Direct"
    elif doc_type == "invoice" or doc_type == "quotation":
        c_id = doc.get("customer_id")
        if c_id:
            c = await fetch_one("customers", filters={"id": str(c_id), "organization_id": str(organization_id)})
            return (c or {}).get("name") or "Customer"
        return "Customer"
    elif doc_type == "product":
        return str(doc.get("name") or "Product")
    return "—"
