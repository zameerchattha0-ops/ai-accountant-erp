"""Curated, original IFRS/IAS scenario treatment card packs.

All cards are original structured summaries citing public authoritative guides
(ICAP, ACCA, ICAEW, ICAI, IFRS Foundation) - never verbatim copyrighted IFRS
standard text. Zero em-dashes or en-dashes allowed in any text field.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence

from app.data.ifrs_packs.ias02_inventories import IAS02_CARDS
from app.data.ifrs_packs.ias10_events_after import IAS10_CARDS
from app.data.ifrs_packs.ias16_ppe import IAS16_CARDS
from app.data.ifrs_packs.ias36_impairment import IAS36_CARDS
from app.data.ifrs_packs.ias37_provisions import IAS37_CARDS
from app.data.ifrs_packs.ias41_agriculture import IAS41_CARDS
from app.data.ifrs_packs.ifrs15_revenue import IFRS15_CARDS
from app.data.ifrs_packs.ifrs16_leases import IFRS16_CARDS

ALL_PACK_CARDS: List[Dict[str, Any]] = [
    *IAS41_CARDS,
    *IAS16_CARDS,
    *IAS02_CARDS,
    *IAS36_CARDS,
    *IFRS16_CARDS,
    *IFRS15_CARDS,
    *IAS10_CARDS,
    *IAS37_CARDS,
]


def build_content_text(card: Dict[str, Any]) -> str:
    """Canonical text representation for embeddings and Postgres tsvector."""
    parts = [
        f"Standard: {card['standard']}",
        f"Paragraphs: {', '.join(card.get('paragraph_refs') or [])}",
        f"Cross-references: {', '.join(card.get('cross_references') or [])}",
        f"Title: {card['title']}",
        f"Topic: {card['topic']}",
        f"Triggers: {', '.join(card.get('triggers') or [])}",
        f"Treatment: {card['treatment_summary']}",
    ]
    tests = card.get("recognition_tests") or []
    if tests:
        parts.append("Recognition tests: " + " | ".join(str(t) for t in tests))
    pitfalls = card.get("pitfalls") or []
    if pitfalls:
        parts.append("Pitfalls: " + " | ".join(str(p) for p in pitfalls))
    journals = card.get("journal_templates") or []
    if journals:
        j_strs = [
            f"{j.get('label', '')}: Dr {j.get('debit', '')} / Cr {j.get('credit', '')}"
            for j in journals
            if isinstance(j, dict)
        ]
        if j_strs:
            parts.append("Journals: " + " ; ".join(j_strs))
    return "\n".join(parts)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def load_cards(standards: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
    """Return normalized cards (optionally filtered by standard names)."""
    allowed = None
    if standards:
        _aliases = {
            "IAS02": "IAS 2", "IAS2": "IAS 2",
            "IAS10": "IAS 10", "IAS16": "IAS 16",
            "IAS36": "IAS 36", "IAS37": "IAS 37",
            "IAS41": "IAS 41",
            "IFRS15": "IFRS 15", "IFRS16": "IFRS 16",
        }
        allowed = {_aliases.get(s.strip().upper(), s.strip().upper()) for s in standards if s.strip()}
    out: List[Dict[str, Any]] = []
    for raw in ALL_PACK_CARDS:
        std_norm = str(raw["standard"]).strip().upper()
        xrefs_norm = {str(x).strip().upper() for x in (raw.get("cross_references") or [])}
        if allowed and std_norm not in allowed and not (xrefs_norm & allowed):
            continue
        card = dict(raw)
        card["content_text"] = build_content_text(card)
        card["content_hash"] = content_hash(card["content_text"])
        out.append(card)
    return out


def assert_no_em_dashes(value: Any, path: str = "root") -> None:
    """Validation helper ensuring zero em-dashes or en-dashes in any pack card."""
    if isinstance(value, str):
        if "\u2014" in value or "\u2013" in value:
            raise ValueError(f"Em-dash/en-dash found at {path}: {value[:80]!r}")
    elif isinstance(value, dict):
        for k, v in value.items():
            assert_no_em_dashes(v, f"{path}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            assert_no_em_dashes(item, f"{path}[{i}]")


def dump_card_compact(card: Dict[str, Any]) -> str:
    return json.dumps(
        {
            "scenario_key": card["scenario_key"],
            "standard": card["standard"],
            "cross_references": card.get("cross_references", []),
            "title": card["title"],
            "treatment_summary": card["treatment_summary"],
            "journal_templates": card.get("journal_templates", []),
            "clarification_questions": card.get("clarification_questions", []),
            "pitfalls": card.get("pitfalls", []),
        },
        ensure_ascii=True,
    )
