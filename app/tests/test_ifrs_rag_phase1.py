"""Unit tests for Phase 1 IFRS/IAS Hybrid RAG knowledge base & service."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.data.ifrs_packs import assert_no_em_dashes, load_cards
from app.services.ifrs_rag_service import (
    embed_text,
    format_cards_for_prompt,
    l2_normalize,
    multi_standard_summary,
    retrieve_ifrs_knowledge,
    retrieve_local_fallback,
)


class TestIfrsPackIntegrity:
    def test_all_packs_have_82_unique_valid_cards_and_zero_em_dashes(self):
        cards = load_cards()
        assert len(cards) == 82
        keys = [c["scenario_key"] for c in cards]
        assert len(keys) == len(set(keys))

        by_std = {}
        for card in cards:
            assert_no_em_dashes(card, card["scenario_key"])
            std = card["standard"]
            by_std[std] = by_std.get(std, 0) + 1
            assert card["title"]
            assert card["topic"]
            assert len(card["triggers"]) >= 3
            assert card["treatment_summary"]
            assert len(card["journal_templates"]) >= 1
            assert len(card["source_citations"]) >= 1
            assert card["content_hash"]

        assert by_std["IAS 41"] == 18
        assert by_std["IAS 16"] == 12
        assert by_std["IAS 2"] == 10
        assert by_std["IAS 36"] == 8
        assert by_std["IFRS 16"] == 10
        assert by_std["IFRS 15"] == 10
        assert by_std["IAS 10"] == 6
        assert by_std["IAS 37"] == 8


class TestIfrsRagRetrieval:
    def test_mango_orchard_and_subsidy_surfaces_ias41_ias16_and_grants(self):
        cards = retrieve_local_fallback(
            "planted mango orchard saplings and received provincial subsidy",
            top_k=5,
        )
        assert cards
        keys = {c.scenario_key for c in cards}
        stds = set(multi_standard_summary(cards))
        assert "ias41_bearer_plant_exclusion_to_ias16" in keys
        assert {"IAS 41", "IAS 16"}.issubset(stds)
        assert any("grant" in k for k in keys)

    def test_harvested_wheat_transfer_to_ias2(self):
        cards = retrieve_local_fallback(
            "harvested wheat and stored grain in warehouse",
            top_k=4,
        )
        keys = {c.scenario_key for c in cards}
        assert "ias41_point_of_harvest_transfer_to_ias2" in keys
        assert "IAS 2" in multi_standard_summary(cards)

    def test_generator_overhaul_surfaces_ias16_repair_vs_overhaul(self):
        cards = retrieve_local_fallback("generator overhaul for 25000", top_k=3)
        assert cards[0].scenario_key == "ias16_repair_maintenance_vs_capital_overhaul"

    def test_urea_fertilizer_and_diesel_never_fixed_asset(self):
        cards = retrieve_local_fallback("bought urea fertilizer and diesel for farm", top_k=3)
        assert cards[0].scenario_key == "ias41_agricultural_inputs_consumables"
        assert "never" in cards[0].treatment_summary.lower()

    def test_newborn_calf_surfaces_procreation(self):
        cards = retrieve_local_fallback("newborn calf born on dairy farm", top_k=3)
        assert cards[0].scenario_key == "ias41_livestock_birth_and_herd_procreation"

    def test_milk_processed_into_cheese_surfaces_ias2_boundary(self):
        cards = retrieve_local_fallback("milk processed into cheese and yogurt", top_k=3)
        assert cards[0].scenario_key == "ias41_post_harvest_processing_vs_agriculture"

    def test_format_cards_for_prompt_is_compact_and_em_dash_free(self):
        cards = retrieve_local_fallback("mango orchard subsidy harvest wheat", top_k=4)
        rendered = format_cards_for_prompt(cards, max_chars=2500)
        assert "VERIFIED IFRS / IAS TREATMENT GUIDANCE" in rendered
        assert "\u2014" not in rendered and "\u2013" not in rendered
        assert len(rendered) <= 2550

    @pytest.mark.asyncio
    async def test_async_retrieve_degrades_gracefully_to_local_pack(self):
        cards = await retrieve_ifrs_knowledge(
            "generator repair vs overhaul",
            use_embeddings=False,
            allow_local_fallback=True,
        )
        assert cards
        assert cards[0].retrieval_source == "local_pack_fallback"
        assert cards[0].scenario_key == "ias16_repair_maintenance_vs_capital_overhaul"


class TestEmbeddingsNormalization:
    def test_l2_normalize_unit_length(self):
        out = l2_normalize([3.0, 4.0])
        assert round(sum(x * x for x in out), 6) == 1.0
        assert round(out[0], 6) == 0.6
        assert round(out[1], 6) == 0.8

    def test_embed_text_normalizes_for_sub_3072_dims(self):
        class _FakeModels:
            def embed_content(self, *, model, contents, config):
                assert model == "gemini-embedding-001"
                return SimpleNamespace(embeddings=[SimpleNamespace(values=[3.0, 4.0])])

        fake_client = SimpleNamespace(models=_FakeModels())
        vec = embed_text("IAS 41 bearer plant", task_type="RETRIEVAL_DOCUMENT", dimensions=1536, genai_client=fake_client)
        assert vec is not None
        assert round(sum(x * x for x in vec), 6) == 1.0


class TestPhase2PromptWiring:
    @pytest.mark.asyncio
    async def test_fetch_ifrs_prompt_guidance_returns_multi_standard_block(self):
        from app.services.ifrs_rag_service import fetch_ifrs_prompt_guidance

        block, stds = await fetch_ifrs_prompt_guidance(
            "planted mango orchard saplings and received provincial subsidy",
            use_embeddings=False,
            top_k=4,
        )
        assert "VERIFIED IFRS / IAS TREATMENT GUIDANCE" in block
        assert "\u2014" not in block and "\u2013" not in block
        assert "IAS 41" in stds and "IAS 16" in stds

    @pytest.mark.asyncio
    async def test_contextual_nature_injects_rag_into_llm_prompt(self, monkeypatch):
        from app.config import get_settings
        from app.contextual_nature import classify_contextual_nature

        captured = {}

        class _CaptureClient:
            async def generate_text_light(self, prompt: str):
                captured["prompt"] = prompt
                return (
                    '{"nature":"FIXED_ASSET","standard":"IAS 16","confidence":0.95,'
                    '"requires_clarification":false,"is_capitalized":true,'
                    '"reasoning":"Bearer plant orchard under IAS 16."}'
                )

        settings = get_settings()
        monkeypatch.setattr(settings, "llm_contextual_nature_enabled", True)
        await classify_contextual_nature(
            query="planted mango orchard saplings and received provincial subsidy",
            org_profile={"name": "Farm", "business_type": "AGRICULTURE"},
            catalog_items=[],
            asset_items=[],
            client=_CaptureClient(),
        )
        assert "VERIFIED IFRS / IAS TREATMENT GUIDANCE" in captured["prompt"]
        assert "Bearer Plants" in captured["prompt"]

    @pytest.mark.asyncio
    async def test_questionnaire_authoring_injects_ifrs_guidance(self):
        import json
        from app.questionnaire import author_questionnaire

        captured = {}

        class _CaptureClient:
            async def generate_text_light(self, prompt: str):
                captured["prompt"] = prompt
                return json.dumps({
                    "intro": "Need one quick detail to classify this generator work.",
                    "questions": [{
                        "field": "transaction_purpose",
                        "kind": "choice",
                        "question": "Does this generator overhaul restore normal running condition or extend its useful life?",
                        "options": [
                            {"value": "EXPENSE", "label": "Routine repair (Operating Expense)"},
                            {"value": "CAPITALIZE", "label": "Major overhaul extending life (Fixed Asset)"},
                        ],
                        "answer_hint": "repair or overhaul",
                        "why": "Decides expense vs asset.",
                    }],
                })

        q = await author_questionnaire(
            client=_CaptureClient(),
            user_request="generator overhaul for 25000",
            intent="record_expense",
            missing_fields=["transaction_purpose"],
        )
        assert q is not None
        assert "IFRS_TREATMENT_GUIDANCE" in captured["prompt"]
        assert "Routine Repair & Maintenance vs Capital Overhaul" in captured["prompt"]

    def test_llm_classification_build_prompt_includes_ifrs_guidance(self):
        from app.llm_classification import CandidateSet, build_prompt

        prompt = build_prompt(
            intent="record_purchase",
            entities={"item_description": "mango saplings"},
            message="planted mango orchard saplings",
            nature_hint=None,
            candidates=CandidateSet(accounts=[{"id": "a1", "code": "1510", "name": "Bearer Plants", "account_type": "ASSET"}]),
            ifrs_guidance="VERIFIED IFRS / IAS TREATMENT GUIDANCE:\n- IAS 41 / IAS 16 Bearer Plants",
        )
        assert "VERIFIED IFRS / IAS TREATMENT GUIDANCE:" in prompt
        assert prompt.index("VERIFIED IFRS / IAS TREATMENT GUIDANCE:") < prompt.index("CANDIDATES (id | code")


class TestPhase3StandardsRetrieval:
    def test_ias36_goodwill_impairment_reversal_prohibited(self):
        cards = retrieve_local_fallback("reverse goodwill impairment loss", top_k=3)
        assert any(c.scenario_key == "ias36_reversal_of_impairment_loss" for c in cards)

    def test_ifrs16_sale_and_leaseback(self):
        cards = retrieve_local_fallback("sold building and leased back sale and leaseback", top_k=3)
        assert cards[0].scenario_key == "ifrs16_sale_and_leaseback"
        assert "IFRS 15" in multi_standard_summary(cards)

    def test_ifrs15_customer_advance_contract_liability(self):
        cards = retrieve_local_fallback("customer advance deposit received before delivery", top_k=3)
        assert any(c.scenario_key == "ifrs15_customer_advances_and_contract_liabilities" for c in cards)

    def test_ias10_dividends_after_year_end(self):
        cards = retrieve_local_fallback("final dividend declared after year end", top_k=3)
        assert cards[0].scenario_key == "ias10_dividends_declared_after_year_end"

    def test_ias37_insurance_claim_contingent_asset(self):
        cards = retrieve_local_fallback("pending insurance claim reimbursement", top_k=3)
        assert cards[0].scenario_key == "ias37_contingent_assets_and_insurance_claims"
