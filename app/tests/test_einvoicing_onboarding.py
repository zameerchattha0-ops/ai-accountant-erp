"""Unit tests for one-time org e-invoicing onboarding & FBR/PRAL DI service."""
from __future__ import annotations

import base64
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import einvoicing_service as svc


class TestUrlValidationSSRF:
    def test_accepts_public_https_url(self):
        assert svc.validate_https_base_url("https://api.example-integrator.pk/v1/") == (
            "https://api.example-integrator.pk/v1"
        )

    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "http://api.example.com/v1",
            "https://localhost/api",
            "https://127.0.0.1/api",
            "https://10.0.0.5/api",
            "https://169.254.169.254/latest/meta-data",
            "https://192.168.1.10/api",
            "https://service.internal/api",
        ],
    )
    def test_rejects_insecure_or_internal_urls(self, bad_url):
        with pytest.raises(ValueError):
            svc.validate_https_base_url(bad_url)


class TestSanitizeAndPayload:
    def test_sanitize_never_leaks_secrets(self):
        view = svc.sanitize_connection_view({
            "id": "00000000-0000-0000-0000-000000000001",
            "provider": "FBR_PRAL_DI",
            "environment": "SANDBOX",
            "status": "LINKED",
            "seller_ntn_cnic": "1234567-8",
            "seller_business_name": "Acme Foods",
            "seller_province": "Punjab",
            "seller_address": "Lahore",
            "token_vault_secret_id": "11111111-1111-1111-1111-111111111111",
            "token_last4": "9f2a",
            "bearer_token": "SUPER-SECRET-TOKEN",
            "certificate_pem": "-----BEGIN CERTIFICATE-----\nSECRET\n-----END CERTIFICATE-----",
            "private_key_pem": "-----BEGIN PRIVATE KEY-----\nSECRET\n-----END PRIVATE KEY-----",
            "cert_fingerprint": "AA:BB:CC",
            "auto_submit": False,
        })
        assert view["has_token"] is True
        assert view["token_last4"] == "9f2a"
        assert "bearer_token" not in view
        assert "certificate_pem" not in view
        assert "private_key_pem" not in view
        assert "SUPER-SECRET" not in str(view)

    def test_build_fbr_invoice_payload_sandbox_includes_scenario_and_tax(self):
        payload = svc.build_fbr_invoice_payload(
            conn={
                "provider": "FBR_PRAL_DI",
                "environment": "SANDBOX",
                "default_scenario_id": "SN001",
                "seller_ntn_cnic": "1234567-8",
                "seller_business_name": "Chattha Farms",
                "seller_province": "Punjab",
                "seller_address": "Sargodha",
            },
            invoice={"invoice_number": "INV-000001", "invoice_date": "2026-12-30"},
            items=[
                {
                    "product_id": "p1",
                    "description": "Wheat Bag 50kg",
                    "quantity": 2,
                    "unit_price": 1000,
                    "discount_amount": 0,
                    "tax_amount": 360,
                }
            ],
            customer={"name": "Al-Noor Traders", "ntn": "7654321-1", "province": "Sindh", "address": "Karachi"},
            products_by_id={
                "p1": {
                    "hs_code": "1001.9900",
                    "fbr_uom": "KG",
                    "default_sale_type": "Goods at standard rate (default)",
                }
            },
        )
        assert payload["scenarioId"] == "SN001"
        assert payload["buyerRegistrationType"] == "Registered"
        assert payload["items"][0]["hsCode"] == "1001.9900"
        assert payload["items"][0]["rate"] == "18%"
        assert payload["items"][0]["valueSalesExcludingST"] == 2000.0
        assert payload["items"][0]["salesTaxApplicable"] == 360.0
        assert payload["items"][0]["totalValues"] == 2360.0

    def test_parse_fbr_response_success_and_item_error(self):
        ok_res = svc.parse_fbr_response({
            "invoiceNumber": "FBR-2026-0001",
            "validationResponse": {
                "statusCode": "00",
                "invoiceStatuses": [{"itemSNo": "1", "statusCode": "00"}],
            },
        })
        assert ok_res["ok"] is True
        assert ok_res["fbr_invoice_number"] == "FBR-2026-0001"

        err_res = svc.parse_fbr_response({
            "validationResponse": {
                "statusCode": "01",
                "error": "Validation failed",
                "invoiceStatuses": [{"itemSNo": "1", "statusCode": "01", "errorCode": "0046", "error": "Invalid HS code"}],
            }
        })
        assert err_res["ok"] is False
        assert "Invalid HS code" in err_res["error"]


