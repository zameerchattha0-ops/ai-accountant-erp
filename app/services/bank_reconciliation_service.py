"""Bank statement CSV/Excel import & deterministic auto-reconciliation."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

import structlog

from app.database import fetch_many, fetch_one, insert_one, update_one
from app.services import accounting_service

log = structlog.get_logger(__name__)


def _dec(val: Any) -> Decimal:
    try:
        return Decimal(str(val or "0").replace(",", "").strip()).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def _parse_date(val: Any) -> date:
    s = str(val or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return datetime.now(timezone.utc).date()


async def import_and_match_statement(
    organization_id: uuid.UUID,
    *,
    bank_account_id: uuid.UUID,
    file_name: str,
    lines: List[Dict[str, Any]],
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Import bank statement lines and auto-match against UNRECONCILED bank_transactions."""
    bank_acct = await fetch_one(
        "bank_accounts",
        filters={"id": str(bank_account_id), "organization_id": str(organization_id)},
    )
    if not bank_acct:
        raise ValueError("Bank account not found.")
    if not lines:
        raise ValueError("At least one bank statement line is required.")

    parsed_lines: List[Dict[str, Any]] = []
    dates: List[date] = []
    for idx, raw in enumerate(lines[:500]):
        tx_date = _parse_date(raw.get("transaction_date") or raw.get("date"))
        dates.append(tx_date)
        dr = _dec(raw.get("debit") or raw.get("withdrawal") or 0)
        cr = _dec(raw.get("credit") or raw.get("deposit") or 0)
        amt = _dec(raw.get("amount") or 0)
        direction = str(raw.get("direction") or "").strip().upper()
        if amt <= 0:
            if cr > 0:
                amt, direction = cr, "IN"
            elif dr > 0:
                amt, direction = dr, "OUT"
        if direction in ("IN", "INBOUND", "INFLOW", "CR", "CREDIT"):
            direction = "INFLOW"
        elif direction in ("OUT", "OUTBOUND", "OUTFLOW", "DR", "DEBIT"):
            direction = "OUTFLOW"
        else:
            direction = "INFLOW" if cr > 0 else "OUTFLOW"
        if amt <= 0:
            continue
        parsed_lines.append({
            "line_number": idx + 1,
            "transaction_date": tx_date.isoformat(),
            "description": str(raw.get("description") or "").strip()[:300] or "Statement line",
            "reference": str(raw.get("reference") or "").strip()[:120] or None,
            "direction": direction,
            "amount": float(amt),
            "balance_after": float(_dec(raw.get("balance_after"))) if raw.get("balance_after") not in (None, "") else None,
        })

    if not parsed_lines:
        raise ValueError("No valid non-zero statement lines found.")

    imp_row = await insert_one(
        "bank_statement_imports",
        data={
            "organization_id": str(organization_id),
            "bank_account_id": str(bank_account_id),
            "file_name": file_name[:180],
            "statement_start": min(dates).isoformat(),
            "statement_end": max(dates).isoformat(),
            "total_lines": len(parsed_lines),
            "imported_lines": len(parsed_lines),
            "status": "COMPLETED",
            "imported_by": str(user_id) if user_id else None,
        },
    )
    import_id = str(imp_row["id"])

    existing_txns = await fetch_many(
        "bank_transactions",
        filters={
            "organization_id": str(organization_id),
            "bank_account_id": str(bank_account_id),
            "status": "UNRECONCILED",
        },
        limit=1000,
    )
    available = list(existing_txns or [])
    used_txn_ids: set[str] = set()
    now_iso = datetime.now(timezone.utc).isoformat()

    saved_lines: List[Dict[str, Any]] = []
    matched_count = 0

    for pl in parsed_lines:
        pl_date = date.fromisoformat(pl["transaction_date"])
        pl_amt = _dec(pl["amount"])
        best_match: Optional[Dict[str, Any]] = None
        best_score = -1

        for tx in available:
            tid = str(tx["id"])
            if tid in used_txn_ids:
                continue
            if ("INFLOW" if str(tx.get("direction") or "").upper() in ("IN", "INBOUND", "INFLOW") else "OUTFLOW") != pl["direction"]:
                continue
            if _dec(tx.get("amount")) != pl_amt:
                continue
            tx_d = _parse_date(tx.get("transaction_date"))
            day_diff = abs((pl_date - tx_d).days)
            if day_diff > 5:
                continue
            score = 10 - day_diff
            if pl.get("reference") and tx.get("reference") and pl["reference"].lower() in str(tx["reference"]).lower():
                score += 5
            if score > best_score:
                best_score = score
                best_match = tx

        is_matched = best_match is not None
        matched_id = str(best_match["id"]) if best_match else None
        if best_match and matched_id:
            used_txn_ids.add(matched_id)
            matched_count += 1
            await update_one(
                "bank_transactions",
                row_id=uuid.UUID(matched_id),
                organization_id=organization_id,
                data={"status": "RECONCILED", "updated_at": now_iso},
            )

        line_row = await insert_one(
            "bank_statement_lines",
            data={
                "organization_id": str(organization_id),
                "import_id": import_id,
                "line_number": pl["line_number"],
                "transaction_date": pl["transaction_date"],
                "description": pl["description"],
                "reference": pl["reference"],
                "direction": pl["direction"],
                "amount": pl["amount"],
                "balance_after": pl["balance_after"],
                "matched_transaction_id": matched_id,
                "is_matched": is_matched,
            },
        )
        saved_lines.append(line_row)

    return {
        "import_id": import_id,
        "total_lines": len(saved_lines),
        "matched_count": matched_count,
        "unmatched_count": len(saved_lines) - matched_count,
        "lines": saved_lines,
    }


