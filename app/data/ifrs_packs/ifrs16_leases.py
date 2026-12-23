"""IFRS 16 Leases scenario treatment cards (zero em-dashes)."""
from __future__ import annotations

from typing import Any, Dict, List

_ACCA_IFRS16 = {
    "source": "ACCA Technical Articles (IFRS 16 Leases)",
    "url": "https://www.accaglobal.com/",
}
_ICAI_IFRS16 = {
    "source": "ICAI Ind AS 116 / IFRS 16 Study Material",
    "url": "https://www.icai.org/",
}
_IFRS_IFRS16 = {
    "source": "IFRS Foundation - IFRS 16 Leases (summary reference)",
    "url": "https://www.ifrs.org/issued-standards/list-of-standards/ifrs-16-leases/",
}

IFRS16_CARDS: List[Dict[str, Any]] = [
    {
        "scenario_key": "ifrs16_identifying_a_lease",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.9", "IFRS 16.B9"],
        "cross_references": ["IFRS 15"],
        "title": "Identifying a Lease vs Service Contract",
        "topic": "identification",
        "triggers": [
            "lease", "office rent agreement", "rented warehouse", "leased vehicle",
            "equipment rental", "tenancy agreement", "right to use", "contract hire",
        ],
        "recognition_tests": [
            "Is there an identified asset (no substantive substitution right held by the supplier)?",
            "Does the customer obtain substantially all economic benefits from using the asset?",
            "Does the customer direct how and for what purpose the asset is used?",
        ],
        "treatment_summary": (
            "A contract contains a lease if it conveys the right to control the use of an identified asset for a "
            "period in exchange for consideration. If the supplier holds a substantive substitution right or "
            "directs usage, treat it as a service contract (operating expense), NOT a lease."
        ),
        "journal_templates": [
            {"label": "Service / non-lease contract payment", "debit": "Service / Rental Expense (P&L)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [
            {
                "field": "transaction_purpose",
                "question": "Is this a short-term/low-value rental (straight-line expense), or a multi-year lease giving you exclusive control of a specific asset?",
                "options": [
                    {"value": "LEASE_CAPITALIZE", "label": "Multi-year lease (ROU Asset & Lease Liability, IFRS 16)"},
                    {"value": "SHORT_TERM_EXPENSE", "label": "Short-term <= 12 mo or low-value (Rent Expense)"},
                ],
            }
        ],
        "pitfalls": [
            "Do not treat every rental invoice automatically as IFRS 16 without checking term, low-value exemption, and substitution rights.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16, _ACCA_IFRS16],
    },
    {
        "scenario_key": "ifrs16_lessee_initial_recognition",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.22", "IFRS 16.23", "IFRS 16.24", "IFRS 16.26"],
        "cross_references": ["IAS 37"],
        "title": "Lessee Initial Recognition: ROU Asset and Lease Liability",
        "topic": "lessee_initial",
        "triggers": [
            "right of use asset", "rou asset", "lease liability", "commencement date",
            "present value lease", "ibr", "incremental borrowing rate", "security deposit lease",
        ],
        "recognition_tests": [
            "Determine lease term (non-cancellable period + reasonably certain extension options - reasonably certain termination).",
            "Discount unpaid lease payments using interest rate implicit in lease, or lessee's IBR.",
        ],
        "treatment_summary": (
            "At commencement, recognize a Lease Liability at PV of unpaid lease payments and a Right-of-Use (ROU) "
            "Asset = Lease Liability + advance/upfront payments + initial direct costs + PV of restoration "
            "obligations (IAS 37) - lease incentives received."
        ),
        "journal_templates": [
            {"label": "Recognize lease at commencement", "debit": "Right-of-Use (ROU) Asset (IFRS 16)", "credit": "Lease Liability + Cash (initial direct/advance)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Exclude refundable security deposits from Lease Liability (record deposits separately as Financial Asset under IFRS 9).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16, _ACCA_IFRS16],
    },
    {
        "scenario_key": "ifrs16_lessee_subsequent_measurement",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.31", "IFRS 16.32", "IFRS 16.36", "IFRS 16.38"],
        "cross_references": ["IAS 16", "IAS 36"],
        "title": "Lessee Subsequent Measurement: Depreciation + Interest Split",
        "topic": "lessee_subsequent",
        "triggers": [
            "lease payment", "monthly lease installment", "rou depreciation",
            "lease interest", "finance cost lease", "lease amortization",
        ],
        "recognition_tests": [
            "Does ownership transfer at end of lease or is there a reasonably certain purchase option? (Depreciate over useful life; otherwise shorter of useful life and lease term.)",
        ],
        "treatment_summary": (
            "Each lease payment splits into (1) Finance Cost (interest on opening lease liability) and (2) principal "
            "reduction of Lease Liability. Separately depreciate the ROU Asset (straight line typically) over the "
            "shorter of lease term and asset useful life (unless ownership transfers / purchase option is reasonably "
            "certain). Test ROU asset under IAS 36 for impairment."
        ),
        "journal_templates": [
            {"label": "Periodic lease payment split", "debit": "Interest Expense (Finance Cost) + Lease Liability (principal)", "credit": "Cash / Bank"},
            {"label": "ROU asset depreciation", "debit": "Depreciation Expense - ROU Asset", "credit": "Accumulated Depreciation - ROU Asset"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do NOT expense the full lease installment straight to Rent Expense for capitalized IFRS 16 leases.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16, _ICAI_IFRS16],
    },
    {
        "scenario_key": "ifrs16_short_term_and_low_value_exemptions",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.5", "IFRS 16.6", "IFRS 16.B3"],
        "cross_references": ["IAS 1"],
        "title": "Short-Term (<= 12 Months) and Low-Value Asset Exemptions",
        "topic": "exemptions",
        "triggers": [
            "short term lease", "11 month rent", "12 month lease", "low value lease",
            "printer rental", "laptop lease", "rent expense straight line", "monthly rent",
        ],
        "recognition_tests": [
            "Short-term: lease term <= 12 months at commencement AND contains NO purchase option (elect by class of underlying asset).",
            "Low-value: underlying asset is low value when new (e.g. tablets, PCs, small office furniture/phones; elect lease-by-lease).",
        ],
        "treatment_summary": (
            "If the lessee elects the short-term (<= 12 months, no purchase option) or low-value asset exemption, "
            "recognize lease payments as Rent/Rental Expense on a straight-line basis (or another systematic basis) "
            "without booking an ROU asset or lease liability."
        ),
        "journal_templates": [
            {"label": "Exempt short-term/low-value rent", "debit": "Rent / Lease Expense (P&L)", "credit": "Cash / Bank / Rent Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "A vehicle or building lease is NOT low-value even if remaining term is short.",
            "Do not use a low-value exemption for an asset that is dependent on or highly interrelated with another asset.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16, _ACCA_IFRS16],
    },
    {
        "scenario_key": "ifrs16_variable_lease_payments",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.27", "IFRS 16.38(b)"],
        "cross_references": [],
        "title": "Variable Lease Payments: Index/Rate vs Usage/Sales-Based",
        "topic": "variable_payments",
        "triggers": [
            "variable rent", "turnover rent", "percentage of sales rent", "cpi rent",
            "annual rent escalation", "index linked lease", "usage based lease",
        ],
        "recognition_tests": [
            "Do payments depend on an index/rate (e.g. CPI, KIBOR) -> include in Lease Liability?",
            "Or depend on sales/turnover/hours/mileage -> expense directly in P&L when triggered?",
        ],
        "treatment_summary": (
            "Include variable payments tied to an index or rate (CPI, KIBOR) in the Lease Liability using the "
            "rate at commencement (remeasure when cash flows change). Expense sales-based or usage-based variable "
            "payments (e.g. 5% of shop turnover) directly in P&L as incurred."
        ),
        "journal_templates": [
            {"label": "Turnover / usage-based rent", "debit": "Variable Lease Expense (P&L)", "credit": "Cash / Bank / Payable"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not forecast future CPI inflation increases at commencement.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16],
    },
    {
        "scenario_key": "ifrs16_lease_modifications_and_remeasurement",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.40", "IFRS 16.44", "IFRS 16.45", "IFRS 16.46"],
        "cross_references": [],
        "title": "Lease Modifications, Extensions, and Early Terminations",
        "topic": "modification",
        "triggers": [
            "lease extension", "renew lease", "terminate lease early", "lease modification",
            "reduced floor space", "rent renegotiation",
        ],
        "recognition_tests": [
            "Did the modification add a distinct right-of-use at a standalone price? (Account as separate lease.)",
            "If scope decreased (partial/early termination), derecognize proportional ROU + Liability and book gain/loss in P&L.",
        ],
        "treatment_summary": (
            "Separate lease if adding new space/assets at standalone price. Otherwise remeasure Lease Liability "
            "using a revised discount rate at modification date and adjust ROU Asset (for scope reduction, recognize "
            "the proportional difference as gain/loss in P&L)."
        ),
        "journal_templates": [
            {"label": "Scope reduction / early termination", "debit": "Lease Liability (reduced portion)", "credit": "ROU Asset (proportional) + Gain on Termination (or Dr Loss)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not forget to update the discount rate on a lease modification.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ICAI_IFRS16, _IFRS_IFRS16],
    },
    {
        "scenario_key": "ifrs16_lessor_finance_vs_operating_lease",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.61", "IFRS 16.62", "IFRS 16.63", "IFRS 16.81"],
        "cross_references": ["IAS 16", "IAS 40"],
        "title": "Lessor Accounting: Finance Lease vs Operating Lease",
        "topic": "lessor",
        "triggers": [
            "leased out property", "lessor", "rental income", "finance lease receivable",
            "operating lease income", "leased out machine",
        ],
        "recognition_tests": [
            "Does the lease transfer substantially all risks and rewards of ownership to the lessee (finance lease)?",
        ],
        "treatment_summary": (
            "Lessors classify leases as Finance (derecognize underlying asset, record Net Investment / Lease "
            "Receivable, recognize finance income over time) or Operating (keep asset on balance sheet, depreciate, "
            "recognize rental income straight line over lease term)."
        ),
        "journal_templates": [
            {"label": "Operating lease rent received", "debit": "Cash / Bank / Rent Receivable", "credit": "Rental Income (P&L)"},
            {"label": "Finance lease commencement (lessor)", "debit": "Lease Receivable (Net Investment)", "credit": "Underlying Asset (derecognized)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Lessors still distinguish finance vs operating leases (only lessees eliminated the distinction).",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16, _ACCA_IFRS16],
    },
    {
        "scenario_key": "ifrs16_sale_and_leaseback",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.98", "IFRS 16.100", "IFRS 16.103"],
        "cross_references": ["IFRS 15", "IFRS 9"],
        "title": "Sale and Leaseback Transactions (Transfer of Control Test)",
        "topic": "sale_and_leaseback",
        "triggers": [
            "sale and leaseback", "sell and lease back", "sold building leased back",
        ],
        "recognition_tests": [
            "First apply IFRS 15 to verify whether the transfer qualifies as a true SALE (control transferred).",
        ],
        "treatment_summary": (
            "If the transfer IS a sale (IFRS 15), seller-lessee measures ROU asset at the proportion of prior "
            "carrying amount retained, recognizing gain/loss ONLY on rights actually transferred to the buyer-lessor. "
            "If NOT a sale, continue carrying the asset and record a financial liability under IFRS 9."
        ),
        "journal_templates": [
            {"label": "Sale and leaseback (failed sale)", "debit": "Cash / Bank", "credit": "Financial Liability (IFRS 9)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not recognize 100% of the gain on sale when leasing back the asset.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_ACCA_IFRS16, _IFRS_IFRS16],
    },
    {
        "scenario_key": "ifrs16_subleases",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.B58"],
        "cross_references": [],
        "title": "Subleases (Classify by Reference to the ROU Asset)",
        "topic": "sublease",
        "triggers": [
            "sublease", "sublet office", "sub-rent", "intermediate lessor",
        ],
        "recognition_tests": [
            "Intermediate lessor classifies the sublease as finance or operating by comparing it to the HEAD-LEASE ROU ASSET (not the underlying property's life!).",
        ],
        "treatment_summary": (
            "Keep the head-lease Liability intact. Classify the sublease against the ROU asset (if sublease "
            "covers most of the ROU term -> finance sublease: derecognize ROU asset, record Lease Receivable)."
        ),
        "journal_templates": [
            {"label": "Finance sublease", "debit": "Sublease Receivable", "credit": "ROU Asset (+ Gain / Dr Loss)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Do not compare a 4-year sublease of a 5-year office lease against a 50-year building life; compare against the 5-year ROU asset.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16],
    },
    {
        "scenario_key": "ifrs16_advance_rent_and_lease_incentives",
        "standard": "IFRS 16",
        "paragraph_refs": ["IFRS 16.24(b)", "IFRS 16.B42"],
        "cross_references": [],
        "title": "Advance Rent, Rent-Free Periods, and Lease Incentives",
        "topic": "incentives_advances",
        "triggers": [
            "rent free period", "advance rent", "fit out contribution", "lease incentive",
            "prepaid rent", "key money",
        ],
        "recognition_tests": [
            "Is the contract capitalized (IFRS 16 ROU) or an exempt short-term lease (straight-line expense)?",
        ],
        "treatment_summary": (
            "Under IFRS 16 capitalized leases, deduct landlord incentives (e.g. fit-out cash) from the ROU Asset "
            "cost and add advance payments made on or before commencement. Under short-term exemptions, spread "
            "rent-free periods and incentives straight-line across the full lease term."
        ),
        "journal_templates": [
            {"label": "Landlord fit-out incentive received", "debit": "Cash / Bank", "credit": "Right-of-Use Asset (cost reduction)"},
        ],
        "clarification_questions": [],
        "pitfalls": [
            "Never record a rent-free period as zero expense in month 1 while full rent hits later months.",
        ],
        "jurisdiction": "GLOBAL",
        "effective_from": "2024-01-01",
        "source_citations": [_IFRS_IFRS16],
    },
]
