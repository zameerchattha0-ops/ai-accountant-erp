"""IAS 16 Property, Plant and Equipment scenario treatment cards (zero em-dashes).

Enforces context-based recognition with NO fixed PKR capitalization threshold,
plus overhaul vs routine repair, componentization, depreciation, revaluation,
derecognition, bearer plants (IAS 41 cross-ref), spare parts, and ITO 2001
3rd Schedule / Section 73 PK tax rules.
"""
from __future__ import annotations

from typing import Any, Dict, List

_ACCA_IAS16 = {
    "source": "ACCA Technical Articles (IAS 16 Property, Plant and Equipment)",
    "url": "https://www.accaglobal.com/",
}
_ICAP_GUIDE = {
    "source": "ICAP Financial Accounting & Reporting Syllabus / Guidance",
    "url": "https://www.icap.org.pk/",
}
_ICAEW_IAS16 = {
    "source": "ICAEW IFRS Standards Navigator (IAS 16 PPE)",
    "url": "https://www.icaew.com/technical/corporate-reporting/ifrs",
}
_IFRS_IAS16 = {
    "source": "IFRS Foundation - IAS 16 PPE (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-16-property-plant-and-equipment/",
}

IAS16_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ias16_initial_recognition_and_no_threshold",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.6", "IAS 16.7", "IAS 16.9"],
        "cross_references": ["IAS 1", "IAS 2"],
        "title": "Initial Recognition Criteria (No Fixed PKR Threshold)",
        "topic": "recognition",
        "triggers": [
            "fixed asset", "capitalize", "capitalise", "ppe", "equipment",
            "laptop", "computer", "furniture", "chair", "desk", "tractor", "vehicle", "machinery",
        ],
        "recognition_tests": [
            "Tangible item held for use in production/supply of goods or services, rental, or admin (NOT resale).",
            "Expected to be used during more than one period (> 12 months).",
            "Probable future economic benefits AND cost can be measured reliably.",
        ],
        "treatment_summary": (
            "Capitalize under IAS 16 strictly on economic substance (useful life > 12 months, operational use, "
            "probable future economic benefits, reliable cost). Do NOT rely on a hardcoded PKR 50,000 threshold: "
            "small items can be aggregated (IAS 16.9) or capitalized when life-extending, and large consumables "
            "or routine upkeep are expensed even if above PKR 50,000."
        ),
        "journal_templates": [
            {"label": "Asset acquisition", "debit": "Property, Plant & Equipment (category leaf, IAS 16)", "credit": "Cash / Bank / Accounts Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_nature",
                "question": "Will this item be used in operations for over 1 year (Fixed Asset), sold to customers (Inventory), or used up now (Expense)?",
                "options": [
                    {"value": "FIXED_ASSET", "label": "Fixed Asset (used > 1 year, depreciated)"},
                    {"value": "INVENTORY", "label": "Inventory (bought for resale)"},
                    {"value": "CONSUMABLE", "label": "Operating Expense (used up now)"},
                ],
            }
        ],
        "pitfalls": [
            "Never auto-capitalize a consumable or routine repair just because it exceeds PKR 50,000.",
            "Never auto-expense a durable asset or major overhaul just because it is below PKR 50,000.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias16_repair_maintenance_vs_capital_overhaul",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.12", "IAS 16.13", "IAS 16.14"],
        "cross_references": ["IAS 1"],
        "title": "Routine Repair & Maintenance vs Capital Overhaul / Upgrade",
        "topic": "subsequent_expenditure",
        "triggers": [
            "repair", "maintenance", "overhaul", "refurbish", "renovation",
            "rebuild", "upgrade", "engine work", "generator repair", "ac repair",
            "vehicle service", "part replacement", "painting", "servicing",
        ],
        "recognition_tests": [
            "Does it ONLY restore or maintain existing normal operating condition (day-to-day servicing, IAS 16.12 -> Expense)?",
            "Or does it extend useful life, increase output/capacity, improve quality, or replace a major component (IAS 16.13-14 -> Capitalize)?",
        ],
        "treatment_summary": (
            "Apply IAS 16.12-14 based on actual work performed, NEVER on a PKR amount threshold. Routine servicing, "
            "consumable parts, and repairs restoring normal operation are expensed immediately in P&L. Major "
            "overhauls, capacity upgrades, or replacements of significant components are capitalized to PPE, and "
            "the carrying amount of any replaced part must be derecognized."
        ),
        "journal_templates": [
            {"label": "Routine repair / maintenance", "debit": "Repairs & Maintenance Expense (P&L)", "credit": "Cash / Bank / Payable"},
            {"label": "Life-extending overhaul / upgrade", "debit": "Property, Plant & Equipment (IAS 16)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Does this work only restore normal running condition, or does it extend useful life, increase capacity, or upgrade the asset?",
                "options": [
                    {"value": "EXPENSE", "label": "Routine repair / upkeep (Operating Expense, IAS 16.12)"},
                    {"value": "CAPITALIZE", "label": "Major overhaul / upgrade extending life or capacity (Fixed Asset, IAS 16.13)"},
                ],
            }
        ],
        "pitfalls": [
            "A PKR 25,000 overhaul that extends life is capital; a PKR 150,000 routine painting/service is expense.",
            "Remember to derecognize the carrying amount of replaced major components (IAS 16.13).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ICAEW_IAS16, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias16_directly_attributable_costs_vs_excluded",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.16", "IAS 16.17", "IAS 16.19", "IAS 16.20"],
        "cross_references": ["IAS 23", "IAS 37"],
        "title": "Directly Attributable Acquisition Costs vs Excluded Expenses",
        "topic": "initial_cost",
        "triggers": [
            "installation", "freight", "shipping cost", "delivery charge", "import duty",
            "customs", "site preparation", "testing cost", "staff training", "commissioning",
            "dismantling provision", "architect fee", "initial operating loss",
        ],
        "recognition_tests": [
            "Is the cost necessary to bring the asset to the location and condition for intended operation?",
            "Or is it staff training, general admin overhead, marketing/opening cost, or initial operating loss (ALWAYS expensed)?",
        ],
        "treatment_summary": (
            "Capitalize purchase price (net of trade discounts), non-refundable duties, site preparation, freight-in, "
            "installation, professional fees, net testing costs, and PV of dismantling obligation (IAS 37). Expense "
            "staff training, opening ceremonies, admin/general overhead, and initial operating losses. Stop "
            "capitalizing once the asset is capable of operating as intended."
        ),
        "journal_templates": [
            {"label": "Purchase + freight + installation", "debit": "Property, Plant & Equipment (IAS 16)", "credit": "Cash / Bank / Payable"},
            {"label": "Staff training / opening cost", "debit": "Training / Admin Expense (P&L)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Refundable sales tax / GST input credit is NOT included in asset cost.",
            "Staff training is NEVER capitalized even when mandatory to operate new machinery.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ACCA_IAS16],
    },
    {
        "scenario_key": "ias16_componentization_and_major_inspection",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.14", "IAS 16.43", "IAS 16.44"],
        "cross_references": [],
        "title": "Component Depreciation and Mandatory Major Inspections",
        "topic": "componentization",
        "triggers": [
            "component", "separate useful life", "major inspection", "safety overhaul",
            "aircraft check", "boiler inspection", "roof replacement", "engine component",
        ],
        "recognition_tests": [
            "Does a part have a cost significant relative to total asset cost AND a different useful life?",
            "Is a periodic major inspection required for continued operation?",
        ],
        "treatment_summary": (
            "Depreciate significant components with different useful lives separately (e.g. building shell vs HVAC/lifts). "
            "Capitalize the cost of mandatory periodic major inspections as a separate component depreciated until the "
            "next inspection, derecognizing any remaining carrying amount of the previous inspection."
        ),
        "journal_templates": [
            {"label": "Major inspection capitalized", "debit": "PPE - Inspection Component (IAS 16.14)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not accrue provisions for future routine maintenance or future overhauls under IAS 37.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ICAEW_IAS16],
    },
    {
        "scenario_key": "ias16_cost_vs_revaluation_model",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.29", "IAS 16.30", "IAS 16.31", "IAS 16.39", "IAS 16.40"],
        "cross_references": ["IFRS 13", "IAS 12"],
        "title": "Cost Model vs Revaluation Model (OCI Surplus / Deficit)",
        "topic": "revaluation",
        "triggers": [
            "revaluation", "revalue building", "revalue land", "revaluation surplus",
            "fair value land", "revaluation reserve", "oci",
        ],
        "recognition_tests": [
            "Is the revaluation applied to the ENTIRE class of PPE (no cherry-picking individual assets)?",
            "Is there an existing revaluation surplus or prior P&L deficit for the same asset?",
        ],
        "treatment_summary": (
            "Under the Cost Model, carry at cost less accumulated depreciation and impairment. Under the Revaluation "
            "Model, revalue an entire class periodically to fair value: upward surplus goes to OCI (Revaluation Surplus), "
            "except reversing a prior P&L deficit; downward deficit hits P&L, except offsetting an existing surplus in OCI. "
            "Note deferred tax impact under IAS 12."
        ),
        "journal_templates": [
            {"label": "Upward revaluation (no prior deficit)", "debit": "PPE Asset / Accum Dep Elimination", "credit": "Revaluation Surplus (OCI)"},
            {"label": "Downward revaluation (no prior surplus)", "debit": "Revaluation Deficit Loss (P&L)", "credit": "PPE Asset"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never revalue a single building while leaving other buildings in the same class at historical cost.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ACCA_IAS16],
    },
    {
        "scenario_key": "ias16_depreciation_methods_and_commencement",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.50", "IAS 16.55", "IAS 16.60", "IAS 16.62"],
        "cross_references": ["IFRS 5"],
        "title": "Depreciation Methods, Commencement, and Cessation",
        "topic": "depreciation",
        "triggers": [
            "depreciation", "straight line", "reducing balance", "units of production",
            "salvage value", "residual value", "useful life", "when to start depreciation",
        ],
        "recognition_tests": [
            "Is the asset available for its intended use (even if idle)?",
            "Which pattern best reflects consumption of economic benefits (Straight Line, Reducing Balance, Units of Production)?",
        ],
        "treatment_summary": (
            "Start depreciation when the asset is available for intended use (do NOT wait for first actual run, "
            "and do NOT stop when temporarily idle). Stop only when derecognized or classified as held for sale "
            "(IFRS 5). Residual value is estimated at current disposal price; depreciation never reduces carrying "
            "amount below residual value."
        ),
        "journal_templates": [
            {"label": "Periodic depreciation charge", "debit": "Depreciation Expense (P&L)", "credit": "Accumulated Depreciation (Contra Asset, 1510-xxx)"},
        ],
        "clarification_questions": [
            {
                "field": "depreciation_method",
                "question": "Which depreciation method should I use?",
                "options": [
                    {"value": "STRAIGHT_LINE", "label": "Straight Line (equal each year, most common)"},
                    {"value": "REDUCING_BALANCE", "label": "Reducing Balance (higher early, tax norm)"},
                    {"value": "NONE", "label": "None for now"},
                ],
            }
        ],
        "pitfalls": [
            "Do not use a revenue-based depreciation method (prohibited under IAS 16.62A).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias16_useful_life_and_residual_change_ias8",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.51", "IAS 16.61", "IAS 8.36"],
        "cross_references": ["IAS 8"],
        "title": "Change in Useful Life, Residual Value, or Method (Prospective)",
        "topic": "estimate_change",
        "triggers": [
            "change useful life", "extend asset life", "change depreciation method",
            "revise residual value", "salvage change", "prospective depreciation",
        ],
        "recognition_tests": [
            "Review residual value, useful life, and method at least at each financial year-end.",
        ],
        "treatment_summary": (
            "Any revision to useful life, residual value, or depreciation method is a change in accounting estimate "
            "under IAS 8: apply PROSPECTIVELY to the remaining carrying amount over the revised remaining life. "
            "Never restate prior periods."
        ),
        "journal_templates": [
            {"label": "Revised periodic charge", "debit": "Depreciation Expense (new prospective rate)", "credit": "Accumulated Depreciation"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not treat a revised useful life as an IAS 8 prior-period error.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ACCA_IAS16],
    },
    {
        "scenario_key": "ias16_derecognition_sale_and_scrap",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.67", "IAS 16.68", "IAS 16.71"],
        "cross_references": ["IFRS 15"],
        "title": "Asset Disposal, Sale, and Scrap Derecognition",
        "topic": "derecognition",
        "triggers": [
            "sold asset", "dispose asset", "scrapped machine", "write off asset",
            "sold vehicle", "sold laptop", "gain on disposal", "loss on disposal",
        ],
        "recognition_tests": [
            "Determine original cost, accumulated depreciation up to disposal date, and net book value (NBV).",
            "Compare net disposal proceeds with NBV.",
        ],
        "treatment_summary": (
            "Remove both the asset gross cost and its accumulated depreciation on disposal. Recognize net "
            "gain or loss (Proceeds minus NBV) in Profit or Loss. Gains on PPE disposal are NEVER classified as "
            "operating revenue (IAS 16.68)."
        ),
        "journal_templates": [
            {"label": "Sale/disposal of fixed asset", "debit": "Cash/Bank + Accum Dep (+ Loss on Disposal if Proceeds < NBV)", "credit": "PPE Asset Gross Cost (+ Gain on Disposal if Proceeds > NBV)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not credit Sales Revenue with gross disposal proceeds of a fixed asset.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias16_bearer_plants_cross_ref_ias41",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.6", "IAS 16.22A"],
        "cross_references": ["IAS 41", "IAS 2"],
        "title": "Bearer Plants Under IAS 16 (Cross-Reference IAS 41 Produce)",
        "topic": "bearer_plants",
        "triggers": [
            "bearer plant ias 16", "orchard depreciation", "mature fruit tree",
            "immature mango tree", "tea plantation asset", "rubber tree ppe",
        ],
        "recognition_tests": [
            "Used to supply agricultural produce for > 1 period with remote likelihood of being sold as produce.",
        ],
        "treatment_summary": (
            "Account for bearer plants identically to self-constructed PPE (IAS 16.22A): capitalize planting, "
            "irrigation, and cultivation costs until commercial maturity, then depreciate over productive life. "
            "Growing fruit/produce on those plants remains under IAS 41 until harvest, then IAS 2."
        ),
        "journal_templates": [
            {"label": "Depreciation of mature orchard", "debit": "Depreciation Expense - Bearer Plants", "credit": "Accumulated Depreciation - Bearer Plants"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not measure mature bearer trees at FVLCTS through P&L under IAS 41.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16, _ACCA_IAS16],
    },
    {
        "scenario_key": "ias16_spare_parts_and_standby_equipment",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.8"],
        "cross_references": ["IAS 2"],
        "title": "Spare Parts, Stand-By Equipment, and Servicing Equipment",
        "topic": "spare_parts",
        "triggers": [
            "spare parts", "standby generator", "stand-by equipment", "critical spares",
            "machine parts", "servicing equipment",
        ],
        "recognition_tests": [
            "Is the spare/stand-by item expected to be used during more than one period (> 12 months) or tied to a single PPE item?",
        ],
        "treatment_summary": (
            "Items meeting the IAS 16 definition of PPE (major spare parts, stand-by equipment, servicing "
            "equipment expected to be used > 1 period) are capitalized under IAS 16 regardless of PKR amount. "
            "Routine, fast-moving spares consumed within a year stay in IAS 2 Inventory and expense when used."
        ),
        "journal_templates": [
            {"label": "Critical multi-year spare part", "debit": "PPE - Spare & Stand-by Equipment (IAS 16.8)", "credit": "Cash / Bank / Payable"},
            {"label": "Routine consumable spares", "debit": "Inventory - Spare Parts (IAS 2)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not treat critical stand-by motors/generators as P&L expense solely due to small PKR value.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16],
    },
    {
        "scenario_key": "ias16_exchange_of_assets_commercial_substance",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.24", "IAS 16.25", "IAS 16.26"],
        "cross_references": [],
        "title": "Non-Monetary Asset Exchange (Commercial Substance Test)",
        "topic": "asset_exchange",
        "triggers": [
            "exchange asset", "trade in vehicle", "swap machinery", "part exchange", "barter asset",
        ],
        "recognition_tests": [
            "Does the exchange change the risk, timing, or amount of future cash flows (commercial substance)?",
            "Is fair value of either asset given up or received reliably measurable?",
        ],
        "treatment_summary": (
            "Measure an acquired asset in a non-monetary exchange at fair value (usually of the asset given up, "
            "adjusted for cash boot) if the transaction has commercial substance and fair value is reliable. "
            "Otherwise carry the new asset at the carrying amount of the asset given up (no gain/loss)."
        ),
        "journal_templates": [
            {"label": "Trade-in with commercial substance", "debit": "New Asset (FV) + Accum Dep Old (+ Cash/Loss)", "credit": "Old Asset Cost + Cash Paid (+ Gain)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never record a gain on swapping similar assets without commercial substance.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS16],
    },
    {
        "scenario_key": "ias16_pk_ito_third_schedule_tax_vs_accounting_dep",
        "standard": "IAS 16",
        "paragraph_refs": ["IAS 16.60", "ITO 2001 3rd Schedule", "ITO 2001 Sec 73"],
        "cross_references": ["IAS 12"],
        "title": "Pakistan ITO 2001 3rd Schedule Tax Depreciation & Sec 73 Cash Limit",
        "topic": "pakistan_tax",
        "triggers": [
            "3rd schedule", "tax depreciation pakistan", "initial allowance", "wdv rate",
            "section 73 asset", "250000 cash limit", "ito 2001",
        ],
        "recognition_tests": [
            "Accounting books MUST follow IAS 16 useful life/pattern; tax schedules are kept separately for deferred tax (IAS 12).",
            "For capital assets in Pakistan, cash payment > PKR 250,000 violates Sec 73(2)/(3) and forfeits tax depreciation.",
        ],
        "treatment_summary": (
            "Record accounting depreciation under IAS 16 (management's real useful-life estimate). Track ITO 2001 "
            "3rd Schedule reducing-balance tax rates separately (Buildings 10%, Furniture 15%, Machinery 15%, "
            "Vehicles 20%, Computer/IT 30%) for deferred tax under IAS 12. Flag any cash capital asset payment "
            "exceeding PKR 250,000 under Section 73."
        ),
        "journal_templates": [
            {"label": "IAS 16 accounting depreciation", "debit": "Depreciation Expense (P&L)", "credit": "Accumulated Depreciation (PPE)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not confuse Section 73 tax payment limits (PKR 50k expense / PKR 250k asset via banking channel) with an accounting capitalization threshold.",
        ],
        "jurisdiction": "PK_ITO_2001",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAP_GUIDE],
    },
]
