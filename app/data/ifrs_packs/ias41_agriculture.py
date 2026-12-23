"""IAS 41 Agriculture scenario treatment cards (original summaries, zero em-dashes).

Covers biological assets, bearer plants (IAS 16 handoff), agricultural produce
at point of harvest (IAS 2 handoff), FVLCTS measurement, cost fallback, livestock
births/mortality, farm inputs, government grants, land allocation, post-harvest
processing, poultry/aquaculture/forestry, and Pakistan ITO 2001 Section 41 nuance.
"""
from __future__ import annotations

from typing import Any, Dict, List

_ACCA_IAS41 = {
    "source": "ACCA Technical Articles (IAS 41 Agriculture / Bearer Plants)",
    "url": "https://www.accaglobal.com/gb/en/student/exam-support-resources/fundamentals-exams-study-resources/f7/technical-articles/ias-41.html",
}
_ICAP_GUIDE = {
    "source": "ICAP Financial Accounting & Reporting Syllabus / Guidance",
    "url": "https://www.icap.org.pk/",
}
_ICAEW_IAS41 = {
    "source": "ICAEW IFRS Standards Navigator (IAS 41 Agriculture)",
    "url": "https://www.icaew.com/technical/corporate-reporting/ifrs",
}
_ICAI_INDAS41 = {
    "source": "ICAI Ind AS 41 (Agriculture) Study Material",
    "url": "https://www.icai.org/",
}
_IFRS_IAS41 = {
    "source": "IFRS Foundation - IAS 41 Agriculture (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-41-agriculture/",
}

