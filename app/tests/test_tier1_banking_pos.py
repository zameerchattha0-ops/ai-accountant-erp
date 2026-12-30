"""Unit tests for Bank Statement Auto-Reconciliation & Retail POS Sync."""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from app.services import bank_reconciliation_service as bank_svc
from app.services import pos_service as pos_svc


class TestBankAutoReconciliation:
    @pytest.mark.asyncio
    async def test_import_and_match_statement_matches_exact_amount_and_direction(self):
        org_id = uuid.uuid4()
        bank_id = uuid.uuid4()
        txn_id = str(uuid.uuid4())

        with (
            patch.object(bank_svc, "fetch_one", new=AsyncMock(return_value={"id": str(bank_id), "organization_id": str(org_id)})),
            patch.object(
                bank_svc,
                "fetch_many",
                new=AsyncMock(
                    return_value=[
                        {
                            "id": txn_id,
                            "transaction_date": "2026-12-29",
                            "direction": "OUT",
                            "amount": 1500.0,
                            "reference": "CHQ-101",
                            "status": "UNRECONCILED",
                        }
                    ]
                ),
            ),
            patch.object(
                bank_svc,
                "insert_one",
                new=AsyncMock(
                    side_effect=[
                        {"id": str(uuid.uuid4())},  # import header
                        {"id": str(uuid.uuid4()), "is_matched": True},
                        {"id": str(uuid.uuid4()), "is_matched": False},
                    ]
                ),
            ),
            patch.object(bank_svc, "update_one", new=AsyncMock(return_value={})) as upd_mock,
        ):
            res = await bank_svc.import_and_match_statement(
                org_id,
                bank_account_id=bank_id,
                file_name="hbl_dec.csv",
                lines=[
                    {"transaction_date": "2026-12-30", "description": "Vendor cheque CHQ-101", "debit": 1500, "credit": 0},
                    {"transaction_date": "2026-12-30", "description": "SMS Bank Charges", "debit": 250, "credit": 0},
                ],
            )

        assert res["total_lines"] == 2
        assert res["matched_count"] == 1
        assert res["unmatched_count"] == 1
        upd_mock.assert_awaited_once()


class TestPosCheckoutAndWebhook:
    @pytest.mark.asyncio
    async def test_record_pos_sale_is_idempotent_by_external_receipt_id(self):
        org_id = uuid.uuid4()
        existing = {"id": str(uuid.uuid4()), "receipt_number": "RCP-1", "external_receipt_id": "EXT-99"}
        with patch.object(pos_svc, "fetch_one", new=AsyncMock(return_value=existing)):
            res = await pos_svc.record_pos_sale(
                org_id,
                payload={"external_receipt_id": "EXT-99", "items": [{"name": "Milk 1L", "quantity": 1, "unit_price": 220}]},
            )
        assert res["already_recorded"] is True
        assert res["sale"]["receipt_number"] == "RCP-1"

    @pytest.mark.asyncio
    async def test_create_pos_terminal_hashes_api_key_and_returns_plaintext_once(self):
        org_id = uuid.uuid4()
        with patch.object(
            pos_svc,
            "insert_one",
            new=AsyncMock(
                side_effect=lambda tbl, data: {
                    "id": str(uuid.uuid4()),
                    **data,
                }
            ),
        ):
            res = await pos_svc.create_pos_terminal(
                org_id,
                terminal_name="Front Counter 1",
                terminal_code="POS-01",
                fbr_pos_id="123456",
            )
        assert res["api_key"].startswith("pos_live_")
        assert "api_key_hash" not in res["terminal"]
        assert res["terminal"]["api_key_last4"] == res["api_key"][-4:]
