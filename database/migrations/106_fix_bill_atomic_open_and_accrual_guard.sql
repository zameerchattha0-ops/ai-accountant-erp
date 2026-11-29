-- =====================================================================
-- Migration 106: Fix create_purchase_bill_atomic OPEN Insert & Bill Voiding
-- =====================================================================
-- Root causes fixed:
-- 1. create_purchase_bill_atomic previously inserted purchase_bills with
--    status='OPEN' BEFORE updating journal_entry_id, causing trigger
--    guard_document_lifecycle() (P0001) to reject the update because
--    journal_entry_id was treated as a material edit on an OPEN bill.
--    Fix: Insert header as 'DRAFT', attach items + journal entry, then
--    set journal_entry_id & requested status ('OPEN' / etc.) while OLD.status = 'DRAFT'.
-- 2. Exclude 'voided_at' in guard_document_lifecycle() so voiding an
--    unpaid OPEN accrual bill (e.g. when cancelling an unpromoted GRN)
--    succeeds cleanly instead of hitting P0001.
-- =====================================================================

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

  -- Always insert initially as DRAFT so attached lines, journal link, and final
  -- status promotion commit inside the single atomic transaction without
  -- tripping guard_document_lifecycle() prematurely.
  insert into public.purchase_bills (
    organization_id, supplier_id, status, bill_date, due_date, payment_terms_days,
    supplier_invoice_ref, currency_code, subtotal, discount_total,
    tax_total, total, notes, created_by,
    source_order_id, source_rfq_id, source_po_id, source_grn_id
  )
  values (
    p_organization_id, v_supplier, 'DRAFT'::public.bill_status,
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
    set journal_entry_id = v_entry_id,
        status = v_bill_status
    where id = v_bill.id
    returning * into v_bill;
  elsif v_bill_status <> 'DRAFT'::public.bill_status then
    update public.purchase_bills
    set status = v_bill_status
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

create or replace function public.guard_document_lifecycle()
returns trigger
language plpgsql
set search_path = public
as $$
declare
  v_label         text;
  v_source_type   text;
  v_terminal      text[];
  v_allocations   integer := 0;
  v_journals      integer := 0;
  v_material_edit boolean;
  v_delete_ok     boolean;
begin
  if TG_TABLE_NAME = 'invoices' then
    v_material_edit :=
      to_jsonb(OLD) - ARRAY['status','updated_at','amount_paid','paid_at','sent_at','voided_at'] is distinct from
      to_jsonb(NEW) - ARRAY['status','updated_at','amount_paid','paid_at','sent_at','voided_at'];
  elsif TG_TABLE_NAME = 'purchase_bills' then
    v_material_edit :=
      to_jsonb(OLD) - ARRAY['status','updated_at','amount_paid','paid_at','voided_at'] is distinct from
      to_jsonb(NEW) - ARRAY['status','updated_at','amount_paid','paid_at','voided_at'];
  else
    v_material_edit :=
      to_jsonb(OLD) - ARRAY['status','updated_at'] is distinct from
      to_jsonb(NEW) - ARRAY['status','updated_at'];
  end if;

  case TG_TABLE_NAME
    when 'quotations' then
      v_label := 'Quotation'; v_source_type := 'quotation';
      v_terminal := ARRAY['CONVERTED'::quotation_status]::text[];
      v_delete_ok := (OLD.status = 'DRAFT');
    when 'purchase_bills' then
      v_label := 'Purchase bill'; v_source_type := 'purchase_bill';
      v_terminal := ARRAY['VOIDED'::bill_status]::text[];
      v_delete_ok := (OLD.status = 'DRAFT');
    when 'invoices' then
      v_label := 'Invoice'; v_source_type := 'invoice';
      v_terminal := ARRAY['CREDITED'::invoice_status,'VOIDED'::invoice_status]::text[];
      v_delete_ok := (OLD.status = 'DRAFT');
    when 'expenses' then
      v_label := 'Expense'; v_source_type := 'expense';
      v_terminal := ARRAY['CANCELLED'::expense_status]::text[];
      v_delete_ok := (OLD.status <> 'PAID');
    when 'payments' then
      v_label := 'Payment'; v_source_type := 'payment';
      v_terminal := ARRAY['CANCELLED'::payment_status,'REVERSED'::payment_status]::text[];
      v_delete_ok := true;
    when 'receipts' then
      v_label := 'Receipt'; v_source_type := 'receipt';
      v_terminal := ARRAY['CANCELLED'::payment_status,'REVERSED'::payment_status]::text[];
      v_delete_ok := true;
    else
      raise exception 'guard_document_lifecycle: unhandled table %', TG_TABLE_NAME;
  end case;

  if TG_OP = 'DELETE' then
    select count(*) into v_journals
    from public.journal_entries je
    where je.source_type = v_source_type and je.source_id = OLD.id;
    if v_journals > 0 then
      raise exception
        '% cannot be deleted because a linked journal entry exists - use the document''s own correction path (reversal / credit note / purchase return) instead.',
        v_label;
    end if;

    if TG_TABLE_NAME = 'payments' then
      select count(*) into v_allocations
      from public.payment_allocations a where a.payment_id = OLD.id;
    elsif TG_TABLE_NAME = 'receipts' then
      select count(*) into v_allocations
      from public.receipt_allocations a where a.receipt_id = OLD.id;
    end if;
    if v_allocations > 0 then
      raise exception
        '% cannot be deleted while allocations exist (% found) - remove the allocations first.',
        v_label, v_allocations;
    end if;

    if not v_delete_ok then
      raise exception
        'Only DRAFT %ss can be deleted (current status: %). Use the native correction path for confirmed documents.',
        v_label, OLD.status;
    end if;
    return OLD;
  end if;

  if OLD.status::text = ANY(v_terminal) then
    raise exception
      '% is % and is locked - it cannot be modified.',
      v_label, OLD.status;
  end if;

  if TG_TABLE_NAME = 'payments' then
    select count(*) into v_allocations
    from public.payment_allocations a where a.payment_id = OLD.id;
  elsif TG_TABLE_NAME = 'receipts' then
    select count(*) into v_allocations
    from public.receipt_allocations a where a.receipt_id = OLD.id;
  end if;
  if v_allocations > 0 and v_material_edit then
    raise exception
      '% has allocations and cannot be edited - remove the allocations first.',
      v_label;
  end if;

  if TG_TABLE_NAME = 'expenses' and OLD.status::text = 'PAID' and v_material_edit then
    raise exception
      'Paid expense cannot be edited - record a reversal instead.';
  end if;

  if TG_TABLE_NAME in ('quotations','purchase_bills','invoices')
     and OLD.status::text <> 'DRAFT' and v_material_edit then
    raise exception
      '% in status % cannot be edited - only DRAFT documents are editable; use the native correction path (reversal / credit note / purchase return).',
      v_label, OLD.status;
  end if;

  return NEW;
end;
$$;
