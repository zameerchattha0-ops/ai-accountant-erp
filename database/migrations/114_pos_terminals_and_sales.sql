-- ============================================================================
-- 114: RETAIL POS TERMINALS, WEBHOOK KEYS & IDEMPOTENT POS RECEIPTS
-- ============================================================================
CREATE TABLE IF NOT EXISTS public.pos_terminals (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    terminal_name   text NOT NULL,
    terminal_code   text NOT NULL,
    fbr_pos_id      text,
    api_key_hash    text NOT NULL,
    api_key_last4   text NOT NULL,
    is_active       boolean NOT NULL DEFAULT true,
    last_used_at    timestamptz,
    created_by      uuid,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, terminal_code)
);

CREATE TABLE IF NOT EXISTS public.pos_sales (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     uuid NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    terminal_id         uuid REFERENCES public.pos_terminals(id) ON DELETE SET NULL,
    external_receipt_id text NOT NULL,
    receipt_number      text NOT NULL,
    sale_date           date NOT NULL DEFAULT current_date,
    payment_method      text NOT NULL DEFAULT 'CASH' CHECK (payment_method IN ('CASH', 'CARD', 'SPLIT', 'MOBILE')),
    subtotal            numeric(18,2) NOT NULL DEFAULT 0,
    tax_total           numeric(18,2) NOT NULL DEFAULT 0,
    discount_total      numeric(18,2) NOT NULL DEFAULT 0,
    total               numeric(18,2) NOT NULL DEFAULT 0,
    items               jsonb NOT NULL DEFAULT '[]'::jsonb,
    journal_entry_id    uuid REFERENCES public.journal_entries(id),
    fbr_invoice_number  text,
    fbr_qr_payload      text,
    created_by          uuid,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, external_receipt_id)
);

CREATE INDEX IF NOT EXISTS idx_pos_terminals_hash
    ON public.pos_terminals (api_key_hash) WHERE is_active = true;
CREATE INDEX IF NOT EXISTS idx_pos_sales_org_date
    ON public.pos_sales (organization_id, sale_date DESC);

ALTER TABLE public.pos_terminals ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pos_sales ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.pos_terminals, public.pos_sales FROM PUBLIC, anon;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.pos_terminals, public.pos_sales TO service_role;
GRANT SELECT ON TABLE public.pos_terminals, public.pos_sales TO authenticated;

DO $$
DECLARE
    tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['pos_terminals', 'pos_sales']
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_org_read', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR SELECT TO authenticated USING (EXISTS (SELECT 1 FROM public.organization_members m WHERE m.organization_id = %I.organization_id AND m.user_id = auth.uid()))',
            tbl || '_org_read', tbl, tbl
        );
    END LOOP;
END $$;
