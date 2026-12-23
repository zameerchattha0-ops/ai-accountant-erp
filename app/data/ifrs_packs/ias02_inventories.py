"""IAS 2 Inventories scenario treatment cards (zero em-dashes).

Covers scope vs PPE/expense, purchase costs, discounts/deferred terms,
FIFO/WAC/specific ID, NRV write-downs & reversals, IAS 41 post-harvest handoff,
farm/production inputs, conversion overheads, spoilage, and commodity brokers.
"""
from __future__ import annotations

from typing import Any, Dict, List

_ICAP_GUIDE = {
    "source": "ICAP Financial Accounting & Reporting Syllabus / Guidance",
    "url": "https://www.icap.org.pk/",
}
_ICAEW_IAS02 = {
    "source": "ICAEW IFRS Standards Navigator (IAS 2 Inventories)",
    "url": "https://www.icaew.com/technical/corporate-reporting/ifrs",
}
_ICAI_INDAS02 = {
    "source": "ICAI Educational Material on Ind AS 2 (Inventories)",
    "url": "https://www.icai.org/",
}
_IFRS_IAS02 = {
    "source": "IFRS Foundation - IAS 2 Inventories (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ias-2-inventories/",
}

IAS02_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ias02_scope_and_resale_vs_ppe_vs_consumable",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.6", "IAS 2.8"],
        "cross_references": ["IAS 16", "IAS 1"],
        "title": "Inventory Scope: Resale Stock vs Fixed Asset vs Immediate Expense",
        "topic": "classification",
        "triggers": [
            "inventory", "stock", "resale", "merchandise", "goods for sale",
            "raw material", "work in progress", "finished goods", "product catalog",
        ],
        "recognition_tests": [
            "Held for sale in the ordinary course of business, in production for sale, or materials/supplies consumed in production.",
        ],
        "treatment_summary": (
            "Classify items held for resale, work-in-progress, or production/service raw materials under IAS 2 "
            "Inventories. Items held for multi-year internal operations belong in IAS 16 PPE; general admin "
            "consumables used immediately expense under IAS 1."
        ),
        "journal_templates": [
            {"label": "Purchase resale or raw material stock", "debit": "Inventory / Stock (IAS 2)", "credit": "Cash / Bank / Accounts Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_nature",
                "question": "Are these items bought to resell or use in production (Inventory), kept for internal use over 1 year (Fixed Asset), or consumed right away (Expense)?",
                "options": [
                    {"value": "INVENTORY", "label": "Inventory (resale or production stock, IAS 2)"},
                    {"value": "FIXED_ASSET", "label": "Fixed Asset (internal use > 1 year, IAS 16)"},
                    {"value": "CONSUMABLE", "label": "Operating Expense (used up now, IAS 1)"},
                ],
            }
        ],
        "pitfalls": [
            "A service firm buying office laptops/furniture is IAS 16 PPE, NOT IAS 2 Inventory (even if identical to products another firm sells).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias02_cost_components_and_exclusions",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.10", "IAS 2.11", "IAS 2.16"],
        "cross_references": [],
        "title": "Cost of Purchase: Inclusions vs Excluded Selling/Storage Costs",
        "topic": "initial_cost",
        "triggers": [
            "freight in", "carriage inwards", "import duty", "customs duty",
            "storage cost", "warehouse rent", "selling expense", "abnormal waste",
            "landed cost",
        ],
        "recognition_tests": [
            "Is the cost required to bring inventory to its present location and condition?",
            "Or is it storage after completion, selling/distribution, admin overhead, or abnormal waste?",
        ],
        "treatment_summary": (
            "Include purchase price, non-refundable import duties/taxes, freight-in, handling, and other costs "
            "directly attributable to acquisition. Expense abnormal waste, routine storage costs (unless essential "
            "before a further production stage), administrative overheads, and selling/delivery-out costs."
        ),
        "journal_templates": [
            {"label": "Capitalize freight-in into stock cost", "debit": "Inventory (IAS 2.11)", "credit": "Cash / Bank / Payable"},
            {"label": "Delivery-out / selling cost", "debit": "Distribution / Selling Expense (P&L)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never capitalize outbound delivery freight or refundable GST input tax into inventory cost.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAI_INDAS02],
    },
    {
        "scenario_key": "ias02_trade_discounts_rebates_and_deferred_terms",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.11", "IAS 2.18"],
        "cross_references": ["IFRS 9"],
        "title": "Trade Discounts, Supplier Rebates, and Deferred Settlement Financing",
        "topic": "discounts_financing",
        "triggers": [
            "trade discount", "volume rebate", "supplier rebate", "deferred payment",
            "12 months credit", "extended credit inventory",
        ],
        "recognition_tests": [
            "Are trade discounts/rebates deducted in arriving at net inventory cost?",
            "Does payment deferral contain a significant financing element beyond normal credit terms?",
        ],
        "treatment_summary": (
            "Deduct trade discounts, rebates, and similar items from purchase cost (IAS 2.11). When inventory is "
            "purchased on extended deferred credit beyond normal terms, separate the implied interest element and "
            "expense it over the financing period rather than inflating inventory cost (IAS 2.18)."
        ),
        "journal_templates": [
            {"label": "Net inventory purchase after discount", "debit": "Inventory (net of trade discount)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not record volume purchase rebates as miscellaneous sales revenue.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02],
    },
    {
        "scenario_key": "ias02_cost_formulas_fifo_wac_specific",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.23", "IAS 2.25", "IAS 2.27"],
        "cross_references": [],
        "title": "Inventory Cost Formulas: FIFO, Weighted Average, and Specific ID",
        "topic": "cost_formulas",
        "triggers": [
            "fifo", "lifo", "weighted average", "avco", "specific identification",
            "cost formula", "inventory valuation method",
        ],
        "recognition_tests": [
            "Are items non-interchangeable / earmarked for specific projects (Specific ID required)?",
            "Otherwise apply FIFO or Weighted Average consistently across similar items (LIFO is prohibited!).",
        ],
        "treatment_summary": (
            "Use Specific Identification for unique/non-interchangeable goods. For interchangeable items use FIFO "
            "or Weighted Average Cost (WAC/AVCO) consistently for all inventories of similar nature and use. "
            "LIFO is strictly PROHIBITED under IAS 2."
        ),
        "journal_templates": [
            {"label": "COGS on sale", "debit": "Cost of Goods Sold (P&L)", "credit": "Inventory (IAS 2)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "LIFO is disallowed under IFRS/IAS 2 and cannot be used in Pakistan IFRS reporting.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAEW_IAS02],
    },
    {
        "scenario_key": "ias02_nrv_writedown_and_reversal",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.9", "IAS 2.28", "IAS 2.33", "IAS 2.34"],
        "cross_references": [],
        "title": "Lower of Cost and NRV Write-Down and Reversal",
        "topic": "nrv_measurement",
        "triggers": [
            "nrv", "net realisable value", "net realizable value", "obsolete stock",
            "damaged inventory", "slow moving stock", "stock write down", "write-off inventory",
            "reversal of write down",
        ],
        "recognition_tests": [
            "NRV = estimated selling price minus estimated costs of completion and estimated costs necessary to make the sale.",
            "Test item-by-item (do not offset a winner against a loser!).",
        ],
        "treatment_summary": (
            "Measure inventories at the lower of cost and NRV item-by-item. Recognize any write-down to NRV as an "
            "expense in P&L in the period incurred. If circumstances later reverse, reverse the write-down through "
            "P&L (reducing COGS), capped strictly at the original cost."
        ),
        "journal_templates": [
            {"label": "NRV write-down", "debit": "Inventory Write-Down / COGS (P&L)", "credit": "Allowance for NRV / Inventory (IAS 2)"},
            {"label": "NRV reversal (capped at cost)", "debit": "Allowance for NRV / Inventory", "credit": "Reversal of Write-Down / COGS (P&L)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never write inventory ABOVE original cost on an NRV reversal.",
            "Raw materials are NOT written down if the finished goods containing them will sell above cost (IAS 2.32).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAI_INDAS02],
    },
    {
        "scenario_key": "ias02_agricultural_produce_after_harvest",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.20", "IAS 41.13"],
        "cross_references": ["IAS 41"],
        "title": "Agricultural Produce Stored or Sold After Harvest",
        "topic": "ias41_handoff",
        "triggers": [
            "stored wheat", "grain warehouse", "stored cotton", "post-harvest inventory",
            "milk stock", "produce after harvest", "ias 2.20",
        ],
        "recognition_tests": [
            "Has harvest occurred? Confirm the deemed cost equals point-of-harvest FVLCTS from IAS 41.",
        ],
        "treatment_summary": (
            "Once agricultural produce is harvested, its IAS 41 FVLCTS at harvest becomes DEEMED COST under IAS 2.20. "
            "Subsequent value changes are tested at lower of deemed cost and NRV (no further IAS 41 FVLCTS gains)."
        ),
        "journal_templates": [
            {"label": "Sale of harvested grain from warehouse", "debit": "Cost of Goods Sold (deemed cost) + Cash/AR", "credit": "Inventory - Grain + Sales Revenue"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not adjust stored wheat upward for market price rises unless operating as a commodity broker-trader (IAS 2.3(b)).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAP_GUIDE],
    },
    {
        "scenario_key": "ias02_farm_and_production_raw_materials",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.6", "IAS 2.32"],
        "cross_references": ["IAS 41", "IAS 1"],
        "title": "Farm and Production Raw Materials (Inputs, Fuel, Packaging)",
        "topic": "raw_materials",
        "triggers": [
            "raw materials", "packaging material", "cartons", "bags", "fertilizer stock",
            "seed stock", "diesel stock", "chemicals", "fabric roll",
        ],
        "recognition_tests": [
            "Will the materials be consumed in production or held for resale rather than long-term operational use?",
        ],
        "treatment_summary": (
            "Raw materials, packaging, seeds, fertilizer, and fuel held for production/farming are IAS 2 "
            "Inventory (if stocked) or Operating Expense (if consumed right away), NEVER IAS 16 Fixed Assets "
            "regardless of PKR amount."
        ),
        "journal_templates": [
            {"label": "Stock raw materials / inputs", "debit": "Inventory - Raw Materials & Inputs (IAS 2)", "credit": "Cash / Bank / Payable"},
            {"label": "Issue to production / field", "debit": "Production / Farming Input Expense (COGS)", "credit": "Inventory - Raw Materials & Inputs"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never route bulk purchases of consumables/raw materials into Fixed Assets.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAP_GUIDE, _ICAI_INDAS02],
    },
    {
        "scenario_key": "ias02_conversion_costs_overhead_allocation",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.12", "IAS 2.13"],
        "cross_references": [],
        "title": "Manufacturing Conversion Costs and Normal Capacity Overhead",
        "topic": "conversion_costs",
        "triggers": [
            "factory overhead", "fixed overhead", "normal capacity", "idle factory",
            "conversion cost", "direct labor wip", "work in progress",
        ],
        "recognition_tests": [
            "Is fixed production overhead allocated based on NORMAL capacity (not abnormally low actual output)?",
        ],
        "treatment_summary": (
            "Allocate fixed production overheads to conversion cost based on NORMAL production capacity. "
            "Unallocated overhead caused by abnormally low production or idle plant MUST be expensed immediately "
            "in P&L (IAS 2.13)."
        ),
        "journal_templates": [
            {"label": "Absorb normal overhead vs idle expense", "debit": "WIP Inventory (normal) + Idle Capacity Expense (P&L)", "credit": "Factory Overhead Applied"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never inflate unit inventory cost during a factory slowdown by allocating full fixed overhead over low output.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAEW_IAS02],
    },
    {
        "scenario_key": "ias02_normal_vs_abnormal_spoilage",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.16(a)"],
        "cross_references": [],
        "title": "Normal vs Abnormal Wastage and Spoilage",
        "topic": "spoilage",
        "triggers": [
            "wastage", "spoilage", "shrinkage", "evaporation", "damaged batch",
            "abnormal loss", "normal loss", "expired stock",
        ],
        "recognition_tests": [
            "Is the loss expected in normal production/handling (normal loss) or caused by fire/flood/error/expiry (abnormal)?",
        ],
        "treatment_summary": (
            "Normal, unavoidable shrinkage/wastage is absorbed into the cost of remaining good units. "
            "Abnormal waste of materials, labor, or other production costs is excluded from inventory and "
            "expensed immediately in P&L (IAS 2.16(a))."
        ),
        "journal_templates": [
            {"label": "Abnormal spoilage / fire loss", "debit": "Abnormal Stock Loss (P&L)", "credit": "Inventory (IAS 2)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not hide abnormal theft/spoilage losses inside closing inventory valuation.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAI_INDAS02],
    },
    {
        "scenario_key": "ias02_commodity_broker_traders_and_biological_handoff",
        "standard": "IAS 2",
        "paragraph_refs": ["IAS 2.3(b)", "IAS 2.5"],
        "cross_references": ["IAS 41"],
        "title": "Commodity Broker-Traders Exception (FVLCTS Allowed)",
        "topic": "broker_traders",
        "triggers": [
            "commodity broker", "grain trader", "commodity trader", "cotton broker",
            "sugar trader", "fvlcts inventory", "ias 2.3",
        ],
        "recognition_tests": [
            "Does the entity principally buy/sell commodities for short-term profit from price/broker margin fluctuations?",
        ],
        "treatment_summary": (
            "Commodity broker-traders are exempt from lower-of-cost-and-NRV and may measure commodity inventories "
            "at Fair Value Less Costs to Sell (FVLCTS), with changes recognized in Profit or Loss (IAS 2.3(b)). "
            "Regular manufacturers, retailers, and farmers holding harvested grain do NOT qualify."
        ),
        "journal_templates": [
            {"label": "Broker-trader period-end FV gain", "debit": "Commodity Inventory (IAS 2.3(b))", "credit": "Fair Value Gain (P&L)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not apply the broker-trader exception to a manufacturing entity holding commodities for production.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IAS02, _ICAEW_IAS02],
    },
]
