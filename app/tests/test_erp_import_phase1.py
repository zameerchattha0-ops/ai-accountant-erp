"""Unit tests for Phase 1 AI-assisted local-first batched ERP import."""
from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import import_service as svc


class TestHeaderMappingAndStrictValidation:
    def test_deterministic_header_mapping_matches_legacy_exports(self):
        mapped = svc.deterministic_header_mapping(
            entity_type="CUSTOMERS",
            headers=["Display Name", "E-mail", "NTN/CNIC", "Province", "Unknown Col"],
        )
        assert mapped["Display Name"] == "name"
        assert mapped["E-mail"] == "email"
        assert mapped["NTN/CNIC"] == "tax_number"
        assert mapped["Province"] == "province"
        assert "Unknown Col" not in mapped

    @pytest.mark.asyncio
    async def test_analyze_headers_rejects_hallucinated_llm_fields(self):
        mock_orch = MagicMock()
        mock_orch.generate_text_light = AsyncMock(
            return_value='{"mapping": {"Vendor": "name", "FakeCol": "phone", "GST": "hallucinated_field"}}'
        )

        with patch("app.ai_orchestrator.get_client", return_value=mock_orch):
            res = await svc.analyze_headers(
                entity_type="SUPPLIERS",
                headers=["Vendor", "GST"],
                sample_rows=[{"Vendor": "Kissan Traders", "GST": "ACTIVE"}],
            )
        assert res["proposed_mapping"]["Vendor"] == "name"
        assert "FakeCol" not in res["proposed_mapping"]
        assert "hallucinated_field" not in res["proposed_mapping"].values()

    def test_decimal_and_opening_balance_validation(self):
        assert svc._to_decimal("1,250.5") == Decimal("1250.50")
        assert svc._to_decimal("(500.25)") == Decimal("-500.25")

        bad_both, err1 = svc._validate_mapped_row(
            "OPENING_BALANCES",
            {"account_code": "1000", "debit": "100", "credit": "50"},
        )
        assert bad_both is None and "both debit and credit" in (err1 or "")

        good, err2 = svc._validate_mapped_row(
            "OPENING_BALANCES",
            {"account_code": "1000", "debit": "10,000.00", "credit": "0"},
        )
        assert err2 is None and good is not None
        assert good["debit"] == "10000.00"


class TestBatchValidationAndIndividualCommit:
    @pytest.mark.asyncio
    async def test_commit_batch_isolates_failed_row_from_valid_sibling(self):
        org_id = uuid.uuid4()
        job_id = uuid.uuid4()
        job = {"id": str(job_id), "organization_id": str(org_id), "entity_type": "CUSTOMERS", "filename": "cust.csv"}
        r1 = {"id": str(uuid.uuid4()), "row_index": 0, "status": "VALID", "payload": {"name": "Alpha Foods", "province": "Punjab", "address": None}, "attempts": 0}
        r2 = {"id": str(uuid.uuid4()), "row_index": 1, "status": "VALID", "payload": {"name": "Bad Row"}, "attempts": 0}

        async def _fake_create(organization_id, **kw):
            if kw.get("name") == "Bad Row":
                raise ValueError("Duplicate customer code")
            return {"id": str(uuid.uuid4())}

        with (
            patch.object(svc, "fetch_one", new=AsyncMock(return_value=job)),
            patch.object(
                svc,
                "fetch_many",
                new=AsyncMock(
                    side_effect=[
                        [r1, r2],
                        [{"status": "IMPORTED"}, {"status": "FAILED"}],
                    ]
                ),
            ),
            patch.object(svc, "update_one", new=AsyncMock(return_value={})),
            patch("app.services.customer_service.create", new=AsyncMock(side_effect=_fake_create)),
        ):
            res = await svc.commit_batch(org_id, job_id=job_id)

        assert res["committed"] == 1
        assert res["failed"] == 1
        assert res["status"] == "PARTIAL"
        assert res["results"][0]["status"] == "IMPORTED"
        assert res["results"][1]["status"] == "FAILED"
        assert "Duplicate customer code" in res["results"][1]["error"]

    @pytest.mark.asyncio
    async def test_opening_balances_refuses_unbalanced_commit(self):
        org_id = uuid.uuid4()
        job_id = uuid.uuid4()
        job = {"id": str(job_id), "organization_id": str(org_id), "entity_type": "OPENING_BALANCES", "filename": "tb.csv"}
        rows = [
            {"id": str(uuid.uuid4()), "row_index": 0, "status": "VALID", "payload": {"account_code": "1000", "debit": "1000.00", "credit": "0.00"}},
            {"id": str(uuid.uuid4()), "row_index": 1, "status": "VALID", "payload": {"account_code": "3000", "debit": "0.00", "credit": "900.00"}},
        ]
        with (
            patch.object(svc, "fetch_one", new=AsyncMock(return_value=job)),
            patch.object(svc, "fetch_many", new=AsyncMock(return_value=rows)),
        ):
            with pytest.raises(ValueError, match="do not balance"):
                await svc.commit_batch(org_id, job_id=job_id)