class TestConnectAndDisconnectFlows:
    @pytest.mark.asyncio
    async def test_connect_stores_secret_in_vault_and_marks_linked(self):
        org_id = uuid.uuid4()
        user_id = uuid.uuid4()
        conn_id = str(uuid.uuid4())
        saved_row = {
            "id": conn_id,
            "organization_id": str(org_id),
            "provider": "FBR_PRAL_DI",
            "environment": "SANDBOX",
            "status": "PENDING_VERIFICATION",
            "seller_ntn_cnic": "1234567-8",
            "seller_business_name": "Chattha Farms",
            "seller_province": "Punjab",
            "seller_address": "Sargodha",
            "token_vault_secret_id": "sec-1",
            "token_last4": "4321",
        }
        linked_row = {**saved_row, "status": "LINKED", "last_verified_at": "2026-12-30T17:00:00+00:00"}

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.get.return_value = mock_resp

        cert_b64 = base64.b64encode(b"-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----").decode()

        with (
            patch.object(svc, "fetch_one", new=AsyncMock(return_value=None)),
            patch.object(svc, "call_rpc", new=AsyncMock(return_value="sec-1")) as rpc_mock,
            patch.object(svc, "insert_one", new=AsyncMock(return_value=saved_row)),
            patch.object(svc, "update_one", new=AsyncMock(return_value=linked_row)),
            patch.object(svc.httpx, "AsyncClient", return_value=mock_client),
        ):
            view = await svc.connect_einvoicing(
                org_id,
                user_id=user_id,
                payload={
                    "provider": "FBR_PRAL_DI",
                    "environment": "SANDBOX",
                    "seller_ntn_cnic": "1234567-8",
                    "seller_business_name": "Chattha Farms",
                    "seller_province": "Punjab",
                    "seller_address": "Sargodha",
                    "bearer_token": "tok_sandbox_123456789_4321",
                    "certificate_base64": cert_b64,
                    "cert_filename": "fbr-client.pem",
                },
            )

        assert view["status"] == "LINKED"
        assert view["token_last4"] == "4321"
        assert "123456789" not in str(view)
        assert rpc_mock.call_count == 2  # token + cert stored via Vault RPC

    @pytest.mark.asyncio
    async def test_disconnect_deletes_all_vault_secrets(self):
        org_id = uuid.uuid4()
        existing = {"id": str(uuid.uuid4()), "organization_id": str(org_id), "status": "LINKED"}
        revoked = {**existing, "status": "REVOKED", "token_vault_secret_id": None, "token_last4": None}

        with (
            patch.object(svc, "call_rpc", new=AsyncMock(return_value=True)) as rpc_mock,
            patch.object(svc, "fetch_one", new=AsyncMock(return_value=existing)),
            patch.object(svc, "update_one", new=AsyncMock(return_value=revoked)),
        ):
            view = await svc.disconnect_einvoicing(org_id)

        assert view["status"] == "REVOKED"
        assert view["has_token"] is False
        assert rpc_mock.call_count == 3  # token, cert, cert_key


