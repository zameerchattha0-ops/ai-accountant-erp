r"""Idempotent CLI seeder for the IFRS/IAS Hybrid RAG knowledge base.

Usage:
    .\venv\Scripts\python.exe scripts/seed_ifrs_rag.py --dry-run
    .\venv\Scripts\python.exe scripts/seed_ifrs_rag.py --standards IAS41,IAS16,IAS2
    .\venv\Scripts\python.exe scripts/seed_ifrs_rag.py --no-embeddings
    .\venv\Scripts\python.exe scripts/seed_ifrs_rag.py --force
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.data.ifrs_packs import assert_no_em_dashes, load_cards
from app.services.ifrs_rag_service import sync_cards_to_db


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed IFRS/IAS scenario cards into Supabase pgvector RAG")
    parser.add_argument("--standards", default="", help="Comma-separated filter e.g. IAS41,IAS16,IAS2")
    parser.add_argument("--no-embeddings", action="store_true", help="Upsert lexical cards without calling Gemini embeddings")
    parser.add_argument("--force", action="store_true", help="Re-upsert and re-embed unchanged cards")
    parser.add_argument("--dry-run", action="store_true", help="Validate cards without writing to DB")
    args = parser.parse_args()

    stds = [s.strip() for s in args.standards.split(",") if s.strip()] or None
    cards = load_cards(standards=stds)
    for card in cards:
        assert_no_em_dashes(card, card["scenario_key"])

    print(f"Loaded & validated {len(cards)} IFRS/IAS cards (zero em-dashes).")
    stats = sync_cards_to_db(
        cards,
        compute_embeddings=not args.no_embeddings,
        force=args.force,
        dry_run=args.dry_run,
    )
    print(f"Sync stats: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
