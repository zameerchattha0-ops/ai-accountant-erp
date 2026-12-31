"""Unit tests for Tier-2 Multi-Warehouse, Stock Transfers, and POS FBR Fiscalization."""
from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from app.services import pos_service, warehouse_service


@pytest.mark.asyncio
async def test_warehouse_create_and_stock_transfer():
    org_id = uuid.uuid4()
    wh1_id = uuid.uuid4()
    wh2_id = uuid.uuid4()
    prod_id = uuid.uuid4()

    with patch("app.services.warehouse_service.fetch_one", new_callable=AsyncMock) as m_one, \
         patch("app.services.warehouse_service.insert_one", new_callable=AsyncMock) as m_ins, \
         patch("app.services.warehouse_service.update_one", new_callable=AsyncMock) as m_upd:
        stk1_id = str(uuid.uuid4())
        # Transfer lookup: src warehouse, dst warehouse, then stock rows (none -> insert)
        m_one.side_effect = [
            {"id": str(wh1_id), "code": "WH-1", "name": "Main"},
            {"id": str(wh2_id), "code": "WH-2", "name": "Gulberg"},
            {"id": stk1_id, "quantity_on_hand": 50},
            None,
        ]
        m_ins.side_effect = [
            {"id": "trf-1", "transfer_number": "TRF-261230-ABCDE", "status": "POSTED"},
            {"id": "trfl-1", "product_id": str(prod_id), "quantity": 10.0},
            {"id": "stk-2", "quantity_on_hand": 10.0},
        ]
        m_upd.return_value = {"id": stk1_id, "quantity_on_hand": 40.0}

        res = await warehouse_service.create_stock_transfer(
            org_id,
            from_warehouse_id=wh1_id,
            to_warehouse_id=wh2_id,
            lines=[{"product_id": str(prod_id), "quantity": 10}],
            notes="Restock branch",
        )
        assert res["status"] == "POSTED"
        assert len(res["lines"]) == 1
        assert m_upd.call_count == 1
        assert m_upd.call_args.kwargs["data"]["quantity_on_hand"] == 40.0


@pytest.mark.asyncio
async def test_pos_sale_generates_fbr_qr_and_deducts_warehouse():
    org_id = uuid.uuid4()
    wh_id = uuid.uuid4()
    prod_id = uuid.uuid4()
    entry_id = str(uuid.uuid4())

    with patch("app.services.pos_service.fetch_one", new_callable=AsyncMock) as m_one, \
         patch("app.services.llm_coa_reviewer.fetch_many", new_callable=AsyncMock) as m_many, \
         patch("app.services.llm_coa_reviewer.insert_one", new_callable=AsyncMock) as m_coa_ins, \
         patch("app.services.pos_service.insert_one", new_callable=AsyncMock) as m_ins, \
         patch("app.services.accounting_service.prepare_journal", new_callable=AsyncMock) as m_prep, \
         patch("app.services.accounting_service.validate_journal", new_callable=AsyncMock), \
         patch("app.services.accounting_service.post_journal", new_callable=AsyncMock), \
         patch("app.services.warehouse_service.adjust_warehouse_stock", new_callable=AsyncMock) as m_adj:
        m_one.side_effect = [
            None,  # existing sale idempotency
            {"id": str(wh_id), "is_default": True},  # default warehouse
            {"is_enabled": True, "fbr_pos_id": "192837"},  # einvoicing settings
        ]
        m_many.return_value = [
            {"id": "a-cash", "code": "1010", "name": "Bank", "account_type": "ASSET", "is_control_account": False, "parent_account_id": None},
            {"id": "a-rev", "code": "4120", "name": "Sales Revenue", "account_type": "REVENUE", "is_control_account": False, "parent_account_id": None},
            {"id": "a-tax", "code": "2110", "name": "Output - Sales Tax Payable", "account_type": "LIABILITY", "is_control_account": False, "parent_account_id": None},
        ]
        m_coa_ins.side_effect = lambda table, data: {"id": "created-coa", **data}
        m_prep.return_value = {"entry": {"id": entry_id}}
        m_ins.side_effect = lambda table, data: {"id": "sale-1", **data}

        res = await pos_service.record_pos_sale(
            org_id,
            payload={
                "external_receipt_id": "EXT-FBR-001",
                "payment_method": "CARD",
                "items": [
                    {"product_id": str(prod_id), "name": "Rice 5kg", "quantity": 2, "unit_price": 1000, "tax_amount": 360}
                ],
            },
        )
        assert res["already_recorded"] is False
        sale = res["sale"]
        assert sale["fbr_status"] == "FISCALIZED"
        assert sale["fbr_invoice_number"].startswith("FBR-192837-RCP-")
        assert "FBR|192837|" in sale["fbr_qr_payload"]
        m_adj.assert_awaited_once()
        assert m_adj.call_args.kwargs["delta_quantity"] == Decimal("-2.00")