IAS41_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ias41_scope_and_biological_asset_recognition",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.1", "IAS 41.5", "IAS 41.10"],
        "cross_references": ["IAS 16", "IAS 2"],
        "title": "Scope and Recognition of Biological Assets",
        "topic": "scope_recognition",
        "triggers": [
            "biological asset", "living animal", "living plant", "farm",
            "agricultural activity", "livestock", "crop", "cattle", "sheep", "goat",
        ],
        "recognition_tests": [
            "Entity manages biological transformation (growth, degeneration, production, or procreation) and harvest.",
            "Entity controls the living animal or plant as a result of past events.",
            "Future economic benefits are probable to flow to the entity.",
            "Fair value or cost can be measured reliably.",
        ],
        "treatment_summary": (
            "Recognize living animals or plants managed for sale, conversion into agricultural produce, "
            "or additional biological assets under IAS 41 when control, probable future benefit, and reliable "
            "fair value or cost are met. Excludes bearer plants (IAS 16), agricultural land (IAS 16/40), and "
            "post-harvest produce/processing (IAS 2)."
        ),
        "journal_templates": [
            {"label": "Purchase of biological asset at market price", "debit": "Biological Assets (IAS 41)", "credit": "Cash / Bank / Accounts Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_nature",
                "question": "Are these living plants or animals raised for sale or produce, or trees/plants kept only to bear fruit over multiple years?",
                "options": [
                    {"value": "CONSUMABLE_BIOLOGICAL", "label": "Living crop or livestock for sale / meat / timber (IAS 41)"},
                    {"value": "BEARER_BIOLOGICAL_ANIMAL", "label": "Dairy or wool animals kept for ongoing produce (IAS 41)"},
                    {"value": "BEARER_PLANT", "label": "Fruit trees, vines, or bushes kept for years (IAS 16)"},
                ],
            }
        ],
        "pitfalls": [
            "Do not classify living animals (dairy cattle, sheep) as IAS 16 PPE; only bearer PLANTS are excluded from IAS 41.",
            "Do not treat unmanaged fishing or wild forest cutting without biological management as IAS 41 agricultural activity.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS41, _ACCA_IAS41, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias41_consumable_vs_bearer_biological_assets",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.43", "IAS 41.44"],
        "cross_references": ["IAS 16"],
        "title": "Consumable vs Bearer Biological Assets (Animals and Crops)",
        "topic": "classification",
        "triggers": [
            "dairy cattle", "buffalo", "milking cow", "beef cattle", "meat animal",
            "sheep for wool", "timber tree", "standing crop", "wheat crop", "rice crop",
            "sugarcane", "cotton crop",
        ],
        "recognition_tests": [
            "Will the living asset itself be harvested/sold (consumable: beef cattle, broilers, wheat, timber)?",
            "Or will it produce ongoing output while staying alive (bearer animal: dairy cows, wool sheep, egg-laying hens)?",
            "Is it a multi-year plant with remote chance of being sold as produce (bearer plant -> IAS 16, not IAS 41)?",
        ],
        "treatment_summary": (
            "Both consumable biological assets (meat livestock, annual crops, timber) and bearer ANIMALS "
            "(dairy cattle, wool sheep, laying hens) remain inside IAS 41 and are measured at FVLCTS. "
            "Separate disclosure between consumable and bearer assets (and mature vs immature) is encouraged."
        ),
        "journal_templates": [
            {"label": "Acquire dairy cattle / livestock", "debit": "Biological Assets - Bearer Livestock (IAS 41)", "credit": "Cash / Bank / Payable"},
            {"label": "Acquire annual crop standing rights", "debit": "Biological Assets - Consumable Crops (IAS 41)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Will these animals or plants be sold directly as meat/crops, or kept to produce ongoing milk, eggs, or wool?",
                "options": [
                    {"value": "CONSUMABLE", "label": "Sold/harvested once (wheat, broilers, beef, timber)"},
                    {"value": "BEARER_ANIMAL", "label": "Kept for ongoing produce (dairy cows, layers, wool sheep)"},
                ],
            }
        ],
        "pitfalls": [
            "Common exam and ERP error: moving dairy cattle or laying hens to IAS 16 PPE. Only bearer PLANTS move to IAS 16.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IAS41, _ICAI_INDAS41],
    },
    {
        "scenario_key": "ias41_bearer_plant_exclusion_to_ias16",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.2(b)", "IAS 41.5", "IAS 16.6"],
        "cross_references": ["IAS 16", "IAS 2"],
        "title": "Bearer Plants Accounted Under IAS 16 (Produce Stays in IAS 41)",
        "topic": "bearer_plants",
        "triggers": [
            "mango orchard", "citrus orchard", "orange tree", "apple tree", "kinnow",
            "tea bush", "grape vine", "oil palm", "rubber tree", "olive tree", "saplings",
            "fruit tree", "bearer plant", "planting orchard",
        ],
        "recognition_tests": [
            "Used in production or supply of agricultural produce.",
            "Expected to bear produce for more than one period (> 12 months).",
            "Remote likelihood of being sold as agricultural produce (except incidental scrap firewood).",
        ],
        "treatment_summary": (
            "Bearer plants (e.g. mango/citrus trees, tea bushes, grape vines, oil palms, rubber trees) are "
            "EXCLUDED from IAS 41 and accounted for under IAS 16 PPE: accumulate self-constructed planting/growing "
            "costs until maturity, then depreciate over productive life (or revalue). However, the FRUIT/PRODUCE "
            "growing on bearer plants stays under IAS 41 at FVLCTS until harvested, then moves to IAS 2."
        ),
        "journal_templates": [
            {"label": "Planting / maturing bearer trees (IAS 16)", "debit": "Bearer Plants - Immature (PPE, IAS 16)", "credit": "Cash / Bank / Payable"},
            {"label": "Transfer to mature on first commercial harvest", "debit": "Bearer Plants - Mature (PPE, IAS 16)", "credit": "Bearer Plants - Immature (PPE, IAS 16)"},
            {"label": "Unpicked fruit growing on trees (IAS 41)", "debit": "Biological Assets - Growing Produce (IAS 41)", "credit": "Fair Value Gain on Biological Assets (P&L)"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_nature",
                "question": "Are these trees/plants kept to bear fruit over several years (bearer plant, IAS 16), or grown to be sold/felled once (IAS 41)?",
                "options": [
                    {"value": "FIXED_ASSET", "label": "Fruit/tea/vine trees kept for years (Bearer Plant, IAS 16)"},
                    {"value": "CONSUMABLE_BIOLOGICAL", "label": "Grown to harvest or sell as timber/plants (IAS 41)"},
                ],
            }
        ],
        "pitfalls": [
            "Trees grown for dual use (both fruit and significant timber sale) do NOT meet the remote-likelihood test and stay under IAS 41.",
            "Immature bearer plants are NOT depreciated until they reach commercial maturity (available for intended use).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IAS41, _IFRS_IAS41, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias41_initial_and_subsequent_fvlcts_measurement",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.12", "IAS 41.26", "IAS 41.5"],
        "cross_references": ["IFRS 13"],
        "title": "Initial and Subsequent Measurement at Fair Value Less Costs to Sell (FVLCTS)",
        "topic": "fvlcts_measurement",
        "triggers": [
            "fair value", "revaluation of cattle", "revalue livestock", "costs to sell",
            "market price livestock", "biological asset valuation", "fvlcts", "year-end farm valuation",
            "broker commission", "mandi fee", "livestock gain", "livestock loss",
        ],
        "recognition_tests": [
            "Is there a reliable market price (principal or most advantageous market under IFRS 13)?",
            "Have incremental costs to sell (broker/mandi commissions, regulatory levies, transfer duties) been deducted?",
            "Have transport costs to get assets to market been excluded from costs to sell (they already adjust fair value itself)?",
        ],
        "treatment_summary": (
            "Measure biological assets at Fair Value Less Costs to Sell (FVLCTS) on initial recognition and at "
            "each reporting date. ALL gains or losses (on initial recognition and subsequent remeasurement) go "
            "directly to Profit or Loss (never OCI). Costs to sell include broker commissions, auction/mandi levies, "
            "and transfer taxes, but exclude finance costs, income taxes, and transport costs to market (transport "
            "is already deducted in arriving at fair value under IFRS 13)."
        ),
        "journal_templates": [
            {"label": "Initial recognition loss (purchase price includes transaction costs)", "debit": "Biological Assets (at FVLCTS) + Loss on Initial Recognition (P&L)", "credit": "Cash / Bank"},
            {"label": "Period-end upward FVLCTS change", "debit": "Biological Assets (IAS 41)", "credit": "Fair Value Gain on Biological Assets (P&L)"},
            {"label": "Period-end downward FVLCTS change", "debit": "Fair Value Loss on Biological Assets (P&L)", "credit": "Biological Assets (IAS 41)"},
        ],
        "clarification_questions": [
            {
                "field": "amount",
                "question": "What is the current market selling price and estimated selling fees (commission, levies) excluding transport to market?",
                "options": [],
            }
        ],
        "pitfalls": [
            "Never route IAS 41 fair value gains to Revaluation Reserve (OCI); they ALWAYS belong in Profit or Loss.",
            "Do not double-deduct transport costs in both fair value and costs to sell.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS41, _ACCA_IAS41, _ICAEW_IAS41],
    },
    {
        "scenario_key": "ias41_point_of_harvest_transfer_to_ias2",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.13", "IAS 41.28", "IAS 41.29", "IAS 2.20"],
        "cross_references": ["IAS 2"],
        "title": "Agricultural Produce at Point of Harvest (Transfer to IAS 2)",
        "topic": "harvest_transfer",
        "triggers": [
            "harvest", "harvested wheat", "picked mangoes", "collected milk", "milking",
            "sheared wool", "felled logs", "cotton picking", "rice harvest", "sugarcane cut",
            "stored grain", "point of harvest", "agricultural produce",
        ],
        "recognition_tests": [
            "Has the produce been detached from the biological asset (or has the life process ceased)?",
            "What is FVLCTS strictly at the point of harvest (before storage or further processing)?",
        ],
        "treatment_summary": (
            "Measure harvested agricultural produce (wheat, milk, wool, picked fruit, cotton, felled logs) at "
            "FVLCTS at the exact point of harvest. Recognize any gain/loss at harvest in Profit or Loss (IAS 41.28). "
            "From that moment onward, IAS 41 STOPS applying: that FVLCTS figure becomes deemed COST under IAS 2 "
            "Inventories, tested subsequently at lower of deemed cost and NRV."
        ),
        "journal_templates": [
            {"label": "Harvest from bearer plant or animal (IAS 41 -> IAS 2)", "debit": "Inventory - Harvested Produce (IAS 2, at FVLCTS)", "credit": "Gain on Initial Recognition of Produce (P&L, IAS 41)"},
            {"label": "Harvest clearing standing consumable crop", "debit": "Inventory - Harvested Produce (IAS 2, at FVLCTS)", "credit": "Biological Assets (IAS 41) + Gain/Loss on Harvest (P&L)"},
        ],
        "clarification_questions": [
            {
                "field": "amount",
                "question": "What is the market value (less broker/mandi selling fees) of this produce right at harvest?",
                "options": [],
            }
        ],
        "pitfalls": [
            "Do NOT keep remeasuring stored wheat, milk, or cotton at FVLCTS under IAS 41 after harvest; move to IAS 2 (lower of cost and NRV).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAP_GUIDE, _ACCA_IAS41, _IFRS_IAS41],
    },
    {
        "scenario_key": "ias41_physical_vs_price_change_decomposition",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.51"],
        "cross_references": ["IAS 1"],
        "title": "Splitting Fair Value Change into Physical Change vs Price Change",
        "topic": "disclosure_analysis",
        "triggers": [
            "physical change", "price change", "animal grew", "market price rose",
            "biological transformation", "reconciliation of biological assets", "ias 41.51",
        ],
        "recognition_tests": [
            "Was part of the value change due to age/weight/growth/procreation (physical change)?",
            "Was part due to market price per kg/head changing between period start and end (price change)?",
        ],
        "treatment_summary": (
            "IAS 41 encourages disclosing the breakdown of total FVLCTS gain/loss into (a) physical change "
            "(growth, aging, birth, weight gain) and (b) price change (market rate movement). Formula: "
            "Price change = Opening qty x (Ending price of opening-age asset - Opening price); "
            "Physical change = Ending qty x Ending price - Opening qty x Ending price of opening-age asset."
        ),
        "journal_templates": [
            {"label": "Combined P&L gain (with sub-ledger tags for physical vs price)", "debit": "Biological Assets (IAS 41)", "credit": "FV Gain - Physical Change / Price Change (P&L)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Mixing opening-age market prices with ending-age prices misattributes herd growth to market inflation.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IAS41, _IFRS_IAS41],
    },
    {
        "scenario_key": "ias41_livestock_birth_and_herd_procreation",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.12", "IAS 41.26", "IAS 41.50"],
        "cross_references": [],
        "title": "Newborn Livestock / Calves (Procreation)",
        "topic": "procreation",
        "triggers": [
            "calf born", "newborn calf", "lamb born", "kid born", "foal born",
            "chick hatched", "birth on farm", "procreation", "herd increase", "calving",
        ],
        "recognition_tests": [
            "New living animal is controlled by the farm and healthy/viable.",
            "Fair value less costs to sell at birth age can be estimated reliably.",
        ],
        "treatment_summary": (
            "A newborn calf, lamb, kid, or hatched chick is recognized immediately as a biological asset at "
            "FVLCTS (not zero cost!), with the full value credited to Profit or Loss as an initial recognition "
            "gain from biological transformation."
        ),
        "journal_templates": [
            {"label": "Birth of calf/lamb/kid on farm", "debit": "Biological Assets - Immature Livestock (IAS 41)", "credit": "Gain on Initial Recognition of Biological Assets (P&L)"},
        ],
        "clarification_questions": [
            {
                "field": "amount",
                "question": "What is the estimated market value (less selling costs) of the newborn animal(s) today?",
                "options": [],
            }
        ],
        "pitfalls": [
            "Leaving newborn livestock off the balance sheet at zero cost violates IAS 41.12 and understates farm income.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IAS41, _ICAI_INDAS41],
    },
    {
        "scenario_key": "ias41_livestock_mortality_disease_and_impairment",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.26", "IAS 41.30", "IAS 36.2(e)"],
        "cross_references": ["IAS 36"],
        "title": "Livestock Mortality, Disease, Drought, and Impairment Boundary",
        "topic": "mortality_impairment",
        "triggers": [
            "cow died", "animal died", "mortality", "dead livestock", "culling",
            "diseased crop", "crop damage", "flood damage", "locust", "drought loss",
            "impairment biological asset",
        ],
        "recognition_tests": [
            "Is the biological asset measured under FVLCTS (IAS 41 default) or Cost Model fallback (IAS 41.30)?",
            "Is there any insurance claim receivable separately (IAS 37 contingent asset / IAS 16/41)?",
        ],
        "treatment_summary": (
            "Biological assets measured at FVLCTS are EXCLUDED from IAS 36 impairment testing (IAS 36.2(e)) "
            "because death, disease, drought, or price drops automatically reduce FVLCTS straight through Profit "
            "or Loss. Only biological assets held under the IAS 41.30 COST fallback require formal IAS 36 impairment "
            "testing. Record insurance proceeds only when virtually certain (IAS 37)."
        ),
        "journal_templates": [
            {"label": "Death/loss under FVLCTS model", "debit": "Fair Value / Mortality Loss on Biological Assets (P&L)", "credit": "Biological Assets (IAS 41)"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Was this biological asset carried at market value (FVLCTS) or at cost fallback (no active market)?",
                "options": [
                    {"value": "FVLCTS", "label": "Market value / FVLCTS (direct P&L write-off, IAS 41)"},
                    {"value": "COST_MODEL", "label": "Cost fallback (test impairment under IAS 36)"},
                ],
            }
        ],
        "pitfalls": [
            "Never book an unconfirmed insurance claim as income before the insurer confirms acceptance.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAEW_IAS41, _IFRS_IAS41],
    },
    {
        "scenario_key": "ias41_agricultural_inputs_consumables",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.12", "IAS 2.6", "IAS 1.99"],
        "cross_references": ["IAS 2", "IAS 1"],
        "title": "Farm Inputs and Consumables (Urea, Fertilizer, Seeds, Pesticides, Feed, Diesel)",
        "topic": "farm_inputs",
        "triggers": [
            "urea", "dap", "fertilizer", "fertiliser", "seed", "seeds", "pesticide",
            "herbicide", "fungicide", "insecticide", "animal feed", "fodder", "silage",
            "diesel", "tractor fuel", "farm input", "crop input", "veterinary medicine",
        ],
        "recognition_tests": [
            "Is the input held in store for future application (IAS 2 Raw Materials / Consumables)?",
            "Or already applied/consumed in the current season (P&L Farming / Production Expense)?",
        ],
        "treatment_summary": (
            "Agricultural inputs (urea, DAP, seeds, pesticides, animal feed, diesel, vet medicines) are NEVER "
            "Fixed Assets (IAS 16 PPE) regardless of PKR amount. Hold unused stock as Inventory - Farm Inputs "
            "(IAS 2) or expense immediately when consumed (IAS 1). Remember: under IAS 41 FVLCTS, do not "
            "capitalize routine growing expenses into biological asset carrying value because growth is already "
            "captured via period-end fair value remeasurement."
        ),
        "journal_templates": [
            {"label": "Purchased and consumed this season", "debit": "Farm Input / Crop Expense (P&L)", "credit": "Cash / Bank / Accounts Payable"},
            {"label": "Purchased and stored for future use", "debit": "Inventory - Farm Inputs & Consumables (IAS 2)", "credit": "Cash / Bank / Accounts Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_nature",
                "question": "Will these farm inputs be stored for later use (Inventory) or used immediately this season (Expense)?",
                "options": [
                    {"value": "CONSUMABLE", "label": "Used right away / this season (Operating Expense)"},
                    {"value": "INVENTORY", "label": "Kept in store for future use (Inventory, IAS 2)"},
                ],
            }
        ],
        "pitfalls": [
            "Never capitalize a large bulk purchase of urea/fertilizer/diesel as a Fixed Asset (PPE).",
            "Do not double-count value by adding input costs to a FVLCTS-measured biological asset.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAP_GUIDE, _ACCA_IAS41],
    },
    {
        "scenario_key": "ias41_inability_to_measure_fair_value_cost_fallback",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.30", "IAS 41.31", "IAS 41.54"],
        "cross_references": ["IAS 16", "IAS 36"],
        "title": "Cost Model Fallback When Fair Value Is Clearly Unreliable",
        "topic": "cost_fallback",
        "triggers": [
            "no market price", "cannot measure fair value", "unreliable fair value",
            "rare animal", "exotic species", "no active market", "cost fallback", "ias 41.30",
        ],
        "recognition_tests": [
            "Rebuttal is allowed ONLY on initial recognition (never after fair value has been measured once!).",
            "Quoted market prices must be unavailable AND alternative estimates clearly unreliable.",
        ],
        "treatment_summary": (
            "If the fair value presumption is rebutted on initial recognition (no quoted market price and "
            "alternative estimates clearly unreliable), carry the biological asset at cost less accumulated "
            "depreciation and accumulated impairment (IAS 36 applies!). Once fair value becomes reliably "
            "measurable, the entity MUST switch to FVLCTS permanently."
        ),
        "journal_templates": [
            {"label": "Initial recognition under cost fallback", "debit": "Biological Assets - Cost Model (IAS 41.30)", "credit": "Cash / Bank / Payable"},
            {"label": "Annual depreciation under cost fallback", "debit": "Depreciation Expense (P&L)", "credit": "Accumulated Depreciation - Biological Assets"},
        ],
        "clarification_questions": [
            {
                "field": "note",
                "question": "Is there truly no active market or reliable estimate for this living asset, requiring the temporary cost model?",
                "options": [
                    {"value": "NO_MARKET", "label": "No active market / unreliable estimate (Cost Model, IAS 41.30)"},
                    {"value": "HAS_MARKET", "label": "Market price can be estimated (FVLCTS, IAS 41.12)"},
                ],
            }
        ],
        "pitfalls": [
            "Once you have measured a biological asset at FVLCTS, you may NEVER revert to the cost model.",
            "Mandatory extra disclosures apply under IAS 41.54 (description, why FV cannot be measured, range of estimates, depreciation method).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS41, _ICAI_INDAS41],
    },
    {
        "scenario_key": "ias41_land_related_to_agricultural_activity",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.2(a)", "IAS 41.25"],
        "cross_references": ["IAS 16", "IAS 40"],
        "title": "Agricultural Land Excluded from IAS 41 (Allocate Combined Value)",
        "topic": "land_allocation",
        "triggers": [
            "farmland", "agricultural land", "farm land purchase", "orchard land",
            "land with standing crop", "land valuation", "ias 41.25",
        ],
        "recognition_tests": [
            "Is the land owner-farmed (IAS 16) or leased out for rentals/capital appreciation (IAS 40)?",
            "Was a single lump-sum paid for land PLUS standing crops or bearer trees?",
        ],
        "treatment_summary": (
            "Agricultural land itself is excluded from IAS 41 and accounted for under IAS 16 (owner-used farm) "
            "or IAS 40 (investment property). If there is no separate active market for biological assets attached "
            "to land, use the combined market price minus the fair value of raw land and land improvements (IAS 41.25) "
            "to derive the biological asset value."
        ),
        "journal_templates": [
            {"label": "Split purchase of farmland + standing crop", "debit": "Land (IAS 16) + Biological Assets (IAS 41)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Is this farmland used for your own farming operations (IAS 16) or held to earn rent/appreciation (IAS 40)?",
                "options": [
                    {"value": "OWNER_USED", "label": "Own farming operations (IAS 16, non-depreciable land)"},
                    {"value": "INVESTMENT_PROPERTY", "label": "Leased out / capital appreciation (IAS 40)"},
                ],
            }
        ],
        "pitfalls": [
            "Never depreciate agricultural land itself, and never merge standing crops into Land cost.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS41, _ACCA_IAS41],
    },
    {
        "scenario_key": "ias41_unconditional_government_grant",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.34", "IAS 41.38"],
        "cross_references": ["IAS 20"],
        "title": "Unconditional Government Grant for FVLCTS Biological Asset",
        "topic": "government_grants",
        "triggers": [
            "government grant", "farm subsidy", "provincial subsidy", "kissan card subsidy",
            "agri grant", "unconditional grant", "free subsidy", "ias 41.34",
        ],
        "recognition_tests": [
            "Does the grant relate to a biological asset measured at FVLCTS (NOT cost model, NOT bearer plants)?",
            "Are there NO future performance conditions attached?",
        ],
        "treatment_summary": (
            "An unconditional government grant relating to a biological asset measured at FVLCTS is recognized "
            "in Profit or Loss WHEN, AND ONLY WHEN, it becomes receivable (IAS 41.34). Do NOT defer it under "
            "IAS 20 or deduct it from the asset carrying amount."
        ),
        "journal_templates": [
            {"label": "Unconditional grant becomes receivable", "debit": "Grant Receivable / Bank", "credit": "Government Grant Income (P&L, IAS 41.34)"},
        ],
        "clarification_questions": [
            {
                "field": "note",
                "question": "Does this government subsidy come with conditions (such as farming/not farming for a set period), or is it unconditional?",
                "options": [
                    {"value": "UNCONDITIONAL", "label": "Unconditional (recognize when receivable, IAS 41.34)"},
                    {"value": "CONDITIONAL", "label": "Has conditions / clawback (recognize when met, IAS 41.35)"},
                    {"value": "BEARER_PLANT_GRANT", "label": "For bearer trees/machinery under IAS 16 (apply IAS 20)"},
                ],
            }
        ],
        "pitfalls": [
            "Grants for bearer plants (IAS 16) or cost-model biological assets (IAS 41.30) follow IAS 20, NOT IAS 41.34.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS41, _ACCA_IAS41, _ICAI_INDAS41],
    },
    {
        "scenario_key": "ias41_conditional_government_grant",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.35", "IAS 41.36"],
        "cross_references": ["IAS 20"],
        "title": "Conditional Government Grant (e.g. Multi-Year Compliance / Retention)",
        "topic": "government_grants",
        "triggers": [
            "conditional grant", "conditional subsidy", "grant with condition",
            "must farm for 5 years", "do not farm", "clawback", "refundable subsidy", "ias 41.35",
        ],
        "recognition_tests": [
            "Is the biological asset measured at FVLCTS?",
            "Can the grant be recognized proportionally over time as conditions are met, or only at the end?",
        ],
        "treatment_summary": (
            "Recognize a conditional grant on a FVLCTS biological asset in Profit or Loss ONLY when the "
            "conditions are met (IAS 41.35). If terms allow retaining part of the grant as time passes (e.g. "
            "20% per year over 5 years), recognize proportionally; if all-or-nothing clawback applies, hold as "
            "Deferred Grant Income (liability) until the entire condition is fulfilled."
        ),
        "journal_templates": [
            {"label": "Cash received before condition met", "debit": "Cash / Bank", "credit": "Deferred Government Grant Liability"},
            {"label": "Condition satisfied (full or allowed portion)", "debit": "Deferred Government Grant Liability", "credit": "Government Grant Income (P&L, IAS 41.35)"},
        ],
        "clarification_questions": [
            {
                "field": "note",
                "question": "If you stop complying early, do you repay the whole grant (all-or-nothing) or only the remaining years (pro-rata)?",
                "options": [
                    {"value": "ALL_OR_NOTHING", "label": "All-or-nothing clawback (recognize at end of condition)"},
                    {"value": "PRO_RATA", "label": "Retain part each year (recognize pro-rata)"},
                ],
            }
        ],
        "pitfalls": [
            "IAS 41.35 is stricter than IAS 20: 'reasonable assurance' is NOT enough to recognize income early when conditions remain open.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IAS41, _IFRS_IAS41],
    },
    {
        "scenario_key": "ias41_grant_under_cost_model_fallback",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.37"],
        "cross_references": ["IAS 20", "IAS 16"],
        "title": "Government Grant for Cost-Model Biological Asset or Bearer Plant",
        "topic": "government_grants",
        "triggers": [
            "grant for bearer plant", "subsidy for orchard trees", "solar tubewell grant",
            "tractor subsidy", "ias 41.37", "ias 20 grant",
        ],
        "recognition_tests": [
            "Is the grant tied to an IAS 16 asset (bearer plants, tractor, tubewell) or an IAS 41.30 cost-model asset?",
        ],
        "treatment_summary": (
            "When a biological asset uses the IAS 41.30 cost model OR is a bearer plant/equipment under IAS 16 "
            "(e.g., subsidized mango saplings, tractor, solar tubewell), IAS 20 applies instead of IAS 41.34-35: "
            "either deduct the grant from asset cost OR record Deferred Grant Income amortized over useful life."
        ),
        "journal_templates": [
            {"label": "IAS 20 deferred income option", "debit": "Cash / Bank", "credit": "Deferred Grant Income (amortized with depreciation)"},
            {"label": "IAS 20 cost-deduction option", "debit": "Cash / Bank", "credit": "PPE / Bearer Plant Cost (IAS 16)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not recognize a machinery/bearer-plant grant immediately in P&L on day 1 under IAS 41.34.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS41, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias41_forward_sales_contracts",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.16"],
        "cross_references": ["IAS 37", "IFRS 9"],
        "title": "Forward Contracts for Future Sale of Biological Assets",
        "topic": "contracts_fair_value",
        "triggers": [
            "forward contract", "fixed price crop contract", "pre-sold wheat",
            "advance contract sale", "locked rate harvest", "ias 41.16",
        ],
        "recognition_tests": [
            "Was a future sale price locked in advance for livestock or standing crops?",
            "Is the contract price different from current active market price (onerous contract check under IAS 37)?",
        ],
        "treatment_summary": (
            "Fair value of a biological asset is NOT automatically adjusted simply because a forward sale contract "
            "exists (IAS 41.16). Continue measuring the biological asset at active market FVLCTS. If the forward "
            "contract becomes onerous (locked price < fulfillment cost), assess a separate provision under IAS 37."
        ),
        "journal_templates": [
            {"label": "Advance deposit received on forward sale", "debit": "Cash / Bank", "credit": "Customer Advance / Contract Liability (IFRS 15)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Using a below-market or above-market forward contract rate as FVLCTS distorts biological asset valuation.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS41, _ICAEW_IAS41],
    },
    {
        "scenario_key": "ias41_post_harvest_processing_vs_agriculture",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.3", "IAS 41.5"],
        "cross_references": ["IAS 2", "IFRS 15"],
        "title": "Post-Harvest Processing Belongs to IAS 2, Not IAS 41",
        "topic": "processing_boundary",
        "triggers": [
            "cheese", "yogurt", "butter", "flour", "wheat milling", "sugar mill",
            "ginned cotton", "yarn", "wine", "juice", "cured tobacco", "post-harvest processing",
        ],
        "recognition_tests": [
            "Is the product already harvested and now being transformed industrially (milling, pasteurizing, fermenting, ginning)?",
        ],
        "treatment_summary": (
            "IAS 41 ends strictly at harvest. Processing harvested produce into cheese, yogurt, flour, sugar, "
            "yarn, juice, or wine is manufacturing under IAS 2 Inventories (not agricultural activity). Use the "
            "harvest FVLCTS as raw-material deemed cost, add conversion costs (IAS 2.12), and value at lower of "
            "cost and NRV."
        ),
        "journal_templates": [
            {"label": "Move harvested milk/wheat into processing", "debit": "Work in Progress / Production (IAS 2)", "credit": "Inventory - Harvested Produce (IAS 2)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not apply FVLCTS revaluation gains to processed inventory such as flour, sugar, cheese, or yarn.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IAS41, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias41_aquaculture_poultry_and_forestry",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.4", "IAS 41.5"],
        "cross_references": ["IAS 2", "IAS 16"],
        "title": "Poultry (Broilers vs Layers), Aquaculture, and Forestry",
        "topic": "sector_examples",
        "triggers": [
            "poultry", "broiler", "layer hen", "day old chick", "fish farm",
            "aquaculture", "shrimp farm", "timber plantation", "eucalyptus", "poplar", "forestry",
        ],
        "recognition_tests": [
            "Are birds raised for meat (broilers = consumable IAS 41) or eggs (layers = bearer animal IAS 41)?",
            "Are fish/timber actively managed (feeding, stocking, replanting -> IAS 41) vs wild harvest (outside scope)?",
        ],
        "treatment_summary": (
            "Managed broilers, layer hens, fish farm stock, and plantation timber are ALL inside IAS 41 at FVLCTS. "
            "Collected eggs, netted/harvested fish, and felled logs transfer to IAS 2 Inventory at point-of-harvest "
            "FVLCTS. Note: Poultry feed, medicines, and fingerling care are operating expenses/inputs (never PPE)."
        ),
        "journal_templates": [
            {"label": "Stock day-old chicks / fish fingerlings", "debit": "Biological Assets (IAS 41)", "credit": "Cash / Bank / Payable"},
            {"label": "Collect eggs / harvest fish", "debit": "Inventory - Eggs / Fish (IAS 2, at FVLCTS)", "credit": "Gain / Harvest Transfer (IAS 41)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Feed and vaccines are inputs (IAS 2 / expense), not additions to biological asset cost under FVLCTS.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAP_GUIDE, _ICAI_INDAS41],
    },
    {
        "scenario_key": "ias41_pk_agriculture_income_tax_interaction",
        "standard": "IAS 41",
        "paragraph_refs": ["IAS 41.12", "ITO 2001 Sec 41", "ITO 2001 Sec 153"],
        "cross_references": ["IAS 12", "IAS 2"],
        "title": "Pakistan Agricultural Income (ITO 2001 Sec 41) vs Processing & WHT",
        "topic": "pakistan_tax",
        "triggers": [
            "agricultural income", "farm tax", "section 41", "kissan", "mandi",
            "pakistan farm", "provincial agri tax", "wht farm", "wheat sale pakistan",
        ],
        "recognition_tests": [
            "Is the revenue pure agricultural income from land in Pakistan (exempt under ITO 2001 Sec 41, provincial agri tax applies)?",
            "Or commercial trading / processing income (flour milling, retail packaging, dairy processing -> normal federal tax)?",
        ],
        "treatment_summary": (
            "Accounting follows IAS 41 regardless of tax exemption. For Pakistan tax, raw agricultural income "
            "from cultivating land in Pakistan is exempt from federal income tax under Section 41 ITO 2001 (subject "
            "to provincial agricultural income tax). Industrial processing or trading of purchased produce is taxable "
            "business income. Note Section 153 WHT applies on prescribed goods/services payments to vendors unless "
            "an exemption certificate applies."
        ),
        "journal_templates": [
            {"label": "Sale of raw harvested produce (farm revenue)", "debit": "Cash / Bank / Trade Receivable", "credit": "Agricultural Produce Sales Revenue (IFRS 15)"},
        ],
        "clarification_questions": [
            {
                "field": "note",
                "question": "Is this income purely from selling your own harvested crop (exempt u/s 41 federal), or from trading/processing purchased produce?",
                "options": [
                    {"value": "OWN_HARVEST", "label": "Own harvested crop (Sec 41 agricultural income)"},
                    {"value": "TRADING_PROCESSING", "label": "Trading or processing (normal business income)"},
                ],
            }
        ],
        "pitfalls": [
            "Do not skip IAS 41 fair value accounting just because farm income is federally exempt.",
            "Do not mix own-farm exempt revenue with commercial trading/processing revenue in the same ledger.",
        ],
        "jurisdiction": "PK_ITO_2001",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAP_GUIDE],
    },
]
