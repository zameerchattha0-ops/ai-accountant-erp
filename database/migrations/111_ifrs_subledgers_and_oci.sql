-- ============================================================================
-- 111: IFRS / IAS SUB-LEDGER TABLES, OCI TAGS & ASSET REVALUATION/IMPAIRMENT
-- ============================================================================
-- Provides real, strongly-typed database schema for advanced IFRS/IAS events
-- so the AI agent never hallucinates missing columns or tables:
--   1. public.accounts: optional statement_section (e.g. OCI_EQUITY) + ifrs_tag
--   2. public.fixed_assets: IAS 16 revaluation + IAS 36 impairment + bearer plants
--      (preserves existing generated column book_value untouched)
--   3. public.asset_transactions: extend transaction_type CHECK to allow
--      IMPAIRMENT and IMPAIRMENT_REVERSAL alongside REVALUATION
--   4. New org-scoped sub-ledger tables:
--        - public.biological_assets     (IAS 41)
--        - public.leases                (IFRS 16)
--        - public.provisions            (IAS 37)
--        - public.contract_balances     (IFRS 15)
--        - public.financial_disclosures (IAS 10 / IAS 37 / IAS 41 notes)
-- ============================================================================

-- 1. Account statement section & IFRS tagging (non-breaking)
ALTER TABLE public.accounts
    ADD COLUMN IF NOT EXISTS statement_section text,
    ADD COLUMN IF NOT EXISTS ifrs_tag text;

-- 2. Fixed assets extensions (IAS 16 revaluation, IAS 36 impairment, bearer plants)
ALTER TABLE public.fixed_assets
    ADD COLUMN IF NOT EXISTS measurement_model text NOT NULL DEFAULT 'COST',
    ADD COLUMN IF NOT EXISTS revaluation_adjustment numeric(18,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS revaluation_surplus_balance numeric(18,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS last_revaluation_date date,
    ADD COLUMN IF NOT EXISTS accumulated_impairment numeric(18,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS last_impairment_date date,
    ADD COLUMN IF NOT EXISTS is_bearer_plant boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS maturity_status text NOT NULL DEFAULT 'MATURE',
    ADD COLUMN IF NOT EXISTS cgu_name text,
    ADD COLUMN IF NOT EXISTS ifrs_standard text NOT NULL DEFAULT 'IAS 16',
    ADD COLUMN IF NOT EXISTS gl_revaluation_surplus_account_id uuid REFERENCES public.accounts(id),
    ADD COLUMN IF NOT EXISTS gl_impairment_account_id uuid REFERENCES public.accounts(id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fixed_assets_measurement_model_check'
    ) THEN
        ALTER TABLE public.fixed_assets
            ADD CONSTRAINT fixed_assets_measurement_model_check
            CHECK (measurement_model IN ('COST', 'REVALUATION'));
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fixed_assets_maturity_status_check'
    ) THEN
        ALTER TABLE public.fixed_assets
            ADD CONSTRAINT fixed_assets_maturity_status_check
            CHECK (maturity_status IN ('IMMATURE', 'MATURE'));
    END IF;
END $$;

-- 3. Extend asset_transactions CHECK for IAS 36 impairment events
ALTER TABLE public.asset_transactions
    DROP CONSTRAINT IF EXISTS asset_transactions_transaction_type_check;
ALTER TABLE public.asset_transactions
    ADD CONSTRAINT asset_transactions_transaction_type_check
    CHECK (transaction_type = ANY (ARRAY[
        'PURCHASE'::text,
        'DEPRECIATION'::text,
        'REVALUATION'::text,
        'IMPAIRMENT'::text,
        'IMPAIRMENT_REVERSAL'::text,
        'DISPOSAL'::text,
        'WRITE_OFF'::text
    ]));

-- 4. IAS 41: Biological Assets Register
CREATE TABLE IF NOT EXISTS public.biological_assets (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    asset_code          text NOT NULL,
    name                text NOT NULL,
    species_category    text NOT NULL CHECK (species_category IN (
                            'CONSUMABLE_ANIMAL', 'BEARER_ANIMAL',
                            'CONSUMABLE_CROP', 'PRODUCE_ON_BEARER'
                        )),
    measurement_model   text NOT NULL DEFAULT 'FVLCTS' CHECK (measurement_model IN ('FVLCTS', 'COST_FALLBACK')),
    quantity            numeric(18,4) NOT NULL DEFAULT 1,
    unit_label          text NOT NULL DEFAULT 'head',
    fair_value_per_unit numeric(18,2) NOT NULL DEFAULT 0,
    costs_to_sell       numeric(18,2) NOT NULL DEFAULT 0,
    carrying_value      numeric(18,2) NOT NULL DEFAULT 0,
    last_valuation_date date,
    gl_account_id       uuid REFERENCES public.accounts(id),
    status              text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'HARVESTED', 'SOLD', 'DECEASED')),
    notes               text,
    created_by          uuid,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, asset_code)
);