@pytest.mark.asyncio
async def test_recurring_endpoints_call_service_with_keyword_args():
    from types import SimpleNamespace
    import app.main as main_mod

    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    tpl_id = uuid.uuid4()
    auth = SimpleNamespace(user_id=user_id, organization_id=org_id, role="OWNER", email="owner@test.com")

    with patch("app.services.recurring_service.create_template", new_callable=AsyncMock) as m_cr, \
         patch("app.services.recurring_service.generate_due", new_callable=AsyncMock) as m_gen, \
         patch("app.services.recurring_service.set_status", new_callable=AsyncMock) as m_st:
        m_cr.return_value = {"id": str(tpl_id), "name": "Monthly Rent", "status": "active"}
        m_gen.return_value = {"executed": [], "skipped": [], "failed": []}
        m_st.return_value = {"id": str(tpl_id), "status": "paused"}

        created = await main_mod.create_recurring_template_endpoint(
            payload={
                "name": "Monthly Rent",
                "frequency": "monthly",
                "start_date": "2026-12-30",
                "auto_post": True,
                "journal_template": {
                    "lines": [
                        {"account_code": "6100", "debit": 50000, "credit": 0},
                        {"account_code": "1000", "debit": 0, "credit": 50000},
                    ]
                },
            },
            auth=auth,
        )
        assert created["name"] == "Monthly Rent"
        assert m_cr.call_args.kwargs["next_due_date"] == "2026-12-30"

        due_res = await main_mod.run_due_recurring_endpoint(auth=auth)
        assert "executed" in due_res
        m_gen.assert_awaited_once_with(org_id)

        st_res = await main_mod.update_recurring_status_endpoint(
            template_id=str(tpl_id), payload={"status": "paused"}, auth=auth
        )
        assert st_res["status"] == "paused"
        assert m_st.call_args.kwargs["status"] == "paused"


@pytest.mark.asyncio
async def test_update_document_status_quotation_accepted():
    from app.tools import document_status_tools

    org_id = uuid.uuid4()
    qtn_id = uuid.uuid4()

    with patch("app.tools.document_status_tools.fetch_many", new_callable=AsyncMock) as m_many, \
         patch("app.tools.document_status_tools.fetch_one", new_callable=AsyncMock) as m_one, \
         patch("app.tools.document_status_tools.update_one", new_callable=AsyncMock) as m_upd:
        m_many.return_value = [
            {
                "id": str(qtn_id),
                "quotation_number": "QTN-000001",
                "status": "DRAFT",
                "total": 30000.0,
                "quotation_date": "2026-12-31",
            }
        ]
        m_one.return_value = None
        m_upd.return_value = {"id": str(qtn_id), "status": "ACCEPTED"}

        res = await document_status_tools.update_document_status(
            org_id,
            document_type="quotation",
            target_status="ACCEPTED",
            document_reference="QTN-000001",
        )
        assert res.success is True
        m_upd.assert_awaited_once()
        assert m_upd.call_args.kwargs["row_id"] == qtn_id
        assert m_upd.call_args.kwargs["organization_id"] == org_id
        assert m_upd.call_args.kwargs["data"]["status"] == "ACCEPTED"


