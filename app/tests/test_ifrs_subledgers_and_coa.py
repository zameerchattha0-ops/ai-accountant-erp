"""Unit tests for migration 111 IFRS COA resolver & sub-ledger tools."""
from __future__ import annotations

import uuid

import pytest


ORG_ID = uuid.UUID("4f20f43c-bb3b-4747-abe1-02d9380884df")


class TestIfrsCoaResolver:
    @pytest.mark.asyncio
    async def test_ensure_ifrs_accounts_creates_heading_and_leaf_then_reuses(self, monkeypatch):
        from app.repositories import account_repository as a_repo
        from app.services import ifrs_coa_resolver as resolver

        store = []

        async def fake_chart(org_id, limit=500):
            return list(store)

        async def fake_next_code(org_id, base):
            return base

        async def fake_create_account(**kw):
            row = {"id": str(uuid.uuid4()), **kw}
            store.append(row)
            return row

        async def fake_tag(org_id, aid, section, tag):
            for r in store:
                if r["id"] == aid:
                    r["statement_section"] = section
                    r["ifrs_tag"] = tag

        monkeypatch.setattr(a_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(a_repo, "next_available_code", fake_next_code)
        monkeypatch.setattr(a_repo, "create_account", fake_create_account)
        monkeypatch.setattr(resolver, "_tag_account", fake_tag)

        first = await resolver.ensure_ifrs_accounts(
            ORG_ID, scenario_key="ias16_cost_vs_revaluation_model"
        )
        assert "revaluation_surplus" in first["resolved"]
        assert "revaluation_deficit" in first["resolved"]
        assert first["resolved"]["revaluation_surplus"]["statement_section"] == "OCI_EQUITY"
        assert first["resolved"]["revaluation_surplus"]["created"] is True
        assert any(a["is_heading"] and a["account_type"] == "EQUITY" for a in first["created_accounts"])

        second = await resolver.ensure_ifrs_accounts(
            ORG_ID, scenario_key="ias16_cost_vs_revaluation_model"
        )
        assert second["created_accounts"] == []
        assert second["resolved"]["revaluation_surplus"]["created"] is False


class TestRevalueAndImpairFixedAsset:
    @pytest.mark.asyncio
    async def test_revalue_up_then_impair_uses_oci_first(self, monkeypatch):
        from app.repositories import fixed_asset_repository as asset_repo
        from app.services import fixed_asset_service as fas
        from app.services import ifrs_coa_resolver as resolver
        from app.services import ifrs_subledger_service as svc

        asset_id = str(uuid.uuid4())
        asset = {
            "id": asset_id,
            "asset_code": "AST-000100",
            "name": "Office Building",
            "purchase_cost": 1_000_000.0,
            "accumulated_depreciation": 200_000.0,
            "revaluation_adjustment": 0.0,
            "revaluation_surplus_balance": 0.0,
            "accumulated_impairment": 0.0,
            "gl_asset_account_id": str(uuid.uuid4()),
        }
        posted = []
        txns = []

        async def fake_get_asset(org_id, *, asset_id):
            return dict(asset)

        async def fake_update_asset(aid, fields):
            asset.update(fields)
            return dict(asset)

        async def fake_record_txn(**kw):
            txns.append(kw)
            return kw

        async def fake_post_journal(**kw):
            posted.append(kw)
            return {"entry": {"id": str(uuid.uuid4()), "entry_number": f"JV-{len(posted):06d}"}}

        async def fake_ensure(org_id, *, account_keys=None, scenario_key=None, create_missing=True):
            return {
                "resolved": {
                    k: {"id": f"acc-{k}", "code": "9999", "name": k, "account_type": "EQUITY"}
                    for k in (account_keys or [])
                },
                "created_accounts": [],
            }

        monkeypatch.setattr(asset_repo, "get_asset", fake_get_asset)
        monkeypatch.setattr(asset_repo, "update_asset_by_id", fake_update_asset)
        monkeypatch.setattr(asset_repo, "record_asset_transaction", fake_record_txn)
        monkeypatch.setattr(fas, "_post_journal", fake_post_journal)
        monkeypatch.setattr(svc, "ensure_ifrs_accounts", fake_ensure)

        # Carrying = 800k -> revalue to 1,000k (+200k OCI surplus)
        r1 = await svc.revalue_fixed_asset(
            ORG_ID, asset_id=asset_id, new_fair_value=1_000_000.0, transaction_date="2026-12-23"
        )
        assert r1["revaluation_delta"] == 200_000.0
        assert r1["revaluation_surplus_balance"] == 200_000.0
        assert asset["measurement_model"] == "REVALUATION"
        assert txns[-1]["transaction_type"] == "REVALUATION"

        # Now carrying = 1,000k -> impair to 700k (loss=300k: 200k OCI first + 100k P&L)
        r2 = await svc.impair_fixed_asset(
            ORG_ID, asset_id=asset_id, recoverable_amount=700_000.0, transaction_date="2026-12-23"
        )
        assert r2["impairment_loss"] == 300_000.0
        assert r2["oci_used"] == 200_000.0
        assert r2["pnl_loss"] == 100_000.0
        assert asset["revaluation_surplus_balance"] == 0.0
        assert asset["accumulated_impairment"] == 300_000.0
        assert txns[-1]["transaction_type"] == "IMPAIRMENT"

    def test_five_new_tools_registered(self):
        from app.tools import list_tools

        tools = set(list_tools())
        assert {
            "ensure_ifrs_accounts",
            "revalue_fixed_asset",
            "impair_fixed_asset",
            "record_ifrs_subledger_entry",
            "record_financial_disclosure",
        }.issubset(tools)
        assert len(tools) >= 94