async def post_unmatched_statement_line(
    organization_id: uuid.UUID,
    *,
    line_id: uuid.UUID,
    counter_account_id: Optional[uuid.UUID] = None,
    description: Optional[str] = None,
) -> Dict[str, Any]:
    """Post a balanced journal for an unmatched bank statement line and mark it reconciled."""
    line = await fetch_one(
        "bank_statement_lines",
        filters={"id": str(line_id), "organization_id": str(organization_id)},
    )
    if not line:
        raise ValueError("Statement line not found.")
    if line.get("is_matched"):
        return {"already_reconciled": True, "line_id": str(line_id)}

    imp = await fetch_one(
        "bank_statement_imports",
        filters={"id": str(line["import_id"]), "organization_id": str(organization_id)},
    )
    if not imp:
        raise ValueError("Parent bank statement import not found.")

    bank_acct = await fetch_one(
        "bank_accounts",
        filters={"id": str(imp["bank_account_id"]), "organization_id": str(organization_id)},
    )
    if not bank_acct:
        raise ValueError("Bank account not found.")

    amt = float(_dec(line.get("amount")))
    direction_raw = str(line.get("direction") or "OUTFLOW").upper()
    direction = "INFLOW" if direction_raw in ("IN", "INBOUND", "INFLOW") else "OUTFLOW"
    desc = (description or line.get("description") or "Bank statement adjustment").strip()
    bank_gl_id = str(bank_acct["gl_account_id"])
    if counter_account_id:
        counter_gl_id = str(counter_account_id)
    else:
        from app.services import llm_coa_reviewer

        expected_type = "REVENUE" if direction == "INFLOW" else "EXPENSE"
        acct_map = await llm_coa_reviewer.review_and_resolve_accounts(
            organization_id,
            context=f"Bank Statement {direction}: '{desc}' amount={amt}",
            roles=[{
                "role": "counter",
                "account_type": expected_type,
                "description": f"Counter account for bank statement {direction}: {desc}",
                "default_create": (
                    {"code": "4900", "name": "Other Income", "account_type": "REVENUE", "normal_balance": "CREDIT", "parent_code": "4000"}
                    if direction == "INFLOW"
                    else {"code": "6710", "name": "Bank Charges", "account_type": "EXPENSE", "normal_balance": "DEBIT", "parent_code": "6700"}
                ),
            }],
        )
        counter_gl_id = str(acct_map["counter"]["id"])

    if direction == "INFLOW":
        j_lines = [
            {"account_id": bank_gl_id, "description": desc, "debit": amt, "credit": 0.0},
            {"account_id": counter_gl_id, "description": desc, "debit": 0.0, "credit": amt},
        ]
    else:
        j_lines = [
            {"account_id": counter_gl_id, "description": desc, "debit": amt, "credit": 0.0},
            {"account_id": bank_gl_id, "description": desc, "debit": 0.0, "credit": amt},
        ]

    entry = await accounting_service.prepare_journal(
        organization_id=organization_id,
        transaction_date=str(line.get("transaction_date"))[:10],
        description=desc,
        lines=j_lines,
        source_type="BANK_RECONCILIATION",
        source_id=line_id,
    )
    entry_id_str = str((entry.get("entry") or entry)["id"])
    await accounting_service.validate_journal(entry_id=uuid.UUID(entry_id_str))
    await accounting_service.post_journal(entry_id=uuid.UUID(entry_id_str))

    txn = await insert_one(
        "bank_transactions",
        data={
            "organization_id": str(organization_id),
            "bank_account_id": str(bank_acct["id"]),
            "transaction_date": str(line.get("transaction_date"))[:10],
            "direction": direction,
            "amount": amt,
            "description": desc,
            "reference": line.get("reference"),
            "status": "RECONCILED",
            "journal_entry_id": entry_id_str,
        },
    )
    await update_one(
        "bank_statement_lines",
        row_id=line_id,
        organization_id=organization_id,
        data={"matched_transaction_id": str(txn["id"]), "is_matched": True},
    )
    return {
        "ok": True,
        "line_id": str(line_id),
        "journal_entry_id": entry_id_str,
        "bank_transaction_id": str(txn["id"]),
    }
