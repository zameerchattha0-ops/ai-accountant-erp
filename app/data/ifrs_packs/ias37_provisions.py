"""IAS 37 Provisions, Contingent Liabilities and Contingent Assets cards (zero em-dashes)."""
from __future__ import annotations

from typing import Any, Dict, List

_ICAEW_IAS37 = {
    "source": "ICAEW Technical Factsheets (IAS 37 Provisions)",
    "url": "https://www.icaew.com/technical/corporate-reporting/ifrs",
}
_ICAI_IAS37 = {
    "source": "ICAI Educational Material on Ind AS 37 (Provisions)",
    "url": "https://www.icai.org/",
}
_IFRS_IAS37 = {
    "source": "IFRS Foundation - IAS 37 (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-37-provisions-contingent-liabilities-and-contingent-assets/",
}

IAS37_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ias37_provision_three_criteria",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.14", "IAS 37.15", "IAS 37.23"],
        "cross_references": ["IAS 10"],
        "title": "Provision Recognition (3 Strict Criteria) vs Contingent Liability",
        "topic": "recognition",
        "triggers": [
            "provision", "contingent liability", "lawsuit", "legal claim",
            "expected penalty", "tax demand", "dispute liability", "ias 37",
        ],
        "recognition_tests": [
            "1. Present legal or constructive obligation from a past event?",
            "2. Probable outflow of economic resources (> 50% chance)?",
            "3. Reliable estimate of the amount can be made?",
        ],
        "treatment_summary": (
            "Recognize a Provision ONLY when ALL 3 criteria hold: present obligation from past event, probable "
            "(> 50%) outflow, and reliable estimate. If possible (<= 50%) or unmeasurable, disclose a Contingent "
            "Liability in notes only (do NOT book a liability). If remote, ignore completely."
        ),
        "journal_templates": [
            {"label": "Recognize provision (all 3 criteria met)", "debit": "Provision Expense (e.g. Legal / Warranty, P&L)", "credit": "Provision Liability (IAS 37)"},
        ],
        "clarification_questions": [
            {
                "field": "note",
                "question": "How likely is the payout for this claim or obligation?",
                "options": [
                    {"value": "PROBABLE", "label": "Probable > 50% (Book Provision on Balance Sheet, IAS 37.14)"},
                    {"value": "POSSIBLE", "label": "Possible <= 50% (Disclose note only, no journal)"},
                    {"value": "REMOTE", "label": "Remote chance (No entry or note needed)"},
                ],
            }
        ],
        "pitfalls": [
            "Never create general 'rainy day' reserves for vague future losses or future operating costs.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS37, _ICAEW_IAS37],
    },
    {
        "scenario_key": "ias37_contingent_assets_and_insurance_claims",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.31", "IAS 37.33", "IAS 37.35", "IAS 37.53"],
        "cross_references": ["IAS 41", "IAS 16"],
        "title": "Contingent Assets & Insurance Claims (Virtually Certain Test)",
        "topic": "contingent_assets",
        "triggers": [
            "insurance claim", "contingent asset", "pending lawsuit win",
            "expected compensation", "reimbursement claim",
        ],
        "recognition_tests": [
            "Is receipt of the claim/compensation VIRTUALLY CERTAIN (e.g. insurer approved payout in writing)?",
        ],
        "treatment_summary": (
            "Asymmetric prudence applies: NEVER recognize a Contingent Asset until inflow is VIRTUALLY CERTAIN "
            "(disclose in notes only if probable). Same for insurance reimbursements (IAS 37.53): record separately "
            "as a receivable, never netted against the related provision on the balance sheet."
        ),
        "journal_templates": [
            {"label": "Insurance claim virtually certain (approved)", "debit": "Insurance Claim Receivable", "credit": "Insurance Recovery / Other Income (P&L)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not book an unapproved insurance claim as income when filing the claim.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS37, _ICAI_IAS37],
    },
    {
        "scenario_key": "ias37_best_estimate_and_discounting",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.36", "IAS 37.39", "IAS 37.45", "IAS 37.60"],
        "cross_references": [],
        "title": "Best Estimate Measurement & Unwinding of Discount",
        "topic": "measurement",
        "triggers": [
            "expected value provision", "single obligation estimate", "discount provision",
            "unwinding discount", "long term provision",
        ],
        "recognition_tests": [
            "Large population of items (e.g. warranties) -> expected value weighted average.",
            "Single obligation (e.g. one lawsuit) -> individual most likely outcome (adjusted for skew).",
            "Time value material -> discount at pre-tax rate; unwind into Finance Cost each period.",
        ],
        "treatment_summary": (
            "Use expected value for large homogeneous populations (warranties) and most-likely outcome for a "
            "single obligation (litigation). When time value is material, discount to PV and unwind annually "
            "through Finance Cost (never Operating Expense)."
        ),
        "journal_templates": [
            {"label": "Annual unwinding of discount", "debit": "Finance Cost / Interest Expense (P&L)", "credit": "Provision Liability (IAS 37.60)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Always unwind provision discounting as Finance Cost, not administrative expense.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS37, _ICAEW_IAS37],
    },
    {
        "scenario_key": "ias37_product_warranty_provision",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.14", "IAS 37.39"],
        "cross_references": ["IFRS 15"],
        "title": "Assurance-Type Product Warranty Provision",
        "topic": "warranty",
        "triggers": [
            "warranty provision", "defect claim reserve", "after sales repair provision",
        ],
        "recognition_tests": [
            "Standard defect-assurance warranty (not an optional extended service warranty under IFRS 15)?",
        ],
        "treatment_summary": (
            "Recognize a Warranty Provision at sale using historical defect rate x sales (expected value). "
            "Charge actual warranty repair costs against the provision (not double-expensed to P&L)."
        ),
        "journal_templates": [
            {"label": "Accrue warranty provision", "debit": "Warranty Expense (P&L)", "credit": "Warranty Provision Liability"},
            {"label": "Pay actual warranty claim", "debit": "Warranty Provision Liability", "credit": "Cash / Bank / Parts Inventory"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not expense actual claims directly to P&L without drawing down the existing warranty provision.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAI_IAS37, _IFRS_IAS37],
    },
    {
        "scenario_key": "ias37_onerous_contracts",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.66", "IAS 37.68", "IAS 37.69"],
        "cross_references": ["IAS 36", "IFRS 15", "IAS 41"],
        "title": "Onerous Contracts (Unavoidable Costs Exceed Benefits)",
        "topic": "onerous_contracts",
        "triggers": [
            "onerous contract", "loss making contract", "penalty to cancel lease",
            "fixed contract loss", "cost exceeds revenue contract",
        ],
        "recognition_tests": [
            "Before booking an onerous provision, recognize any impairment loss on assets dedicated to that contract (IAS 36).",
            "Unavoidable cost = LOWER of (cost of fulfilling contract, including direct + incremental allocated costs) and (compensation/penalty to exit).",
        ],
        "treatment_summary": (
            "If unavoidable costs of meeting a contract exceed expected economic benefits, recognize a provision "
            "for the net present obligation (lower of fulfillment cost vs cancellation penalty), AFTER impairing "
            "any dedicated assets first."
        ),
        "journal_templates": [
            {"label": "Onerous contract loss", "debit": "Onerous Contract Loss (P&L)", "credit": "Onerous Contract Provision"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Include BOTH incremental costs AND directly allocated costs (e.g. depreciation of machine used) in fulfillment cost (2022 IAS 37 amendment).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS37, _ICAEW_IAS37],
    },
    {
        "scenario_key": "ias37_restructuring_provisions",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.72", "IAS 37.80", "IAS 37.81"],
        "cross_references": ["IAS 19"],
        "title": "Restructuring Provisions (Detailed Plan + Announcement Test)",
        "topic": "restructuring",
        "triggers": [
            "restructuring provision", "branch closure", "downsizing", "redundancy provision",
            "staff layoff cost", "reorganization reserve",
        ],
        "recognition_tests": [
            "Detailed formal plan in place AND valid expectation raised in those affected (started or announced) by year-end?",
        ],
        "treatment_summary": (
            "Book a restructuring provision ONLY if a formal detailed plan exists AND implementation/announcement "
            "created a valid expectation before year-end. Include ONLY direct, unavoidable exit costs (e.g. "
            "redundancy, contract penalties). EXCLUDE retraining, relocation, marketing, and ongoing staff costs."
        ),
        "journal_templates": [
            {"label": "Qualifying restructuring provision", "debit": "Restructuring Expense (P&L)", "credit": "Restructuring Provision"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "A board decision alone without announcing it to affected employees/stakeholders before year-end does NOT allow a provision.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS37, _ICAEW_IAS37],
    },
    {
        "scenario_key": "ias37_decommissioning_and_dismantling",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.14", "IAS 16.16(c)"],
        "cross_references": ["IAS 16", "IFRS 16"],
        "title": "Decommissioning, Restoration & Dismantling Obligations",
        "topic": "decommissioning",
        "triggers": [
            "decommissioning", "dismantling cost", "site restoration", "make good obligation",
            "environmental cleanup", "remediation provision",
        ],
        "recognition_tests": [
            "Is the entity legally or constructively required to restore the site / dismantle equipment at end of life?",
        ],
        "treatment_summary": (
            "Capitalize the PV of mandatory dismantling/restoration obligations into the cost of the PPE (IAS 16) "
            "or ROU Asset (IFRS 16) and credit a long-term Provision. Depreciate the capitalized cost and unwind "
            "the provision discount annually to Finance Cost."
        ),
        "journal_templates": [
            {"label": "Initial dismantling obligation", "debit": "PPE / ROU Asset (PV)", "credit": "Decommissioning Provision (PV)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not wait until final year to expense mandatory site restoration; recognize at installation/damage.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS37],
    },
    {
        "scenario_key": "ias37_future_repairs_and_self_insurance_prohibited",
        "standard": "IAS 37",
        "paragraph_refs": ["IAS 37.18", "IAS 37.63"],
        "cross_references": ["IAS 16"],
        "title": "Future Operating Losses, Routine Repairs & Self-Insurance Prohibited",
        "topic": "prohibitions",
        "triggers": [
            "future loss provision", "routine maintenance reserve", "future overhaul provision",
            "self insurance reserve", "expected operating loss",
        ],
        "recognition_tests": [
            "Can the entity avoid the future outlay by selling the asset or changing operations? (If yes -> NO provision!)",
        ],
        "treatment_summary": (
            "Provisions for future operating losses, future routine maintenance/overhauls, or self-insurance are "
            "STRICTLY PROHIBITED under IAS 37 because no present obligation exists from a past event."
        ),
        "journal_templates": [
            {"label": "No journal allowed (disclose/budget off-ledger only)", "debit": "None", "credit": "None"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never set up a liability reserve for next year's expected plant overhaul or staff training.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS37, _ICAEW_IAS37],
    },
]
