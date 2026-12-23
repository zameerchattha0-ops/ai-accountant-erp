-- ============================================================================
-- 110: IFRS / IAS HYBRID RAG KNOWLEDGE BASE (pgvector + tsvector RRF)
-- ============================================================================
-- Stores original, structured IFRS/IAS scenario treatment cards (IAS 41,
-- IAS 16, IAS 2, and future Phase 3 standards) for multi-standard accounting
-- verification. Supports Reciprocal Rank Fusion (RRF) combining:
--   1. Semantic cosine similarity via pgvector (gemini-embedding-001, 1536d)
--   2. Lexical BM25-style tsvector + trigger phrase matching (works even when
--      no embedding key is configured)
--
-- Exposed to PostgREST through service-role-only public view & RPC to match
-- the migration 109 convention (PostgREST exposes `public`, not `ai`).
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;

CREATE TABLE IF NOT EXISTS ai.ifrs_knowledge_chunks (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scenario_key            text NOT NULL UNIQUE,
    standard                text NOT NULL,
    paragraph_refs          text[] NOT NULL DEFAULT '{}'::text[],
    cross_references        text[] NOT NULL DEFAULT '{}'::text[],
    title                   text NOT NULL,
    topic                   text NOT NULL,
    triggers                text[] NOT NULL DEFAULT '{}'::text[],
    recognition_tests       jsonb NOT NULL DEFAULT '[]'::jsonb,
    treatment_summary       text NOT NULL,
    journal_templates       jsonb NOT NULL DEFAULT '[]'::jsonb,
    clarification_questions jsonb NOT NULL DEFAULT '[]'::jsonb,
    pitfalls                jsonb NOT NULL DEFAULT '[]'::jsonb,
    jurisdiction            text NOT NULL DEFAULT 'GLOBAL',
    effective_from          date NOT NULL DEFAULT DATE '2024-01-01',
    source_citations        jsonb NOT NULL DEFAULT '[]'::jsonb,
    content_text            text NOT NULL,
    content_hash            text NOT NULL,
    fts                     tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(standard, '') || ' ' || coalesce(title, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(topic, '')), 'B') ||
        setweight(to_tsvector('english', coalesce(treatment_summary, '') || ' ' || coalesce(content_text, '')), 'C')
    ) STORED,
    embedding_model         text,
    embedding               extensions.vector(1536),
    is_active               boolean NOT NULL DEFAULT true,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now()
);

-- Indexes for fast hybrid retrieval
CREATE INDEX IF NOT EXISTS idx_ifrs_knowledge_embedding_hnsw
    ON ai.ifrs_knowledge_chunks
    USING hnsw (embedding extensions.vector_cosine_ops)
    WITH (m = 16, ef_construction = 64)
    WHERE embedding IS NOT NULL AND is_active = true;

CREATE INDEX IF NOT EXISTS idx_ifrs_knowledge_fts_gin
    ON ai.ifrs_knowledge_chunks
    USING gin (fts);

CREATE INDEX IF NOT EXISTS idx_ifrs_knowledge_cross_refs_gin
    ON ai.ifrs_knowledge_chunks
    USING gin (cross_references);

CREATE INDEX IF NOT EXISTS idx_ifrs_knowledge_triggers_gin
    ON ai.ifrs_knowledge_chunks
    USING gin (triggers);

CREATE INDEX IF NOT EXISTS idx_ifrs_knowledge_standard
    ON ai.ifrs_knowledge_chunks (standard)
    WHERE is_active = true;

-- Lock down base table; expose via service-role-only public view & RPC
ALTER TABLE ai.ifrs_knowledge_chunks ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE ai.ifrs_knowledge_chunks FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ai.ifrs_knowledge_chunks TO service_role;

CREATE OR REPLACE VIEW public.ai_ifrs_knowledge_chunks AS
SELECT
    id,
    scenario_key,
    standard,
    paragraph_refs,
    cross_references,
    title,
    topic,
    triggers,
    recognition_tests,
    treatment_summary,
    journal_templates,
    clarification_questions,
    pitfalls,
    jurisdiction,
    effective_from,
    source_citations,
    content_text,
    content_hash,
    embedding_model,
    embedding,
    is_active,
    created_at,
    updated_at
FROM ai.ifrs_knowledge_chunks;

