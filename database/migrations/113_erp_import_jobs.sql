-- ============================================================================
-- 113: AI-ASSISTED CSV / EXCEL ERP IMPORT JOBS & PER-ROW IDEMPOTENT LEDGER
-- ============================================================================
-- Supports local-first (IndexedDB) chunked batching with server-side
-- dry-run validation, Decimal Trial Balance gating, per-row idempotency,
-- and resumable batch commits with zero LLM hallucination.
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.import_jobs (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id    uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    entity_type        text NOT NULL CHECK (entity_type IN (
                           'CHART_OF_ACCOUNTS',
                           'CUSTOMERS',
                           'SUPPLIERS',
                           'PRODUCTS',
                           'SERVICES',
                           'OPENING_BALANCES',
                           'INVOICES',
                           'PURCHASE_BILLS',
                           'JOURNAL_ENTRIES',
                           'FIXED_ASSETS'
                       )),
    source_system      text,
    filename           text NOT NULL,
    file_sha256        text NOT NULL,
    column_mapping     jsonb NOT NULL DEFAULT '{}'::jsonb,
    total_rows         integer NOT NULL DEFAULT 0 CHECK (total_rows >= 0),
    validated_rows     integer NOT NULL DEFAULT 0 CHECK (validated_rows >= 0),
    imported_rows      integer NOT NULL DEFAULT 0 CHECK (imported_rows >= 0),
    failed_rows        integer NOT NULL DEFAULT 0 CHECK (failed_rows >= 0),
    status             text NOT NULL DEFAULT 'MAPPING' CHECK (status IN (
                           'MAPPING',
                           'VALIDATING',
                           'READY',
                           'IMPORTING',
                           'PARTIAL',
                           'COMPLETED',
                           'CANCELLED'
                       )),
    trial_balance_diff numeric(18,2),
    created_by         uuid,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.import_job_rows (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id  uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    job_id           uuid NOT NULL REFERENCES public.import_jobs(id) ON DELETE CASCADE,
    row_index        integer NOT NULL CHECK (row_index >= 0),
    idempotency_key  text NOT NULL,
    payload          jsonb NOT NULL DEFAULT '{}'::jsonb,
    status           text NOT NULL DEFAULT 'PENDING' CHECK (status IN (
                         'PENDING',
                         'VALID',
                         'INVALID',
                         'IMPORTED',
                         'SKIPPED',
                         'FAILED'
                     )),
    target_record_id uuid,
    error_code       text,
    error_message    text,
    attempts         integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (job_id, row_index),
    UNIQUE (organization_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_import_jobs_org
    ON public.import_jobs (organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_import_job_rows_job_status
    ON public.import_job_rows (job_id, status, row_index);

ALTER TABLE public.import_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.import_job_rows ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE
    public.import_jobs,
    public.import_job_rows
FROM PUBLIC, anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.import_jobs,
    public.import_job_rows
TO service_role;

GRANT SELECT ON TABLE
    public.import_jobs,
    public.import_job_rows
TO authenticated;

DO $$
DECLARE
    tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['import_jobs', 'import_job_rows']
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_org_read', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR SELECT TO authenticated USING (EXISTS (SELECT 1 FROM public.organization_members m WHERE m.organization_id = %I.organization_id AND m.user_id = auth.uid()))',
            tbl || '_org_read', tbl, tbl
        );
    END LOOP;
END $$;
