-- ============================================================================
-- 112: ONE-TIME ORG E-INVOICING ONBOARDING (FBR/PRAL DI + LICENSED INTEGRATOR)
-- ============================================================================
-- Stores per-organization e-invoicing configuration & fiscal identity WITHOUT
-- ever persisting plaintext API tokens, client certificates, or private keys
-- in public tables.  All secrets live encrypted in Supabase Vault behind
-- service-role-only SECURITY DEFINER RPCs (matching migration 083).
--
-- Also adds:
--   - public.einvoicing_submissions (immutable submission / retry audit log)
--   - FBR tracking columns on public.invoices
--   - Optional HS/UOM/SRO defaults on public.products & province on customers
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.org_einvoicing_connections (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id         uuid NOT NULL UNIQUE REFERENCES public.organizations(id) ON DELETE CASCADE,
    provider                text NOT NULL DEFAULT 'FBR_PRAL_DI'
                            CHECK (provider IN ('FBR_PRAL_DI', 'FBR_TIER1_POS', 'LICENSED_INTEGRATOR')),
    environment             text NOT NULL DEFAULT 'SANDBOX'
                            CHECK (environment IN ('SANDBOX', 'PRODUCTION')),
    status                  text NOT NULL DEFAULT 'NOT_CONFIGURED'
                            CHECK (status IN ('NOT_CONFIGURED', 'PENDING_VERIFICATION', 'LINKED', 'ERROR', 'REVOKED')),
    api_base_url            text,
    seller_ntn_cnic         text NOT NULL DEFAULT '',
    seller_strn             text,
    seller_business_name    text NOT NULL DEFAULT '',
    seller_province         text NOT NULL DEFAULT '',
    seller_address          text NOT NULL DEFAULT '',
    pos_id                  text,
    default_scenario_id     text DEFAULT 'SN001',
    token_vault_secret_id   uuid,
    token_last4             text,
    cert_vault_secret_id    uuid,
    cert_key_vault_secret_id uuid,
    cert_filename           text,
    cert_fingerprint        text,
    cert_expires_at         timestamptz,
    auto_submit             boolean NOT NULL DEFAULT false,
    last_verified_at        timestamptz,
    last_error              text,
    updated_by              uuid,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.einvoicing_submissions (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id    uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    invoice_id         uuid NOT NULL REFERENCES public.invoices(id) ON DELETE CASCADE,
    provider           text NOT NULL,
    environment        text NOT NULL,
    status             text NOT NULL CHECK (status IN ('PENDING', 'SUBMITTED', 'FAILED')),
    http_status        integer,
    fbr_status_code    text,
    fbr_invoice_number text,
    qr_payload         text,
    request_payload    jsonb NOT NULL DEFAULT '{}'::jsonb,
    response_payload   jsonb,
    error_message      text,
    submitted_by       uuid,
    created_at         timestamptz NOT NULL DEFAULT now()
);

-- FBR tracking columns on invoices (non-breaking)
ALTER TABLE public.invoices
    ADD COLUMN IF NOT EXISTS fbr_status text NOT NULL DEFAULT 'NOT_SUBMITTED',
    ADD COLUMN IF NOT EXISTS fbr_invoice_number text,
    ADD COLUMN IF NOT EXISTS fbr_qr_payload text,
    ADD COLUMN IF NOT EXISTS fbr_submitted_at timestamptz,
    ADD COLUMN IF NOT EXISTS fbr_last_error text;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'invoices_fbr_status_check'
    ) THEN
        ALTER TABLE public.invoices
            ADD CONSTRAINT invoices_fbr_status_check
            CHECK (fbr_status IN ('NOT_SUBMITTED', 'PENDING', 'SUBMITTED', 'FAILED', 'EXEMPT'));
    END IF;
END $$;

-- Optional FBR item classification defaults on products
ALTER TABLE public.products
    ADD COLUMN IF NOT EXISTS hs_code text,
    ADD COLUMN IF NOT EXISTS fbr_uom text,
    ADD COLUMN IF NOT EXISTS default_sale_type text,
    ADD COLUMN IF NOT EXISTS sro_schedule_no text,
    ADD COLUMN IF NOT EXISTS sro_item_serial_no text;