class TestEinvoicingAgentToolsAndRouting:
    def test_all_five_tools_registered(self):
        from app.tools import list_tools

        expected = {
            "get_einvoicing_status",
            "configure_einvoicing",
            "test_einvoicing_connection",
            "disconnect_einvoicing",
            "submit_invoice_to_fbr",
        }
        assert expected.issubset(set(list_tools()))

    def test_tool_selector_and_planner_routing(self):
        from app.planner import plan
        from app.tool_selector import intent_tools

        assert "configure_einvoicing" in intent_tools("configure_einvoicing")
        assert "get_einvoicing_status" in intent_tools("configure_einvoicing")
        assert "submit_invoice_to_fbr" in intent_tools("submit_invoice_to_fbr")

        p_link = plan("link my organisation with FBR e-invoicing")
        assert p_link.intent == "configure_einvoicing"
        assert "configure_einvoicing" in p_link.potential_tools

        p_status = plan("is our FBR e-invoicing connected?")
        assert p_status.intent == "get_einvoicing_status"

        p_sub = plan("submit INV-000001 to FBR")
        assert p_sub.intent == "submit_invoice_to_fbr"
        assert p_sub.requires_confirmation is True

    def test_agent_step_log_redacts_secrets(self):
        from app.agent import _redact_secret_fields

        scrubbed = _redact_secret_fields({
            "tool": "configure_einvoicing",
            "args": {
                "provider": "FBR_PRAL_DI",
                "bearer_token": "tok_live_secret_9999",
                "api_key": "key_live_secret",
                "certificate_pem": "-----BEGIN CERTIFICATE-----\nDATA",
                "private_key_pem": "-----BEGIN PRIVATE KEY-----\nKEY",
                "nested": [{"secret_value": "hidden"}],
            },
            "token_last4": "9999",
        })
        assert scrubbed["token_last4"] == "9999"
        assert scrubbed["args"]["provider"] == "FBR_PRAL_DI"
        assert scrubbed["args"]["bearer_token"] == "[REDACTED]"
        assert scrubbed["args"]["api_key"] == "[REDACTED]"
        assert scrubbed["args"]["certificate_pem"] == "[REDACTED]"
        assert scrubbed["args"]["private_key_pem"] == "[REDACTED]"
        assert scrubbed["args"]["nested"][0]["secret_value"] == "[REDACTED]"
        assert "tok_live_secret" not in str(scrubbed)

    def test_einvoicing_questionnaire_chips_and_settings_tip(self):
        from app.questionnaire import QUESTION_BANK, parse_model_question_text

        assert len(QUESTION_BANK["einvoicing_provider"].options) == 3
        assert len(QUESTION_BANK["einvoicing_environment"].options) == 2
        assert len(QUESTION_BANK["einvoicing_auto_submit"].options) == 2

        sample_turn2 = (
            "Your organisation is not yet linked to FBR e-invoicing (status: NOT_CONFIGURED).\n\n"
            "Please provide the following:\n"
            "1. Integration method - FBR_PRAL_DI (direct), LICENSED_INTEGRATOR, or FBR_TIER1_POS.\n"
            "2. Environment - SANDBOX (recommended) or PRODUCTION.\n"
            "3. Credentials: bearer_token, api_base_url (only for LICENSED_INTEGRATOR), pos_id (only for FBR_TIER1_POS), optional certificate.\n"
            "4. Whether finalized invoices should auto-submit to FBR (default is manual submit per invoice)."
        )
        parsed = parse_model_question_text(sample_turn2, intent="configure_einvoicing")
        assert parsed is not None
        assert "Settings > FBR E-Invoicing Onboarding" in parsed.intro
        fields = [q.field for q in parsed.questions]
        assert fields == [
            "einvoicing_provider",
            "einvoicing_environment",
            "einvoicing_credentials",
            "einvoicing_auto_submit",
        ]
        assert parsed.questions[0].kind == "choice" and parsed.questions[0].options
        assert parsed.questions[1].kind == "choice" and parsed.questions[1].options
        assert parsed.questions[2].kind == "text" and not parsed.questions[2].options
        assert parsed.questions[3].kind == "choice" and parsed.questions[3].options
        assert [v for v, _ in parsed.questions[0].options] == [
            "FBR_PRAL_DI", "LICENSED_INTEGRATOR", "FBR_TIER1_POS"
        ]
        assert [v for v, _ in parsed.questions[1].options] == ["SANDBOX", "PRODUCTION"]
