"""LLM-first Chart of Accounts reviewer & categorizer for automated postings.

Every non-chat posting path (POS checkout, bank reconciliation, recurring
journals) routes through this reviewer so the LLM inspects the live leaf COA
and transaction context, chooses the exact leaf account for each leg, and
provisions missing leaf sub-accounts under their proper parent header before
``accounting_service.prepare_journal`` runs.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any, Dict, List, Optional

import structlog

from app.database import fetch_many, insert_one

log = structlog.get_logger(__name__)


async def load_leaf_and_header_accounts(
    organization_id: uuid.UUID,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
    accts = await fetch_many(
        "accounts",
        filters={"organization_id": str(organization_id), "is_active": True},
        select="id, code, name, account_type, is_control_account, parent_account_id, chart_of_accounts_id",
        limit=500,
    )
    all_rows = list(accts or [])
    parent_ids = {
        str(a.get("parent_account_id"))
        for a in all_rows
        if a.get("parent_account_id")
    }
    leafs = [
        a
        for a in all_rows
        if not a.get("is_control_account") and str(a.get("id")) not in parent_ids
    ]
    coa_id = next((str(a.get("chart_of_accounts_id")) for a in all_rows if a.get("chart_of_accounts_id")), None)
    return leafs, all_rows, coa_id


async def _provision_leaf_account(
    organization_id: uuid.UUID,
    *,
    all_rows: List[Dict[str, Any]],
    coa_id: Optional[str],
    spec: Dict[str, str],
) -> Dict[str, Any]:
    existing_codes = {str(a.get("code") or "").strip() for a in all_rows}
    parent_code = str(spec.get("parent_code") or "").strip()
    parent_row = next(
        (a for a in all_rows if str(a.get("code") or "").strip() == parent_code),
        None,
    )
    if not coa_id:
        coas = await fetch_many("chart_of_accounts", filters={"organization_id": str(organization_id)}, limit=1)
        coa_id = str(coas[0]["id"]) if coas else None

    candidate_code = str(spec.get("code") or "6990")
    if candidate_code in existing_codes:
        base_num = int(candidate_code) if candidate_code.isdigit() else 6990
        for offset in range(1, 50):
            alt = str(base_num + offset)
            if alt not in existing_codes:
                candidate_code = alt
                break

    created = await insert_one(
        "accounts",
        data={
            "organization_id": str(organization_id),
            "chart_of_accounts_id": coa_id,
            "parent_account_id": str(parent_row["id"]) if parent_row else None,
            "code": candidate_code,
            "name": str(spec.get("name") or "General Ledger Account"),
            "account_type": str(spec.get("account_type") or "EXPENSE").upper(),
            "normal_balance": str(spec.get("normal_balance") or "DEBIT").upper(),
            "is_control_account": False,
            "is_active": True,
        },
    )
    all_rows.append(created)
    return created


async def review_and_resolve_accounts(
    organization_id: uuid.UUID,
    *,
    context: str,
    roles: List[Dict[str, Any]],
    timeout: float = 5.0,
) -> Dict[str, Dict[str, Any]]:
    """Use the LLM to review transaction context against leaf COA accounts.

    Returns a mapping ``{role_name: account_row}``. Every returned account is
    guaranteed to be a postable leaf account (never a parent/control header).
    If the required category does not exist in the leaf COA, it is provisioned
    under its proper parent header before returning.
    """
    leafs, all_rows, coa_id = await load_leaf_and_header_accounts(organization_id)
    leafs_by_id = {str(a["id"]): a for a in leafs if a.get("id")}

    compact_coa = [
        {"id": str(a["id"]), "code": a.get("code"), "name": a.get("name"), "type": a.get("account_type")}
        for a in leafs[:120]
    ]
    role_specs = [
        {
            "role": r["role"],
            "expected_type": r.get("account_type"),
            "guidance": r.get("description", ""),
        }
        for r in roles
    ]

    llm_choices: Dict[str, str] = {}
    if leafs:
        prompt = (
            "You are a Chartered Accountant reviewing an ERP accounting entry before posting.\n"
            "Select the exact postable LEAF account ID from LEAF_COA for each role in ROLES.\n"
            "Rules:\n"
            "1. Only choose an ID from LEAF_COA (never invent IDs, never pick Payroll for Rent, never pick Cash for Card/Bank).\n"
            "2. For Sales Tax on sales, pick an Output Sales Tax Payable account (e.g. 'Output - Sales Tax Payable').\n"
            "3. If no suitable leaf account exists for a role, return 'CREATE' for that role.\n"
            "Return STRICT JSON ONLY: {\"<role>\": \"<leaf_account_id_or_CREATE>\"}\n\n"
            f"TRANSACTION CONTEXT: {context}\n"
            f"ROLES: {json.dumps(role_specs)}\n"
            f"LEAF_COA: {json.dumps(compact_coa)}"
        )
        try:
            from app.ai_orchestrator import get_client

            client = get_client()
            raw = await asyncio.wait_for(client.generate_text_light(prompt=prompt), timeout=timeout)
            m = re.search(r"\{.*\}", str(raw or ""), re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict):
                    llm_choices = {str(k): str(v).strip() for k, v in parsed.items()}
        except Exception as exc:
            log.debug("llm_coa_reviewer.fallback", reason=str(exc)[:120])

    resolved: Dict[str, Dict[str, Any]] = {}
    for role_req in roles:
        r_name = str(role_req["role"])
        expected_type = str(role_req.get("account_type") or "").upper()
        chosen_id = llm_choices.get(r_name, "")

        # 1. Accept verified LLM leaf choice
        if chosen_id in leafs_by_id:
            acct = leafs_by_id[chosen_id]
            if not expected_type or str(acct.get("account_type") or "").upper() == expected_type:
                resolved[r_name] = acct
                continue

        # 2. If LLM requested CREATE or no LLM choice, check deterministic keywords/codes on leafs
        if chosen_id.upper() != "CREATE":
            matched = None
            for kw in role_req.get("name_keywords", ()):
                kw_l = str(kw).lower()
                matched = next(
                    (
                        a for a in leafs
                        if (not expected_type or str(a.get("account_type") or "").upper() == expected_type)
                        and kw_l in str(a.get("name") or "").lower()
                    ),
                    None,
                )
                if matched:
                    break
            if not matched:
                for code in role_req.get("preferred_codes", ()):
                    matched = next((a for a in leafs if str(a.get("code") or "").strip() == str(code)), None)
                    if matched:
                        break
            if matched:
                resolved[r_name] = matched
                continue

        # 3. Provision missing leaf sub-account under its proper parent header
        default_spec = role_req.get("default_create")
        if isinstance(default_spec, dict):
            created = await _provision_leaf_account(
                organization_id, all_rows=all_rows, coa_id=coa_id, spec=default_spec
            )
            leafs.append(created)
            leafs_by_id[str(created["id"])] = created
            resolved[r_name] = created
            continue

        # 4. Last-resort same-type leaf (never a parent/control header)
        fallback = next(
            (a for a in leafs if not expected_type or str(a.get("account_type") or "").upper() == expected_type),
            None,
        )
        if not fallback:
            raise ValueError(f"No active {expected_type or 'matching'} leaf GL account found for '{r_name}'.")
        resolved[r_name] = fallback

    return resolved