class TestPhase2GroupedImports:
    @pytest.mark.asyncio
    async def test_grouped_invoices_commit_multi_line_and_isolate_missing_customer(self):
        org_id = uuid.uuid4()
        job_id = uuid.uuid4()
        cust_id = str(uuid.uuid4())
        inv_id = str(uuid.uuid4())
        job = {"id": str(job_id), "organization_id": str(org_id), "entity_type": "INVOICES", "filename": "inv.csv"}
        rows = [
            {"id": str(uuid.uuid4()), "row_index": 0, "status": "VALID", "attempts": 0, "payload": {"invoice_ref": "INV-1", "customer_name": "Alpha Co", "description": "Item A", "quantity": "2.00", "unit_price": "100.00", "tax_amount": "36.00", "discount_amount": "0.00"}},
            {"id": str(uuid.uuid4()), "row_index": 1, "status": "VALID", "attempts": 0, "payload": {"invoice_ref": "INV-1", "customer_name": "Alpha Co", "description": "Item B", "quantity": "1.00", "unit_price": "50.00", "tax_amount": "9.00", "discount_amount": "0.00"}},
            {"id": str(uuid.uuid4()), "row_index": 2, "status": "VALID", "attempts": 0, "payload": {"invoice_ref": "INV-2", "customer_name": "Ghost Co", "description": "Item C", "quantity": "1.00", "unit_price": "10.00", "tax_amount": "0.00", "discount_amount": "0.00"}},
        ]

        create_mock = AsyncMock(return_value={"id": inv_id})
        with (
            patch.object(svc, "fetch_one", new=AsyncMock(return_value=job)),
            patch.object(
                svc,
                "fetch_many",
                new=AsyncMock(
                    side_effect=[
                        rows,
                        [{"id": cust_id, "name": "Alpha Co"}],
                        [{"status": "IMPORTED"}, {"status": "IMPORTED"}, {"status": "FAILED"}],
                    ]
                ),
            ),
            patch.object(svc, "update_one", new=AsyncMock(return_value={})),
            patch("app.services.invoice_service.create_invoice", new=create_mock),
        ):
            res = await svc.commit_batch(org_id, job_id=job_id)

        assert res["committed"] == 2
        assert res["failed"] == 1
        assert res["status"] == "PARTIAL"
        create_mock.assert_awaited_once()
        kw = create_mock.call_args.kwargs
        assert kw["subtotal"] == 250.0
        assert kw["tax_total"] == 45.0
        assert kw["total"] == 295.0
        assert len(kw["items"]) == 2

    @pytest.mark.asyncio
    async def test_grouped_journals_rejects_unbalanced_voucher(self):
        org_id = uuid.uuid4()
        job_id = uuid.uuid4()
        job = {"id": str(job_id), "organization_id": str(org_id), "entity_type": "JOURNAL_ENTRIES", "filename": "jv.csv"}
        rows = [
            {"id": str(uuid.uuid4()), "row_index": 0, "status": "VALID", "attempts": 0, "payload": {"voucher_no": "JV-9", "account_code": "1000", "debit": "500.00", "credit": "0.00"}},
            {"id": str(uuid.uuid4()), "row_index": 1, "status": "VALID", "attempts": 0, "payload": {"voucher_no": "JV-9", "account_code": "4000", "debit": "0.00", "credit": "400.00"}},
        ]
        with (
            patch.object(svc, "fetch_one", new=AsyncMock(return_value=job)),
            patch.object(
                svc,
                "fetch_many",
                new=AsyncMock(
                    side_effect=[
                        rows,
                        [{"id": str(uuid.uuid4()), "code": "1000", "name": "Cash"}, {"id": str(uuid.uuid4()), "code": "4000", "name": "Sales"}],
                        [{"status": "FAILED"}, {"status": "FAILED"}],
                    ]
                ),
            ),
            patch.object(svc, "update_one", new=AsyncMock(return_value={})),
        ):
            res = await svc.commit_batch(org_id, job_id=job_id)

        assert res["committed"] == 0
        assert res["failed"] == 2
        assert "unbalanced" in res["results"][0]["error"]

    @pytest.mark.asyncio
    async def test_customer_commit_filters_address_and_updates_province(self):
        org_id = uuid.uuid4()
        job_id = uuid.uuid4()
        cust_id = str(uuid.uuid4())
        job = {"id": str(job_id), "organization_id": str(org_id), "entity_type": "CUSTOMERS", "filename": "cust.csv"}
        rows = [
            {
                "id": str(uuid.uuid4()),
                "row_index": 0,
                "status": "VALID",
                "attempts": 0,
                "payload": {
                    "name": "Alpha Dairy Buyers",
                    "email": "alpha@dairy.pk",
                    "phone": "03001234567",
                    "tax_number": "1234567-8",
                    "province": "Punjab",
                    "address": None,
                    "currency_code": "PKR",
                    "payment_terms_days": 30,
                },
            }
        ]
        create_mock = AsyncMock(return_value={"id": cust_id})
        update_mock = AsyncMock(return_value={})
        with (
            patch.object(svc, "fetch_one", new=AsyncMock(return_value=job)),
            patch.object(svc, "fetch_many", new=AsyncMock(side_effect=[rows, [{"status": "IMPORTED"}]])),
            patch.object(svc, "update_one", new=update_mock),
            patch("app.services.customer_service.create", new=create_mock),
        ):
            res = await svc.commit_batch(org_id, job_id=job_id)

        assert res["committed"] == 1
        assert res["failed"] == 0
        assert "address" not in create_mock.call_args.kwargs
        assert "province" not in create_mock.call_args.kwargs
        assert any(
            call.args and call.args[0] == "customers" and call.kwargs.get("data") == {"province": "Punjab"}
            for call in update_mock.call_args_list
        )
