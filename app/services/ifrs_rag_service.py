"""Hybrid IFRS/IAS RAG Service (Supabase pgvector + tsvector RRF + offline fallback).

Retrieves structured, cross-referenced IFRS/IAS scenario treatment cards
(IAS 41, IAS 16, IAS 2, and future Phase 3 standards) for multi-standard
accounting verification.

Embedding model: `gemini-embedding-001` (output_dimensionality=1536, L2-normalized
since < 3072 dims). Uses `google-genai` SDK already installed in requirements.txt.
Degrades cleanly to Postgres lexical/tsvector search (or local Python pack scoring
offline) when no Gemini API key or DB connection is available.
"""
from __future__ import annotations

import asyncio
import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

import structlog

from app.data.ifrs_packs import load_cards

log = structlog.get_logger(__name__)

EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIM = 1536
_DASH_SPACED_RE = re.compile(r"\s+[\u2014\u2013]\s+")
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _clean_dashes(text: str) -> str:
    if "\u2014" not in text and "\u2013" not in text:
        return text
    return _DASH_SPACED_RE.sub(" - ", text).replace("\u2014", "-").replace("\u2013", "-")


def l2_normalize(vec: Sequence[float]) -> List[float]:
    """L2-normalize a vector (required for gemini-embedding-001 dims < 3072)."""
    norm = math.sqrt(sum(float(x) * float(x) for x in vec))
    if norm <= 0.0:
        return [float(x) for x in vec]
    return [float(x) / norm for x in vec]


def format_pgvector(vec: Sequence[float]) -> str:
    """Format a float sequence as a Postgres pgvector literal."""
    return "[" + ",".join(f"{float(x):.8f}" for x in vec) + "]"


@dataclass
class IfrsRetrievedCard:
    scenario_key: str
    standard: str
    title: str
    topic: str
    treatment_summary: str
    paragraph_refs: List[str] = field(default_factory=list)
    cross_references: List[str] = field(default_factory=list)
    triggers: List[str] = field(default_factory=list)
    recognition_tests: List[str] = field(default_factory=list)
    journal_templates: List[Dict[str, Any]] = field(default_factory=list)
    clarification_questions: List[Dict[str, Any]] = field(default_factory=list)
    pitfalls: List[str] = field(default_factory=list)
    jurisdiction: str = "GLOBAL"
    source_citations: List[Dict[str, Any]] = field(default_factory=list)
    vector_score: float = 0.0
    lexical_score: float = 0.0
    rrf_score: float = 0.0
    retrieval_source: str = "hybrid_db"

    @classmethod
    def from_dict(cls, row: Dict[str, Any], *, source: str = "hybrid_db") -> "IfrsRetrievedCard":
        return cls(
            scenario_key=str(row.get("scenario_key") or ""),
            standard=str(row.get("standard") or ""),
            title=_clean_dashes(str(row.get("title") or "")),
            topic=str(row.get("topic") or ""),
            treatment_summary=_clean_dashes(str(row.get("treatment_summary") or "")),
            paragraph_refs=list(row.get("paragraph_refs") or []),
            cross_references=list(row.get("cross_references") or []),
            triggers=list(row.get("triggers") or []),
            recognition_tests=[_clean_dashes(str(x)) for x in (row.get("recognition_tests") or [])],
            journal_templates=list(row.get("journal_templates") or []),
            clarification_questions=list(row.get("clarification_questions") or []),
            pitfalls=[_clean_dashes(str(x)) for x in (row.get("pitfalls") or [])],
            jurisdiction=str(row.get("jurisdiction") or "GLOBAL"),
            source_citations=list(row.get("source_citations") or []),
            vector_score=float(row.get("vector_score") or 0.0),
            lexical_score=float(row.get("lexical_score") or 0.0),
            rrf_score=float(row.get("rrf_score") or 0.0),
            retrieval_source=source,
        )


