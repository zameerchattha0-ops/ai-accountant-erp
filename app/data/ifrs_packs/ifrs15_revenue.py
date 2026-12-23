"""IFRS 15 Revenue from Contracts with Customers scenario treatment cards (zero em-dashes)."""
from __future__ import annotations

from typing import Any, Dict, List

_ACCA_IFRS15 = {
    "source": "ACCA Technical Articles (IFRS 15 Revenue)",
    "url": "https://www.accaglobal.com/",
}
_ICAI_IFRS15 = {
    "source": "ICAI Ind AS 115 / IFRS 15 Educational Material",
    "url": "https://www.icai.org/",
}
_IFRS_IFRS15 = {
    "source": "IFRS Foundation - IFRS 15 Revenue (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ifrs-15-revenue-from-contracts-with-customers/",
}

IFRS15_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ifrs15_five_step_model_overview",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.9", "IFRS 15.22", "IFRS 15.31", "IFRS 15.46", "IFRS 15.73"],
        "cross_references": ["IFRS 9"],
        "title": "Five-Step Revenue Recognition Model",
        "topic": "core_model",
        "triggers": [
            "revenue recognition", "ifrs 15", "performance obligation", "contract with customer",
            "when to record sale", "service revenue", "sales invoice",
        ],
        "recognition_tests": [
            "1. Approved contract with enforceable rights and probable collection?",
            "2. Distinct performance obligations identified?",
            "3. Transaction price determined (incl. variable consideration)?",
            "4. Allocated by standalone selling prices (SSP)?",
            "5. Recognized as/when control transfers (over time vs point in time)?",
        ],
        "treatment_summary": (
            "Recognize revenue only when control of promised goods or services transfers to the customer "
            "(either over time or at a point in time), measured at the allocated transaction price. Cash received "
            "BEFORE delivery is a Contract Liability (Customer Advance), NOT revenue."
        ),
        "journal_templates": [
            {"label": "Recognize satisfied sale", "debit": "Cash / Bank / Trade Receivable", "credit": "Sales Revenue (IFRS 15)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never book customer advance deposits directly into Revenue before performance obligations are satisfied.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15, _ACCA_IFRS15],
    },
    {
        "scenario_key": "ifrs15_point_in_time_vs_over_time",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.35", "IFRS 15.38"],
        "cross_references": [],
        "title": "Over-Time vs Point-in-Time Revenue Recognition",
        "topic": "timing",
        "triggers": [
            "milestone billing", "project revenue", "construction contract", "retainer",
            "annual subscription", "software development contract", "percent completion", "over time",
        ],
        "recognition_tests": [
            "Does customer simultaneously receive & consume benefits (e.g. cleaning, SaaS, retainer)?",
            "Does entity create/enhance an asset the customer controls as built (e.g. building on customer land)?",
            "Does asset have no alternative use AND entity has enforceable right to payment for work completed to date?",
        ],
        "treatment_summary": (
            "If ANY one of the 3 IFRS 15.35 criteria holds, recognize revenue OVER time (input/output progress "
            "measure). Otherwise recognize strictly at a POINT in time when control passes (delivery, acceptance, "
            "legal title, risks and rewards)."
        ),
        "journal_templates": [
            {"label": "Over-time progress revenue", "debit": "Contract Asset / Trade Receivable", "credit": "Contract Revenue (IFRS 15.35)"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Is this a one-time delivery (recognize at handover) or ongoing work/subscription earned over months?",
                "options": [
                    {"value": "POINT_IN_TIME", "label": "One-time delivery / handover (Point in time)"},
                    {"value": "OVER_TIME", "label": "Ongoing service / subscription / project (Over time)"},
                ],
            }
        ],
        "pitfalls": [
            "Milestone invoicing does NOT equal revenue recognition; measure real progress toward satisfaction.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15, _ICAI_IFRS15],
    },
    {
        "scenario_key": "ifrs15_customer_advances_and_contract_liabilities",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.105", "IFRS 15.106", "IFRS 15.107"],
        "cross_references": [],
        "title": "Customer Advances (Contract Liability) vs Unbilled Revenue (Contract Asset)",
        "topic": "contract_balances",
        "triggers": [
            "customer advance", "upfront payment", "retainer received", "deposit from customer",
            "unearned revenue", "deferred revenue", "unbilled revenue", "contract liability",
            "contract asset",
        ],
        "recognition_tests": [
            "Cash received or billed before work delivered -> Contract Liability (Deferred Revenue).",
            "Work completed before unconditional right to bill -> Contract Asset (distinct from Trade Receivable).",
        ],
        "treatment_summary": (
            "Record cash received before delivering goods/services as a Contract Liability (Customer Advance / "
            "Deferred Revenue). Release to Revenue as obligations are satisfied. Use Contract Asset when earned "
            "but billing is still conditional on further performance; use Trade Receivable once unconditional."
        ),
        "journal_templates": [
            {"label": "Advance deposit received", "debit": "Cash / Bank", "credit": "Customer Advance / Contract Liability"},
            {"label": "Satisfy obligation against advance", "debit": "Customer Advance / Contract Liability", "credit": "Sales / Service Revenue"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not net Contract Assets and Contract Liabilities across different customer contracts.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15, _ACCA_IFRS15],
    },
    {
        "scenario_key": "ifrs15_bundled_contracts_and_ssp_allocation",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.27", "IFRS 15.73", "IFRS 15.76"],
        "cross_references": [],
        "title": "Bundled Deliverables and Standalone Selling Price (SSP) Allocation",
        "topic": "allocation",
        "triggers": [
            "bundle", "package deal", "hardware and support", "software plus installation",
            "free service included", "standalone selling price", "ssp allocation",
        ],
        "recognition_tests": [
            "Are goods and services distinct (customer can benefit on its own + separately identifiable in contract)?",
        ],
        "treatment_summary": (
            "When a single contract bundles distinct obligations (e.g. machine + 2-year maintenance, or telecom "
            "handset + monthly plan), allocate the total transaction price proportionally based on each item's "
            "Standalone Selling Price (SSP), NOT nominal invoice prices."
        ),
        "journal_templates": [
            {"label": "Bundled sale (equipment + deferred maintenance)", "debit": "Cash / AR", "credit": "Equipment Revenue (SSP) + Deferred Maintenance Liability (SSP)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not recognize 100% of a bundled contract upfront when ongoing maintenance/support is bundled inside.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15, _ACCA_IFRS15],
    },
    {
        "scenario_key": "ifrs15_variable_consideration_discounts_returns",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.50", "IFRS 15.51", "IFRS 15.56", "IFRS 15.B21"],
        "cross_references": ["IAS 2"],
        "title": "Variable Consideration, Volume Discounts, Penalties, and Right of Return",
        "topic": "variable_consideration",
        "triggers": [
            "right of return", "volume discount", "rebate to customer", "early payment discount",
            "performance bonus", "late penalty", "refund liability", "credit note estimate",
        ],
        "recognition_tests": [
            "Estimate using expected value or most likely amount, constrained to avoid significant revenue reversal.",
        ],
        "treatment_summary": (
            "Reduce revenue for expected rebates, discounts, penalties, and returns (record a Refund Liability "
            "and a Right-to-Recover Asset for returned goods). Recognize variable bonuses only when it is highly "
            "probable no significant cumulative revenue reversal will occur."
        ),
        "journal_templates": [
            {"label": "Sale with expected return/rebate", "debit": "Cash / AR", "credit": "Revenue (net) + Refund Liability"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not defer expected sales returns as Bad Debt Expense; reduce Revenue directly.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15, _ICAI_IFRS15],
    },
    {
        "scenario_key": "ifrs15_principal_vs_agent",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.B34", "IFRS 15.B37"],
        "cross_references": [],
        "title": "Principal (Gross Revenue) vs Agent (Net Commission Only)",
        "topic": "principal_agent",
        "triggers": [
            "commission", "agent", "marketplace", "dropshipping", "broker fee",
            "pass through billing", "gross vs net revenue", "consignment broker",
        ],
        "recognition_tests": [
            "Who has primary responsibility for fulfilling the promise?",
            "Who bears inventory risk before/after transfer?",
            "Who has discretion in establishing the selling price?",
        ],
        "treatment_summary": (
            "If the entity controls the good/service before transfer (Principal), recognize GROSS sales revenue "
            "and COGS. If it only arranges transfer for another party (Agent, e.g. marketplace, travel agent, "
            "commission broker), recognize ONLY the NET fee or commission."
        ),
        "journal_templates": [
            {"label": "Agent commission transaction", "debit": "Cash / Receivable", "credit": "Commission Income (net) + Payable to Principal"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Did you buy and control these goods before selling (Principal), or just arrange the sale for a commission (Agent)?",
                "options": [
                    {"value": "PRINCIPAL", "label": "Principal (record full sale & COGS)"},
                    {"value": "AGENT", "label": "Agent (record commission fee only)"},
                ],
            }
        ],
        "pitfalls": [
            "Grossing up pass-through customer receipts overstates revenue and misleads tax/audit metrics.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IFRS15, _IFRS_IFRS15],
    },
    {
        "scenario_key": "ifrs15_warranties_assurance_vs_service",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.B28", "IFRS 15.B30", "IFRS 15.B31"],
        "cross_references": ["IAS 37"],
        "title": "Warranties: Assurance (IAS 37 Provision) vs Service-Type (IFRS 15)",
        "topic": "warranties",
        "triggers": [
            "warranty", "extended warranty", "service warranty", "product guarantee", "defect guarantee",
        ],
        "recognition_tests": [
            "Can the customer purchase the warranty separately, or does it provide an extra service beyond fixing defects at delivery?",
        ],
        "treatment_summary": (
            "Standard statutory/defect-assurance warranty is NOT a separate revenue obligation (recognize a "
            "Warranty Provision under IAS 37). An extended or separately sold service-type warranty IS a separate "
            "performance obligation under IFRS 15 (defer revenue and recognize over coverage period)."
        ),
        "journal_templates": [
            {"label": "Extended service warranty sold", "debit": "Cash / AR", "credit": "Deferred Warranty Revenue (Contract Liability)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not book 100% of an extended 3-year warranty fee as revenue on day 1.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15, _ICAI_IFRS15],
    },
    {
        "scenario_key": "ifrs15_significant_financing_component",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.60", "IFRS 15.63"],
        "cross_references": ["IFRS 9"],
        "title": "Significant Financing Component (Deferred Payment > 12 Months)",
        "topic": "financing_component",
        "triggers": [
            "installment sale", "deferred customer payment", "2 year credit sale",
            "significant financing", "interest free installments",
        ],
        "recognition_tests": [
            "Is the gap between delivery and payment > 12 months (practical expedient allows ignoring <= 12 months)?",
        ],
        "treatment_summary": (
            "If timing between delivery and payment exceeds 12 months and confers a significant financing benefit, "
            "split the consideration into (1) Revenue at cash selling price today and (2) Interest Income (or "
            "Expense for early upfront prepayments) over the financing term."
        ),
        "journal_templates": [
            {"label": "Installment sale > 12 months", "debit": "Trade Receivable (PV)", "credit": "Sales Revenue (cash price)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Discounting is not required if payment is due within 12 months of transfer (IFRS 15.63).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15],
    },
    {
        "scenario_key": "ifrs15_bill_and_hold_and_consignment",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.B77", "IFRS 15.B79", "IFRS 15.B81"],
        "cross_references": ["IAS 2"],
        "title": "Bill-and-Hold and Consignment Arrangements",
        "topic": "control_transfer",
        "triggers": [
            "bill and hold", "consignment", "goods at dealer", "hold stock for customer",
            "dispatched on approval",
        ],
        "recognition_tests": [
            "Bill-and-hold requires: substantive customer-requested reason, separately identified goods, ready for transfer, entity cannot redirect them.",
            "Consignment: NO revenue until the dealer/distributor sells to an end customer (goods stay in YOUR IAS 2 inventory!).",
        ],
        "treatment_summary": (
            "Do NOT recognize revenue on consignment shipments until the consignee sells to the end buyer (or "
            "control passes). For bill-and-hold, recognize revenue before shipment ONLY if all 4 strict criteria "
            "in IFRS 15.B81 are documented."
        ),
        "journal_templates": [
            {"label": "Dispatch goods on consignment (no revenue)", "debit": "Inventory on Consignment (IAS 2)", "credit": "Inventory - Warehouse (IAS 2)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Booking revenue simply by raising an invoice for goods kept unsold at a dealer violates IFRS 15.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15, _ACCA_IFRS15],
    },
    {
        "scenario_key": "ifrs15_contract_costs_capitalization",
        "standard": "IFRS 15",
        "paragraph_refs": ["IFRS 15.91", "IFRS 15.94", "IFRS 15.95"],
        "cross_references": ["IAS 38"],
        "title": "Incremental Costs of Obtaining a Contract (Sales Commissions)",
        "topic": "contract_costs",
        "triggers": [
            "sales commission contract", "bid cost", "tender fee", "cost to obtain contract",
            "ifrs 15.91",
        ],
        "recognition_tests": [
            "Would the cost have been incurred ONLY because the contract was won (incremental)?",
            "Practical expedient: expense immediately if amortization period <= 12 months.",
        ],
        "treatment_summary": (
            "Capitalize incremental costs to win a contract (e.g. success-based sales commissions) when expected to "
            "be recovered and amortization > 12 months; expense bid/proposal/legal costs incurred win-or-lose immediately."
        ),
        "journal_templates": [
            {"label": "Capitalize multi-year sales commission", "debit": "Contract Acquisition Cost Asset (IFRS 15.91)", "credit": "Cash / Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never capitalize unsuccessful tender costs or salaried sales team base pay.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS15],
    },
]
