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
        r1 = {"id": str(uuid.uuid4()), "row_index": 0, "status": "VALID", "payload": {"name": "Alpha Foods"}, "attempts": 0}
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
