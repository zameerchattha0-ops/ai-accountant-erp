"""Agentic IFRS/IAS Chart-of-Accounts & Section Auto-Provisioning Resolver.

Allows the LLM to resolve missing IFRS/IAS ledger dependencies in ANY org on
demand (without bloating new organizations with unused accounts):
  1. Checks the org's live COA first (by ifrs_tag, canonical name, or alias)
     so existing accounts are always reused (zero duplicates).
  2. If missing, resolves or creates the correct parent section heading
     (matching account_type) first, then creates the postable leaf account
     with an explicit `statement_section` (e.g. OCI_EQUITY) and `ifrs_tag`.
  3. Maps RAG `scenario_key` values directly to the exact account slots needed.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import structlog

from app.database import update_one
from app.repositories import account_repository as a_repo

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class IfrsAccountBlueprint:
    key: str
    code: str
    name: str
    account_type: str  # ASSET | LIABILITY | EQUITY | REVENUE | EXPENSE
    normal_balance: str  # DEBIT | CREDIT (matches DB CHECK)
    statement_section: str
    ifrs_tag: str
    parent_code: str
    parent_name: str
    aliases: tuple[str, ...] = ()


# Note: DB CHECK enforces normal_balance = DEBIT for ASSET/EXPENSE and CREDIT
# for LIABILITY/EQUITY/REVENUE (same convention as 1510-006 Accum Depreciation).
IFRS_ACCOUNT_BLUEPRINTS: Dict[str, IfrsAccountBlueprint] = {
    "revaluation_surplus": IfrsAccountBlueprint(
        key="revaluation_surplus",
        code="3300",
        name="Revaluation Surplus (OCI)",
        account_type="EQUITY",
        normal_balance="CREDIT",
        statement_section="OCI_EQUITY",
        ifrs_tag="IAS16_REVALUATION_SURPLUS",
        parent_code="3000",
        parent_name="Equity",
        aliases=("revaluation surplus", "revaluation reserve", "oci revaluation"),
    ),
    "revaluation_deficit": IfrsAccountBlueprint(
        key="revaluation_deficit",
        code="6810",
        name="Revaluation Deficit Loss",
        account_type="EXPENSE",
        normal_balance="DEBIT",
        statement_section="OPERATING_EXPENSE",
        ifrs_tag="IAS16_REVALUATION_DEFICIT",
        parent_code="6000",
        parent_name="General Operating Expense",
        aliases=("revaluation deficit", "revaluation loss"),
    ),
    "accumulated_impairment": IfrsAccountBlueprint(
        key="accumulated_impairment",
        code="1590",
        name="Accumulated Impairment - PPE",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="NON_CURRENT_ASSET",
        ifrs_tag="IAS36_ACCUMULATED_IMPAIRMENT",
        parent_code="1500",
        parent_name="Property, Plant & Equipment",
        aliases=("accumulated impairment", "impairment allowance ppe"),
    ),
    "impairment_loss": IfrsAccountBlueprint(
        key="impairment_loss",
        code="6820",
        name="Impairment Loss on Assets",
        account_type="EXPENSE",
        normal_balance="DEBIT",
        statement_section="OPERATING_EXPENSE",
        ifrs_tag="IAS36_IMPAIRMENT_LOSS",
        parent_code="6000",
        parent_name="General Operating Expense",
        aliases=("impairment loss", "asset impairment expense"),
    ),
    "biological_assets": IfrsAccountBlueprint(
        key="biological_assets",
        code="1410",
        name="Biological Assets (IAS 41)",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="BIOLOGICAL_ASSET",
        ifrs_tag="IAS41_BIOLOGICAL_ASSETS",
        parent_code="1400",
        parent_name="Biological Assets",
        aliases=("biological assets", "livestock", "standing crops"),
    ),
    "bearer_plants_immature": IfrsAccountBlueprint(
        key="bearer_plants_immature",
        code="1540",
        name="Bearer Plants - Immature (IAS 16)",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="NON_CURRENT_ASSET",
        ifrs_tag="IAS16_BEARER_PLANTS_IMMATURE",
        parent_code="1500",
        parent_name="Property, Plant & Equipment",
        aliases=("immature bearer plants", "orchard immature"),
    ),
    "bearer_plants_mature": IfrsAccountBlueprint(
        key="bearer_plants_mature",
        code="1545",
        name="Bearer Plants - Mature (IAS 16)",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="NON_CURRENT_ASSET",
        ifrs_tag="IAS16_BEARER_PLANTS_MATURE",
        parent_code="1500",
        parent_name="Property, Plant & Equipment",
        aliases=("mature bearer plants", "orchard trees"),
    ),
    "harvested_produce_inventory": IfrsAccountBlueprint(
        key="harvested_produce_inventory",
        code="1210",
        name="Inventory - Harvested Produce (IAS 2)",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="CURRENT_ASSET",
        ifrs_tag="IAS2_HARVESTED_PRODUCE",
        parent_code="1200",
        parent_name="Inventory",
        aliases=("harvested produce", "agricultural produce inventory"),
    ),
    "fv_gain_biological": IfrsAccountBlueprint(
        key="fv_gain_biological",
        code="4810",
        name="Fair Value Gain on Biological Assets",
        account_type="REVENUE",
        normal_balance="CREDIT",
        statement_section="FAIR_VALUE_PNL",
        ifrs_tag="IAS41_FV_GAIN",
        parent_code="4900",
        parent_name="Other Income",
        aliases=("fair value gain biological", "biological asset gain"),
    ),
    "fv_loss_biological": IfrsAccountBlueprint(
        key="fv_loss_biological",
        code="6830",
        name="Fair Value Loss on Biological Assets",
        account_type="EXPENSE",
        normal_balance="DEBIT",
        statement_section="FAIR_VALUE_PNL",
        ifrs_tag="IAS41_FV_LOSS",
        parent_code="6000",
        parent_name="General Operating Expense",
        aliases=("fair value loss biological", "biological mortality loss"),
    ),
    "deferred_grant_liability": IfrsAccountBlueprint(
        key="deferred_grant_liability",
        code="2410",
        name="Deferred Government Grant Liability",
        account_type="LIABILITY",
        normal_balance="CREDIT",
        statement_section="NON_CURRENT_LIABILITY",
        ifrs_tag="IAS20_IAS41_DEFERRED_GRANT",
        parent_code="2400",
        parent_name="Deferred Income & Grants",
        aliases=("deferred government grant", "deferred grant"),
    ),
    "grant_income": IfrsAccountBlueprint(
        key="grant_income",
        code="4820",
        name="Government Grant Income",
        account_type="REVENUE",
        normal_balance="CREDIT",
        statement_section="OTHER_INCOME",
        ifrs_tag="IAS41_IAS20_GRANT_INCOME",
        parent_code="4900",
        parent_name="Other Income",
        aliases=("government grant income", "subsidy income"),
    ),
    "rou_asset": IfrsAccountBlueprint(
        key="rou_asset",
        code="1610",
        name="Right-of-Use (ROU) Assets",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="NON_CURRENT_ASSET",
        ifrs_tag="IFRS16_ROU_ASSET",
        parent_code="1600",
        parent_name="Right-of-Use Assets",
        aliases=("right of use", "rou asset", "leased asset"),
    ),
    "rou_accumulated_depreciation": IfrsAccountBlueprint(
        key="rou_accumulated_depreciation",
        code="1615",
        name="Accumulated Depreciation - ROU Assets",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="NON_CURRENT_ASSET",
        ifrs_tag="IFRS16_ROU_ACCUM_DEP",
        parent_code="1600",
        parent_name="Right-of-Use Assets",
        aliases=("accumulated depreciation rou", "rou depreciation reserve"),
    ),
    "lease_liability": IfrsAccountBlueprint(
        key="lease_liability",
        code="2310",
        name="Lease Liabilities (IFRS 16)",
        account_type="LIABILITY",
        normal_balance="CREDIT",
        statement_section="NON_CURRENT_LIABILITY",
        ifrs_tag="IFRS16_LEASE_LIABILITY",
        parent_code="2300",
        parent_name="Lease Liabilities",
        aliases=("lease liability", "lease liabilities"),
    ),
    "rou_depreciation_expense": IfrsAccountBlueprint(
        key="rou_depreciation_expense",
        code="6215",
        name="Depreciation Expense - ROU Assets",
        account_type="EXPENSE",
        normal_balance="DEBIT",
        statement_section="OPERATING_EXPENSE",
        ifrs_tag="IFRS16_ROU_DEP_EXPENSE",
        parent_code="6200",
        parent_name="Depreciation Expense",
        aliases=("rou depreciation expense",),
    ),
    "lease_interest_expense": IfrsAccountBlueprint(
        key="lease_interest_expense",
        code="6710",
        name="Finance Cost - Lease Interest",
        account_type="EXPENSE",
        normal_balance="DEBIT",
        statement_section="FINANCE_COST",
        ifrs_tag="IFRS16_LEASE_INTEREST",
        parent_code="6700",
        parent_name="Finance Costs",
        aliases=("lease interest", "finance cost lease"),
    ),
    "provision_liability": IfrsAccountBlueprint(
        key="provision_liability",
        code="2510",
        name="Provisions (IAS 37)",
        account_type="LIABILITY",
        normal_balance="CREDIT",
        statement_section="PROVISION",
        ifrs_tag="IAS37_PROVISION_LIABILITY",
        parent_code="2500",
        parent_name="Provisions & Contingencies",
        aliases=("warranty provision", "legal provision", "decommissioning provision", "provisions"),
    ),
    "provision_expense": IfrsAccountBlueprint(
        key="provision_expense",
        code="6840",
        name="Provision Expense (IAS 37)",
        account_type="EXPENSE",
        normal_balance="DEBIT",
        statement_section="OPERATING_EXPENSE",
        ifrs_tag="IAS37_PROVISION_EXPENSE",
        parent_code="6000",
        parent_name="General Operating Expense",
        aliases=("warranty expense", "litigation expense", "provision expense"),
    ),
    "contract_liability": IfrsAccountBlueprint(
        key="contract_liability",
        code="2210",
        name="Contract Liabilities (Deferred Revenue)",
        account_type="LIABILITY",
        normal_balance="CREDIT",
        statement_section="CURRENT_LIABILITY",
        ifrs_tag="IFRS15_CONTRACT_LIABILITY",
        parent_code="2200",
        parent_name="Contract Liabilities",
        aliases=("contract liability", "deferred revenue", "unearned revenue", "customer advance"),
    ),
    "contract_asset": IfrsAccountBlueprint(
        key="contract_asset",
        code="1150",
        name="Contract Assets (Unbilled Revenue)",
        account_type="ASSET",
        normal_balance="DEBIT",
        statement_section="CURRENT_ASSET",
        ifrs_tag="IFRS15_CONTRACT_ASSET",
        parent_code="1100",
        parent_name="Current Assets",
        aliases=("contract asset", "unbilled revenue"),
    ),
    "refund_liability": IfrsAccountBlueprint(
        key="refund_liability",
        code="2220",
        name="Refund Liabilities (IFRS 15)",
        account_type="LIABILITY",
        normal_balance="CREDIT",
        statement_section="CURRENT_LIABILITY",
        ifrs_tag="IFRS15_REFUND_LIABILITY",
        parent_code="2200",
        parent_name="Contract Liabilities",
        aliases=("refund liability",),
    ),
}

SCENARIO_ACCOUNT_KEYS: Dict[str, tuple[str, ...]] = {
    "ias16_cost_vs_revaluation_model": ("revaluation_surplus", "revaluation_deficit"),
    "ias36_recognition_cost_vs_revalued_asset": ("accumulated_impairment", "impairment_loss", "revaluation_surplus"),
    "ias36_internal_and_external_indicators": ("accumulated_impairment", "impairment_loss"),
    "ias36_recoverable_amount_fvlcd_vs_viu": ("accumulated_impairment", "impairment_loss"),
    "ias41_scope_and_biological_asset_recognition": ("biological_assets", "fv_gain_biological", "fv_loss_biological"),
    "ias41_bearer_plant_exclusion_to_ias16": ("bearer_plants_immature", "bearer_plants_mature", "biological_assets", "fv_gain_biological"),
    "ias41_point_of_harvest_transfer_to_ias2": ("harvested_produce_inventory", "biological_assets", "fv_gain_biological"),
    "ias41_unconditional_government_grant": ("grant_income",),
    "ias41_conditional_government_grant": ("deferred_grant_liability", "grant_income"),
    "ias41_livestock_birth_and_herd_procreation": ("biological_assets", "fv_gain_biological"),
    "ias41_livestock_mortality_disease_and_impairment": ("biological_assets", "fv_loss_biological"),
    "ifrs16_lessee_initial_recognition": ("rou_asset", "lease_liability"),
    "ifrs16_lessee_subsequent_measurement": ("rou_asset", "rou_accumulated_depreciation", "lease_liability", "rou_depreciation_expense", "lease_interest_expense"),
    "ifrs15_customer_advances_and_contract_liabilities": ("contract_liability", "contract_asset"),
    "ifrs15_variable_consideration_discounts_returns": ("refund_liability",),
    "ias37_provision_three_criteria": ("provision_liability", "provision_expense"),
    "ias37_product_warranty_provision": ("provision_liability", "provision_expense"),
    "ias37_decommissioning_and_dismantling": ("provision_liability",),
}


def required_keys_for_scenario(scenario_key: str) -> List[str]:
    return list(SCENARIO_ACCOUNT_KEYS.get((scenario_key or "").strip(), ()))


def _match_existing(chart: Sequence[Dict[str, Any]], bp: IfrsAccountBlueprint) -> Optional[Dict[str, Any]]:
    want_tag = bp.ifrs_tag.lower()
    want_name = bp.name.lower()
    for acc in chart:
        if str(acc.get("ifrs_tag") or "").strip().lower() == want_tag:
            return acc
    for acc in chart:
        name = str(acc.get("name") or "").strip().lower()
        atype = str(acc.get("account_type") or "").strip().upper()
        if atype != bp.account_type:
            continue
        if name == want_name or any(alias in name for alias in bp.aliases):
            return acc
    return None


def _find_parent(chart: Sequence[Dict[str, Any]], bp: IfrsAccountBlueprint) -> Optional[Dict[str, Any]]:
    for acc in chart:
        if (
            str(acc.get("code") or "").strip() == bp.parent_code
            and str(acc.get("account_type") or "").strip().upper() == bp.account_type
        ):
            return acc
    p_low = bp.parent_name.lower()
    for acc in chart:
        if (
            str(acc.get("account_type") or "").strip().upper() == bp.account_type
            and p_low in str(acc.get("name") or "").strip().lower()
        ):
            return acc
    return None


async def _tag_account(
    organization_id: uuid.UUID, account_id: str, statement_section: str, ifrs_tag: str
) -> None:
    try:
        await update_one(
            "accounts",
            row_id=uuid.UUID(str(account_id)),
            organization_id=organization_id,
            data={"statement_section": statement_section, "ifrs_tag": ifrs_tag},
        )
    except Exception as exc:  # noqa: BLE001 - non-fatal metadata tagging
        log.warning("ifrs_coa.tag_failed", account_id=account_id, error=str(exc)[:160])


async def ensure_ifrs_accounts(
    organization_id: uuid.UUID,
    *,
    account_keys: Optional[Sequence[str]] = None,
    scenario_key: Optional[str] = None,
    create_missing: bool = True,
) -> Dict[str, Any]:
    """Ensure required IFRS/IAS accounts (and parent headings) exist in this org."""
    keys: List[str] = []
    for k in list(account_keys or ()):
        nk = str(k or "").strip().lower()
        if nk in IFRS_ACCOUNT_BLUEPRINTS and nk not in keys:
            keys.append(nk)
    if scenario_key:
        for k in required_keys_for_scenario(scenario_key):
            if k not in keys:
                keys.append(k)
    if not keys:
        return {
            "resolved": {},
            "created_accounts": [],
            "missing_keys": [],
            "available_keys": sorted(IFRS_ACCOUNT_BLUEPRINTS.keys()),
        }

    chart = list(await a_repo.get_chart_of_accounts(organization_id, limit=500) or [])
    resolved: Dict[str, Dict[str, Any]] = {}
    created_accounts: List[Dict[str, Any]] = []
    missing_keys: List[str] = []

    for key in keys:
        bp = IFRS_ACCOUNT_BLUEPRINTS[key]
        existing = _match_existing(chart, bp)
        if existing:
            resolved[key] = {
                "id": str(existing["id"]),
                "code": existing.get("code"),
                "name": existing.get("name"),
                "account_type": existing.get("account_type"),
                "statement_section": existing.get("statement_section") or bp.statement_section,
                "ifrs_tag": existing.get("ifrs_tag") or bp.ifrs_tag,
                "created": False,
            }
            continue
        if not create_missing:
            missing_keys.append(key)
            continue

        parent = _find_parent(chart, bp)
        parent_id: Optional[uuid.UUID] = uuid.UUID(str(parent["id"])) if parent else None
        if parent is None:
            p_code = await a_repo.next_available_code(organization_id, bp.parent_code)
            parent = await a_repo.create_account(
                organization_id=organization_id,
                code=p_code,
                name=bp.parent_name,
                account_type=bp.account_type,
                normal_balance=bp.normal_balance,
                is_control_account=True,
                description=f"IFRS section heading auto-provisioned for {bp.ifrs_tag}",
            )
            chart.append(parent)
            parent_id = uuid.UUID(str(parent["id"]))
            await _tag_account(organization_id, str(parent["id"]), bp.statement_section, f"HEADING_{bp.ifrs_tag}")
            created_accounts.append({
                "id": str(parent["id"]),
                "code": parent.get("code"),
                "name": parent.get("name"),
                "account_type": parent.get("account_type"),
                "is_heading": True,
            })

        leaf_code = await a_repo.next_available_code(organization_id, bp.code)
        leaf = await a_repo.create_account(
            organization_id=organization_id,
            code=leaf_code,
            name=bp.name,
            account_type=bp.account_type,
            normal_balance=bp.normal_balance,
            parent_account_id=parent_id,
            is_control_account=False,
            description=f"Auto-provisioned IFRS account ({bp.ifrs_tag})",
        )
        await _tag_account(organization_id, str(leaf["id"]), bp.statement_section, bp.ifrs_tag)
        leaf["statement_section"] = bp.statement_section
        leaf["ifrs_tag"] = bp.ifrs_tag
        chart.append(leaf)
        info = {
            "id": str(leaf["id"]),
            "code": leaf.get("code"),
            "name": leaf.get("name"),
            "account_type": leaf.get("account_type"),
            "statement_section": bp.statement_section,
            "ifrs_tag": bp.ifrs_tag,
            "created": True,
        }
        resolved[key] = info
        created_accounts.append({
            "id": info["id"],
            "code": info["code"],
            "name": info["name"],
            "account_type": info["account_type"],
            "is_heading": False,
        })

    return {
        "resolved": resolved,
        "created_accounts": created_accounts,
        "missing_keys": missing_keys,
    }
