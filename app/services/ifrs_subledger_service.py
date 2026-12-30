"""IFRS/IAS Sub-Ledger Execution Service (migration 111).

Provides real, DB-backed operations synced with the GL so the LLM never
hallucinates missing columns or leaves fixed_assets out of sync:
  - revalue_fixed_asset (IAS 16.39-40 + asset_transactions REVALUATION)
  - impair_fixed_asset (IAS 36.60-61 OCI-first + asset_transactions IMPAIRMENT)
  - record_ifrs_subledger_entry (biological_assets, leases, provisions, contract_balances)
  - record_financial_disclosure (financial_disclosures: IAS 10, IAS 37, IAS 41 notes)
"""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Dict, List, Optional

import structlog

from app.database import fetch_many, insert_one
from app.repositories import fixed_asset_repository as asset_repo
from app.services import fixed_asset_service as fas
from app.services.ifrs_coa_resolver import ensure_ifrs_accounts

log = structlog.get_logger(__name__)


def _parse_date(value: Optional[str]) -> date:
    if not value:
        return date.today()
    return date.fromisoformat(str(value).strip()[:10])


def _effective_carrying_amount(asset: Dict[str, Any]) -> float:
    cost = float(asset.get("purchase_cost") or 0.0)
    accum_dep = float(asset.get("accumulated_depreciation") or 0.0)
    reval_adj = float(asset.get("revaluation_adjustment") or 0.0)
    accum_imp = float(asset.get("accumulated_impairment") or 0.0)
    return round(cost - accum_dep + reval_adj - accum_imp, 2)


async def _resolve_asset(
    organization_id: uuid.UUID,
    *,
    asset_id: Optional[str] = None,
    asset_name: Optional[str] = None,
) -> Dict[str, Any]:
    if asset_id:
        row = await asset_repo.get_asset(organization_id, asset_id=uuid.UUID(str(asset_id)))
        if row:
            return row
    if asset_name:
        matches = await asset_repo.search_assets(organization_id, query=asset_name, limit=5)
        if matches:
            return matches[0]
    raise ValueError("Fixed asset not found. Provide a valid asset_id or asset_name.")