@pytest.mark.asyncio
async def test_pos_segregates_cash_card_and_skips_parent_headers():
    org_id = uuid.uuid4()
    hdr_cash_id = str(uuid.uuid4())
    hdr_tax_id = str(uuid.uuid4())
    hdr_rev_id = str(uuid.uuid4())
    entry_id = str(uuid.uuid4())

    coa_rows = [
        {"id": hdr_cash_id, "code": "1000", "name": "Cash & Cash Equivalents", "account_type": "ASSET", "is_control_account": False, "parent_account_id": None},
        {"id": "leaf-bank", "code": "1010", "name": "Bank", "account_type": "ASSET", "is_control_account": False, "parent_account_id": hdr_cash_id},
        {"id": "leaf-cash", "code": "1020", "name": "Cash", "account_type": "ASSET", "is_control_account": False, "parent_account_id": hdr_cash_id},
        {"id": hdr_rev_id, "code": "4000", "name": "Operating Revenue", "account_type": "REVENUE", "is_control_account": False, "parent_account_id": None},
        {"id": "leaf-rev", "code": "4120", "name": "Sales Revenue", "account_type": "REVENUE", "is_control_account": False, "parent_account_id": hdr_rev_id},
        {"id": hdr_tax_id, "code": "2100", "name": "Tax Payables", "account_type": "LIABILITY", "is_control_account": False, "parent_account_id": None},
        {"id": "leaf-tax", "code": "2110", "name": "Output - Sales Tax Payable", "account_type": "LIABILITY", "is_control_account": False, "parent_account_id": hdr_tax_id},
    ]

    with patch("app.services.pos_service.fetch_one", new_callable=AsyncMock) as m_one, \
         patch("app.services.llm_coa_reviewer.fetch_many", new_callable=AsyncMock) as m_many, \
         patch("app.services.pos_service.insert_one", new_callable=AsyncMock) as m_ins, \
         patch("app.services.accounting_service.prepare_journal", new_callable=AsyncMock) as m_prep, \
         patch("app.services.accounting_service.validate_journal", new_callable=AsyncMock), \
         patch("app.services.accounting_service.post_journal", new_callable=AsyncMock):
        m_one.return_value = None
        m_many.return_value = coa_rows
        m_prep.return_value = {"entry": {"id": entry_id}}
        m_ins.side_effect = lambda table, data: {"id": "sale-1", **data}

        await pos_service.record_pos_sale(
            org_id,
            payload={
                "external_receipt_id": "EXT-CASH-1",
                "payment_method": "CASH",
                "items": [{"name": "Rice", "quantity": 1, "unit_price": 1000, "tax_amount": 180}],
            },
        )
        cash_lines = m_prep.call_args.kwargs["lines"]
        assert cash_lines[0]["account_id"] == "leaf-cash"
        assert cash_lines[1]["account_id"] == "leaf-rev"
        assert cash_lines[2]["account_id"] == "leaf-tax"

        await pos_service.record_pos_sale(
            org_id,
            payload={
                "external_receipt_id": "EXT-CARD-1",
                "payment_method": "CARD",
                "items": [{"name": "Rice", "quantity": 1, "unit_price": 1000, "tax_amount": 180}],
            },
        )
        card_lines = m_prep.call_args.kwargs["lines"]
        assert card_lines[0]["account_id"] == "leaf-bank"


@pytest.mark.asyncio
async def test_accounting_prepare_journal_rejects_parent_header_account():
    from app.services import accounting_service

    org_id = uuid.uuid4()
    hdr_id = str(uuid.uuid4())
    leaf_cash_id = str(uuid.uuid4())
    leaf_rev_id = str(uuid.uuid4())

    coa_rows = [
        {"id": hdr_id, "code": "1000", "name": "Cash & Cash Equivalents", "parent_account_id": None},
        {"id": leaf_cash_id, "code": "1020", "name": "Cash", "parent_account_id": hdr_id},
        {"id": leaf_rev_id, "code": "4120", "name": "Sales Revenue", "parent_account_id": None},
    ]

    with patch("app.database.fetch_many", new_callable=AsyncMock, return_value=coa_rows):
        with pytest.raises(ValueError, match="parent/header account.*1020 - Cash"):
            await accounting_service.prepare_journal(
                organization_id=org_id,
                transaction_date="2026-12-31",
                description="Bad header post",
                lines=[
                    {"account_id": hdr_id, "description": "Debit header", "debit": 100.0, "credit": 0.0},
                    {"account_id": leaf_rev_id, "description": "Credit rev", "debit": 0.0, "credit": 100.0},
                ],
            )


@pytest.mark.asyncio
async def test_pos_auto_creates_missing_leaf_output_sales_tax_account():
    org_id = uuid.uuid4()
    hdr_tax_id = str(uuid.uuid4())
    coa_id = str(uuid.uuid4())
    coa_rows = [
        {"id": hdr_tax_id, "code": "2100", "name": "Tax Payables", "account_type": "LIABILITY", "is_control_account": False, "parent_account_id": None, "chart_of_accounts_id": coa_id},
        {"id": "other-liab", "code": "2010", "name": "Accounts Payable", "account_type": "LIABILITY", "is_control_account": False, "parent_account_id": None, "chart_of_accounts_id": coa_id},
    ]

    with patch("app.services.pos_service.fetch_many", new_callable=AsyncMock, return_value=coa_rows), \
         patch("app.services.pos_service.insert_one", new_callable=AsyncMock) as m_ins:
        m_ins.side_effect = lambda table, data: {"id": "created-tax-leaf", **data}
        acct = await pos_service._pick_gl_account(
            org_id,
            preferred_codes=("2110",),
            account_type="LIABILITY",
            name_keywords=("output - sales tax", "sales tax payable"),
            default_create={"code": "2110", "name": "Output - Sales Tax Payable", "account_type": "LIABILITY", "normal_balance": "CREDIT", "parent_code": "2100"},
        )
        assert acct["id"] == "created-tax-leaf"
        assert acct["code"] == "2110"
        assert acct["name"] == "Output - Sales Tax Payable"
        assert acct["parent_account_id"] == hdr_tax_id