REVOKE ALL ON TABLE public.ai_ifrs_knowledge_chunks FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.ai_ifrs_knowledge_chunks TO service_role;

-- Hybrid Reciprocal Rank Fusion (RRF) RPC
-- Accepts query_embedding as text so PostgREST callers never hit vector-type coercion issues.
CREATE OR REPLACE FUNCTION public.match_ifrs_knowledge(
    query_text       text,
    query_embedding  text DEFAULT NULL,
    standards_filter text[] DEFAULT NULL,
    top_k            integer DEFAULT 6,
    rrf_k            integer DEFAULT 60
)
RETURNS TABLE (
    scenario_key            text,
    standard                text,
    paragraph_refs          text[],
    cross_references        text[],
    title                   text,
    topic                   text,
    triggers                text[],
    recognition_tests       jsonb,
    treatment_summary       text,
    journal_templates       jsonb,
    clarification_questions jsonb,
    pitfalls                jsonb,
    jurisdiction            text,
    source_citations        jsonb,
    vector_score            double precision,
    lexical_score           double precision,
    rrf_score               double precision
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, ai, extensions
AS $$
DECLARE
    q_vec extensions.vector(1536);
    q_ts  tsquery;
    q_low text := lower(coalesce(query_text, ''));
    k_lim integer := GREATEST(1, LEAST(coalesce(top_k, 6), 25));
    k_rrf integer := GREATEST(1, coalesce(rrf_k, 60));
BEGIN
    IF query_embedding IS NOT NULL AND length(trim(query_embedding)) > 2 THEN
        q_vec := query_embedding::extensions.vector(1536);
    END IF;

    IF length(trim(coalesce(query_text, ''))) > 0 THEN
        q_ts := websearch_to_tsquery('english', query_text);
    END IF;

    RETURN QUERY
    WITH base AS (
        SELECT
            c.*,
            CASE
                WHEN q_vec IS NOT NULL AND c.embedding IS NOT NULL
                    THEN 1.0 - (c.embedding <=> q_vec)
                ELSE 0.0
            END::double precision AS v_score,
            (
                CASE
                    WHEN q_ts IS NOT NULL THEN ts_rank_cd(c.fts, q_ts)::double precision
                    ELSE 0.0
                END
                + COALESCE((
                    SELECT count(*)::double precision * 0.35
                    FROM unnest(c.triggers) AS trig
                    WHERE length(trig) >= 3 AND position(lower(trig) IN q_low) > 0
                ), 0.0)
            ) AS l_score
        FROM ai.ifrs_knowledge_chunks c
        WHERE c.is_active = true
          AND (
              standards_filter IS NULL
              OR array_length(standards_filter, 1) IS NULL
              OR c.standard = ANY(standards_filter)
              OR c.cross_references && standards_filter
          )
    ),
    ranked AS (
        SELECT
            b.*,
            CASE
                WHEN q_vec IS NOT NULL AND b.embedding IS NOT NULL
                    THEN row_number() OVER (ORDER BY b.v_score DESC)
                ELSE NULL
            END AS v_rank,
            CASE
                WHEN b.l_score > 0
                    THEN row_number() OVER (ORDER BY b.l_score DESC)
                ELSE NULL
            END AS l_rank
        FROM base b
    )
    SELECT
        r.scenario_key,
        r.standard,
        r.paragraph_refs,
        r.cross_references,
        r.title,
        r.topic,
        r.triggers,
        r.recognition_tests,
        r.treatment_summary,
        r.journal_templates,
        r.clarification_questions,
        r.pitfalls,
        r.jurisdiction,
        r.source_citations,
        r.v_score AS vector_score,
        r.l_score AS lexical_score,
        (
            COALESCE(1.0 / (k_rrf + r.v_rank), 0.0) +
            COALESCE(1.0 / (k_rrf + r.l_rank), 0.0)
        )::double precision AS rrf_score
    FROM ranked r
    WHERE r.v_rank IS NOT NULL OR r.l_rank IS NOT NULL
    ORDER BY rrf_score DESC, r.l_score DESC, r.v_score DESC
    LIMIT k_lim;
END;
$$;

REVOKE ALL ON FUNCTION public.match_ifrs_knowledge(text, text, text[], integer, integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.match_ifrs_knowledge(text, text, text[], integer, integer) TO service_role;