-- Optional province on customers for FBR buyerProvince
ALTER TABLE public.customers
    ADD COLUMN IF NOT EXISTS province text;

-- Indexes
CREATE INDEX IF NOT EXISTS idx_einvoicing_connections_org
    ON public.org_einvoicing_connections (organization_id, status);
CREATE INDEX IF NOT EXISTS idx_einvoicing_submissions_invoice
    ON public.einvoicing_submissions (organization_id, invoice_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_invoices_fbr_status
    ON public.invoices (organization_id, fbr_status);

-- RLS & grants (metadata tables readable by org members; writes service-role only)
ALTER TABLE public.org_einvoicing_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.einvoicing_submissions ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE
    public.org_einvoicing_connections,
    public.einvoicing_submissions
FROM PUBLIC, anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.org_einvoicing_connections,
    public.einvoicing_submissions
TO service_role;

GRANT SELECT ON TABLE
    public.org_einvoicing_connections,
    public.einvoicing_submissions
TO authenticated;

DO $$
DECLARE
    tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'org_einvoicing_connections', 'einvoicing_submissions'
    ]
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_org_read', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR SELECT TO authenticated USING (EXISTS (SELECT 1 FROM public.organization_members m WHERE m.organization_id = %I.organization_id AND m.user_id = auth.uid()))',
            tbl || '_org_read', tbl, tbl
        );
    END LOOP;
END $$;

-- ----------------------------------------------------------------------------
-- Service-role-only Supabase Vault RPCs (zero secrets in browser or public DB)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.upsert_org_einvoicing_secret(
    p_organization_id uuid,
    p_kind text,
    p_secret_value text
)
RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = vault, public
AS $$
DECLARE
    v_name text;
    v_existing_id uuid;
    v_secret_id uuid;
BEGIN
    IF p_kind NOT IN ('token', 'cert', 'cert_key') THEN
        RAISE EXCEPTION 'Invalid e-invoicing secret kind: %', p_kind;
    END IF;
    IF p_secret_value IS NULL OR length(btrim(p_secret_value)) = 0 THEN
        RAISE EXCEPTION 'Secret value cannot be empty';
    END IF;

    v_name := 'einvoicing:' || p_organization_id::text || ':' || p_kind;

    SELECT id INTO v_existing_id
    FROM vault.secrets
    WHERE name = v_name
    LIMIT 1;

    IF v_existing_id IS NOT NULL THEN
        PERFORM vault.update_secret(
            v_existing_id,
            p_secret_value,
            v_name,
            'Per-org e-invoicing credential (' || p_kind || ')'
        );
        RETURN v_existing_id;
    END IF;

    SELECT vault.create_secret(
        p_secret_value,
        v_name,
        'Per-org e-invoicing credential (' || p_kind || ')'
    ) INTO v_secret_id;

    RETURN v_secret_id;
END;
$$;

CREATE OR REPLACE FUNCTION public.get_org_einvoicing_secret(
    p_organization_id uuid,
    p_kind text
)
RETURNS text
LANGUAGE sql
SECURITY DEFINER
SET search_path = vault, public
AS $$
    SELECT decrypted_secret
    FROM vault.decrypted_secrets
    WHERE name = 'einvoicing:' || p_organization_id::text || ':' || p_kind
    LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION public.delete_org_einvoicing_secret(
    p_organization_id uuid,
    p_kind text
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = vault, public
AS $$
DECLARE
    v_deleted integer;
BEGIN
    DELETE FROM vault.secrets
    WHERE name = 'einvoicing:' || p_organization_id::text || ':' || p_kind;
    GET DIAGNOSTICS v_deleted = ROW_COUNT;
    RETURN v_deleted > 0;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.upsert_org_einvoicing_secret(uuid, text, text) FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.get_org_einvoicing_secret(uuid, text) FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.delete_org_einvoicing_secret(uuid, text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.upsert_org_einvoicing_secret(uuid, text, text) TO service_role;
GRANT EXECUTE ON FUNCTION public.get_org_einvoicing_secret(uuid, text) TO service_role;
GRANT EXECUTE ON FUNCTION public.delete_org_einvoicing_secret(uuid, text) TO service_role;
