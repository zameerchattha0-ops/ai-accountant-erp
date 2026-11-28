-- =====================================================================
-- Migration 105: Procurement Accrual Bill/JE, Payment Traceability & Tool Seed
-- =====================================================================
-- 1. Link GRN stage rows to their accrued Purchase Bill (PUR-#), posted
--    accrual Journal Entry, and settlement Payment (PAY-#) + channel.
-- 2. Extend create_purchase_bill_atomic to honour p_header->>'status'
--    (so GRN accrual creates PUR-# atomically in 'OPEN' status alongside
--    its balanced accrual journal).
-- 3. Seed missing procurement/status tool slugs in ai.tools so /ai-activity
--    tool telemetry records deterministic calls cleanly.
-- =====================================================================

alter table public.purchase_orders
  add column if not exists accrual_bill_id uuid references public.purchase_bills(id) on delete set null,
  add column if not exists accrual_journal_entry_id uuid references public.journal_entries(id) on delete set null,
  add column if not exists payment_id uuid references public.payments(id) on delete set null,
  add column if not exists payment_method text,
  add column if not exists bank_account_id uuid references public.bank_accounts(id) on delete set null,
  add column if not exists cash_account_id uuid references public.cash_accounts(id) on delete set null;

create index if not exists idx_purchase_orders_accrual_bill
  on public.purchase_orders (organization_id, accrual_bill_id);

create index if not exists idx_purchase_orders_payment
  on public.purchase_orders (organization_id, payment_id);

create or replace function public.create_purchase_bill_atomic(
  p_organization_id uuid,
  p_header jsonb,
  p_items jsonb default '[]'::jsonb,
  p_journal jsonb default null
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $function$
declare
  v_bill public.purchase_bills;
  v_item jsonb;
  v_line jsonb;
  v_idx integer := 0;
  v_items jsonb := '[]'::jsonb;
  v_entry_id uuid;
  v_supplier uuid;
  v_bill_status public.bill_status;
begin
  v_supplier := (p_header->>'supplier_id')::uuid;
  if v_supplier is null then
    raise exception 'supplier_id is required' using errcode = '22023';
  end if;
  if not exists (
    select 1 from public.suppliers s
    where s.id = v_supplier and s.organization_id = p_organization_id
  ) then
    raise exception 'supplier % does not belong to organization %',
      v_supplier, p_organization_id using errcode = '42501';
  end if;

  v_bill_status := coalesce(
    nullif(upper(trim(coalesce(p_header->>'status', ''))), '')::public.bill_status,
    'DRAFT'::public.bill_status
  );

  insert into public.purchase_bills (
    organization_id, supplier_id, status, bill_date, due_date, payment_terms_days,
    supplier_invoice_ref, currency_code, subtotal, discount_total,
    tax_total, total, notes, created_by,
    source_order_id, source_rfq_id, source_po_id, source_grn_id
  )
  values (
    p_organization_id, v_supplier, v_bill_status,
    coalesce((p_header->>'bill_date')::date, current_date),
    (p_header->>'due_date')::date,
    coalesce((p_header->>'payment_terms_days')::smallint, 30),
    p_header->>'supplier_invoice_ref',
    (p_header->>'currency_code')::char(3),
    coalesce((p_header->>'subtotal')::numeric, 0),
    coalesce((p_header->>'discount_total')::numeric, 0),
    coalesce((p_header->>'tax_total')::numeric, 0),
    coalesce((p_header->>'total')::numeric, 0),
    p_header->>'notes',
    (p_header->>'created_by')::uuid,
    (p_header->>'source_order_id')::uuid,
    (p_header->>'source_rfq_id')::uuid,
    (p_header->>'source_po_id')::uuid,
    (p_header->>'source_grn_id')::uuid
  )
  returning * into v_bill;

  for v_item in select * from jsonb_array_elements(coalesce(p_items, '[]'::jsonb))
  loop
    v_idx := v_idx + 1;
    insert into public.purchase_bill_items (
      organization_id, bill_id, line_number, description, product_id,
      expense_account_id, project_id, fixed_asset_id, quantity, unit_price,
      discount_amount, tax_rate_id, tax_amount, line_total
    )
    values (
      p_organization_id, v_bill.id, v_idx,
      coalesce(v_item->>'description', ''),
      (v_item->>'product_id')::uuid,
      (v_item->>'expense_account_id')::uuid,
      (v_item->>'project_id')::uuid,
      (v_item->>'fixed_asset_id')::uuid,
      coalesce((v_item->>'quantity')::numeric, 1),
      coalesce((v_item->>'unit_price')::numeric, 0),
      coalesce((v_item->>'discount_amount')::numeric, 0),
      (v_item->>'tax_rate_id')::uuid,
      coalesce((v_item->>'tax_amount')::numeric, 0),
      coalesce((v_item->>'line_total')::numeric, 0)
    )
    returning to_jsonb(purchase_bill_items.*) into v_line;
    v_items := v_items || jsonb_build_array(v_line);
  end loop;

  if p_journal is not null
     and jsonb_typeof(coalesce(p_journal->'lines', 'null'::jsonb)) = 'array'
     and jsonb_array_length(p_journal->'lines') > 0
  then
    if (
      select coalesce(sum(coalesce((l->>'debit')::numeric, 0)), 0)
           - coalesce(sum(coalesce((l->>'credit')::numeric, 0)), 0)
      from jsonb_array_elements(p_journal->'lines') l
    ) <> 0 then
      raise exception 'journal for bill % is not balanced', v_bill.id
        using errcode = '23514';
    end if;

    insert into public.journal_entries (
      organization_id, transaction_date, description, reference,
      status, source_type, source_id, currency_code, created_by
    )
    values (
      p_organization_id,
      coalesce((p_journal->>'transaction_date')::date, v_bill.bill_date),
      coalesce(p_journal->>'description', 'Bill ' || v_bill.bill_number),
      p_journal->>'reference',
      'DRAFT', 'purchase_bill', v_bill.id,
      (p_journal->>'currency_code')::char(3),
      (p_header->>'created_by')::uuid
    )
    returning id into v_entry_id;

    for v_line in select * from jsonb_array_elements(p_journal->'lines')
    loop
      insert into public.journal_lines (
        organization_id, entry_id, account_id, description,
        debit, credit, supplier_id, project_id
      )
      values (
        p_organization_id, v_entry_id,
        (v_line->>'account_id')::uuid,
        v_line->>'description',
        coalesce((v_line->>'debit')::numeric, 0),
        coalesce((v_line->>'credit')::numeric, 0),
        (v_line->>'supplier_id')::uuid,
        (v_line->>'project_id')::uuid
      );
    end loop;

    update public.purchase_bills
    set journal_entry_id = v_entry_id
    where id = v_bill.id
    returning * into v_bill;
  end if;

  return jsonb_build_object(
    'bill', to_jsonb(v_bill),
    'items', v_items,
    'item_count', v_idx,
    'journal_entry_id', v_entry_id
  );
end;
$function$;

revoke all on function public.create_purchase_bill_atomic(uuid, jsonb, jsonb, jsonb) from public;
revoke all on function public.create_purchase_bill_atomic(uuid, jsonb, jsonb, jsonb) from anon;
revoke all on function public.create_purchase_bill_atomic(uuid, jsonb, jsonb, jsonb) from authenticated;
grant execute on function public.create_purchase_bill_atomic(uuid, jsonb, jsonb, jsonb) to service_role;

-- Seed procurement & document status tools in ai.tools for complete telemetry
do $$
declare
  v_mod_router uuid;
begin
  select id into v_mod_router
  from ai.agent_modules
  where module_type = 'TOOL_ROUTER'
  order by execution_order asc
  limit 1;

  if v_mod_router is not null then
    insert into ai.tools (
      name, slug, description, purpose, module_id, tool_type,
      read_only, requires_confirmation, requires_validation, requires_accounting_engine,
      organization_scoped, risk_level, status, implementation_reference
    ) values
    (
      'Update Document Status', 'update_document_status',
      'Advance procurement or document status across ERP modules',
      'Promote RFQ -> PO -> GRN -> Bill or update document status safely',
      v_mod_router, 'MUTATION', false, false, true, true, true, 'MEDIUM', 'ACTIVE',
      'tools/document_status_tools.py'
    ),
    (
      'Create Purchase Order', 'create_purchase_order',
      'Create an RFQ or confirmed Purchase Order',
      'Initiate procurement workflow with linked line items',
      v_mod_router, 'MUTATION', false, false, false, false, true, 'LOW', 'ACTIVE',
      'services/purchase_order_service.py'
    ),
    (
      'Get Purchase Order', 'get_purchase_order',
      'Retrieve purchase order or RFQ details',
      'Load procurement document with items and chain',
      v_mod_router, 'QUERY', true, false, false, false, true, 'LOW', 'ACTIVE',
      'services/purchase_order_service.py'
    )
    on conflict (slug) do nothing;
  end if;
end $$;