async def revalue_fixed_asset(
    organization_id: uuid.UUID,
    *,
    new_fair_value: float,
    transaction_date: Optional[str] = None,
    asset_id: Optional[str] = None,
    asset_name: Optional[str] = None,
    notes: Optional[str] = None,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """IAS 16.39-40 revaluation synced across fixed_assets, asset_transactions, and GL."""
    asset = await _resolve_asset(organization_id, asset_id=asset_id, asset_name=asset_name)
    aid = uuid.UUID(str(asset["id"]))
    txn_date = _parse_date(transaction_date)
    target_fv = round(float(new_fair_value), 2)
    if target_fv < 0:
        raise ValueError("new_fair_value cannot be negative.")

    current_carrying = _effective_carrying_amount(asset)
    delta = round(target_fv - current_carrying, 2)
    if abs(delta) < 0.01:
        return {
            "asset_id": str(aid),
            "asset_code": asset.get("asset_code"),
            "name": asset.get("name"),
            "previous_carrying_amount": current_carrying,
            "new_fair_value": target_fv,
            "revaluation_delta": 0.0,
            "journal_posted": False,
            "message": "Asset is already carried at the stated fair value.",
        }

    if not asset.get("gl_asset_account_id"):
        raise ValueError(f"Asset '{asset.get('name')}' has no gl_asset_account_id linked.")

    coa = await ensure_ifrs_accounts(
        organization_id,
        account_keys=["revaluation_surplus", "revaluation_deficit"],
        create_missing=True,
    )
    surplus_acc = coa["resolved"]["revaluation_surplus"]
    deficit_acc = coa["resolved"]["revaluation_deficit"]
    prior_surplus = float(asset.get("revaluation_surplus_balance") or 0.0)
    desc = f"IAS 16 revaluation - {asset.get('name')} ({asset.get('asset_code')})"
    lines: List[Dict[str, Any]] = []

    if delta > 0:
        lines = [
            {"account_id": str(asset["gl_asset_account_id"]), "description": desc, "debit": delta, "credit": 0},
            {"account_id": surplus_acc["id"], "description": f"Revaluation surplus (OCI) - {asset.get('name')}", "debit": 0, "credit": delta},
        ]
        new_surplus = round(prior_surplus + delta, 2)
    else:
        drop = abs(delta)
        oci_used = round(min(drop, prior_surplus), 2)
        pnl_deficit = round(drop - oci_used, 2)
        if oci_used > 0:
            lines.append({"account_id": surplus_acc["id"], "description": f"Reduce OCI revaluation surplus - {asset.get('name')}", "debit": oci_used, "credit": 0})
        if pnl_deficit > 0:
            lines.append({"account_id": deficit_acc["id"], "description": f"Revaluation deficit (P&L) - {asset.get('name')}", "debit": pnl_deficit, "credit": 0})
        lines.append({"account_id": str(asset["gl_asset_account_id"]), "description": desc, "debit": 0, "credit": drop})
        new_surplus = round(prior_surplus - oci_used, 2)

    journal = await fas._post_journal(
        organization_id=organization_id,
        transaction_date=txn_date,
        description=desc,
        lines=lines,
        source_type="fixed_asset",
        source_id=aid,
    )
    entry = journal.get("entry") or journal
    jid = entry.get("id")

    new_reval_adj = round(float(asset.get("revaluation_adjustment") or 0.0) + delta, 2)
    await asset_repo.update_asset_by_id(
        aid,
        fields={
            "measurement_model": "REVALUATION",
            "revaluation_adjustment": new_reval_adj,
            "revaluation_surplus_balance": new_surplus,
            "last_revaluation_date": txn_date.isoformat(),
            "gl_revaluation_surplus_account_id": surplus_acc["id"],
        },
    )
    await asset_repo.record_asset_transaction(
        organization_id=organization_id,
        asset_id=aid,
        transaction_type="REVALUATION",
        transaction_date=txn_date,
        amount=delta,
        journal_entry_id=uuid.UUID(str(jid)) if jid else None,
        details={
            "previous_carrying_amount": current_carrying,
            "new_fair_value": target_fv,
            "revaluation_surplus_balance": new_surplus,
            "notes": notes,
        },
    )
    return {
        "asset_id": str(aid),
        "asset_code": asset.get("asset_code"),
        "name": asset.get("name"),
        "previous_carrying_amount": current_carrying,
        "new_fair_value": target_fv,
        "revaluation_delta": delta,
        "revaluation_surplus_balance": new_surplus,
        "journal_entry_id": str(jid) if jid else None,
        "journal_number": entry.get("journal_number") or entry.get("entry_number"),
        "created_accounts": coa["created_accounts"],
        "journal_posted": True,
    }


async def impair_fixed_asset(
    organization_id: uuid.UUID,
    *,
    recoverable_amount: float,
    transaction_date: Optional[str] = None,
    asset_id: Optional[str] = None,
    asset_name: Optional[str] = None,
    cgu_name: Optional[str] = None,
    notes: Optional[str] = None,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """IAS 36.60-61 impairment (OCI revaluation surplus first, excess to P&L)."""
    asset = await _resolve_asset(organization_id, asset_id=asset_id, asset_name=asset_name)
    aid = uuid.UUID(str(asset["id"]))
    txn_date = _parse_date(transaction_date)
    rec_amt = round(float(recoverable_amount), 2)
    if rec_amt < 0:
        raise ValueError("recoverable_amount cannot be negative.")

    current_carrying = _effective_carrying_amount(asset)
    loss = round(current_carrying - rec_amt, 2)
    if loss <= 0:
        return {
            "asset_id": str(aid),
            "asset_code": asset.get("asset_code"),
            "name": asset.get("name"),
            "carrying_amount": current_carrying,
            "recoverable_amount": rec_amt,
            "impairment_loss": 0.0,
            "journal_posted": False,
            "message": "Asset is not impaired (recoverable amount >= carrying amount).",
        }

    coa = await ensure_ifrs_accounts(
        organization_id,
        account_keys=["accumulated_impairment", "impairment_loss", "revaluation_surplus"],
        create_missing=True,
    )
    acc_imp = coa["resolved"]["accumulated_impairment"]
    imp_exp = coa["resolved"]["impairment_loss"]
    surplus_acc = coa["resolved"]["revaluation_surplus"]

    prior_surplus = float(asset.get("revaluation_surplus_balance") or 0.0)
    oci_used = round(min(loss, prior_surplus), 2)
    pnl_loss = round(loss - oci_used, 2)
    desc = f"IAS 36 impairment - {asset.get('name')} ({asset.get('asset_code')})"
    lines: List[Dict[str, Any]] = []
    if oci_used > 0:
        lines.append({"account_id": surplus_acc["id"], "description": f"OCI surplus offset - {asset.get('name')}", "debit": oci_used, "credit": 0})
    if pnl_loss > 0:
        lines.append({"account_id": imp_exp["id"], "description": desc, "debit": pnl_loss, "credit": 0})
    lines.append({"account_id": acc_imp["id"], "description": f"Accumulated impairment - {asset.get('name')}", "debit": 0, "credit": loss})

    journal = await fas._post_journal(
        organization_id=organization_id,
        transaction_date=txn_date,
        description=desc,
        lines=lines,
        source_type="fixed_asset",
        source_id=aid,
    )
    entry = journal.get("entry") or journal
    jid = entry.get("id")

    new_accum_imp = round(float(asset.get("accumulated_impairment") or 0.0) + loss, 2)
    new_surplus = round(prior_surplus - oci_used, 2)
    fields: Dict[str, Any] = {
        "accumulated_impairment": new_accum_imp,
        "revaluation_surplus_balance": new_surplus,
        "last_impairment_date": txn_date.isoformat(),
        "gl_impairment_account_id": acc_imp["id"],
    }
    if cgu_name:
        fields["cgu_name"] = cgu_name
    await asset_repo.update_asset_by_id(aid, fields=fields)
    await asset_repo.record_asset_transaction(
        organization_id=organization_id,
        asset_id=aid,
        transaction_type="IMPAIRMENT",
        transaction_date=txn_date,
        amount=loss,
        journal_entry_id=uuid.UUID(str(jid)) if jid else None,
        details={
            "previous_carrying_amount": current_carrying,
            "recoverable_amount": rec_amt,
            "oci_used": oci_used,
            "pnl_loss": pnl_loss,
            "cgu_name": cgu_name,
            "notes": notes,
        },
    )
    return {
        "asset_id": str(aid),
        "asset_code": asset.get("asset_code"),
        "name": asset.get("name"),
        "previous_carrying_amount": current_carrying,
        "recoverable_amount": rec_amt,
        "impairment_loss": loss,
        "oci_used": oci_used,
        "pnl_loss": pnl_loss,
        "accumulated_impairment": new_accum_imp,
        "journal_entry_id": str(jid) if jid else None,
        "journal_number": entry.get("journal_number") or entry.get("entry_number"),
        "created_accounts": coa["created_accounts"],
        "journal_posted": True,
    }


_SUBLEDGER_CONFIG: Dict[str, Dict[str, Any]] = {
    "biological_assets": {
        "prefix": "BIO",
        "code_col": "asset_code",
        "account_key": "biological_assets",
        "gl_col": "gl_account_id",
        "allowed": {
            "asset_code", "name", "species_category", "measurement_model",
            "quantity", "unit_label", "fair_value_per_unit", "costs_to_sell",
            "carrying_value", "last_valuation_date", "gl_account_id", "status", "notes",
        },
    },
    "leases": {
        "prefix": "LSE",
        "code_col": "lease_code",
        "account_key": "rou_asset",
        "gl_col": "rou_account_id",
        "allowed": {
            "lease_code", "asset_description", "role", "classification",
            "commencement_date", "end_date", "term_months",
            "incremental_borrowing_rate", "periodic_payment", "payment_frequency",
            "initial_rou_cost", "lease_liability_balance",
            "rou_accumulated_depreciation", "rou_account_id",
            "liability_account_id", "status", "notes",
        },
    },
    "provisions": {
        "prefix": "PRV",
        "code_col": "provision_code",
        "account_key": "provision_liability",
        "gl_col": "gl_account_id",
        "allowed": {
            "provision_code", "name", "category", "probability",
            "best_estimate", "discount_rate", "carrying_amount",
            "expected_settlement_date", "gl_account_id", "status", "notes",
        },
    },
    "contract_balances": {
        "prefix": "CTR",
        "code_col": "balance_code",
        "account_key": "contract_liability",
        "gl_col": "gl_account_id",
        "allowed": {
            "balance_code", "customer_id", "contract_ref", "balance_type",
            "description", "original_amount", "recognized_amount",
            "remaining_amount", "start_date", "end_date",
            "recognition_basis", "gl_account_id", "status", "notes",
        },
    },
}


async def _next_code(organization_id: uuid.UUID, table: str, prefix: str, code_col: str) -> str:
    rows = await fetch_many(
        table,
        filters={"organization_id": str(organization_id)},
        select=code_col,
        limit=500,
    )
    return f"{prefix}-{len(rows) + 1:05d}"


async def record_ifrs_subledger_entry(
    organization_id: uuid.UUID,
    *,
    table: str,
    payload: Dict[str, Any],
    auto_provision_accounts: bool = True,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Insert a schema-validated row into biological_assets, leases, provisions, or contract_balances."""
    t_name = str(table or "").strip().lower()
    cfg = _SUBLEDGER_CONFIG.get(t_name)
    if not cfg:
        raise ValueError(f"Unsupported IFRS sub-ledger '{t_name}'. Choose one of: {', '.join(sorted(_SUBLEDGER_CONFIG))}.")

    clean: Dict[str, Any] = {
        k: v for k, v in (payload or {}).items()
        if k in cfg["allowed"] and v is not None
    }
    if not clean.get(cfg["code_col"]):
        clean[cfg["code_col"]] = await _next_code(organization_id, t_name, cfg["prefix"], cfg["code_col"])

    created_accounts: List[Dict[str, Any]] = []
    if auto_provision_accounts and not clean.get(cfg["gl_col"]):
        keys = [cfg["account_key"]]
        if t_name == "leases":
            keys.append("lease_liability")
        coa = await ensure_ifrs_accounts(organization_id, account_keys=keys, create_missing=True)
        clean[cfg["gl_col"]] = coa["resolved"][cfg["account_key"]]["id"]
        if t_name == "leases" and not clean.get("liability_account_id"):
            clean["liability_account_id"] = coa["resolved"]["lease_liability"]["id"]
        created_accounts = coa["created_accounts"]

    clean["organization_id"] = str(organization_id)
    if user_id:
        clean["created_by"] = str(user_id)
    row = await insert_one(t_name, data=clean)
    return {
        "table": t_name,
        "record": row,
        "created_accounts": created_accounts,
    }


async def record_financial_disclosure(
    organization_id: uuid.UUID,
    *,
    standard: str,
    disclosure_type: str,
    title: str,
    description: str,
    reporting_period_end: Optional[str] = None,
    event_date: Optional[str] = None,
    estimated_amount: Optional[float] = None,
    is_material: bool = True,
    journal_entry_id: Optional[str] = None,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Record an IAS 10 / IAS 37 / IAS 41 financial statement disclosure note."""
    code = await _next_code(organization_id, "financial_disclosures", "DSC", "disclosure_code")
    data: Dict[str, Any] = {
        "organization_id": str(organization_id),
        "disclosure_code": code,
        "standard": str(standard).strip().upper(),
        "disclosure_type": str(disclosure_type).strip().upper(),
        "title": str(title).strip(),
        "description": str(description).strip(),
        "is_material": bool(is_material),
        "status": "ACTIVE",
    }
    if reporting_period_end:
        data["reporting_period_end"] = str(reporting_period_end)[:10]
    if event_date:
        data["event_date"] = str(event_date)[:10]
    if estimated_amount is not None:
        data["estimated_amount"] = round(float(estimated_amount), 2)
    if journal_entry_id:
        data["journal_entry_id"] = str(journal_entry_id)
    if user_id:
        data["created_by"] = str(user_id)
    row = await insert_one("financial_disclosures", data=data)
    return {"record": row}
