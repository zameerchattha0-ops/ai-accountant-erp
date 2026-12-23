"""IAS 36 Impairment of Assets scenario treatment cards (zero em-dashes)."""
from __future__ import annotations

from typing import Any, Dict, List

_ICAEW_IAS36 = {
    "source": "ICAEW - Applying IAS 36 Impairment of Assets",
    "url": "https://www.icaew.com/technical/corporate-reporting/ifrs",
}
_ICAI_IAS36 = {
    "source": "ICAI Educational Material on Ind AS 36 (Impairment of Assets)",
    "url": "https://www.icai.org/",
}
_IFRS_IAS36 = {
    "source": "IFRS Foundation - IAS 36 Impairment of Assets (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-36-impairment-of-assets/",
}

IAS36_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ias36_scope_and_exclusions",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.2", "IAS 36.9"],
        "cross_references": ["IAS 2", "IAS 41", "IFRS 9", "IAS 40"],
        "title": "IAS 36 Scope and Exclusions (Check Impairment Indicators)",
        "topic": "scope",
        "triggers": [
            "impairment", "impaired asset", "asset value dropped", "impairment test",
            "recoverable amount", "ias 36",
        ],
        "recognition_tests": [
            "Applies to PPE (IAS 16), intangible assets (IAS 38), ROU assets (IFRS 16), goodwill, and cost-model biological assets (IAS 41.30).",
            "EXCLUDES inventory (IAS 2 NRV), FVLCTS biological assets (IAS 41), financial assets (IFRS 9 ECL), and fair-value investment property (IAS 40).",
        ],
        "treatment_summary": (
            "Assess at each reporting date whether indicators of impairment exist for assets inside IAS 36 scope. "
            "Test goodwill and indefinite-life intangibles annually even without indicators. Do NOT apply IAS 36 "
            "to inventory (use IAS 2 NRV) or FVLCTS biological assets (use IAS 41)."
        ),
        "journal_templates": [
            {"label": "Impairment test triggered (cost-model asset)", "debit": "Impairment Loss (P&L)", "credit": "Accumulated Impairment Loss (contra asset)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never run IAS 36 impairment tests on inventory or FVLCTS livestock/crops.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS36, _ICAEW_IAS36],
    },
    {
        "scenario_key": "ias36_internal_and_external_indicators",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.12", "IAS 36.14"],
        "cross_references": ["IAS 16", "IAS 38"],
        "title": "External and Internal Impairment Indicators",
        "topic": "indicators",
        "triggers": [
            "machine damaged", "idle machine", "obsolete equipment", "market decline",
            "physical damage", "discontinued line", "asset breakdown", "impairment indicator",
        ],
        "recognition_tests": [
            "External: sharp market-value drop, adverse tech/legal/market change, rising discount rates, market cap < net assets.",
            "Internal: physical damage, obsolescence, plan to discontinue/restructure, worse-than-expected economic performance.",
        ],
        "treatment_summary": (
            "When any internal or external indicator is present (e.g. damaged machinery, obsolete IT equipment, "
            "idle production line, market downturn), calculate the asset's recoverable amount and compare with "
            "carrying amount. Review remaining useful life and residual value at the same time."
        ),
        "journal_templates": [
            {"label": "Write down damaged/obsolete asset", "debit": "Impairment Loss (P&L)", "credit": "Accumulated Impairment Loss (PPE/Intangible)"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Is this asset permanently reduced in recoverable value (impairment), or only temporarily offline?",
                "options": [
                    {"value": "IMPAIRMENT", "label": "Value permanently below book value (Impairment Loss, IAS 36)"},
                    {"value": "TEMP_IDLE", "label": "Temporarily idle (keep depreciating under IAS 16)"},
                ],
            }
        ],
        "pitfalls": [
            "Do not stop depreciation while testing impairment or when an asset is merely idle.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAEW_IAS36, _ICAI_IAS36],
    },
    {
        "scenario_key": "ias36_recoverable_amount_fvlcd_vs_viu",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.18", "IAS 36.28", "IAS 36.30"],
        "cross_references": ["IFRS 13"],
        "title": "Recoverable Amount: Higher of FVLCD and Value in Use (VIU)",
        "topic": "measurement",
        "triggers": [
            "value in use", "viu", "fvlcd", "fair value less costs of disposal",
            "recoverable amount formula", "pre-tax discount rate",
        ],
        "recognition_tests": [
            "FVLCD: market selling price minus incremental disposal costs (stamp duties, legal fees, dismantling).",
            "VIU: present value of expected future cash flows using a pre-tax discount rate reflecting current market assessments.",
        ],
        "treatment_summary": (
            "Recoverable amount is the HIGHER of Fair Value Less Costs of Disposal (FVLCD) and Value in Use (VIU). "
            "If either exceeds carrying amount, the asset is NOT impaired and no need to compute the other. "
            "Exclude financing flows, income taxes, and uncommitted future restructurings/enhancements from VIU."
        ),
        "journal_templates": [
            {"label": "Recognize impairment shortfall", "debit": "Impairment Loss (Carrying - Recoverable)", "credit": "Accumulated Impairment Loss"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never include future uncommitted expansion capex or tax cash flows in a pre-tax VIU forecast.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS36, _ICAI_IAS36],
    },
    {
        "scenario_key": "ias36_recognition_cost_vs_revalued_asset",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.60", "IAS 36.61", "IAS 36.63"],
        "cross_references": ["IAS 16"],
        "title": "Impairment Loss on Cost Model vs Revalued Asset (OCI First)",
        "topic": "recognition",
        "triggers": [
            "impairment revalued asset", "revaluation surplus impairment", "oci impairment",
            "adjust depreciation after impairment",
        ],
        "recognition_tests": [
            "Is the asset carried at Cost Model or Revaluation Model (with an existing OCI surplus)?",
        ],
        "treatment_summary": (
            "For a cost-model asset, recognize the entire impairment loss in Profit or Loss. For a revalued asset, "
            "charge the loss first against any existing Revaluation Surplus in OCI for THAT same asset, with only "
            "the excess hitting Profit or Loss. Adjust future depreciation prospectively over remaining useful life."
        ),
        "journal_templates": [
            {"label": "Impairment of revalued asset (with surplus)", "debit": "Revaluation Surplus (OCI) + Excess Impairment Loss (P&L)", "credit": "PPE Asset / Accum Impairment"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never charge an entire impairment loss to P&L while an unused OCI revaluation surplus remains on the same asset.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS36, _ICAEW_IAS36],
    },
    {
        "scenario_key": "ias36_cgu_allocation_and_goodwill",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.66", "IAS 36.104", "IAS 36.105"],
        "cross_references": ["IFRS 3"],
        "title": "Cash-Generating Unit (CGU) Impairment Allocation Order",
        "topic": "cgu_goodwill",
        "triggers": [
            "cgu", "cash generating unit", "goodwill impairment", "unit impairment",
            "branch impairment", "factory impairment allocation",
        ],
        "recognition_tests": [
            "Can the individual asset generate cash inflows largely independent of other assets? If not, test its CGU.",
        ],
        "treatment_summary": (
            "Allocate a CGU impairment loss strictly in this order: (1) first reduce goodwill allocated to the CGU; "
            "(2) then pro-rata across other IAS 36 assets in the CGU based on carrying amount. Never reduce any "
            "individual asset below the highest of its own FVLCD, VIU (if determinable), or zero."
        ),
        "journal_templates": [
            {"label": "CGU impairment allocation", "debit": "Impairment Loss (P&L)", "credit": "Goodwill (first), then other CGU PPE/Intangibles (pro-rata)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never write down inventory or cash inside a CGU allocation under IAS 36.104.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS36, _ICAEW_IAS36],
    },
    {
        "scenario_key": "ias36_reversal_of_impairment_loss",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.114", "IAS 36.117", "IAS 36.124"],
        "cross_references": ["IAS 16", "IAS 38"],
        "title": "Reversal of Impairment Loss (Cap and Goodwill Prohibition)",
        "topic": "reversal",
        "triggers": [
            "reverse impairment", "impairment reversal", "asset recovered value",
            "goodwill reversal", "ias 36.117",
        ],
        "recognition_tests": [
            "Has there been a change in the estimates used to determine recoverable amount since the last loss?",
            "Is the asset goodwill? (Goodwill impairment can NEVER be reversed!)",
        ],
        "treatment_summary": (
            "Reverse a prior impairment loss (except goodwill, which is NEVER reversible) when recoverable amount "
            "recovers due to changed estimates. Cap the increased carrying amount at what it WOULD have been "
            "(net of normal depreciation/amortization) had no impairment ever been recognized."
        ),
        "journal_templates": [
            {"label": "Reversal of impairment (cost model)", "debit": "Accumulated Impairment Loss", "credit": "Reversal of Impairment Loss (P&L)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "NEVER reverse goodwill impairment (IAS 36.124).",
            "Do not reverse simply because time passed and the discount unwound.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS36, _ICAI_IAS36],
    },
    {
        "scenario_key": "ias36_intangible_annual_impairment_test",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.10"],
        "cross_references": ["IAS 38"],
        "title": "Annual Mandatory Test for Goodwill & Indefinite-Life Intangibles",
        "topic": "annual_test",
        "triggers": [
            "indefinite life intangible", "trademark impairment", "brand impairment",
            "software not yet available", "development asset impairment", "annual impairment test",
        ],
        "recognition_tests": [
            "Is the asset goodwill, an indefinite-useful-life intangible, or an intangible not yet available for use?",
        ],
        "treatment_summary": (
            "Test (a) intangible assets with indefinite useful lives, (b) intangible assets not yet available for "
            "use (e.g. capitalized software under development), and (c) goodwill annually for impairment, even "
            "if ZERO impairment indicators exist."
        ),
        "journal_templates": [
            {"label": "Annual intangible impairment", "debit": "Impairment Loss (P&L)", "credit": "Accumulated Impairment - Intangible"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not skip annual testing for in-progress software development costs just because launch has not happened.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS36],
    },
    {
        "scenario_key": "ias36_corporate_assets_allocation",
        "standard": "IAS 36",
        "paragraph_refs": ["IAS 36.100", "IAS 36.102"],
        "cross_references": [],
        "title": "Corporate Head-Office Assets in CGU Testing",
        "topic": "corporate_assets",
        "triggers": [
            "head office building impairment", "corporate asset", "shared erp impairment",
            "central facility",
        ],
        "recognition_tests": [
            "Can the corporate asset's carrying amount be allocated to individual CGUs on a reasonable, consistent basis?",
        ],
        "treatment_summary": (
            "Allocate corporate assets (head office, shared R&D/IT center) to each CGU when a reasonable and "
            "consistent basis exists and test together. If not, test individual CGUs without corporate assets "
            "first, then test the smallest group of CGUs that includes the corporate asset."
        ),
        "journal_templates": [
            {"label": "Allocated corporate asset impairment", "debit": "Impairment Loss (P&L)", "credit": "Corporate Asset / Accum Impairment"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not omit head-office assets when evaluating overall business impairment.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAEW_IAS36],
    },
]