def embed_text(
    text: str,
    *,
    task_type: str = "RETRIEVAL_QUERY",
    dimensions: int = EMBEDDING_DIM,
    api_key: Optional[str] = None,
    genai_client: Any = None,
) -> Optional[List[float]]:
    """Generate an L2-normalized Gemini embedding vector, or None if unavailable."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    try:
        if genai_client is None:
            key = api_key
            if not key:
                from app.database import get_gemini_api_key

                key = get_gemini_api_key()
            from google import genai

            genai_client = genai.Client(api_key=key)

        from google.genai import types

        resp = genai_client.models.embed_content(
            model=EMBEDDING_MODEL,
            contents=cleaned,
            config=types.EmbedContentConfig(
                task_type=task_type,
                output_dimensionality=dimensions,
            ),
        )
        values = resp.embeddings[0].values
        return l2_normalize(values) if dimensions < 3072 else [float(x) for x in values]
    except Exception as exc:  # noqa: BLE001 - graceful fallback to lexical search
        log.warning("ifrs_rag.embed_unavailable", error=str(exc)[:160])
        return None


def _score_local_card(query_low: str, query_tokens: set[str], card: Dict[str, Any]) -> float:
    """Deterministic lexical scorer over in-memory pack cards (offline fallback)."""
    score = 0.0
    for trig in card.get("triggers") or []:
        t_low = str(trig).lower().strip()
        if len(t_low) >= 3 and t_low in query_low:
            score += 2.5 + (0.4 * len(t_low.split()))
        elif t_low:
            t_toks = set(_TOKEN_RE.findall(t_low))
            overlap = t_toks & query_tokens
            if overlap:
                score += 0.6 * len(overlap)

    title_toks = set(_TOKEN_RE.findall(str(card.get("title") or "").lower()))
    summary_toks = set(_TOKEN_RE.findall(str(card.get("treatment_summary") or "").lower()))
    std_low = str(card.get("standard") or "").lower()
    if std_low and std_low in query_low:
        score += 3.0
    for xref in card.get("cross_references") or []:
        if str(xref).lower() in query_low:
            score += 1.5
    score += 0.8 * len(title_toks & query_tokens)
    score += 0.15 * len(summary_toks & query_tokens)
    return score


def retrieve_local_fallback(
    query: str,
    *,
    standards: Optional[Sequence[str]] = None,
    top_k: int = 5,
) -> List[IfrsRetrievedCard]:
    """Search bundled Python IFRS packs without requiring DB or embedding API."""
    q_low = (query or "").lower()
    q_tokens = {t for t in _TOKEN_RE.findall(q_low) if len(t) >= 3}
    cards = load_cards(standards=standards)
    scored: List[tuple[float, Dict[str, Any]]] = []
    for card in cards:
        s = _score_local_card(q_low, q_tokens, card)
        if s > 0:
            scored.append((s, card))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [
        IfrsRetrievedCard.from_dict(
            {**card, "lexical_score": round(s, 4), "rrf_score": round(s, 4)},
            source="local_pack_fallback",
        )
        for s, card in scored[: max(1, top_k)]
    ]


async def retrieve_ifrs_knowledge(
    query: str,
    *,
    standards: Optional[Sequence[str]] = None,
    org_context: str = "",
    top_k: int = 5,
    use_embeddings: bool = True,
    allow_local_fallback: bool = True,
) -> List[IfrsRetrievedCard]:
    """Hybrid pgvector + tsvector RRF retrieval with clean local fallback."""
    combined_query = f"{query} {org_context}".strip() if org_context else (query or "").strip()
    if not combined_query:
        return []

    vec_literal: Optional[str] = None
    if use_embeddings:
        vec = await asyncio.to_thread(embed_text, combined_query, task_type="RETRIEVAL_QUERY")
        if vec is not None:
            vec_literal = format_pgvector(vec)

    try:
        from app.database import get_service_client

        def _rpc() -> List[Dict[str, Any]]:
            client = get_service_client()
            resp = client.rpc(
                "match_ifrs_knowledge",
                {
                    "query_text": combined_query,
                    "query_embedding": vec_literal,
                    "standards_filter": list(standards) if standards else None,
                    "top_k": top_k,
                    "rrf_k": 60,
                },
            ).execute()
            return list(resp.data or [])

        rows = await asyncio.to_thread(_rpc)
        if rows:
            src = "hybrid_db" if vec_literal else "lexical_db"
            return [IfrsRetrievedCard.from_dict(r, source=src) for r in rows]
    except Exception as exc:  # noqa: BLE001 - safe degradation
        log.warning("ifrs_rag.db_retrieve_failed", error=str(exc)[:180])

    if allow_local_fallback:
        return retrieve_local_fallback(combined_query, standards=standards, top_k=top_k)
    return []


def multi_standard_summary(cards: Sequence[IfrsRetrievedCard]) -> List[str]:
    """Ordered unique list of all primary and cross-referenced IFRS/IAS standards."""
    seen: List[str] = []
    for c in cards:
        for s in [c.standard, *(c.cross_references or [])]:
            norm = str(s or "").strip()
            if norm and norm not in seen:
                seen.append(norm)
    return seen


def format_cards_for_prompt(
    cards: Sequence[IfrsRetrievedCard],
    *,
    max_chars: int = 4200,
) -> str:
    """Compact, em-dash-free RAG context block for LLM reasoning prompts."""
    if not cards:
        return ""
    lines = [
        "VERIFIED IFRS / IAS TREATMENT GUIDANCE (check ALL referenced standards before deciding):",
        f"Relevant standards: {', '.join(multi_standard_summary(cards))}",
    ]
    used = sum(len(x) + 1 for x in lines)
    for idx, c in enumerate(cards, start=1):
        xref_txt = f" | Cross-refs: {', '.join(c.cross_references)}" if c.cross_references else ""
        j_txt = "; ".join(
            f"{j.get('label', '')}: Dr {j.get('debit', '')} / Cr {j.get('credit', '')}"
            for j in (c.journal_templates or [])[:2]
            if isinstance(j, dict)
        )
        block = [
            f"[{idx}] {c.standard} - {c.title}{xref_txt}",
            f"    Treatment: {c.treatment_summary}",
        ]
        if j_txt:
            block.append(f"    Journals: {j_txt}")
        if c.pitfalls:
            block.append(f"    Avoid: {c.pitfalls[0]}")
        rendered = "\n".join(_clean_dashes(b) for b in block)
        if used + len(rendered) + 1 > max_chars:
            break
        lines.append(rendered)
        used += len(rendered) + 1
    return "\n".join(lines)


async def fetch_ifrs_prompt_guidance(
    query: str,
    *,
    org_context: str = "",
    standards: Optional[Sequence[str]] = None,
    top_k: int = 4,
    max_chars: int = 3200,
    timeout: float = 3.0,
    use_embeddings: bool = True,
) -> tuple[str, List[str]]:
    """Fail-safe helper returning (formatted_guidance_text, standards_list) for LLM prompts."""
    if not (query or "").strip():
        return "", []
    try:
        cards = await asyncio.wait_for(
            retrieve_ifrs_knowledge(
                query,
                standards=standards,
                org_context=org_context,
                top_k=top_k,
                use_embeddings=use_embeddings,
                allow_local_fallback=True,
            ),
            timeout=timeout,
        )
        if not cards:
            return "", []
        return format_cards_for_prompt(cards, max_chars=max_chars), multi_standard_summary(cards)
    except Exception as exc:  # noqa: BLE001 - never block agent execution on RAG lookup
        log.warning("ifrs_rag.prompt_guidance_skipped", error=str(exc)[:160])
        return "", []


def sync_cards_to_db(
    cards: Sequence[Dict[str, Any]],
    *,
    compute_embeddings: bool = True,
    force: bool = False,
    dry_run: bool = False,
) -> Dict[str, int]:
    """Idempotently upsert IFRS scenario cards (and optional Gemini embeddings) into Supabase."""
    from datetime import datetime, timezone

    from app.database import get_service_client

    stats = {"total": len(cards), "upserted": 0, "embedded": 0, "skipped_unchanged": 0}
    if dry_run:
        return stats

    client = get_service_client()
    existing_resp = (
        client.table("ai_ifrs_knowledge_chunks")
        .select("scenario_key,content_hash,embedding_model")
        .execute()
    )
    existing_by_key = {
        r["scenario_key"]: r for r in (existing_resp.data or []) if r.get("scenario_key")
    }

    now_iso = datetime.now(timezone.utc).isoformat()
    for card in cards:
        skey = card["scenario_key"]
        prev = existing_by_key.get(skey)
        same_hash = (
            prev is not None
            and prev.get("content_hash") == card["content_hash"]
            and (not compute_embeddings or prev.get("embedding_model") == EMBEDDING_MODEL)
        )
        if same_hash and not force:
            stats["skipped_unchanged"] += 1
            continue

        payload: Dict[str, Any] = {
            "scenario_key": skey,
            "standard": card["standard"],
            "paragraph_refs": list(card.get("paragraph_refs") or []),
            "cross_references": list(card.get("cross_references") or []),
            "title": _clean_dashes(card["title"]),
            "topic": card["topic"],
            "triggers": list(card.get("triggers") or []),
            "recognition_tests": list(card.get("recognition_tests") or []),
            "treatment_summary": _clean_dashes(card["treatment_summary"]),
            "journal_templates": list(card.get("journal_templates") or []),
            "clarification_questions": list(card.get("clarification_questions") or []),
            "pitfalls": list(card.get("pitfalls") or []),
            "jurisdiction": card.get("jurisdiction") or "GLOBAL",
            "effective_from": card.get("effective_from") or "2024-01-01",
            "source_citations": list(card.get("source_citations") or []),
            "content_text": _clean_dashes(card["content_text"]),
            "content_hash": card["content_hash"],
            "is_active": True,
            "updated_at": now_iso,
        }
        if compute_embeddings:
            vec = embed_text(card["content_text"], task_type="RETRIEVAL_DOCUMENT")
            if vec is not None:
                payload["embedding_model"] = EMBEDDING_MODEL
                payload["embedding"] = format_pgvector(vec)
                stats["embedded"] += 1

        client.table("ai_ifrs_knowledge_chunks").upsert(
            payload, on_conflict="scenario_key"
        ).execute()
        stats["upserted"] += 1
    return stats