-- 5. IFRS 16: Leases Register
CREATE TABLE IF NOT EXISTS public.leases (
    id                           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id              uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    lease_code                   text NOT NULL,
    asset_description            text NOT NULL,
    role                         text NOT NULL DEFAULT 'LESSEE' CHECK (role IN ('LESSEE', 'LESSOR')),
    classification               text NOT NULL DEFAULT 'CAPITALIZED' CHECK (classification IN (
                                     'CAPITALIZED', 'SHORT_TERM_EXEMPT', 'LOW_VALUE_EXEMPT', 'FINANCE', 'OPERATING'
                                 )),
    commencement_date            date NOT NULL,
    end_date                     date,
    term_months                  integer NOT NULL CHECK (term_months > 0),
    incremental_borrowing_rate   numeric(8,4) NOT NULL DEFAULT 0,
    periodic_payment             numeric(18,2) NOT NULL DEFAULT 0,
    payment_frequency            text NOT NULL DEFAULT 'MONTHLY' CHECK (payment_frequency IN ('MONTHLY', 'QUARTERLY', 'ANNUALLY')),
    initial_rou_cost             numeric(18,2) NOT NULL DEFAULT 0,
    lease_liability_balance      numeric(18,2) NOT NULL DEFAULT 0,
    rou_accumulated_depreciation numeric(18,2) NOT NULL DEFAULT 0,
    rou_account_id               uuid REFERENCES public.accounts(id),
    liability_account_id         uuid REFERENCES public.accounts(id),
    status                       text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'TERMINATED', 'EXPIRED')),
    notes                        text,
    created_by                   uuid,
    created_at                   timestamptz NOT NULL DEFAULT now(),
    updated_at                   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, lease_code)
);

-- 6. IAS 37: Provisions Register
CREATE TABLE IF NOT EXISTS public.provisions (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id          uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    provision_code           text NOT NULL,
    name                     text NOT NULL,
    category                 text NOT NULL CHECK (category IN (
                                 'WARRANTY', 'LEGAL', 'DECOMMISSIONING',
                                 'RESTRUCTURING', 'ONEROUS_CONTRACT', 'OTHER'
                             )),
    probability              text NOT NULL DEFAULT 'PROBABLE' CHECK (probability IN ('PROBABLE', 'POSSIBLE', 'REMOTE')),
    best_estimate            numeric(18,2) NOT NULL DEFAULT 0,
    discount_rate            numeric(8,4) NOT NULL DEFAULT 0,
    carrying_amount          numeric(18,2) NOT NULL DEFAULT 0,
    expected_settlement_date date,
    gl_account_id            uuid REFERENCES public.accounts(id),
    status                   text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'PARTIALLY_SETTLED', 'SETTLED', 'REVERSED')),
    notes                    text,
    created_by               uuid,
    created_at               timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, provision_code)
);

-- 7. IFRS 15: Contract Balances (Contract Liability / Asset / Refund Liability)
CREATE TABLE IF NOT EXISTS public.contract_balances (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id   uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    balance_code      text NOT NULL,
    customer_id       uuid REFERENCES public.customers(id),
    contract_ref      text,
    balance_type      text NOT NULL CHECK (balance_type IN ('CONTRACT_LIABILITY', 'CONTRACT_ASSET', 'REFUND_LIABILITY')),
    description       text NOT NULL,
    original_amount   numeric(18,2) NOT NULL DEFAULT 0,
    recognized_amount numeric(18,2) NOT NULL DEFAULT 0,
    remaining_amount  numeric(18,2) NOT NULL DEFAULT 0,
    start_date        date,
    end_date          date,
    recognition_basis text NOT NULL DEFAULT 'POINT_IN_TIME' CHECK (recognition_basis IN ('POINT_IN_TIME', 'OVER_TIME')),
    gl_account_id     uuid REFERENCES public.accounts(id),
    status            text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'SETTLED', 'CANCELLED')),
    notes             text,
    created_by        uuid,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, balance_code)
);

-- 8. IAS 10 / IAS 37 / IAS 41: Financial Statement Disclosures Register
CREATE TABLE IF NOT EXISTS public.financial_disclosures (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id      uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    disclosure_code      text NOT NULL,
    standard             text NOT NULL,
    disclosure_type      text NOT NULL CHECK (disclosure_type IN (
                             'NON_ADJUSTING_EVENT', 'CONTINGENT_LIABILITY',
                             'CONTINGENT_ASSET', 'GOING_CONCERN',
                             'FAIR_VALUE_NOTE', 'ESTIMATE_CHANGE', 'OTHER'
                         )),
    reporting_period_end date,
    event_date           date,
    title                text NOT NULL,
    description          text NOT NULL,
    estimated_amount     numeric(18,2),
    is_material          boolean NOT NULL DEFAULT true,
    journal_entry_id     uuid REFERENCES public.journal_entries(id),
    status               text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'RESOLVED', 'SUPERSEDED')),
    created_by           uuid,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, disclosure_code)
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_biological_assets_org ON public.biological_assets (organization_id, status);
CREATE INDEX IF NOT EXISTS idx_leases_org ON public.leases (organization_id, status);
CREATE INDEX IF NOT EXISTS idx_provisions_org ON public.provisions (organization_id, status);
CREATE INDEX IF NOT EXISTS idx_contract_balances_org ON public.contract_balances (organization_id, status);
CREATE INDEX IF NOT EXISTS idx_financial_disclosures_org ON public.financial_disclosures (organization_id, standard);

-- RLS & service-role / member access
ALTER TABLE public.biological_assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.leases ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.provisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.contract_balances ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.financial_disclosures ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE
    public.biological_assets,
    public.leases,
    public.provisions,
    public.contract_balances,
    public.financial_disclosures
FROM PUBLIC, anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.biological_assets,
    public.leases,
    public.provisions,
    public.contract_balances,
    public.financial_disclosures
TO service_role;

GRANT SELECT ON TABLE
    public.biological_assets,
    public.leases,
    public.provisions,
    public.contract_balances,
    public.financial_disclosures
TO authenticated;

DO $$
DECLARE
    tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'biological_assets', 'leases', 'provisions', 'contract_balances', 'financial_disclosures'
    ]
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_org_read', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR SELECT TO authenticated USING (EXISTS (SELECT 1 FROM public.organization_members m WHERE m.organization_id = %I.organization_id AND m.user_id = auth.uid()))',
            tbl || '_org_read', tbl, tbl
        );
    END LOOP;
END $$;