@pytest.mark.asyncio
async def test_llm_coa_reviewer_uses_llm_choice_and_creates_missing_leaf():
    from app.services import llm_coa_reviewer

    org_id = uuid.uuid4()
    hdr_tax_id = str(uuid.uuid4())
    coa_id = str(uuid.uuid4())
    coa_rows = [
        {"id": hdr_tax_id, "code": "2100", "name": "Tax Payables", "account_type": "LIABILITY", "is_control_account": False, "parent_account_id": None, "chart_of_accounts_id": coa_id},
        {"id": "leaf-bank", "code": "1010", "name": "Bank", "account_type": "ASSET", "is_control_account": False, "parent_account_id": None, "chart_of_accounts_id": coa_id},
        {"id": "leaf-cash", "code": "1020", "name": "Cash", "account_type": "ASSET", "is_control_account": False, "parent_account_id": None, "chart_of_accounts_id": coa_id},
    ]

    class _FakeLLM:
        async def generate_text_light(self, prompt: str) -> str:
            return '{"tender": "leaf-bank", "output_tax": "CREATE"}'

    with patch("app.services.llm_coa_reviewer.fetch_many", new_callable=AsyncMock, return_value=coa_rows), \
         patch("app.services.llm_coa_reviewer.insert_one", new_callable=AsyncMock) as m_ins, \
         patch("app.ai_orchestrator.get_client", return_value=_FakeLLM()):
        m_ins.side_effect = lambda table, data: {"id": "created-tax-leaf", **data}
        res = await llm_coa_reviewer.review_and_resolve_accounts(
            org_id,
            context="POS CARD sale with GST",
            roles=[
                {"role": "tender", "account_type": "ASSET", "description": "Card bank tender"},
                {
                    "role": "output_tax",
                    "account_type": "LIABILITY",
                    "description": "Output Sales Tax Payable",
                    "default_create": {"code": "2110", "name": "Output - Sales Tax Payable", "account_type": "LIABILITY", "normal_balance": "CREDIT", "parent_code": "2100"},
                },
            ],
        )
        assert res["tender"]["id"] == "leaf-bank"
        assert res["output_tax"]["id"] == "created-tax-leaf"
        assert res["output_tax"]["parent_account_id"] == hdr_tax_id


def test_stock_purchase_above_50k_asks_item_quantity_and_wht():
    from app.planner import _missing_fields

    missing = _missing_fields(
        "record_cash_purchase",
        {
            "supplier_name": "Al-Noor Agro Mills",
            "amount": 60000.0,
            "transaction_nature": "INVENTORY",
            "item_description": "stock",
            "payment_method": "BANK",
            "transaction_date": "2026-12-31",
        },
    )
    assert "item_description" in missing
    assert "quantity" in missing
    assert "wht_certificate" in missing


@pytest.mark.asyncio
async def test_record_cash_purchase_bank_and_wht_splits_credit():
    from app.tools import _record_cash_purchase

    org_id = uuid.uuid4()
    with patch("app.accounting_engine.ensure_inventory_account", new_callable=AsyncMock, return_value={"id": "acct-inv", "name": "Inventory"}), \
         patch("app.accounting_engine.ensure_bank_account", new_callable=AsyncMock, return_value={"gl_account_id": "acct-bank", "account_name": "Meezan Bank"}), \
         patch("app.services.llm_coa_reviewer.review_and_resolve_accounts", new_callable=AsyncMock, return_value={"wht_payable": {"id": "acct-wht", "name": "WHT Payable u/s 153"}}), \
         patch("app.services.accounting_service.prepare_journal", new_callable=AsyncMock) as m_prep, \
         patch("app.services.accounting_service.validate_journal", new_callable=AsyncMock), \
         patch("app.services.accounting_service.post_journal", new_callable=AsyncMock):
        m_prep.return_value = {"entry": {"id": str(uuid.uuid4())}}
        res = await _record_cash_purchase(
            org_id,
            amount=60000.0,
            transaction_nature="INVENTORY",
            payment_method="BANK",
            bank_name="Meezan Bank",
            wht_rate_percent=5.0,
            description="Bank purchase: Basmati Rice from Al-Noor Agro Mills",
        )
        assert res.success is True
        lines = m_prep.call_args.kwargs["lines"]
        assert len(lines) == 3
        assert lines[0]["account_id"] == "acct-inv" and lines[0]["debit"] == 60000.0
        assert lines[1]["account_id"] == "acct-bank" and lines[1]["credit"] == 57000.0
        assert lines[2]["account_id"] == "acct-wht" and lines[2]["credit"] == 3000.0
