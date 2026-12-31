-- Migration 116: Allow quotation lifecycle timestamp updates (sent_at, accepted_at, rejected_at, converted_at)
-- without triggering the material-edit immutability guard in guard_document_lifecycle().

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
  elsif TG_TABLE_NAME = 'quotations' then
    v_material_edit :=
      to_jsonb(OLD) - ARRAY['status','updated_at','sent_at','accepted_at','rejected_at','converted_at'] is distinct from
      to_jsonb(NEW) - ARRAY['status','updated_at','sent_at','accepted_at','rejected_at','converted_at'];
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
