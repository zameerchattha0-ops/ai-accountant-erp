"""Regression tests for 2026-12-06 stress-test bug fixes.

Covers:
1. Scrap sale classification -> OTHER_INCOME (REVENUE), no FIXED_ASSET / useful-life loop.
2. OWNER_DRAWING answer routing -> Owner Capital compound journal, no Expense purpose picker loop.
3. record_loan -> registered in FINANCIAL_WRITE_TOOLS, multi-slot parsing, deterministic builder.
4. PTCL utility description preservation & 12-month prepaid insurance classification.
5. Fixed Asset acquisition summary, lifecycle asset_name extraction (no useful-life re-ask),
   category-matched Accumulated Depreciation resolution, and disposal loss auto-provisioning.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest


ORG_ID = uuid.UUID("4f20f43c-bb3b-4747-abe1-02d9380884df")


class TestScrapSaleNotFixedAsset:
    def test_derive_nature_from_text_scrap_sale_is_other_income(self):
        from app.reasoning import derive_nature_from_text

        nature = derive_nature_from_text(
            "record_sale",
            "Sold metal scrap and damaged packaging waste for 15,000 cash today",
        )
        assert nature == "OTHER_INCOME"

    @pytest.mark.asyncio
    async def test_preflight_gap_for_scrap_sale_line_is_revenue_not_asset(self, monkeypatch):
        from app.account_resolution import preflight_account_gaps
        from app.models.schemas import ToolCall
        from app.repositories import account_repository as a_repo

        async def fake_search(org_id, *, query="", limit=25):
            return []

        monkeypatch.setattr(a_repo, "search_accounts", fake_search)

        tc = ToolCall(
            tool_name="create_compound_journal",
            arguments={
                "transaction_date": "2026-12-06",
                "lines": [
                    {"account": "Cash", "debit": 15000, "credit": 0},
                    {"account": "Scrap & Waste Sales", "debit": 0, "credit": 15000},
                ],
            },
        )
        gaps = await preflight_account_gaps(
            ORG_ID,
            tool_calls=[tc],
            entities={"item_description": "metal scrap and damaged packaging waste"},
            intent="create_compound_journal",
            message="Sold metal scrap and damaged packaging waste for 15,000 cash today",
            include_nature_probes=False,
        )
        scrap_gap = next((g for g in gaps if "Scrap" in g.name), None)
        assert scrap_gap is not None
        assert scrap_gap.account_type == "REVENUE"

    def test_clarification_answer_4900_other_income_not_an_asset_clears_fixed_asset(self):
        from app.planner import plan

        p = plan(
            "Sold metal scrap and damaged packaging waste for 15,000 cash today",
            clarification_history=[
                {
                    "question": (
                        "This entry needs the 'Scrap & Waste Sales' ledger, but there is no "
                        "'Scrap & Waste Sales' account in your chart of accounts. Should I create it "
                        "(REVENUE — IFRS: other income)? If a suitable account already exists, name it instead."
                    ),
                    "answer": "Use existing 4900 - Other Income since scrap sale is income, not an asset",
                    "field": "account_configuration",
                }
            ],
        )
        assert p.transaction_nature == "OTHER_INCOME"
        assert p.extracted_entities.get("account_name") == "Other Income"
        assert p.extracted_entities.get("account_code") == "4900"
        assert "useful_life_years" not in (p.missing_fields or [])
        assert "depreciation_method" not in (p.missing_fields or [])

    def test_build_compound_journal_for_other_income_with_line_items_credits_4900(self):
        from app.multi_item_disaggregator import build_compound_journal_from_entities

        out = build_compound_journal_from_entities({
            "transaction_nature": "OTHER_INCOME",
            "amount": 15000,
            "payment_method": "CASH",
            "transaction_date": "2026-12-06",
            "line_items": [{"description": "Metal scrap and damaged packaging waste", "amount": 15000}],
            "account_name": "an existing account",
        })
        lines = out.get("lines") or []
        assert len(lines) == 2
        assert lines[0]["account_code"] == "1000"
        assert lines[0]["debit"] == 15000.0
        assert lines[1]["account_code"] == "4900"
        assert lines[1]["account_name"] == "Other Income"
        assert lines[1]["credit"] == 15000.0


class TestOwnerDrawingRouting:
    def test_owner_drawing_answer_never_reverts_to_expense_picker(self):
        from app.planner import plan

        p = plan(
            "Owner withdrew 50,000 cash today for a personal family vacation",
            clarification_history=[
                {
                    "question": (
                        "You withdrew PKR 50,000 cash today for a personal family vacation — "
                        "should this be recorded as an owner's drawing against Owner Capital "
                        "(reducing your equity), not as a business expense?"
                    ),
                    "answer": "OWNER_DRAWING",
                    "field": "resolution",
                }
            ],
        )
        assert p.transaction_nature == "OWNER_DRAWING"
        assert p.intent == "create_compound_journal"
        assert "transaction_purpose" not in (p.missing_fields or [])
        assert "settlement_position" not in (p.missing_fields or [])

    def test_owner_drawing_turn1_prefill_does_not_keyerror_transaction_purpose(self):
        from app.planner import plan

        p = plan(
            "Owner withdrew 50,000 cash today for a personal family vacation",
            prefill_entities={
                "semantic_intent": "record_expense",
                "transaction_nature": "OWNER_DRAWING",
                "account_name": "Owner Capital",
                "account_type": "EQUITY",
            },
        )
        assert p.transaction_nature == "OWNER_DRAWING"
        assert "transaction_purpose" not in (p.missing_fields or [])

    def test_build_compound_journal_for_owner_drawing(self):
        from app.multi_item_disaggregator import build_compound_journal_from_entities

        out = build_compound_journal_from_entities({
            "transaction_nature": "OWNER_DRAWING",
            "amount": 50000,
            "payment_method": "CASH",
            "transaction_date": "2026-12-06",
            "description": "personal family vacation",
        })
        lines = out.get("lines") or []
        assert len(lines) == 2
        assert lines[0]["account_code"] == "3010"
        assert lines[0]["debit"] == 50000.0
        assert lines[1]["account_code"] == "1000"
        assert lines[1]["credit"] == 50000.0


class TestRecordLoanFixes:
    def test_record_loan_is_in_financial_write_tools(self):
        from app.agent_post_execution import plan_performs_no_financial_mutation
        from app.idempotency import FINANCIAL_MUTATION_TOOLS, FINANCIAL_WRITE_TOOLS
        from app.models.schemas import ToolCall

        assert {"record_loan", "record_loan_repayment", "record_loan_restructure"}.issubset(
            FINANCIAL_MUTATION_TOOLS
        )
        assert {"record_loan", "record_loan_repayment", "record_loan_restructure"}.issubset(
            FINANCIAL_WRITE_TOOLS
        )
        assert (
            plan_performs_no_financial_mutation(
                intent="record_loan",
                calls=[ToolCall(tool_name="record_loan", arguments={"principal": 500000})],
            )
            is False
        )

    def test_record_loan_multislot_and_loans_page_extraction(self):
        from app.agent import _loan_tool_call_from_entities
        from app.planner import plan

        p = plan(
            "Record a new borrowed loan. Narration: HBL Working Capital Loan. Lender: HBL Bank. "
            "Amount: 1000000, loan date 2026-12-06, first repayment 2027-01-06, tenure 24 months, "
            "frequency MONTHLY, interest 12% per year, method REDUCING.",
            prefill_entities={"semantic_intent": "record_loan"},
        )
        ents = p.extracted_entities
        assert ents.get("loan_direction") == "BORROWED"
        assert ents.get("first_payment_date") == "2027-01-06"
        assert ents.get("tenure_months") == 24
        assert ents.get("frequency") == "MONTHLY"
        assert ents.get("interest_rate") == 12.0
        assert ents.get("interest_method") == "REDUCING"

        tc = _loan_tool_call_from_entities(ents)
        assert tc is not None
        assert tc.tool_name == "record_loan"
        assert tc.arguments["principal"] == 1000000.0
        assert tc.arguments["first_payment_date"] == "2027-01-06"
        assert tc.arguments["tenure_months"] == 24

    def test_record_loan_multislot_comma_reply_merges_all_three(self):
        from app.planner import plan

        p = plan(
            "Borrowed 500,000 from Meezan Bank today at 14% annual reducing interest",
            prefill_entities={"semantic_intent": "record_loan"},
            clarification_history=[
                {
                    "question": "Please provide first repayment date, tenure in months, and frequency.",
                    "answer": "2027-01-06, 24, MONTHLY",
                    "field": "first_payment_date",
                }
            ],
        )
        assert p.extracted_entities.get("first_payment_date") == "2027-01-06"
        assert p.extracted_entities.get("tenure_months") == 24
        assert p.extracted_entities.get("frequency") == "MONTHLY"


class TestExpensePolish:
    def test_ptcl_preserves_specific_item_description(self):
        from app.planner import plan

        p = plan(
            "Paid 25,000 via bank transfer today to PTCL for monthly office internet bill",
            prefill_entities={
                "semantic_intent": "record_expense",
                "item_description": "monthly office internet bill",
                "supplier_name": "PTCL",
            },
        )
        assert p.intent == "record_expense"
        assert "Electricity / utilities" not in str(p.extracted_entities.get("description") or "")
        assert "internet" in str(p.extracted_entities.get("description") or "").lower()

    def test_twelve_month_insurance_defaults_to_prepaid_expense(self):
        from app.planner import plan

        p = plan(
            "Paid 120,000 via bank transfer today to Jubilee Insurance "
            "for a 12-month annual office insurance policy",
            prefill_entities={
                "semantic_intent": "record_expense",
                "item_description": "12-month annual office insurance policy",
                "supplier_name": "Jubilee Insurance",
            },
        )
        assert p.intent == "record_expense"
        assert p.transaction_nature == "PREPAID_EXPENSE"
        assert p.extracted_entities.get("settlement_position") == "ACCRUAL_PREPAID"

    @pytest.mark.asyncio
    async def test_prepaid_expense_named_account_classify_no_name_error(self, monkeypatch):
        from app.classifier import classify_transaction
        from app.repositories import account_repository as a_repo

        async def fake_search(org_id, *, query="", limit=15):
            return [
                {
                    "id": "c1000000-0000-0000-0000-000000001300",
                    "code": "1300",
                    "name": "Prepaid Expenses",
                    "account_type": "ASSET",
                    "normal_balance": "DEBIT",
                    "is_active": True,
                }
            ]

        monkeypatch.setattr(a_repo, "search_accounts", fake_search)
        cls = await classify_transaction(
            organization_id=ORG_ID,
            intent="record_expense",
            entities={
                "entity_name": "Jubilee Insurance",
                "account_name": "Prepaid Expenses",
                "transaction_nature": "PREPAID_EXPENSE",
                "item_description": "12-month annual office insurance policy",
                "amount": 120000.0,
            },
            message="Paid 120,000 via bank transfer today to Jubilee Insurance for a 12-month annual office insurance policy",
            resolve_account_hints=True,
        )
        assert cls is not None
        assert cls.account_hint_code == "1300"

    def test_llm_classification_rewrites_declarative_clarification_to_question(self, monkeypatch):
        from app import llm_classification as lc

        candidates = lc.CandidateSet(
            accounts=[
                {
                    "id": "b1000000-0000-0000-0000-000000006131",
                    "code": "6131",
                    "name": "Utilities Expense",
                    "account_type": "EXPENSE",
                    "normal_balance": "DEBIT",
                }
            ]
        )
        res = lc.validate(
            {
                "nature": "OPERATING_EXPENSE",
                "account_id": "b1000000-0000-0000-0000-000000006131",
                "fit": "EXACT",
                "confidence": "HIGH",
                "needs_clarification": True,
                "question": "Utilities Expense (account 6131) — the account suggested by the classification hint.",
            },
            candidates=candidates,
            entity="monthly office internet bill",
        )
        assert res is not None
        assert res.requires_clarification is True
        assert "?" in (res.clarification_reason or "")
        assert "6131" in (res.clarification_reason or "")


class TestFixedAssetFixes:
    def test_purchase_via_bank_transfer_never_matches_record_bank_transfer(self):
        from app.planner import plan

        p = plan(
            "Purchased a CNC Milling Machine for 500,000 via bank transfer today, "
            "5 year useful life, 50,000 residual value"
        )
        assert p.intent != "record_bank_transfer"
        assert p.intent in ("register_fixed_asset", "record_purchase", "record_cash_purchase")

    def test_verified_summary_overrides_stale_bank_transfer_outcome(self):
        from app.agent import _format_tool_verified_summary
        from app.models.schemas import ToolResult

        summary = _format_tool_verified_summary(
            [
                ToolResult(
                    tool_name="register_fixed_asset",
                    success=True,
                    data={
                        "asset": {
                            "asset_code": "AST-000018",
                            "name": "CNC Milling Machine",
                            "purchase_cost": 500000.0,
                            "useful_life_years": 5,
                            "depreciation_method": "STRAIGHT_LINE",
                        }
                    },
                )
            ],
            {"asset_name": "CNC Milling Machine", "purchase_cost": 500000.0},
        )
        assert summary is not None
        assert "Fixed Asset Registered & Capitalized" in summary
        assert "AST-000018" in summary
        assert "Bank-to-bank transfer" not in summary

    def test_lifecycle_intents_extract_asset_name_without_useful_life_reask(self):
        from app.planner import plan

        dep_plan = plan("Depreciate the CNC Milling Machine up to today")
        assert dep_plan.intent == "record_asset_depreciation"
        assert dep_plan.extracted_entities.get("asset_name") == "CNC Milling Machine"
        assert "useful_life_years" not in (dep_plan.missing_fields or [])

        disp_plan = plan("Sold the CNC Milling Machine for 380,000 cash today")
        assert disp_plan.intent == "dispose_fixed_asset"
        assert disp_plan.extracted_entities.get("asset_name") == "CNC Milling Machine"
        assert "useful_life_years" not in (disp_plan.missing_fields or [])

        imp_plan = plan("Record impairment loss of 40,000 on the CNC Milling Machine today due to physical damage")
        assert imp_plan.intent == "impair_fixed_asset"
        assert imp_plan.extracted_entities.get("asset_name") == "CNC Milling Machine"
        assert "useful_life_years" not in (imp_plan.missing_fields or [])

    @pytest.mark.asyncio
    async def test_machinery_depreciation_avoids_computer_equipment_contra(self, monkeypatch):
        from app.services import fixed_asset_service as fas

        chart = [
            {
                "id": "a1000000-0000-0000-0000-000000000001",
                "code": "1510",
                "name": "Property, Plant & Equipment",
                "account_type": "ASSET",
            },
            {
                "id": "a1000000-0000-0000-0000-000000000005",
                "code": "1510-005",
                "name": "Accumulated Depreciation - Computer Equipment",
                "account_type": "ASSET",
            },
        ]
        created = []

        async def fake_chart(org_id, *, account_type=None, limit=150, **kw):
            return list(chart)

        async def fake_next_code(org_id, req_code, **kw):
            return "1510-006"

        async def fake_create_account(**kw):
            row = {
                "id": "a1000000-0000-0000-0000-000000000006",
                "code": kw["code"],
                "name": kw["name"],
                "account_type": kw["account_type"],
                "normal_balance": kw["normal_balance"],
            }
            created.append(row)
            return row

        monkeypatch.setattr(fas.account_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(fas.account_repo, "next_available_code", fake_next_code)
        monkeypatch.setattr(fas.account_repo, "create_account", fake_create_account)

        acct = await fas._resolve_accumulated_depreciation_account(
            ORG_ID,
            asset_name="CNC Milling Machine",
            asset_account_name="Property, Plant & Equipment",
        )
        assert acct is not None
        assert acct["id"] != "a1000000-0000-0000-0000-000000000005"
        assert "Machinery" in acct["name"]
        assert len(created) == 1
        assert created[0]["account_type"] == "ASSET"
        assert created[0]["normal_balance"] == "DEBIT"

    @pytest.mark.asyncio
    async def test_dispose_asset_auto_provisions_loss_on_disposal_account(self, monkeypatch):
        from app.repositories import fixed_asset_repository as repo
        from app.repositories import organization_repository as org_repo
        from app.services import fixed_asset_service as fas

        asset_acct = {"id": "a0000000-0000-0000-0000-000000000001", "code": "1510", "name": "Property, Plant & Equipment", "account_type": "ASSET"}
        acc_dep_acct = {"id": "a0000000-0000-0000-0000-000000000002", "code": "1510-006", "name": "Accumulated Depreciation - Machinery & Equipment", "account_type": "ASSET"}
        cash_acct = {"id": "a0000000-0000-0000-0000-000000000003", "code": "1000", "name": "Cash on Hand", "account_type": "ASSET"}
        other_exp_parent = {"id": "a0000000-0000-0000-0000-000000000004", "code": "6000", "name": "Operating Expenses", "account_type": "EXPENSE"}
        chart = [asset_acct, acc_dep_acct, cash_acct, other_exp_parent]
        by_id = {a["id"]: a for a in chart}
        created_accounts = []

        async def fake_chart(org_id, *, account_type=None, limit=150, **kw):
            if account_type:
                return [a for a in chart if a["account_type"] == account_type]
            return list(chart)

        async def fake_get_account(org_id, *, account_id):
            return by_id.get(str(account_id))

        async def fake_next_code(org_id, req_code, **kw):
            return req_code

        async def fake_create_account(**kw):
            row = {
                "id": "a0000000-0000-0000-0000-000000000099",
                "code": kw["code"],
                "name": kw["name"],
                "account_type": kw["account_type"],
            }
            created_accounts.append(row)
            return row

        async def fake_get_asset(org_id, *, asset_id):
            return {
                "id": str(uuid.uuid4()),
                "name": "CNC Milling Machine",
                "purchase_cost": 500000.0,
                "accumulated_depreciation": 7500.0,
                "book_value": 492500.0,
                "status": "ACTIVE",
                "gl_asset_account_id": asset_acct["id"],
                "gl_accumulated_depreciation_account_id": acc_dep_acct["id"],
            }

        posted_journals = []

        async def fake_post_journal(*, organization_id, transaction_date, description, lines, source_type, source_id):
            posted_journals.append({"description": description, "lines": lines, "source_type": source_type})
            return {"entry": {"id": str(uuid.uuid4())}}

        async def noop(*args, **kw):
            return {"status": "SOLD"}

        monkeypatch.setattr(fas.account_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(fas.account_repo, "get_account", fake_get_account)
        monkeypatch.setattr(fas.account_repo, "next_available_code", fake_next_code)
        monkeypatch.setattr(fas.account_repo, "create_account", fake_create_account)
        async def fake_banks(org_id):
            return []

        monkeypatch.setattr(org_repo, "get_bank_accounts", fake_banks)
        monkeypatch.setattr(repo, "get_asset", fake_get_asset)
        monkeypatch.setattr(repo, "update_asset_by_id", noop)
        monkeypatch.setattr(repo, "record_asset_transaction", noop)
        monkeypatch.setattr(fas, "_post_journal", fake_post_journal)

        result = await fas.dispose_asset(
            ORG_ID,
            asset_id=str(uuid.uuid4()),
            disposal_amount=380000.0,
            transaction_date="2026-12-06",
            disposal_type="SALE",
        )
        assert result is not None
        loss_acct = next(
            (a for a in created_accounts if a["name"] == "Loss on Disposal of Assets"),
            None,
        )
        assert loss_acct is not None
        assert len(posted_journals) == 1
        loss_line = next(
            (ln for ln in posted_journals[0]["lines"] if ln["account_id"] == loss_acct["id"]),
            None,
        )
        assert loss_line is not None
        assert loss_line["debit"] == 112500.0


class TestAgentRecoveryAndDepreciationGuard:
    def test_same_day_depreciation_error_produces_user_question(self):
        from app.agent_post_execution import user_input_required_question
        from app.tools import ToolResult

        q = user_input_required_question([
            ToolResult(
                tool_name="record_asset_depreciation",
                success=False,
                error=(
                    "Nothing to depreciate for AST-000018 as of 2026-12-06 "
                    "(next period starts after 2026-12-06). Choose a later date, "
                    "or enter an explicit amount."
                ),
            )
        ])
        assert q is not None
        assert "later date" in q.lower() or "amount" in q.lower()

    def test_failed_ops_is_guarded_by_if_required_failures(self):
        import pathlib
        import re

        src = pathlib.Path(__file__).resolve().parents[1].joinpath("agent.py").read_text(encoding="utf-8")
        # Ensure failed_ops is bound before any use under `if required_failures:`
        m = re.search(
            r"if required_failures:\s*\n\s*failed_ops\s*=\s*\[tr\.tool_name for tr in required_failures\]",
            src,
        )
        assert m is not None
        # Ensure no unguarded `"failed_operations": failed_ops` outside `if required_failures:`
        block = src[m.start():m.start() + 3000]
        assert '"failed_operations": failed_ops' in block
        lines = block.splitlines()
        base_indent = len(lines[0]) - len(lines[0].lstrip())
        for line in lines[1:]:
            if '"failed_operations": failed_ops' in line:
                assert (len(line) - len(line.lstrip())) > base_indent
                break


class TestLiveQaPolish20261207:
    def test_depreciate_by_amount_extracted_alongside_asset_name(self):
        from app.planner import plan

        p = plan("Depreciate CNC Milling Machine by 2,500 today")
        assert p.intent == "record_asset_depreciation"
        assert p.extracted_entities.get("asset_name") == "CNC Milling Machine"
        assert p.extracted_entities.get("amount") == pytest.approx(2500.0)

    def test_sanitize_compound_journal_promotes_narration_to_description(self):
        from app.multi_item_disaggregator import (
            build_compound_journal_from_entities,
            sanitize_compound_journal_tool_args,
        )

        comp = build_compound_journal_from_entities({
            "transaction_nature": "OTHER_INCOME",
            "amount": 15000,
            "payment_method": "CASH",
            "transaction_date": "2026-12-07",
            "item_description": "metal scrap and damaged packaging waste",
        })
        sanitized = sanitize_compound_journal_tool_args(comp)
        assert sanitized.get("description")
        assert "metal scrap" in sanitized["description"].lower()

    def test_execution_failure_summary_includes_error_reason(self):
        from app.agent_post_execution import execution_failure_summary
        from app.models.schemas import ToolResult

        summary = execution_failure_summary(
            [ToolResult(tool_name="get_fixed_asset", success=True)],
            [
                ToolResult(
                    tool_name="record_asset_depreciation",
                    success=False,
                    error="Nothing to depreciate for AST-000018 as of 2026-12-07. Choose a later date.",
                )
            ],
            intent="record_asset_depreciation",
        )
        assert "Reason:" in summary
        assert "Nothing to depreciate for AST-000018" in summary

    @pytest.mark.asyncio
    async def test_next_available_code_preserves_zero_padding_and_contra_uses_hierarchical(self, monkeypatch):
        from app.repositories import account_repository as a_repo
        from app.services import fixed_asset_service as fas

        taken = {"1510-006"}

        async def fake_by_code(org_id, *, code):
            return {"code": code} if code in taken else None

        monkeypatch.setattr(a_repo, "get_account_by_code", fake_by_code)
        nxt = await a_repo.next_available_code(ORG_ID, "1510-006")
        assert nxt == "1510-007"

        parent_id = str(uuid.uuid4())
        created_codes = []

        async def fake_chart(org_id, account_type=None, limit=150):
            return [
                {"id": parent_id, "code": "1510", "name": "Property, Plant & Equipment", "account_type": "ASSET"},
                {"id": str(uuid.uuid4()), "code": "1510-006", "name": "Accumulated Depreciation - Machinery & Equipment", "account_type": "ASSET"},
            ]

        async def fake_hier(org_id, parent_code, width=3):
            return f"{parent_code}-007"

        async def fake_create(**kw):
            created_codes.append(kw["code"])
            return {"id": str(uuid.uuid4()), **kw}

        monkeypatch.setattr(a_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(a_repo, "next_hierarchical_child_code", fake_hier)
        monkeypatch.setattr(a_repo, "create_account", fake_create)
        res = await fas._resolve_accumulated_depreciation_account(
            ORG_ID,
            asset_name="Hydraulic Press",
            asset_account_name="Non-Current Assets",
        )
        assert res is not None and created_codes == ["1510-007"]

    def test_treatment_review_preserves_depreciation_amount_and_asset_name(self):
        from app.models.schemas import ToolCall
        from app.treatment_review import _extract_facts_and_plan

        facts, plan_calls = _extract_facts_and_plan(
            intent="record_asset_depreciation",
            classification=None,
            entities={"amount": 2500.0, "asset_name": "CNC Milling Machine", "transaction_date": "2026-12-07"},
            calls=[
                ToolCall(
                    tool_name="record_asset_depreciation",
                    arguments={"asset_name": "CNC Milling Machine", "depreciation_amount": 2500.0, "transaction_date": "2026-12-07"},
                )
            ],
        )
        assert facts.get("asset_name") == "CNC Milling Machine"
        assert plan_calls[0]["arguments"].get("asset_name") == "CNC Milling Machine"
        assert plan_calls[0]["arguments"].get("depreciation_amount") == pytest.approx(2500.0)

    def test_duplicate_depreciation_error_skips_recovery_and_preserves_reason(self):
        import pathlib

        src = pathlib.Path(__file__).resolve().parents[1].joinpath("agent.py").read_text(encoding="utf-8")
        assert "_is_non_recoverable_block" in src
        assert "_non_recoverable_business_block" in src
        assert "already been posted" in src
        assert "_layer1_prior_errors" in src
        assert "_prior_primary_err" in src

        from app.agent import _strip_contract_grounding
        from app.agent_post_execution import execution_failure_summary, user_input_required_question
        from app.models.schemas import ToolResult

        cleaned = _strip_contract_grounding(
            "Tool 'record_asset_depreciation' failed with error: Depreciation has already been posted for 2026-12-07..\n"
            "[ENDPOINT CONTRACT for 'record_asset_depreciation']:\n- Required arguments: []"
        )
        assert cleaned == "Depreciation has already been posted for 2026-12-07."
        assert "ENDPOINT CONTRACT" not in cleaned

        cleaned_recovery = _strip_contract_grounding(
            "Tool 'record_asset_depreciation' failed with error: Period is closed.."
            "COGNITIVE RECOVERY INSTRUCTION: Read the error and inspect your book state."
        )
        assert cleaned_recovery == "Period is closed."
        assert "COGNITIVE RECOVERY INSTRUCTION" not in cleaned_recovery

        summary = execution_failure_summary(
            [],
            [
                ToolResult(
                    tool_name="record_asset_depreciation",
                    success=False,
                    error=(
                        "Tool 'record_asset_depreciation' failed with error: "
                        "Depreciation has already been posted for 2026-12-07..\n"
                        "[ENDPOINT CONTRACT for 'record_asset_depreciation']:\n- Required arguments: []"
                    ),
                )
            ],
            intent="record_asset_depreciation",
        )
        assert "ENDPOINT CONTRACT" not in summary
        assert "COGNITIVE RECOVERY" not in summary
        assert "Depreciation has already been posted for 2026-12-07" in summary

        clar = user_input_required_question(
            [
                ToolResult(
                    tool_name="record_asset_depreciation",
                    success=False,
                    error=(
                        "Tool 'record_asset_depreciation' failed with error: "
                        "Depreciation amount must be supplied by the user."
                        "COGNITIVE RECOVERY INSTRUCTION: Retry with contract args."
                    ),
                )
            ]
        )
        assert clar is not None
        assert "COGNITIVE RECOVERY" not in clar
        assert "Tool 'record_asset_depreciation'" not in clar

    def test_confirmation_summary_no_duplicate_record_verb(self):
        from types import SimpleNamespace
        from app.agent import _confirmation_summary

        plan = SimpleNamespace(
            intent="record_asset_depreciation",
            extracted_entities={"amount": 2500},
            entity_name=None,
            potential_tools=[],
        )
        msg = _confirmation_summary(plan)
        assert msg == "Pending confirmation — record asset depreciation; amount 2,500 PKR."
        assert "record record" not in msg.lower()

        plan2 = SimpleNamespace(
            intent="asset_purchase",
            extracted_entities={"amount": 10000},
            entity_name=None,
            potential_tools=[],
        )
        assert _confirmation_summary(plan2) == "Pending confirmation — record asset purchase; amount 10,000 PKR."

    @pytest.mark.asyncio
    async def test_execution_step_caches_order_per_session(self, monkeypatch):
        from app import database as db

        sid = uuid.uuid4()
        fetch_calls = []
        insert_orders = []

        async def fake_fetch_many(table, **kwargs):
            fetch_calls.append(table)
            return [{"step_order": 3}]

        async def fake_insert_one(table, data):
            insert_orders.append(data["step_order"])
            return {"id": str(uuid.uuid4()), "step_order": data["step_order"]}

        monkeypatch.setattr(db, "fetch_many", fake_fetch_many)
        monkeypatch.setattr(db, "insert_one", fake_insert_one)

        await db.create_execution_step(session_id=sid, step_type="PLANNING", step_data={"a": 1})
        await db.create_execution_step(session_id=sid, step_type="ROUTING", step_data={"b": 2})
        await db.create_execution_step(session_id=sid, step_type="EXECUTION", step_data={"c": 3})

        assert len(fetch_calls) == 1
        assert insert_orders == [4, 5, 6]

    @pytest.mark.asyncio
    async def test_permissions_and_period_rpc_negative_cache(self, monkeypatch):
        from app import permissions as perms
        from app import validator as val
        from app import database as db

        perms._permissions_cache = None
        perms._permissions_cache_at = 0.0
        perm_calls = []

        class FakePgrst106(Exception):
            code = "PGRST106"

        async def fake_fetch(*args, **kwargs):
            perm_calls.append(1)
            raise FakePgrst106("Invalid schema: ai")

        monkeypatch.setattr(perms, "fetch_many", fake_fetch)
        assert await perms._load_permissions() == []
        assert await perms._load_permissions() == []
        assert len(perm_calls) == 1

        val._PERIOD_RPC_MISSING = False
        rpc_calls = []

        class FakePgrst202(Exception):
            code = "PGRST202"

        async def fake_rpc(*args, **kwargs):
            rpc_calls.append(1)
            raise FakePgrst202("Could not find the function public.get_period_for_date")

        monkeypatch.setattr(db, "call_rpc", fake_rpc)
        assert await val._check_period_open(uuid.uuid4(), "2026-12-19") is None
        assert await val._check_period_open(uuid.uuid4(), "2026-12-19") is None
        assert len(rpc_calls) == 1

    def test_migration_108_syncs_depreciation_reversal(self):
        import pathlib

        sql = pathlib.Path(__file__).resolve().parents[2].joinpath(
            "database", "migrations", "108_reverse_journal_sync_depreciation.sql"
        ).read_text(encoding="utf-8")
        assert "CREATE OR REPLACE FUNCTION public.reverse_journal_entry" in sql
        assert "from public.asset_depreciation_schedules" in sql
        assert "delete from public.asset_depreciation_schedules" in sql
        assert "accumulated_depreciation = greatest(" in sql
        assert "insert into public.asset_transactions" in sql

    @pytest.mark.asyncio
    async def test_confirm_fast_path_skips_redundant_llm_calls_and_pins_icn1(self):
        import json
        import pathlib
        from app.models.schemas import ToolCall
        from app.treatment_review import review_plan_treatment

        class _BoomClient:
            async def generate_text_light(self, *args, **kwargs):
                raise AssertionError("LLM must not be called when skip_llm=True")

        rev = await review_plan_treatment(
            organization_id=uuid.uuid4(),
            intent="record_asset_depreciation",
            classification=None,
            entities={"amount": 2500.0, "asset_name": "CNC Milling Machine"},
            calls=[
                ToolCall(
                    tool_name="record_asset_depreciation",
                    arguments={"asset_name": "CNC Milling Machine", "depreciation_amount": 2500.0},
                )
            ],
            client=_BoomClient(),
            skip_llm=True,
        )
        assert rev.ok is True
        assert rev.blocked is False
        assert rev.audit.get("llm") in ("skipped_approved_plan", "skipped_disabled")

        agent_src = pathlib.Path(__file__).resolve().parents[1].joinpath("agent.py").read_text(encoding="utf-8")
        assert "if not clarification_history and approved_tool_calls is None:" in agent_src
        assert "approved_plan_fast_path" in agent_src
        assert "if approved_tool_calls is None and getattr(settings, \"llm_contextual_nature_enabled\", False):" in agent_src
        assert "skip_llm=approved_tool_calls is not None" in agent_src
        assert "await _resolve_open_document_reference(organization_id, _ai_prefill)" in agent_src
        assert "if approved_tool_calls is None:\n            await _resolve_open_document_reference(organization_id, _ai_prefill)" in agent_src
        assert "if approved_tool_calls is None:\n            await _resolve_open_document_reference(organization_id, execution_plan.extracted_entities)" in agent_src
        assert '"record_asset_depreciation", "dispose_fixed_asset", "revalue_fixed_asset"' in agent_src
        assert 'if approved_tool_calls is None and getattr(_settings, "multi_item_disaggregator_enabled", True):' in agent_src
        assert 'if approved_tool_calls is None and getattr(settings, "multi_item_disaggregator_enabled", True):' in agent_src

        vercel_cfg = json.loads(
            pathlib.Path(__file__).resolve().parents[2].joinpath("vercel.json").read_text(encoding="utf-8")
        )
        assert vercel_cfg.get("regions") == ["icn1"]

    @pytest.mark.asyncio
    async def test_period_check_uses_scalar_uuid_and_disaggregator_skips_lifecycle(self, monkeypatch):
        from app import database as db
        from app import validator as val
        from app.multi_item_disaggregator import disaggregate_conversational_items

        seen_params = {}
        period_id = str(uuid.uuid4())
        val._PERIOD_RPC_MISSING = False

        async def fake_rpc(name, params=None):
            seen_params["name"] = name
            seen_params["params"] = params
            return period_id

        async def fake_fetch_one(table, filters=None, select="*"):
            assert table == "accounting_periods"
            assert filters["id"] == period_id
            return {"status": "OPEN"}

        monkeypatch.setattr(db, "call_rpc", fake_rpc)
        monkeypatch.setattr(db, "fetch_one", fake_fetch_one)
        assert await val._check_period_open(uuid.uuid4(), "2026-12-20") is True
        assert seen_params["name"] == "get_period_for_date"
        assert "p_org" in seen_params["params"] and "p_date" in seen_params["params"]

        class _BoomClient:
            async def generate_text_light(self, *args, **kwargs):
                raise AssertionError("LLM must not be called for single-item depreciation")

        res = await disaggregate_conversational_items(
            "Depreciate CNC Milling Machine by 2,500 on 2026-12-07",
            entities={"amount": 2500.0},
            client=_BoomClient(),
        )
        assert res.is_composite is False
        assert res.line_items == []

        assert {
            "ai_execution_results",
            "ai_org_preferences",
            "ai_permissions",
            "ai_validation_rules",
        }.issubset(db._PUBLIC_AI_VIEWS)

    def test_pl_structure_keeps_direct_group_postings(self):
        from app.pl_structure import build_statement, classify_rows

        rows = [
            {"account_code": "4000-001", "account_name": "Product Sales", "account_type": "REVENUE", "net_amount": -100000, "parent_account_name": "Sales", "is_group": False},
            {"account_code": "6000", "account_name": "General Operating Expense", "account_type": "EXPENSE", "net_amount": 1023851, "is_group": True},
            {"account_code": "6910", "account_name": "Loss on Disposal of Assets", "account_type": "EXPENSE", "net_amount": 39500, "parent_account_name": "General Operating Expense", "is_group": False},
        ]
        stmt = build_statement(classify_rows(rows))
        assert stmt["operating_expenses"]["total"] == pytest.approx(1063351.0)
        assert stmt["net_profit"] == pytest.approx(-963351.0)

    def test_casual_owner_qa_fixes_20261220(self):
        import pathlib
        from app.agent import _ambiguous_asset_spend_question, _preference_memory_hint
        from app.planner import run_planner

        # 1. Ambiguous "Spent 85,000 on the generator" asks repair vs overhaul vs new asset
        q = _ambiguous_asset_spend_question(
            "Spent 85,000 on the generator",
            entities={"amount": 85000.0},
            prior_qa=[],
        )
        assert q is not None
        assert "generator" in q.lower()
        assert "repair" in q.lower() and "overhaul" in q.lower()
        assert _ambiguous_asset_spend_question(
            "Bought a new generator for 85,000",
            entities={"amount": 85000.0},
            prior_qa=[],
        ) is None
        assert _ambiguous_asset_spend_question(
            "Spent 85,000 on the generator",
            entities={"amount": 85000.0},
            prior_qa=[{"question": "x", "answer": "It was a repair"}],
        ) is None

        # 2. "paid from bank" never becomes supplier_name: "bank"
        plan = run_planner(
            "Spent 85,000 on the generator repair, paid from bank",
            prefill_entities={"supplier_name": "bank", "amount": 85000.0},
        )
        assert plan.extracted_entities.get("supplier_name") is None

        # 3. Stale CASH hint suppressed for high-value >= 25,000 PKR transactions
        prefs = {"payment_method": "CASH"}
        pay_q = ["Was it paid via cash, bank transfer, or on credit?"]
        assert _preference_memory_hint(prefs, pay_q, amount=185000.0) == ""
        assert _preference_memory_hint(prefs, pay_q, amount=5000.0) == "previously: CASH - reply SAME to reuse"

        # 4. Repair account-hint guard and personal-use OWNER_DRAWING intent normalization
        agent_src = pathlib.Path(__file__).resolve().parents[1].joinpath("agent.py").read_text(encoding="utf-8")
        assert "_hint_is_wrong_for_repair" in agent_src
        assert '"personal use"' in agent_src
        assert '_model_intent = "create_compound_journal"' in agent_src
        assert '_ents_pol["capitalization_decision"] = "EXPENSE"' in agent_src

        # 5. Explicit routine repair ("just a repair") does not re-ask capitalization_decision
        repair_plan = run_planner(
            "Spent 85,000 on the generator\n[User direction update]: It was just a repair, paid from bank",
            clarification_history=[{"question": "What kind of spend was it?", "answer": "It was just a repair, paid from bank"}],
            prefill_entities={"amount": 85000.0, "transaction_purpose": "REPAIRS_MAINTENANCE"},
        )
        assert "capitalization_decision" not in repair_plan.missing_fields
        assert repair_plan.extracted_entities.get("capitalization_decision") == "EXPENSE"

        # 6. OWNER_DRAWING normalizes record_expense -> create_compound_journal in planner
        #    and requires both transaction_date and confirmation (never silently auto-posts).
        drawing_plan = run_planner(
            "Took 50,000 out of the company\n[User direction update]: Personal use, took cash",
            clarification_history=[{"question": "Is this a withdrawal or loan?", "answer": "Personal use, took cash"}],
            prefill_entities={"amount": 50000.0, "payment_method": "CASH", "transaction_nature": "OWNER_DRAWING"},
        )
        assert drawing_plan.intent == "create_compound_journal"
        assert "transaction_date" in drawing_plan.missing_fields
        assert drawing_plan.requires_confirmation is True

        # 7. Single OWNER_DRAWING summary uses accurate wording instead of "Multi-Entity Split".
        from app.agent_compound import format_compound_journal_summary
        summary = format_compound_journal_summary(
            tool_result_data={"entry_number": "JV-999999", "total_debit": 50000.0},
            entities={
                "transaction_nature": "OWNER_DRAWING",
                "amount": 50000.0,
                "item_description": "Owner drawings - personal use cash withdrawal",
                "line_items": [{"description": "Owner drawings", "unit_price": 50000.0}],
            },
            capitalized_assets=[],
            useful_life_years=3,
            depreciation_method="STRAIGHT_LINE",
        )
        assert "Owner's Drawing Posted" in summary
        assert "Multi-Entity Split" not in summary
        assert "Segregated Items" not in summary

        # 8. Living draft preview for OWNER_DRAWING shows 3010 Owner Capital (not
        #    "General Ledger Debits") and accurate compliance notes at PKR 50,000.
        from app.living_draft import build_living_draft
        draw_draft = build_living_draft(
            intent="create_compound_journal",
            entities={
                "transaction_nature": "OWNER_DRAWING",
                "amount": 50000.0,
                "payment_method": "CASH",
                "transaction_date": "2026-12-20",
                "item_description": "Owner drawings - personal use cash withdrawal",
            },
            missing_fields=[],
        )
        assert draw_draft.document_type == "Cash Withdrawal Voucher (Owner's Drawing)"
        assert draw_draft.voucher_preview[0].account_code == "3010"
        assert draw_draft.voucher_preview[0].account_name == "3010 - Owner Capital"
        assert draw_draft.voucher_preview[0].debit == 50000.0
        assert draw_draft.voucher_preview[1].account_code == "1000"
        assert draw_draft.voucher_preview[1].credit == 50000.0
        notes_joined = " ".join(draw_draft.compliance_notes)
        assert "Equity Withdrawal" in notes_joined
        assert "under PKR 50,000" not in notes_joined
        draw_draft.attach_interactive_artifact()
        draw_ctrl_ids = [c["control_id"] for c in (draw_draft.interactive_artifact or {}).get("controls", [])]
        assert "wht_toggle" not in draw_ctrl_ids

        # 9. Regular cash expense at exact PKR 50,000 says "at statutory limit", not "under PKR 50,000".
        exact_50k_exp = build_living_draft(
            intent="record_expense",
            entities={"amount": 50000.0, "payment_method": "CASH", "item_description": "Office supplies"},
            missing_fields=[],
        )
        exact_notes = " ".join(exact_50k_exp.compliance_notes)
        assert "at statutory limit (up to PKR 50,000)" in exact_notes
        assert "under PKR 50,000" not in exact_notes
        exact_50k_exp.attach_interactive_artifact()
        exp_ctrl_ids = [c["control_id"] for c in (exact_50k_exp.interactive_artifact or {}).get("controls", [])]
        assert "wht_toggle" in exp_ctrl_ids

        under_50k_exp = build_living_draft(
            intent="record_expense",
            entities={"amount": 49999.0, "payment_method": "CASH", "item_description": "Office supplies"},
            missing_fields=[],
        )
        assert "under PKR 50,000" in " ".join(under_50k_exp.compliance_notes)

        fa_150k = build_living_draft(
            intent="register_fixed_asset",
            entities={"transaction_nature": "FIXED_ASSET", "amount": 150000.0, "payment_method": "CASH", "item_description": "Laptop"},
            missing_fields=[],
        )
        assert "up to PKR 250,000" in " ".join(fa_150k.compliance_notes)

        # 10. _confirmation_summary uses human-friendly document_type when provided
        from app.agent import _confirmation_summary
        plan_obj = SimpleNamespace(
            intent="create_compound_journal",
            extracted_entities={"amount": 50000.0},
            entity_name=None,
            potential_tools=["create_compound_journal"],
        )
        assert _confirmation_summary(plan_obj, document_type="Cash Withdrawal Voucher (Owner's Drawing)") == (
            "Pending confirmation — Cash Withdrawal Voucher (Owner's Drawing); amount 50,000 PKR."
        )

    @pytest.mark.asyncio
    async def test_router_clarify_emits_tappable_options(self, monkeypatch):
        from app import config
        from app.analytics_agent import route_message

        monkeypatch.setattr(
            config,
            "get_settings",
            lambda: SimpleNamespace(llm_router_enabled=True, llm_router_timeout=5.0),
        )

        class _FakeClient:
            async def generate_text_light(self, prompt: str):
                return (
                    '{"route":"clarify","reason":"ambiguous withdrawal",'
                    '"question":"Is this 50,000 an owner drawing, transfer, or expense?",'
                    '"options":["Owner personal drawing","Bank transfer","Expense or bill payment"]}'
                )

        route, audit = await route_message(
            question="Took 50,000 out of the company",
            client=_FakeClient(),
        )
        assert route == "clarify"
        assert audit["options"] == [
            "Owner personal drawing",
            "Bank transfer",
            "Expense or bill payment",
        ]

    def test_single_hop_defers_owner_drawing_for_confirmation(self):
        import pathlib

        agent_src = pathlib.Path(__file__).resolve().parents[1].joinpath("agent.py").read_text(encoding="utf-8")
        assert 'in ("OWNER_DRAWING", "EQUITY_DRAWING")' in agent_src
        assert "agent.single_hop_deferred_for_confirmation" in agent_src
        assert '_raw_sh_nat = str(merged_entities.get("transaction_nature") or "").upper()' in agent_src

    def test_wht_negation_safe_parser_and_llm_category_mapping(self):
        from app.services.tax_service import parse_wht_answer_fallback, resolve_section_153_rate

        # Negation MUST NEVER flip to EXEMPT
        r1 = parse_wht_answer_fallback("NO EXEMPTION CERTIFICATE", supplier_name="Kissan Traders")
        assert r1["wht_status"] == "DEDUCT"
        assert r1["wht_exempt"] is False
        assert r1["wht_rate_percent"] == 5.5

        r2 = parse_wht_answer_fallback("NO CERTIFICATE PROVIDED", supplier_name="Kissan Traders")
        assert r2["wht_status"] == "DEDUCT"
        assert r2["wht_exempt"] is False

        r3 = parse_wht_answer_fallback("BANK, TODAY & NO EXEMPTION CERTIFICATE", supplier_name="Kissan Traders")
        assert r3["wht_status"] == "DEDUCT"
        assert r3["wht_exempt"] is False

        # Positive exemption & explicit 0% still resolve to EXEMPT
        r4 = parse_wht_answer_fallback("YES, PROVIDED TAX EXEMPTION CERTIFICATE")
        assert r4["wht_status"] == "EXEMPT"
        assert r4["wht_exempt"] is True
        assert r4["wht_rate_percent"] == 0.0

        r5 = parse_wht_answer_fallback("0% RATE")
        assert r5["wht_status"] == "EXEMPT"
        assert r5["wht_exempt"] is True
        assert r5["wht_rate_percent"] == 0.0

        # Structured LLM category/payee maps deterministically without keywords
        assert resolve_section_153_rate(payment_category="GOODS", payee_type="INDIVIDUAL_AOP") == (5.5, "GOODS_INDIVIDUAL")
        assert resolve_section_153_rate(payment_category="GOODS", payee_type="COMPANY") == (5.0, "GOODS_CORP")
        assert resolve_section_153_rate(payment_category="IT_SERVICES", payee_type="COMPANY") == (4.0, "IT_SERVICES")

    @pytest.mark.asyncio
    async def test_wht_4_tier_resolution_db_then_schedule(self, monkeypatch):
        from app import database
        from app.services.tax_service import resolve_wht_rate_with_db_and_schedule

        async def fake_fetch_many_empty(table, filters=None, limit=50):
            return [
                {"name": "WHT on Services 8%", "rate_percent": 8.0, "is_active": True},
                {"name": "WHT on Imports 6%", "rate_percent": 6.0, "is_active": True},
            ]

        monkeypatch.setattr(database, "fetch_many", fake_fetch_many_empty)
        res = await resolve_wht_rate_with_db_and_schedule(
            ORG_ID,
            payment_category="GOODS",
            payee_type="INDIVIDUAL_AOP",
            supplier_name="Kissan Traders",
        )
        assert res["source"] == "section_153_schedule"
        assert res["rate_percent"] == 5.5
        assert res["needs_research"] is False

        async def fake_fetch_many_goods(table, filters=None, limit=50):
            return [{"name": "WHT on Goods 4.5%", "rate_percent": 4.5, "is_active": True}]

        monkeypatch.setattr(database, "fetch_many", fake_fetch_many_goods)
        res_db = await resolve_wht_rate_with_db_and_schedule(
            ORG_ID,
            payment_category="GOODS",
            payee_type="INDIVIDUAL_AOP",
            supplier_name="Kissan Traders",
        )
        assert res_db["source"] == "saved_tax_rates"
        assert res_db["rate_percent"] == 4.5

    def test_planner_preserves_wht_deduct_and_strips_stale_fixed_asset_on_payment(self):
        from app.planner import plan as run_planner

        p = run_planner(
            "Gave Kissan Traders 70,000\n[User direction update]: BANK, TODAY & NO EXEMPTION CERTIFICATE",
            clarification_history=[
                {
                    "question": "Has Kissan Traders provided a Section 153 exemption certificate?",
                    "answer": "BANK, TODAY & NO EXEMPTION CERTIFICATE",
                    "field": "wht_certificate",
                }
            ],
            prefill_entities={
                "semantic_intent": "record_payment",
                "amount": 70000.0,
                "supplier_name": "Kissan Traders",
                "payment_method": "BANK_TRANSFER",
                "transaction_date": "2026-12-20",
                "transaction_nature": "FIXED_ASSET",
                "useful_life_years": 5,
                "depreciation_method": "STRAIGHT_LINE",
                "salvage_value": 0.0,
            },
        )
        assert "wht_certificate" not in p.missing_fields
        assert p.extracted_entities.get("wht_status") == "DEDUCT"
        assert p.extracted_entities.get("wht_exempt") is False
        assert p.extracted_entities.get("wht_rate_percent") == 5.5
        assert "useful_life_years" not in p.extracted_entities
        assert "depreciation_method" not in p.extracted_entities
        assert "salvage_value" not in p.extracted_entities
        assert p.extracted_entities.get("transaction_nature") != "FIXED_ASSET"

    @pytest.mark.asyncio
    async def test_cumulative_synthesis_uses_llm_wht_and_category_fields(self):
        import json as _json
        from app.conversational_manager import synthesize_cumulative_dialogue_intent

        class _FakeLlm:
            async def generate_text_light(self, prompt: str):
                return _json.dumps({
                    "next_action": "PROCEED",
                    "resolved_intent": "record_payment",
                    "diversion_reason": None,
                    "updated_entities": {
                        "payment_method": "BANK_TRANSFER",
                        "transaction_date": "2026-12-20",
                        "wht_status": "DEDUCT",
                        "wht_exempt": False,
                        "payment_category": "GOODS",
                        "payee_type": "INDIVIDUAL_AOP",
                    },
                    "reasoning": "User answered all questions with no exemption certificate.",
                })

        out = await synthesize_cumulative_dialogue_intent(
            user_request="Gave Kissan Traders 70,000",
            history=[],
            current_entities={"amount": 70000.0, "supplier_name": "Kissan Traders"},
            latest_question="Payment method, date, and WHT certificate?",
            user_reply="BANK, TODAY & NO EXEMPTION CERTIFICATE",
            missing_fields=["payment_type", "transaction_date", "wht_certificate"],
            client=_FakeLlm(),
        )
        assert out["next_action"] == "PROCEED"
        ents = out["entities"]
        assert ents["wht_status"] == "DEDUCT"
        assert ents["wht_exempt"] is False
        assert ents["wht_rate_percent"] == 5.5
        assert ents["wht_category"] == "GOODS_INDIVIDUAL"

    def test_supplier_payment_living_draft_ap_wht_split_and_progression_label(self):
        from app.living_draft import build_living_draft
        from app.conversational_manager import build_intent_progression

        ents = {
            "supplier_name": "Kissan Traders",
            "amount": 70000.0,
            "payment_method": "BANK_TRANSFER",
            "transaction_date": "2026-12-21",
            "wht_status": "DEDUCT",
            "wht_exempt": False,
            "wht_rate_percent": 5.5,
        }
        ld = build_living_draft(
            intent="record_payment",
            entities=ents,
            missing_fields=[],
            session_phase="AWAITING_CONFIRMATION",
        )
        assert ld.document_type == "Supplier Payment Voucher"
        assert ld.voucher_preview[0].account_code == "2010"
        assert "Kissan Traders" in ld.voucher_preview[0].account_name
        assert ld.voucher_preview[0].debit == 70000.0
        assert ld.voucher_preview[1].account_code == "2120"
        assert ld.voucher_preview[1].credit == 3850.0
        assert ld.voucher_preview[2].account_code == "1010"
        assert ld.voucher_preview[2].credit == 66150.0

        ld.attach_interactive_artifact()
        wht_ctrl = next(c for c in ld.interactive_artifact["controls"] if c["control_id"] == "wht_toggle")
        assert wht_ctrl["toggle"]["is_enabled"] is True
        assert wht_ctrl["toggle"]["rate_percent"] == 5.5
        assert wht_ctrl["toggle"]["wht_deduction_amount"] == 3850.0
        assert wht_ctrl["toggle"]["net_payable_amount"] == 66150.0

        prog = build_intent_progression(
            intent="record_payment",
            entities={**ents, "transaction_nature": "OPERATING_EXPENSE"},
            missing_fields=[],
            status="reviewing",
        )
        cls_fact = next(f for f in prog["verified_facts"] if f["label"] == "Classification")
        assert "Supplier Payment" in cls_fact["value"]
        assert "Operating Expense" not in cls_fact["value"]

    @pytest.mark.asyncio
    async def test_maybe_missing_bank_account_clarification_when_empty(self, monkeypatch):
        from app import agent as agent_mod
        from app.repositories import bank_repository

        async def fake_banks(org_id, is_active=True, limit=10):
            return []

        async def fake_create_clar(**kwargs):
            return {"question": kwargs["question"]}

        async def fake_update_status(*args, **kwargs):
            return None

        async def fake_log_step(*args, **kwargs):
            return None

        monkeypatch.setattr(bank_repository, "list_bank_accounts", fake_banks)
        monkeypatch.setattr(agent_mod, "create_clarification", fake_create_clar)
        monkeypatch.setattr(agent_mod, "_update_status", fake_update_status)

        resp = await agent_mod._maybe_missing_bank_account_clarification(
            organization_id=ORG_ID,
            session_id=uuid.uuid4(),
            intent="record_payment",
            entities={"supplier_name": "Kissan Traders", "amount": 70000.0, "payment_method": "BANK_TRANSFER"},
            log_step_fn=fake_log_step,
        )
        assert resp is not None
        assert resp.required_information == ["payment_type"]
        assert resp.options == ["Pay from Cash in Hand instead", "Create a new bank account"]


class TestPrepaidInsuranceAndScrapSaleAndMachineryContra:
    @pytest.mark.asyncio
    async def test_preflight_skips_expense_category_gap_for_prepaid_insurance(self, monkeypatch):
        from app.account_resolution import expense_category_gap, preflight_account_gaps
        from app.models.schemas import ToolCall
        from app.repositories import account_repository as a_repo

        async def fake_chart(org_id, account_type=None, limit=150):
            if account_type == "EXPENSE":
                return [
                    {"id": str(uuid.uuid4()), "code": "5000", "name": "Cost of Goods Sold", "account_type": "EXPENSE"},
                    {"id": str(uuid.uuid4()), "code": "6200", "name": "Utilities Expense", "account_type": "EXPENSE"},
                ]
            return []

        async def fake_next_code(org_id, base):
            return base

        monkeypatch.setattr(a_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(a_repo, "next_available_code", fake_next_code)
        monkeypatch.setattr(a_repo, "search_accounts", lambda *a, **kw: __import__("asyncio").sleep(0, result=[]))

        msg = "Paid 120,000 via bank transfer today to Jubilee Insurance for a 12-month annual office insurance policy"
        tc = ToolCall(
            tool_name="create_expense",
            arguments={"description": msg, "subtotal": 120000.0, "total": 120000.0, "payment_mode": "BANK"},
        )
        gaps = await preflight_account_gaps(
            ORG_ID,
            tool_calls=[tc],
            entities={
                "transaction_nature": "PREPAID_EXPENSE",
                "settlement_position": "ACCRUAL_PREPAID",
                "account_hint": "1300",
                "item_description": "12-month annual office insurance policy",
            },
            intent="record_expense",
            message=msg,
        )
        assert not any("insurance" in (g.name or "").lower() for g in gaps)

        # Control check: plain OPERATING_EXPENSE insurance still proposes Insurance Expense when absent
        normal_gap = await expense_category_gap(
            ORG_ID,
            entities={"transaction_nature": "OPERATING_EXPENSE", "item_description": "office insurance"},
            message="Paid monthly office insurance",
        )
        assert normal_gap is not None
        assert "insurance" in normal_gap.name.lower()

    @pytest.mark.asyncio
    async def test_scrap_sale_uses_4900_other_income_leaf_never_4000_007(self, monkeypatch):
        from app.agent import _cash_sale_fast_path_call, _revenue_ledger_review_gate
        from app.repositories import account_repository as a_repo
        from app.services import revenue_ledger_service as rls

        p_4000 = str(uuid.uuid4())
        id_4000_007 = str(uuid.uuid4())
        id_4900 = str(uuid.uuid4())
        id_4900_001 = str(uuid.uuid4())
        id_4900_002 = str(uuid.uuid4())
        chart = [
            {"id": p_4000, "code": "4000", "name": "Product Sales", "account_type": "REVENUE", "parent_account_id": None, "is_active": True},
            {"id": id_4000_007, "code": "4000-007", "name": "General Sales Revenue", "account_type": "REVENUE", "parent_account_id": p_4000, "is_active": True},
            {"id": id_4900, "code": "4900", "name": "Other Income", "account_type": "REVENUE", "parent_account_id": None, "is_active": True},
            {"id": id_4900_001, "code": "4900-001", "name": "Interest Income", "account_type": "REVENUE", "parent_account_id": id_4900, "is_active": True},
        ]

        async def fake_chart(org_id, account_type=None, limit=150):
            return list(chart)

        async def fake_group_ids(org_id):
            return {p_4000, id_4900}

        async def fake_create_account(**kw):
            acc = {
                "id": id_4900_002,
                "code": kw["code"],
                "name": kw["name"],
                "account_type": "REVENUE",
                "parent_account_id": str(kw.get("parent_account_id") or ""),
                "is_active": True,
            }
            chart.append(acc)
            return acc

        async def fake_hier_code(org_id, parent_code, width=3):
            return f"{parent_code}-002"

        monkeypatch.setattr(a_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(a_repo, "get_grouping_account_ids", fake_group_ids)
        monkeypatch.setattr(a_repo, "next_hierarchical_child_code", fake_hier_code)
        monkeypatch.setattr(a_repo, "next_available_code", lambda org_id, base: __import__("asyncio").sleep(0, result=base))
        monkeypatch.setattr(a_repo, "create_account", fake_create_account)

        # 1. Answering "Use existing 4900 Other Income" strips wrapper and resolves 4900 (not 4000-007)
        assert rls.extract_account_name("Use existing 4900 Other Income") == "4900 Other Income"
        acc, created = await rls.apply_decision(
            ORG_ID, "metal scrap", "USE_EXISTING", named_account="Use existing 4900 Other Income"
        )
        assert acc is not None and acc["id"] == id_4900 and created is False
        leaf = await rls.resolve_postable_general_revenue(ORG_ID, preferred_account=acc)
        assert leaf is not None
        assert leaf["id"] == id_4900_002
        assert leaf["name"] == "General Other Income"
        assert leaf["id"] != id_4000_007

        # 2. OTHER_INCOME cash sale resolves General Other Income directly without nagging
        plan = SimpleNamespace(
            intent="record_cash_sale",
            extracted_entities={
                "transaction_nature": "OTHER_INCOME",
                "amount": 15000.0,
                "transaction_date": "2026-12-06",
                "item_description": "metal scrap and damaged packaging waste",
            },
        )
        gate_q = await _revenue_ledger_review_gate(organization_id=ORG_ID, execution_plan=plan)
        assert gate_q is None
        assert plan.extracted_entities.get("revenue_account_id") == id_4900_002
        calls = _cash_sale_fast_path_call(plan.extracted_entities)
        assert calls and calls[0].arguments.get("revenue_account_id") == id_4900_002

    @pytest.mark.asyncio
    async def test_machinery_compressor_creates_debit_contra_never_computer_equipment(self, monkeypatch):
        from app.repositories import account_repository as a_repo
        from app.services.fixed_asset_service import _resolve_accumulated_depreciation_account

        p_1510 = str(uuid.uuid4())
        chart = [
            {"id": p_1510, "code": "1510", "name": "Property, Plant & Equipment", "account_type": "ASSET", "normal_balance": "DEBIT"},
            {"id": str(uuid.uuid4()), "code": "1510-001", "name": "Computer Equipment", "account_type": "ASSET", "normal_balance": "DEBIT"},
            {"id": str(uuid.uuid4()), "code": "1510-002", "name": "Other Equipment & Fixtures", "account_type": "ASSET", "normal_balance": "DEBIT"},
            {"id": str(uuid.uuid4()), "code": "1510-005", "name": "Accumulated Depreciation - Computer Equipment", "account_type": "ASSET", "normal_balance": "DEBIT"},
        ]
        captured = {}

        async def fake_chart(org_id, account_type=None, limit=150):
            return list(chart)

        async def fake_next_code(org_id, base):
            return base

        async def fake_create_account(**kw):
            captured.update(kw)
            return {"id": str(uuid.uuid4()), **kw}

        monkeypatch.setattr(a_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(a_repo, "next_available_code", fake_next_code)
        monkeypatch.setattr(a_repo, "create_account", fake_create_account)

        res = await _resolve_accumulated_depreciation_account(
            ORG_ID,
            asset_name="Industrial Air Compressor",
            asset_account_name="Other Equipment & Fixtures",
        )
        assert res is not None
        assert captured.get("code") == "1510-006"
        assert captured.get("name") == "Accumulated Depreciation - Machinery & Equipment"
        assert captured.get("normal_balance") == "DEBIT"
        assert "Computer Equipment" not in str(res.get("name") or "")


class TestDec22AndNonAccountantFixes:
    @pytest.mark.asyncio
    async def test_resolve_cash_account_prefers_leaf_1020_over_parent_equivalents(self, monkeypatch):
        from app.repositories import account_repository as a_repo
        from app.services.fixed_asset_service import _resolve_cash_account

        parent_id = str(uuid.uuid4())
        cash_id = str(uuid.uuid4())
        bank_id = str(uuid.uuid4())

        async def fake_chart(org_id, account_type=None, limit=150):
            return [
                {"id": parent_id, "code": "1000", "name": "Cash & Cash Equivalents", "account_type": "ASSET", "is_group": True},
                {"id": bank_id, "code": "1010", "name": "Bank Account", "account_type": "ASSET", "parent_id": parent_id},
                {"id": cash_id, "code": "1020", "name": "Cash", "account_type": "ASSET", "parent_id": parent_id},
            ]

        monkeypatch.setattr(a_repo, "get_chart_of_accounts", fake_chart)
        picked = await _resolve_cash_account(ORG_ID)
        assert picked is not None
        assert picked["id"] == cash_id
        assert picked["code"] == "1020"

    @pytest.mark.asyncio
    async def test_resolve_default_expense_falls_back_to_general_parent_when_all_generic_have_children(self, monkeypatch):
        import app.accounting_engine as engine
        from app.repositories import account_repository as a_repo

        gen_id = str(uuid.uuid4())
        op_id = str(uuid.uuid4())
        dep_id = str(uuid.uuid4())
        loss_id = str(uuid.uuid4())

        async def fake_chart(org_id, account_type=None, limit=100):
            return [
                {"id": dep_id, "code": "6200", "name": "Depreciation Expense", "account_type": "EXPENSE"},
                {"id": op_id, "code": "6150", "name": "Operating Expenses", "account_type": "EXPENSE"},
                {"id": gen_id, "code": "6000", "name": "General Operating Expense", "account_type": "EXPENSE"},
                {"id": loss_id, "code": "6910", "name": "Loss on Disposal of Assets", "account_type": "EXPENSE"},
            ]

        async def fake_groups(org_id):
            return {gen_id, op_id}

        monkeypatch.setattr(a_repo, "get_chart_of_accounts", fake_chart)
        monkeypatch.setattr(a_repo, "get_grouping_account_ids", fake_groups)
        picked = await engine._resolve_default_account(ORG_ID, "EXPENSE")
        assert picked is not None
        assert picked["id"] == gen_id
        assert picked["code"] == "6000"

    def test_agent_response_strips_all_em_and_en_dashes(self):
        from app.models.schemas import AgentResponse, ExecutionStatus, QuestionOption

        resp = AgentResponse(
            status=ExecutionStatus.AWAITING_CLARIFICATION,
            summary="Recorded JV-000100 \u2014 posted today\u2013ok",
            question="How was this paid \u2014 cash or bank?",
            options=["Cash \u2014 on hand", "Bank \u2013 transfer"],
            question_options=[[QuestionOption(value="CASH_EM\u2014RAW", label="Cash \u2014 on hand")]],
            questionnaire={
                "version": 1,
                "intent": "record_expense",
                "intro": "Quick details \u2014 one moment:",
                "questions": [
                    {
                        "id": "q1",
                        "field": "payment_type",
                        "kind": "choice",
                        "question": "Paid how \u2014 cash or bank?",
                        "options": [{"value": "BANK", "label": "Bank \u2014 recommended"}],
                        "answer_hint": "cash \u2013 or bank",
                        "why": "Needed \u2014 for ledger",
                        "required": True,
                    }
                ],
            },
            living_draft={"compliance_notes": ["Limit \u2014 PKR 50,000"]},
        )
        assert "\u2014" not in resp.summary and "\u2013" not in resp.summary
        assert "\u2014" not in resp.question and "\u2013" not in resp.question
        assert all("\u2014" not in o and "\u2013" not in o for o in resp.options)
        assert resp.question_options[0][0].value == "CASH_EM\u2014RAW"
        assert "\u2014" not in resp.question_options[0][0].label
        q_json = str(resp.questionnaire)
        assert "\u2014" not in q_json and "\u2013" not in q_json
        assert "\u2014" not in str(resp.living_draft)

    def test_amount_question_has_no_arbitrary_chips_and_payment_has_plain_options(self):
        from app.conversational_manager import author_single_focused_question

        q_amt = author_single_focused_question(
            field_to_ask="amount",
            intent="record_expense",
            entities={"item_description": "2 bags from Hameed Stationery"},
        )
        assert q_amt.chips == []

        q_pay = author_single_focused_question(
            field_to_ask="payment_type",
            intent="record_expense",
            entities={"item_description": "2 bags", "amount": 2500},
        )
        assert "Cash in Hand" in q_pay.chips
        assert "Bank Transfer / Online" in q_pay.chips
        assert "Cheque" in q_pay.chips
        assert "On Credit (Pay Later)" in q_pay.chips
        assert len(q_pay.chips) <= 6

    def test_questionnaire_prompts_and_render_text_have_no_em_dashes_and_include_options(self):
        import app.questionnaire as qmod

        for prompt_text in (qmod._AUTHORED_QUESTIONNAIRE_PROMPT, qmod.QUESTIONNAIRE_LLM_INSTRUCTIONS):
            assert "\u2014" not in prompt_text
            assert "\u2013" not in prompt_text
            assert "em-dash" in prompt_text.lower()

        assert "Straight Line (equal each year, most common)" in qmod._AUTHORED_QUESTIONNAIRE_PROMPT
        assert "Reducing Balance (higher early, tax norm)" in qmod._AUTHORED_QUESTIONNAIRE_PROMPT
        assert "Cash in Hand" in qmod._AUTHORED_QUESTIONNAIRE_PROMPT

        q = qmod.Questionnaire(
            intent="record_expense",
            intro="A few quick details to record your purchase:",
            questions=[
                qmod.QUESTION_BANK["payment_type"],
                qmod.QUESTION_BANK["depreciation_method"],
            ],
        )
        rendered = q.render_text()
        assert rendered is not None
        assert "\u2014" not in rendered and "\u2013" not in rendered
        assert "Cash in Hand" in rendered
        assert "Bank Transfer / Online" in rendered
        assert "Straight Line (equal each year, most common)" in rendered
        assert "Reducing Balance (higher early, tax norm)" in rendered


class TestStressWaveP0P1Fixes:
    def test_s9_client_advance_receipt_debits_cash_credits_contract_liability(self):
        from app.living_draft import build_living_draft
        from app.interactive_artifacts import build_interactive_artifact

        draft = build_living_draft(
            intent="create_compound_journal",
            entities={
                "amount": 300000.0,
                "payment_method": "CASH",
                "description": "client paid upfront for project plus 2 years extra support",
                "line_items": [
                    {"description": "Software project upfront advance", "amount": 300000.0, "account_code": "2300", "account_name": "Deferred Revenue (Contract Liability)"},
                    {"description": "2 years extra support", "amount": 0.0, "account_code": "2300", "account_name": "Deferred Revenue (Contract Liability)"},
                ],
            },
        )
        assert "Contract Liability" in draft.document_type
        assert draft.voucher_preview[0].debit == 300000.0
        assert "Cash" in draft.voucher_preview[0].account_name
        assert draft.voucher_preview[1].credit == 300000.0
        assert "Contract Liabilities" in draft.voucher_preview[1].account_name
        assert all("exceeds the statutory business limit" not in n for n in draft.compliance_notes)
        assert any("IFRS 15" in n for n in draft.compliance_notes)
        art = build_interactive_artifact(draft)
        assert "\u2014" not in art.title
        assert not any(c.control_type == "wht_toggle" for c in art.controls)

    def test_s7_impairment_and_s6_revaluation_route_to_own_intents(self):
        from app.planner import plan

        p_imp = plan("our tractor was damaged in flooding and is worth much less now")
        assert p_imp.intent == "impair_fixed_asset"

        p_rev = plan("our tractor or farm land was valued higher today by a surveyor")
        assert p_rev.intent == "revalue_fixed_asset"

    def test_non_it_tractor_overhaul_does_not_trigger_it_services_wht(self):
        from app.living_draft import build_living_draft
        from app.interactive_artifacts import build_interactive_artifact

        draft = build_living_draft(
            intent="register_fixed_asset",
            nature="FIXED_ASSET",
            entities={
                "amount": 28000.0,
                "payment_method": "CASH",
                "item_description": "tractor engine overhaul with profit benefit limit",
            },
        )
        art = build_interactive_artifact(draft)
        wht = next((c for c in art.controls if c.control_type == "wht_toggle"), None)
        assert wht is not None and wht.toggle is not None
        assert wht.toggle.applicable_category != "IT_SERVICES"
        assert "\u2014" not in art.title
        assert all("standard IT is 3 years" not in p for p in draft.pending_requirements)

    def test_agent_response_strips_em_dashes_in_data_and_affected_entities(self):
        from app.models.schemas import AgentResponse, AffectedEntity, AccountingImpactLine, ExecutionStatus

        resp = AgentResponse(
            status=ExecutionStatus.COMPLETED,
            affected_entities=[AffectedEntity(type="cash_purchase", action="created", name="Cash purchase \u2014 bags")],
            accounting_impact=[AccountingImpactLine(account="Cash \u2014 hand", description="Payment \u2013 bags", debit=0, credit=2500)],
            data={"living_draft": {"interactive_artifact": {"title": "Interactive Voucher \u2014 Purchase Voucher"}}},
        )
        assert "\u2014" not in resp.affected_entities[0].name
        assert "\u2014" not in resp.accounting_impact[0].account
        assert "\u2013" not in resp.accounting_impact[0].description
        assert "\u2014" not in resp.data["living_draft"]["interactive_artifact"]["title"]

    def test_s7_impairment_and_s6_revaluation_require_amount_date_and_hide_slider(self):
        from app.interactive_artifacts import build_interactive_artifact
        from app.living_draft import build_living_draft
        from app.planner import plan

        p_imp = plan("our tractor was damaged in flooding and is worth much less now")
        assert p_imp.intent == "impair_fixed_asset"
        assert "recoverable_amount" in p_imp.missing_fields
        assert "transaction_date" in p_imp.missing_fields

        p_rev = plan("our tractor was valued higher by a surveyor")
        assert p_rev.intent == "revalue_fixed_asset"
        assert "new_fair_value" in p_rev.missing_fields
        assert "transaction_date" in p_rev.missing_fields

        draft = build_living_draft(
            intent="impair_fixed_asset",
            nature="FIXED_ASSET",
            entities={"asset_name": "tractor", "amount": 250000.0},
        )
        assert draft.document_type == "IAS 36 Asset Impairment Voucher"
        assert draft.depreciation_schedule is None
        assert len(draft.voucher_preview) == 2
        assert "Impairment Loss" in draft.voucher_preview[0].account_name
        assert "Accumulated Impairment" in draft.voucher_preview[1].account_name
        assert any("IAS 36" in n for n in draft.compliance_notes)
        assert all("Long-term economic benefits" not in n for n in draft.compliance_notes)
        assert all("Payment settlement method" not in p for p in draft.pending_requirements)
        assert all("Intended useful life" not in p for p in draft.pending_requirements)
        art = build_interactive_artifact(draft)
        assert not any(c.control_type == "depreciation_slider" for c in art.controls)
        assert not any(c.control_type == "wht_toggle" for c in art.controls)

    def test_s9_receipt_chips_and_s2_single_question_intro_and_s1_capitalize_label(self):
        from app.conversational_manager import author_single_focused_question
        import app.questionnaire as qmod

        q_rcpt = author_single_focused_question(
            field_to_ask="payment_type",
            intent="record_receipt",
            entities={"amount": 300000.0, "description": "customer advance deferred revenue"},
        )
        assert "On Credit (Pay Later)" not in q_rcpt.chips
        assert all("73" not in c and "Tax Risk" not in c for c in q_rcpt.chips)

        q_single = qmod.Questionnaire(
            intent="record_expense",
            intro="This is routine repainting and cleaning (Section 73 bank channel recommended above PKR 50,000).",
            questions=[qmod.QUESTION_BANK["transaction_date"]],
        )
        rendered = q_single.render_text()
        assert rendered is not None
        assert "routine repainting" in rendered
        assert "Section 73" in rendered

        cap_opts = dict(qmod.QUESTION_BANK["capitalization_decision"].options)
        assert cap_opts["CAPITALIZE"] == "Capitalize as Fixed Asset (extends life or capacity)"

    def test_s7_s6_delta_preview_s3_bearer_plants_s2_unsplit_compound_s9_options_and_s4_phrases(self):
        from app.living_draft import build_living_draft
        from app.conversational_manager import author_single_focused_question
        import app.questionnaire as qmod

        # S7: impairment preview uses carrying_amount - recoverable_amount (1,200,000 - 800,000 = 400,000)
        imp = build_living_draft(
            intent="impair_fixed_asset",
            nature="FIXED_ASSET",
            entities={
                "asset_name": "tractor",
                "carrying_amount": 1200000.0,
                "recoverable_amount": 800000.0,
                "amount": 800000.0,
            },
        )
        assert len(imp.voucher_preview) == 2
        assert imp.voucher_preview[0].debit == 400000.0
        assert imp.voucher_preview[1].credit == 400000.0

        # S6: downward revaluation preview splits OCI surplus first, excess to P&L
        reval_down = build_living_draft(
            intent="revalue_fixed_asset",
            nature="FIXED_ASSET",
            entities={
                "asset_name": "building",
                "carrying_amount": 1000000.0,
                "new_fair_value": 700000.0,
                "revaluation_surplus_balance": 100000.0,
            },
        )
        assert len(reval_down.voucher_preview) == 3
        assert reval_down.voucher_preview[0].debit == 100000.0
        assert reval_down.voucher_preview[1].debit == 200000.0
        assert reval_down.voucher_preview[2].credit == 300000.0

        # S3: mango trees for fruit production -> 1580 Bearer Plants (NOT 1510 Computer & IT via "fruit ")
        mango = build_living_draft(
            intent="register_fixed_asset",
            nature="FIXED_ASSET",
            entities={"item_description": "Mango trees for fruit production", "amount": 500000.0},
        )
        assert "1580" in mango.voucher_preview[0].account_name
        assert "Computer & IT" not in mango.voucher_preview[0].account_name

        # S3: date question has no raw ** markdown
        q_date = author_single_focused_question(
            field_to_ask="transaction_date",
            intent="register_fixed_asset",
            entities={"item_description": "Mango trees for fruit production"},
        )
        assert "**" not in q_date.question_text

        # S2: multi-item descriptions with zero per-line amounts keep one combined balanced debit line under Repairs & Maintenance
        s2 = build_living_draft(
            intent="create_compound_journal",
            nature="COMPOUND",
            entities={
                "amount": 120000.0,
                "payment_method": "CASH",
                "line_items": [
                    {"description": "Painting of farm shed walls", "amount": 0},
                    {"description": "Routine cleaning", "amount": 0},
                ],
            },
        )
        assert len(s2.voucher_preview) == 2
        assert s2.voucher_preview[0].debit == 120000.0
        assert s2.voucher_preview[1].credit == 120000.0
        assert "Repairs & Maintenance" in s2.voucher_preview[0].account_name
        assert "Office Supplies" not in s2.voucher_preview[0].account_name

        # S9: sanitize payment options strips raw BANK and removes On Credit on receipts
        q_rcpt = qmod.build_questionnaire(
            missing_fields=["payment_type"],
            intent="record_receipt",
            entities={"amount": 300000.0, "description": "client paid upfront deferred revenue"},
        )
        labels = [lbl for _, lbl in q_rcpt.questions[0].options]
        assert "On Credit (Pay Later)" not in labels
        assert "BANK" not in labels
        assert any("bank transfer" in lbl.lower() for lbl in labels)
        rendered_rcpt = q_rcpt.render_text() or ""
        assert "On Credit (Pay Later)" not in rendered_rcpt
        assert "Options: " in rendered_rcpt and ", BANK," not in rendered_rcpt

        # S9: explicit raw BANK label from LLM also normalizes
        sanitized = qmod._sanitize_payment_specs(
            [
                qmod.QuestionSpec(
                    field="payment_type",
                    kind=qmod.KIND_CHOICE,
                    question="How did the client pay the advance?",
                    options=(("CASH", "Cash in Hand"), ("BANK", "BANK"), ("CREDIT", "On Credit (Pay Later)")),
                )
            ],
            is_receipt=True,
        )
        s_labels = [lbl for _, lbl in sanitized[0].options]
        assert s_labels == ["Cash in Hand", "Bank Transfer / Online"]

        # S4: verify agent.py guard contains exact live phrases
        from pathlib import Path
        agent_src = Path("app/agent.py").read_text(encoding="utf-8")
        assert '"before i can post"' in agent_src
        assert '"i need the fair value"' in agent_src
