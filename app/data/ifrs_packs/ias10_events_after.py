"""IAS 10 Events After the Reporting Period scenario treatment cards (zero em-dashes)."""
from __future__ import annotations

from typing import Any, Dict, List

_ACCA_IAS10 = {
    "source": "ACCA Technical Articles (IAS 10 Events After Reporting Period)",
    "url": "https://www.accaglobal.com/",
}
_IFRS_IAS10 = {
    "source": "IFRS Foundation - IAS 10 (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-10-events-after-the-reporting-period/",
}

IAS10_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ias10_adjusting_vs_non_adjusting_test",
        "standard": "IAS 10",
        "paragraph_refs": ["IAS 10.3", "IAS 10.8", "IAS 10.10"],
        "cross_references": ["IAS 37"],
        "title": "Adjusting vs Non-Adjusting Events After Year-End",
        "topic": "classification",
        "triggers": [
            "after year end", "post balance sheet", "subsequent event", "adjusting event",
            "non-adjusting event", "ias 10", "after reporting date",
        ],
        "recognition_tests": [
            "Did the event happen between the reporting period end date and the date financial statements are authorized for issue?",
            "Did the underlying condition ALREADY exist at the reporting date (adjusting) or arise after (non-adjusting)?",
        ],
        "treatment_summary": (
            "Adjust the financial statements for events providing evidence of conditions that EXISTED at the "
            "reporting date (IAS 10.8). Do NOT adjust for conditions arising AFTER year-end (IAS 10.10); instead "
            "disclose material non-adjusting events in the notes."
        ),
        "journal_templates": [
            {"label": "Adjusting event recorded in closing period", "debit": "Expense / Loss / Liability adjustment", "credit": "Asset / Receivable / Provision"},
        ],
        "clarification_questions": [
            {
                "field": "note",
                "question": "Did the underlying condition already exist before year-end (adjusting entry), or did it happen strictly after year-end (note disclosure only)?",
                "options": [
                    {"value": "ADJUSTING", "label": "Condition existed at year-end (Adjust closing books, IAS 10.8)"},
                    {"value": "NON_ADJUSTING", "label": "Arose after year-end (Disclose only, IAS 10.10)"},
                ],
            }
        ],
        "pitfalls": [
            "Do not book non-adjusting post-year-end fires/floods into the closed year P&L.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS10, _ACCA_IAS10],
    },
    {
        "scenario_key": "ias10_customer_bankruptcy_and_bad_debt",
        "standard": "IAS 10",
        "paragraph_refs": ["IAS 10.9(b)"],
        "cross_references": ["IFRS 9"],
        "title": "Customer Bankruptcy or Insolvency After Year-End",
        "topic": "adjusting_examples",
        "triggers": [
            "customer bankrupt", "debtor insolvent", "bad debt after year end",
            "customer liquidated", "receivable uncollectible",
        ],
        "recognition_tests": [
            "Was the receivable balance already outstanding at year-end? (Bankruptcy usually confirms pre-existing loss.)",
        ],
        "treatment_summary": (
            "A customer's bankruptcy after the reporting date generally confirms that a credit loss already "
            "existed at year-end (IAS 10.9(b)). Adjust the year-end allowance / write-off for that receivable."
        ),
        "journal_templates": [
            {"label": "Adjust year-end bad debt allowance", "debit": "Impairment Loss / Bad Debt Expense (P&L)", "credit": "Allowance for Expected Credit Losses / AR"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Contrast with a debtor's sudden post-year-end uninsured factory fire (non-adjusting!).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS10, _ACCA_IAS10],
    },
    {
        "scenario_key": "ias10_inventory_sold_below_cost_post_year_end",
        "standard": "IAS 10",
        "paragraph_refs": ["IAS 10.9(b)"],
        "cross_references": ["IAS 2"],
        "title": "Sale of Year-End Inventory Below Cost After Reporting Date",
        "topic": "adjusting_examples",
        "triggers": [
            "sold stock below cost", "post year end sale nrv", "inventory nrv evidence",
        ],
        "recognition_tests": [
            "Was the inventory held at year-end and sold shortly after for less than carrying amount (evidence of NRV at year-end)?",
        ],
        "treatment_summary": (
            "Post-year-end sale of inventory below cost provides adjusting evidence of NRV at the reporting date "
            "(IAS 2 + IAS 10.9(b)). Write down closing inventory to realized NRV in the closing period."
        ),
        "journal_templates": [
            {"label": "Adjust closing inventory NRV", "debit": "Inventory Write-Down / COGS (P&L)", "credit": "Inventory / NRV Allowance"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not adjust if the price drop was caused purely by a new catastrophe occurring after year-end.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS10],
    },
    {
        "scenario_key": "ias10_court_case_settlement_post_year_end",
        "standard": "IAS 10",
        "paragraph_refs": ["IAS 10.9(a)"],
        "cross_references": ["IAS 37"],
        "title": "Court Case Settlement After Year-End",
        "topic": "adjusting_examples",
        "triggers": [
            "court ruling after year end", "lawsuit settled", "legal judgment",
            "tax penalty finalized", "litigation settlement",
        ],
        "recognition_tests": [
            "Did the claim/event giving rise to the lawsuit occur on or before the reporting date?",
        ],
        "treatment_summary": (
            "Settlement of a court case after year-end confirming a present obligation existed at the reporting date "
            "is an ADJUSTING event: recognize or update the IAS 37 provision/liability in the closing period."
        ),
        "journal_templates": [
            {"label": "Adjust year-end legal provision", "debit": "Legal / Litigation Expense (P&L)", "credit": "Provision / Payable (IAS 37)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "If the lawsuit arose purely from an incident occurring after year-end, it is non-adjusting.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS10, _ACCA_IAS10],
    },
    {
        "scenario_key": "ias10_dividends_declared_after_year_end",
        "standard": "IAS 10",
        "paragraph_refs": ["IAS 10.12", "IAS 10.13"],
        "cross_references": [],
        "title": "Dividends Declared After the Reporting Period (Never a Liability)",
        "topic": "non_adjusting_examples",
        "triggers": [
            "dividend declared", "proposed dividend", "final dividend", "dividend after year end",
        ],
        "recognition_tests": [
            "Was the dividend declared/approved AFTER the reporting date?",
        ],
        "treatment_summary": (
            "Dividends declared AFTER the reporting period are NOT recognized as a liability at year-end (IAS 10.12) "
            "because no present obligation existed at that date. Disclose them in the notes only."
        ),
        "journal_templates": [
            {"label": "Record dividend when actually approved/declared (next period)", "debit": "Retained Earnings", "credit": "Dividend Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never accrue a proposed final dividend as a liability in the prior year's balance sheet.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS10],
    },
    {
        "scenario_key": "ias10_going_concern_and_fraud_errors",
        "standard": "IAS 10",
        "paragraph_refs": ["IAS 10.9(e)", "IAS 10.14"],
        "cross_references": ["IAS 1", "IAS 8"],
        "title": "Fraud/Errors Discovered & Going Concern Deterioration",
        "topic": "going_concern_fraud",
        "triggers": [
            "fraud discovered", "error discovered after year end", "going concern",
            "cease trading", "major fire after year end", "liquidation",
        ],
        "recognition_tests": [
            "Does a post-year-end event (even non-adjusting like a major fire) indicate going concern is no longer appropriate?",
        ],
        "treatment_summary": (
            "Discovery of fraud or errors showing financial statements were incorrect is ALWAYS an adjusting event "
            "(IAS 10.9(e)). Furthermore, even a non-adjusting catastrophe requires abandoning the going-concern "
            "basis if management intends to liquidate or has no realistic alternative (IAS 10.14)."
        ),
        "journal_templates": [
            {"label": "Correct discovered fraud/error", "debit": "Loss / Error Correction", "credit": "Overstated Asset / Liability"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Going-concern deterioration overrides the normal non-adjusting rule.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS10, _ACCA_IAS10],
    },
]
