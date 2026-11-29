-- =====================================================================
-- Migration 107: Structured Hierarchical Chart of Accounts & Duplicate Cleanup
-- =====================================================================
-- 1. Universal (all orgs):
--    - Re-parents party sub-ledgers off duplicate AR (1101/1102/...) and
--      AP (2011/2012/...) control roots onto canonical 1100 / 2010 and
--      removes orphaned, unreferenced duplicate control headings.
--    - Marks canonical 1100 Accounts Receivable and 2010 Accounts Payable
--      with is_control_account = true.
--    - Re-parents obvious unnested Asset/Liability/Expense/Revenue accounts
--      under Current Assets, Non-Current Assets, Property Plant & Equipment,
--      Current Liabilities, Non-Current Liabilities, Operating Expenses,
--      and Finance Costs (collision-safe, UUID-preserving).
-- 2. Structured Hierarchy & Code Numbering (collision-safe for legacy
--    unnested charts such as Zameer Labs PVT Ltd):
--    - Revenue split:
--        4000 Product Sales -> 4000-001, 4000-002, ... + General Sales Revenue
--        4001 Revenue from Services -> 4001-001, 4001-002, ...
--        4900 Other Income -> 4900-001 Interest Income
--    - Assets hierarchy:
--        1000 Current Assets -> Bank, Cash, Clearing, 1100 AR (-> 1100-0001...),
--                               Inventory, Prepaid Expenses, Sales Tax Input
--        1500 Non-Current Assets -> 1510 Property, Plant & Equipment
--                                     (-> 1510-001..), 1600 Loans Receivable
--    - Liabilities hierarchy:
--        2000 Current Liabilities -> 2010 AP (-> 2010-0001...), Sales Tax Payable,
--                                    WHT Payable, Accrued Salaries, Current Loan
--        2200 Non-Current Liabilities -> 2300 Long-Term Loans (-> 2310)
-- =====================================================================

-- ---------------------------------------------------------------------
-- PART A — Universal Duplicate AR/AP Consolidation & Control Flag
-- ---------------------------------------------------------------------
do $$
declare
  org        record;
  canon_ar   uuid;
  canon_ap   uuid;
  dup_row    record;
  child_row  record;
  next_idx   int;
  new_code   text;
  fk_count   int;
begin
  for org in select id from public.organizations loop
    -- 1. Canonical 1100 AR
    select id into canon_ar from public.accounts
     where organization_id = org.id and code = '1100'
       and account_type::text = 'ASSET' and is_active
     limit 1;
    if canon_ar is not null then
      update public.accounts set is_control_account = true
       where id = canon_ar and is_control_account = false;

      for dup_row in
        select id, code from public.accounts
         where organization_id = org.id
           and account_type::text = 'ASSET'
           and lower(trim(name)) in ('accounts receivable', 'receivables', 'trade receivables')
           and id <> canon_ar
           and code ~ '^110[1-9]$'
         order by code
      loop
        -- Move any children onto canon_ar with next 1100-xxxx sub-code
        for child_row in
          select id, code from public.accounts
           where organization_id = org.id and parent_account_id = dup_row.id
           order by code
        loop
          next_idx := 1;
          loop
            new_code := '1100-' || lpad(next_idx::text, 4, '0');
            exit when not exists (
              select 1 from public.accounts a
               where a.organization_id = org.id and a.code = new_code
            );
            next_idx := next_idx + 1;
          end loop;
          update public.accounts
             set parent_account_id = canon_ar,
                 code = new_code,
                 updated_at = now()
           where id = child_row.id;
        end loop;

        -- Only remove duplicate control row if 0 children and 0 FK refs remain
        select count(*) into fk_count from (
          select 1 from public.accounts where parent_account_id = dup_row.id
          union all
          select 1 from public.journal_lines where account_id = dup_row.id
          union all
          select 1 from public.customers where receivable_account_id = dup_row.id
        ) refs;
        if fk_count = 0 then
          delete from public.accounts where id = dup_row.id;
        end if;
      end loop;
    end if;

    -- 2. Canonical 2010 AP
    select id into canon_ap from public.accounts
     where organization_id = org.id and code = '2010'
       and account_type::text = 'LIABILITY' and is_active
     limit 1;
    if canon_ap is not null then
      update public.accounts set is_control_account = true
       where id = canon_ap and is_control_account = false;

      for dup_row in
        select id, code from public.accounts
         where organization_id = org.id
           and account_type::text = 'LIABILITY'
           and lower(trim(name)) in ('accounts payable', 'payables', 'trade payables')
           and id <> canon_ap
           and code ~ '^201[1-9]$'
         order by code
      loop
        for child_row in
          select id, code from public.accounts
           where organization_id = org.id and parent_account_id = dup_row.id
           order by code
        loop
          next_idx := 1;
          loop
            new_code := '2010-' || lpad(next_idx::text, 4, '0');
            exit when not exists (
              select 1 from public.accounts a
               where a.organization_id = org.id and a.code = new_code
            );
            next_idx := next_idx + 1;
          end loop;
          update public.accounts
             set parent_account_id = canon_ap,
                 code = new_code,
                 updated_at = now()
           where id = child_row.id;
        end loop;

        select count(*) into fk_count from (
          select 1 from public.accounts where parent_account_id = dup_row.id
          union all
          select 1 from public.journal_lines where account_id = dup_row.id
          union all
          select 1 from public.suppliers where payable_account_id = dup_row.id
        ) refs;
        if fk_count = 0 then
          delete from public.accounts where id = dup_row.id;
        end if;
      end loop;
    end if;
  end loop;
