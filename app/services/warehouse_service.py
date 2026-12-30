"""Multi-warehouse inventory & inter-branch stock transfers."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

import structlog

from app.database import fetch_many, fetch_one, insert_one, update_one

log = structlog.get_logger(__name__)


def _qty(val: Any) -> Decimal:
    try:
        return Decimal(str(val if val is not None else "0").replace(",", "").strip()).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, ValueError):
        return Decimal("0.0000")


async def list_warehouses(organization_id: uuid.UUID) -> List[Dict[str, Any]]:
    rows = await fetch_many(
        "warehouses",
        filters={"organization_id": str(organization_id), "is_active": True},
        limit=100,
    )
    return list(rows or [])


async def create_warehouse(
    organization_id: uuid.UUID,
    *,
    code: str,
    name: str,
    address: Optional[str] = None,
    is_default: bool = False,
) -> Dict[str, Any]:
    clean_code = (code or "").strip().upper()
    clean_name = (name or "").strip()
    if not clean_code or not clean_name:
        raise ValueError("Warehouse code and name are required.")

    existing = await fetch_one(
        "warehouses",
        filters={"organization_id": str(organization_id), "code": clean_code},
    )
    if existing:
        raise ValueError(f"Warehouse code '{clean_code}' already exists.")

    if is_default:
        prev_defaults = await fetch_many(
            "warehouses",
            filters={"organization_id": str(organization_id), "is_default": True},
            limit=20,
        )
        for prev in (prev_defaults or []):
            await update_one(
                "warehouses",
                row_id=uuid.UUID(str(prev["id"])),
                organization_id=organization_id,
                data={"is_default": False},
            )

    return await insert_one(
        "warehouses",
        data={
            "organization_id": str(organization_id),
            "code": clean_code,
            "name": clean_name,
            "address": (address or "").strip() or None,
            "is_default": bool(is_default),
            "is_active": True,
        },
    )


async def adjust_warehouse_stock(
    organization_id: uuid.UUID,
    *,
    warehouse_id: uuid.UUID,
    product_id: uuid.UUID,
    delta_quantity: Decimal,
) -> Dict[str, Any]:
    existing = await fetch_one(
        "warehouse_stock",
        filters={
            "organization_id": str(organization_id),
            "warehouse_id": str(warehouse_id),
            "product_id": str(product_id),
        },
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    if existing:
        new_qty = _qty(existing.get("quantity_on_hand")) + delta_quantity
        return await update_one(
            "warehouse_stock",
            row_id=uuid.UUID(str(existing["id"])),
            organization_id=organization_id,
            data={"quantity_on_hand": float(new_qty), "updated_at": now_iso},
        )
    return await insert_one(
        "warehouse_stock",
        data={
            "organization_id": str(organization_id),
            "warehouse_id": str(warehouse_id),
            "product_id": str(product_id),
            "quantity_on_hand": float(delta_quantity),
            "updated_at": now_iso,
        },
    )


async def list_warehouse_stock(
    organization_id: uuid.UUID,
    *,
    warehouse_id: Optional[uuid.UUID] = None,
) -> List[Dict[str, Any]]:
    filters: Dict[str, Any] = {"organization_id": str(organization_id)}
    if warehouse_id:
        filters["warehouse_id"] = str(warehouse_id)
    rows = await fetch_many("warehouse_stock", filters=filters, limit=500)
    return list(rows or [])


async def list_stock_transfers(organization_id: uuid.UUID) -> List[Dict[str, Any]]:
    transfers = await fetch_many(
        "stock_transfers",
        filters={"organization_id": str(organization_id)},
        limit=100,
    )
    if not transfers:
        return []
    out: List[Dict[str, Any]] = []
    for t in reversed(transfers):
        lines = await fetch_many(
            "stock_transfer_lines",
            filters={"transfer_id": str(t["id"])},
            limit=100,
        )
        out.append({**t, "lines": list(lines or [])})
    return out


async def create_stock_transfer(
    organization_id: uuid.UUID,
    *,
    from_warehouse_id: uuid.UUID,
    to_warehouse_id: uuid.UUID,
    lines: List[Dict[str, Any]],
    transfer_date: Optional[str] = None,
    notes: Optional[str] = None,
    user_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    if str(from_warehouse_id) == str(to_warehouse_id):
        raise ValueError("Source and destination warehouses must be different.")
    if not lines:
        raise ValueError("At least one product line is required for a stock transfer.")

    src = await fetch_one(
        "warehouses",
        filters={"id": str(from_warehouse_id), "organization_id": str(organization_id)},
    )
    dst = await fetch_one(
        "warehouses",
        filters={"id": str(to_warehouse_id), "organization_id": str(organization_id)},
    )
    if not src or not dst:
        raise ValueError("Source or destination warehouse not found for this organization.")

    clean_lines: List[Dict[str, Any]] = []
    for ln in lines:
        pid = str(ln.get("product_id") or "").strip()
        q = _qty(ln.get("quantity"))
        if not pid or q <= 0:
            raise ValueError("Each transfer line requires a valid product_id and quantity > 0.")
        clean_lines.append({"product_id": uuid.UUID(pid), "quantity": q})

    t_no = f"TRF-{datetime.now(timezone.utc).strftime('%y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
    t_date = (transfer_date or datetime.now(timezone.utc).date().isoformat())[:10]
    transfer = await insert_one(
        "stock_transfers",
        data={
            "organization_id": str(organization_id),
            "transfer_number": t_no,
            "from_warehouse_id": str(from_warehouse_id),
            "to_warehouse_id": str(to_warehouse_id),
            "transfer_date": t_date,
            "notes": (notes or "").strip() or None,
            "status": "POSTED",
            "created_by": str(user_id) if user_id else None,
        },
    )
    saved_lines: List[Dict[str, Any]] = []
    for ln in clean_lines:
        row = await insert_one(
            "stock_transfer_lines",
            data={
                "transfer_id": str(transfer["id"]),
                "product_id": str(ln["product_id"]),
                "quantity": float(ln["quantity"]),
            },
        )
        saved_lines.append(row)
        await adjust_warehouse_stock(
            organization_id,
            warehouse_id=from_warehouse_id,
            product_id=ln["product_id"],
            delta_quantity=-ln["quantity"],
        )
        await adjust_warehouse_stock(
            organization_id,
            warehouse_id=to_warehouse_id,
            product_id=ln["product_id"],
            delta_quantity=ln["quantity"],
        )

    return {**transfer, "lines": saved_lines}
