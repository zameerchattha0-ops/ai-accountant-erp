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
    def test_all_packs_have_40_unique_valid_cards_and_zero_em_dashes(self):
        cards = load_cards()
        assert len(cards) == 40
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