end $$;


-- ---------------------------------------------------------------------
-- PART B — Structured Asset, Liability, Revenue & Expense Hierarchy
--   Re-codes legacy 1900/1910/1920 & 4000..4030 flat rows cleanly when
--   their canonical target codes are free (idempotent on repeated runs),
--   links parent_account_id across all sections, and preserves every UUID.
-- ---------------------------------------------------------------------
do $$
declare
  org          record;
  ca_id        uuid;
  nca_id       uuid;
  ppe_id       uuid;
  cl_id        uuid;
  ncl_id       uuid;
  prod_rev_id  uuid;
  svc_rev_id   uuid;
  other_inc_id uuid;
  opex_id      uuid;
  fin_cost_id  uuid;
  acc_rec      record;
  next_idx     int;
  new_code     text;
begin
  for org in select id from public.organizations loop

    -- B1. ASSETS: 1900 Current Assets -> 1000, 1910 Non-Current -> 1500,
    --     1920 PPE -> 1510, PPE leaves -> 1510-001.., Loans Receivable -> 1600
    select id into ca_id from public.accounts
     where organization_id = org.id and account_type::text = 'ASSET'
       and lower(trim(name)) = 'current assets' and is_active limit 1;
    select id into nca_id from public.accounts
     where organization_id = org.id and account_type::text = 'ASSET'
       and lower(trim(name)) = 'non-current assets' and is_active limit 1;
    select id into ppe_id from public.accounts
     where organization_id = org.id and account_type::text = 'ASSET'
       and lower(trim(name)) = 'property, plant & equipment' and is_active limit 1;

    if ca_id is not null and not exists (
      select 1 from public.accounts a where a.organization_id = org.id and a.code = '1000' and a.id <> ca_id
    ) then
      update public.accounts set code = '1000', updated_at = now()
       where id = ca_id and code <> '1000';
    end if;

    -- Re-parent Current Assets leaves under ca_id
    if ca_id is not null then
      update public.accounts
         set parent_account_id = ca_id, updated_at = now()
       where organization_id = org.id
         and account_type::text = 'ASSET'
         and parent_account_id is null
         and id <> ca_id
         and code in ('1010','1020','1030','1090','1100','1200','1300','1310','1320','1330')
         and lower(trim(name)) not in ('current assets', 'non-current assets', 'property, plant & equipment', 'loans receivable');
    end if;

    -- Move flat legacy PPE leaves (1500..1520) into 1510-001.. first so 1500 & 1510 codes are freed
    if ppe_id is not null then
      for acc_rec in
        select id, code, name from public.accounts
         where organization_id = org.id
           and account_type::text = 'ASSET'
           and id <> ppe_id
           and id <> coalesce(nca_id, gen_random_uuid())
           and is_active
           and (
             parent_account_id = ppe_id
             or code in ('1500','1501','1502','1510','1520')
           )
           and lower(trim(name)) not in ('current assets','non-current assets','property, plant & equipment')
           and code !~ '^1510-\d+$'
         order by
           case when lower(name) like '%accumulated depreciation%' then 2 else 1 end,
           code
      loop
        next_idx := 1;
        loop
          new_code := '1510-' || lpad(next_idx::text, 3, '0');
          exit when not exists (
            select 1 from public.accounts a where a.organization_id = org.id and a.code = new_code
          );
          next_idx := next_idx + 1;
        end loop;
        update public.accounts
           set parent_account_id = ppe_id,
               code = new_code,
               updated_at = now()
         where id = acc_rec.id;
      end loop;
    end if;

    if nca_id is not null and not exists (
      select 1 from public.accounts a where a.organization_id = org.id and a.code = '1500' and a.id <> nca_id
    ) then
      update public.accounts set code = '1500', parent_account_id = null, updated_at = now()
       where id = nca_id and code <> '1500';
    end if;

    if ppe_id is not null and nca_id is not null and not exists (
      select 1 from public.accounts a where a.organization_id = org.id and a.code = '1510' and a.id <> ppe_id
    ) then
      update public.accounts set code = '1510', parent_account_id = nca_id, updated_at = now()
       where id = ppe_id and (code <> '1510' or parent_account_id is distinct from nca_id);
    end if;

    if nca_id is not null then
      -- Loans Receivable (1350 -> 1600) under Non-Current Assets if 1600 is free
      update public.accounts
         set parent_account_id = nca_id,
             code = case
               when code = '1350' and not exists (
                 select 1 from public.accounts x where x.organization_id = org.id and x.code = '1600'
               ) then '1600'
               else code
             end,
             updated_at = now()
       where organization_id = org.id
         and account_type::text = 'ASSET'
         and lower(trim(name)) = 'loans receivable'
         and (parent_account_id is distinct from nca_id or code = '1350');
    end if;


    -- B2. LIABILITIES: 2900 Current Liabilities -> 2000, 2910 Non-Current -> 2200
    select id into cl_id from public.accounts
     where organization_id = org.id and account_type::text = 'LIABILITY'
       and lower(trim(name)) = 'current liabilities' and is_active limit 1;
    select id into ncl_id from public.accounts
     where organization_id = org.id and account_type::text = 'LIABILITY'
       and lower(trim(name)) = 'non-current liabilities' and is_active limit 1;

    if cl_id is not null and not exists (
      select 1 from public.accounts a where a.organization_id = org.id and a.code = '2000' and a.id <> cl_id
    ) then
      update public.accounts set code = '2000', parent_account_id = null, updated_at = now()
       where id = cl_id and code <> '2000';
    end if;
    if cl_id is not null then
      update public.accounts
         set parent_account_id = cl_id, updated_at = now()
       where organization_id = org.id
         and account_type::text = 'LIABILITY'
         and parent_account_id is null
         and id <> cl_id
         and code in ('2010','2110','2120','2121','2130','2140');
    end if;

    if ncl_id is not null and not exists (
      select 1 from public.accounts a where a.organization_id = org.id and a.code = '2200' and a.id <> ncl_id
    ) then
      update public.accounts set code = '2200', parent_account_id = null, updated_at = now()
       where id = ncl_id and code <> '2200';
    end if;


    -- B3. REVENUE:
    --   Organize flat 4000..4030 charts into:
    --     4000 Product Sales -> 4000-001, 4000-002, ...
    --     4001 Revenue from Services -> 4001-001, 4001-002, ...
    --     4900 Other Income -> 4900-001 Interest Income
    --   Applies to orgs that have flat "4000 Revenue" (or missing "Product Sales"/"Revenue from Services"
    --   with 4xxx sub-accounts), preserving onboarding template orgs that already use Operating Revenue.
    select id into prod_rev_id from public.accounts
     where organization_id = org.id and account_type::text = 'REVENUE'
       and (lower(trim(name)) = 'product sales' or (code = '4000' and lower(trim(name)) = 'revenue'))
       and is_active
     limit 1;

    if prod_rev_id is not null then
      -- First move any existing product revenue streams (4001..4009, 4011..4099 excluding 4010/4020/4030 services) under 4000-xxx
      for acc_rec in
        select id, code, name from public.accounts
         where organization_id = org.id
           and account_type::text = 'REVENUE'
           and id <> prod_rev_id
           and is_active
           and code ~ '^40(0[1-9]|1[1-9]|[2-9]\d)$'
           and lower(trim(name)) not like '%service%'
           and lower(trim(name)) not like '%consulting%'
           and lower(trim(name)) not like '%maintenance%'
           and lower(trim(name)) not like '%software development%'
           and lower(trim(name)) <> 'other income'
           and lower(trim(name)) <> 'interest income'
         order by
           case when lower(trim(name)) = 'general sales revenue' then 2 else 1 end,
           code
      loop
        next_idx := 1;
        loop
          new_code := '4000-' || lpad(next_idx::text, 3, '0');
          exit when not exists (
            select 1 from public.accounts a where a.organization_id = org.id and a.code = new_code
          );
          next_idx := next_idx + 1;
        end loop;
        update public.accounts
           set parent_account_id = prod_rev_id,
               code = new_code,
               updated_at = now()
         where id = acc_rec.id;
      end loop;

      -- Rename 4000 Revenue -> 4000 Product Sales
      update public.accounts
         set name = 'Product Sales',
             parent_account_id = null,
             description = 'Parent heading for product sales revenue sub-accounts.',
             updated_at = now()
       where id = prod_rev_id and lower(trim(name)) = 'revenue';

      -- Ensure 4001 Revenue from Services exists
      select id into svc_rev_id from public.accounts
       where organization_id = org.id and account_type::text = 'REVENUE'
         and lower(trim(name)) = 'revenue from services' and is_active
       limit 1;

      if svc_rev_id is null and not exists (
        select 1 from public.accounts a where a.organization_id = org.id and a.code = '4001'
      ) then
        insert into public.accounts (
          organization_id, code, name, account_type, normal_balance,
          parent_account_id, is_control_account, is_active, is_system, description
        ) values (
          org.id, '4001', 'Revenue from Services', 'REVENUE'::account_type_code,
          'CREDIT'::normal_balance_code, null, false, true, false,
          'Parent heading for service revenue sub-accounts.'
        ) returning id into svc_rev_id;
      end if;

      -- Move service revenue streams (Software Development Revenue, Consulting Revenue, Maintenance Revenue, etc.) -> 4001-001..
      if svc_rev_id is not null then
        for acc_rec in
          select id, code, name from public.accounts
           where organization_id = org.id
             and account_type::text = 'REVENUE'
             and id <> svc_rev_id
             and id <> prod_rev_id
             and is_active
             and code !~ '^4001-\d+$'
             and lower(trim(name)) <> 'other income'
             and lower(trim(name)) <> 'interest income'
             and (
               lower(trim(name)) like '%service%'
               or lower(trim(name)) like '%consulting%'
               or lower(trim(name)) like '%maintenance%'
               or lower(trim(name)) like '%software development%'
               or lower(trim(name)) like '%subscription%'
               or lower(trim(name)) like '%advisory%'
             )
           order by code
        loop
          next_idx := 1;
          loop
            new_code := '4001-' || lpad(next_idx::text, 3, '0');
            exit when not exists (
              select 1 from public.accounts a where a.organization_id = org.id and a.code = new_code
            );
            next_idx := next_idx + 1;
          end loop;
          update public.accounts
             set parent_account_id = svc_rev_id,
                 code = new_code,
                 updated_at = now()
           where id = acc_rec.id;
        end loop;
      end if;
    end if;

    -- 4900 Other Income -> 4900-001 Interest Income
    select id into other_inc_id from public.accounts
     where organization_id = org.id and account_type::text = 'REVENUE'
       and lower(trim(name)) = 'other income' and is_active limit 1;
    if other_inc_id is not null then
      for acc_rec in
        select id, code from public.accounts
         where organization_id = org.id
           and account_type::text = 'REVENUE'
           and parent_account_id = other_inc_id
           and is_active
           and code !~ '^4900-\d+$'
         order by code
      loop
        next_idx := 1;
        loop
          new_code := '4900-' || lpad(next_idx::text, 3, '0');
          exit when not exists (
            select 1 from public.accounts a where a.organization_id = org.id and a.code = new_code
          );
          next_idx := next_idx + 1;
        end loop;
        update public.accounts set code = new_code, updated_at = now() where id = acc_rec.id;
      end loop;
    end if;


    -- B4. EXPENSES: link orphaned Operating Expenses under 6150 / Finance Costs under 6700
    --     (Keep Cost of Sales & Finance Costs strictly separated so pl_structure Gross/Operating Profit stays exact!)
    select id into opex_id from public.accounts
     where organization_id = org.id and account_type::text = 'EXPENSE'
       and lower(trim(name)) = 'operating expenses' and is_active limit 1;
    if opex_id is not null then
      update public.accounts
         set parent_account_id = opex_id, updated_at = now()
       where organization_id = org.id
         and account_type::text = 'EXPENSE'
         and parent_account_id is null
         and id <> opex_id
         and lower(trim(name)) not in (
           'cost of sales', 'cost of goods sold', 'finance costs',
           'interest expense', 'bank charges', 'tax expense', 'income tax expense',
           'operating expenses'
         );
    end if;

    select id into fin_cost_id from public.accounts
     where organization_id = org.id and account_type::text = 'EXPENSE'
       and lower(trim(name)) = 'finance costs' and is_active limit 1;
    if fin_cost_id is not null then
      update public.accounts
         set parent_account_id = fin_cost_id, updated_at = now()
       where organization_id = org.id
         and account_type::text = 'EXPENSE'
         and parent_account_id is null
         and id <> fin_cost_id
         and lower(trim(name)) in ('interest expense', 'bank charges');
    end if;

  end loop;
end $$;
