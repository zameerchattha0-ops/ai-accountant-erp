"""Idempotent Demo Showcase Seeder for investor pitches & E2E verification."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List

from app.database import fetch_many, fetch_one, insert_one
from app.services import accounting_service, pos_service, recurring_service, warehouse_service


async def _ensure_account(
    organization_id: uuid.UUID,
    *,
    code: str,
    name: str,
    account_type: str,
    normal_balance: str,
) -> Dict[str, Any]:
    existing = await fetch_one(
        "accounts",
        filters={"organization_id": str(organization_id), "code": code},
    )
    if existing:
        return existing
    coas = await fetch_many(
        "chart_of_accounts",
        filters={"organization_id": str(organization_id)},
        limit=1,
    )
    coa_id = coas[0]["id"] if coas else None
    return await insert_one(
        "accounts",
        data={
            "organization_id": str(organization_id),
            "chart_of_accounts_id": coa_id,
            "code": code,
            "name": name,
            "account_type": account_type,
            "normal_balance": normal_balance,
            "is_control_account": False,
            "is_active": True,
        },
    )


async def seed_demo_showcase(
    organization_id: uuid.UUID,
    *,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """Idempotently populate realistic retail + distribution demo data."""
    today = datetime.now(timezone.utc).date().isoformat()
    summary: Dict[str, Any] = {"seeded": [], "skipped": []}

    # 1. Core leaf GL accounts (never pick parent/header accounts like 1000, 2100, 4000, 6100)
    cash_acct = await _ensure_account(organization_id, code="1020", name="Cash", account_type="ASSET", normal_balance="DEBIT")
    bank_acct = await _ensure_account(organization_id, code="1010", name="Bank", account_type="ASSET", normal_balance="DEBIT")
    wht_acct = await _ensure_account(organization_id, code="2250", name="WHT Payable u/s 153", account_type="LIABILITY", normal_balance="CREDIT")
    await _ensure_account(organization_id, code="2110", name="Output - Sales Tax Payable", account_type="LIABILITY", normal_balance="CREDIT")
    await _ensure_account(organization_id, code="4120", name="Sales Revenue", account_type="REVENUE", normal_balance="CREDIT")
    rent_acct = await _ensure_account(organization_id, code="6210", name="Rent", account_type="EXPENSE", normal_balance="DEBIT")
    accrued_acct = await _ensure_account(organization_id, code="2220", name="Accrued Expenses", account_type="LIABILITY", normal_balance="CREDIT")
    await _ensure_account(organization_id, code="6710", name="Bank Charges", account_type="EXPENSE", normal_balance="DEBIT")

    # 2. Warehouses & stock transfer
    warehouses = await warehouse_service.list_warehouses(organization_id)
    if not warehouses:
        wh1 = await warehouse_service.create_warehouse(
            organization_id, code="WH-MAIN", name="Main Warehouse - Lahore", address="Sundar Industrial Estate", is_default=True
        )
        wh2 = await warehouse_service.create_warehouse(
            organization_id, code="WH-GLB", name="Gulberg Retail Store", address="MM Alam Road, Lahore", is_default=False
        )
        summary["seeded"].append("warehouses(2)")
    else:
        wh1 = warehouses[0]
        wh2 = warehouses[1] if len(warehouses) > 1 else warehouses[0]
        summary["skipped"].append("warehouses")

    # 3. Products
    products = await fetch_many("products", filters={"organization_id": str(organization_id)}, limit=10)
    if not products:
        p1 = await insert_one(
            "products",
            data={
                "organization_id": str(organization_id),
                "product_code": "DEMO-RICE-5KG",
                "name": "Organic Basmati Rice 5kg",
                "unit_price": 2400.0,
                "cost_price": 1850.0,
                "unit": "Bag",
                "is_stock_tracked": True,
                "is_active": True,
            },
        )
        p2 = await insert_one(
            "products",
            data={
                "organization_id": str(organization_id),
                "product_code": "DEMO-OIL-1L",
                "name": "Cold-Pressed Mustard Oil 1L",
                "unit_price": 950.0,
                "cost_price": 720.0,
                "unit": "Bottle",
                "is_stock_tracked": True,
                "is_active": True,
            },
        )
        await warehouse_service.adjust_warehouse_stock(
            organization_id, warehouse_id=uuid.UUID(str(wh1["id"])), product_id=uuid.UUID(str(p1["id"])), delta_quantity=Decimal("100")
        )
        await warehouse_service.adjust_warehouse_stock(
            organization_id, warehouse_id=uuid.UUID(str(wh1["id"])), product_id=uuid.UUID(str(p2["id"])), delta_quantity=Decimal("80")
        )
        if str(wh1["id"]) != str(wh2["id"]):
            await warehouse_service.create_stock_transfer(
                organization_id,
                from_warehouse_id=uuid.UUID(str(wh1["id"])),
                to_warehouse_id=uuid.UUID(str(wh2["id"])),
                lines=[
                    {"product_id": str(p1["id"]), "quantity": 25},
                    {"product_id": str(p2["id"]), "quantity": 20},
                ],
                transfer_date=today,
                notes="Initial Gulberg store replenishment",
                user_id=user_id,
            )
        products = [p1, p2]
        summary["seeded"].append("products_and_transfer(2)")
    else:
        summary["skipped"].append("products")

    # 4. Supplier + Sec 153 WHT Journal
    suppliers = await fetch_many("suppliers", filters={"organization_id": str(organization_id)}, limit=5)
    if not suppliers:
        sup = await insert_one(
            "suppliers",
            data={
                "organization_id": str(organization_id),
                "name": "Al-Noor Agro Mills",
                "tax_number": "42101-8899221-3",
                "is_active": True,
            },
        )
        summary["seeded"].append("supplier")
    else:
        sup = suppliers[0]
        summary["skipped"].append("supplier")

    existing_wht = await fetch_many(
        "journal_lines",
        filters={"organization_id": str(organization_id), "account_id": str(wht_acct["id"])},
        limit=1,
    )
    if not existing_wht:
        wht_entry = await accounting_service.prepare_journal(
            organization_id=organization_id,
            transaction_date=today,
            description="Supplier payment with Sec 153 WHT (5%)",
            lines=[
                {"account_id": str(rent_acct["id"]), "description": "Godown & Packaging Services", "debit": 100000.0, "credit": 0.0, "supplier_id": str(sup["id"])},
                {"account_id": str(bank_acct["id"]), "description": "Net bank payment", "debit": 0.0, "credit": 95000.0},
                {"account_id": str(wht_acct["id"]), "description": "Sec 153 WHT Deducted (5%)", "debit": 0.0, "credit": 5000.0, "supplier_id": str(sup["id"])},
            ],
            source_type="DEMO_WHT",
        )
        wht_entry_id = uuid.UUID(str((wht_entry.get("entry") or wht_entry)["id"]))
        await accounting_service.validate_journal(entry_id=wht_entry_id)
        await accounting_service.post_journal(entry_id=wht_entry_id)
        summary["seeded"].append("wht_153_entry")
    else:
        summary["skipped"].append("wht_153_entry")

    # 5. Bank Account + Statement Import
    banks = await fetch_many("bank_accounts", filters={"organization_id": str(organization_id)}, limit=5)
    if not banks:
        ba = await insert_one(
            "bank_accounts",
            data={
                "organization_id": str(organization_id),
                "account_name": "Meezan Bank - Gulberg Branch",
                "account_number_masked": "****3741",
                "bank_name": "Meezan Bank",
                "gl_account_id": str(bank_acct["id"]),
                "currency_code": "PKR",
                "current_balance": 250000.0,
                "is_default": True,
                "is_active": True,
            },
        )
        summary["seeded"].append("bank_account")
    else:
        ba = banks[0]
        summary["skipped"].append("bank_account")

    imports = await fetch_many("bank_statement_imports", filters={"organization_id": str(organization_id)}, limit=1)
    if not imports:
        imp = await insert_one(
            "bank_statement_imports",
            data={
                "organization_id": str(organization_id),
                "bank_account_id": str(ba["id"]),
                "file_name": "meezan_dec_statement.csv",
                "total_lines": 2,
                "imported_lines": 2,
                "status": "COMPLETED",
            },
        )
        await insert_one(
            "bank_statement_lines",
            data={
                "organization_id": str(organization_id),
                "import_id": str(imp["id"]),
                "line_number": 1,
                "transaction_date": today,
                "description": "Counter Cash Deposit - Gulberg",
                "reference": "DEP-8812",
                "direction": "INFLOW",
                "amount": 45000.0,
                "is_matched": False,
            },
        )
        await insert_one(
            "bank_statement_lines",
            data={
                "organization_id": str(organization_id),
                "import_id": str(imp["id"]),
                "line_number": 2,
                "transaction_date": today,
                "description": "Bank SMS & Clearing Fee",
                "reference": "FEE-12",
                "direction": "OUTFLOW",
                "amount": 350.0,
                "is_matched": False,
            },
        )
        summary["seeded"].append("bank_statement_lines(2)")
    else:
        summary["skipped"].append("bank_statement_lines")

    # 6. POS Terminal + Sample FBR Sale
    terminals = await pos_service.list_pos_terminals(organization_id)
    if not terminals:
        term_res = await pos_service.create_pos_terminal(
            organization_id,
            terminal_name="Counter 1 - Gulberg",
            terminal_code="POS-GLB-01",
            fbr_pos_id="192837",
            warehouse_id=uuid.UUID(str(wh2["id"])),
            user_id=user_id,
        )
        term_id = uuid.UUID(str(term_res["terminal"]["id"]))
        summary["seeded"].append("pos_terminal")
    else:
        term_id = uuid.UUID(str(terminals[0]["id"]))
        summary["skipped"].append("pos_terminal")

    z = await pos_service.get_shift_z_report(organization_id, sale_date=today)
    if z["receipt_count"] == 0 and products:
        p0 = products[0]
        await pos_service.record_pos_sale(
            organization_id,
            terminal_id=term_id,
            user_id=user_id,
            payload={
                "external_receipt_id": f"DEMO-POS-{today}",
                "payment_method": "CASH",
                "fiscalize": True,
                "items": [
                    {
                        "product_id": str(p0["id"]),
                        "name": str(p0["name"]),
                        "quantity": 2,
                        "unit_price": float(p0.get("unit_price") or 2400),
                        "tax_amount": round(float(p0.get("unit_price") or 2400) * 2 * 0.18, 2),
                    }
                ],
            },
        )
        summary["seeded"].append("pos_sample_sale")
    else:
        summary["skipped"].append("pos_sample_sale")

    # 7. Recurring Monthly Rent Template (Dr 6210 Rent, Cr 2220 Accrued Expenses)
    rec_list = await recurring_service.list_templates(organization_id)
    if not rec_list:
        await recurring_service.create_template(
            organization_id=organization_id,
            name="Monthly Store Rent - Gulberg",
            frequency="monthly",
            next_due_date=today,
            journal_template={
                "description": "Monthly Gulberg store rent accrual",
                "lines": [
                    {"account_code": str(rent_acct["code"]), "debit": 85000.0, "credit": 0.0},
                    {"account_code": str(accrued_acct["code"]), "debit": 0.0, "credit": 85000.0},
                ],
            },
            auto_post=False,
            created_by=user_id,
        )
        summary["seeded"].append("recurring_template")
    else:
        summary["skipped"].append("recurring_template")

    return summary
