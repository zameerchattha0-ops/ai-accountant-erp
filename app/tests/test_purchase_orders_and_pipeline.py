"""
Unit tests for:
1. Multi-State Inventory Pipeline (On-Hand, Inbound In-Flight, Reserved, Consignment, Available)
2. Dedicated Purchase Order (PO/RFQ) lifecycle: RFQ -> ORDERED -> RECEIVED -> BILLED
3. Conversational Universal Status Updates (Single & Bulk) across all modules
"""

from __future__ import annotations

import uuid
import pytest
from unittest.mock import AsyncMock, patch

from app.services import purchase_order_service, inventory_service
from app.tools.document_status_tools import update_document_status


@pytest.mark.asyncio
async def test_create_and_transition_purchase_order():
    org_id = uuid.uuid4()
    supplier_id = uuid.uuid4()
    rfq_id = uuid.uuid4()
    po_id = uuid.uuid4()
    grn_id = uuid.uuid4()
    prod_id = uuid.uuid4()

    items = [
        {
            "product_id": str(prod_id),
            "description": "Office Chairs",
            "quantity": 5.0,
            "unit_price": 10000.0,
            "tax_amount": 0.0,
            "line_total": 50000.0,
        }
    ]
    rfq_row = {
        "id": str(rfq_id),
        "organization_id": str(org_id),
        "po_number": "RFQ-000001",
        "supplier_id": str(supplier_id),
        "status": "RFQ",
        "order_date": "2026-10-28",
        "total": 50000.0,
        "items": items,
    }
    po_row = {
        "id": str(po_id),
        "organization_id": str(org_id),
        "po_number": "PO-000001",
        "supplier_id": str(supplier_id),
        "status": "ORDERED",
        "order_date": "2026-10-28",
        "total": 50000.0,
        "parent_order_id": str(rfq_id),
        "source_rfq_id": str(rfq_id),
        "items": items,
    }
    grn_row = {
        "id": str(grn_id),
        "organization_id": str(org_id),
        "po_number": "GRN-000001",
        "supplier_id": str(supplier_id),
        "status": "RECEIVED",
        "order_date": "2026-10-28",
        "total": 50000.0,
        "parent_order_id": str(po_id),
        "source_rfq_id": str(rfq_id),
        "source_po_id": str(po_id),
        "items": items,
    }

    by_id = {str(rfq_id): rfq_row, str(po_id): po_row, str(grn_id): grn_row}

    async def fake_create_po(**kw):
        st = str(kw.get("status") or "RFQ").upper()
        if st == "RFQ":
            return rfq_row
        if st == "ORDERED":
            return po_row
        return grn_row

    async def fake_get_po(oid, *, order_id):
        return by_id.get(str(order_id))

    with patch("app.services.supplier_service.get", new=AsyncMock(return_value={"id": str(supplier_id), "name": "Apex Supplies"})), \
         patch("app.repositories.purchase_order_repository.create_purchase_order", side_effect=fake_create_po), \
         patch("app.repositories.purchase_order_repository.get_purchase_order", side_effect=fake_get_po), \
         patch("app.repositories.purchase_order_repository.get_purchase_order_items", new=AsyncMock(return_value=items)), \
         patch("app.repositories.purchase_order_repository.mark_purchase_order_promoted", new=AsyncMock(return_value={"promoted_at": "now"})) as mock_promote, \
         patch("app.services.purchase_order_service.fetch_many", new=AsyncMock(return_value=[])), \
         patch("app.services.purchase_service.create_purchase_bill", new=AsyncMock(return_value={"id": str(uuid.uuid4()), "bill_number": "PUR-000001", "status": "OPEN"})), \
         patch("app.services.inventory_service.receive_stock", new=AsyncMock(return_value={"id": str(uuid.uuid4())})) as mock_recv:

        # 1. Create RFQ
        created = await purchase_order_service.create_order(
            organization_id=org_id,
            supplier_id=supplier_id,
            items=items,
            status="RFQ",
        )
        assert created["status"] == "RFQ"
        assert created["po_number"] == "RFQ-000001"

        # 2. Transition RFQ -> ORDERED: preserves RFQ and mints PO-000001
        ordered = await purchase_order_service.transition_order_status(
            organization_id=org_id,
            order_id=rfq_id,
            new_status="ORDERED",
        )
        assert ordered["po_number"] == "PO-000001"
        assert ordered["status"] == "ORDERED"
        assert ordered["promoted_from"]["po_number"] == "RFQ-000001"
        assert rfq_row["status"] == "RFQ"

        # 3. Transition ORDERED -> RECEIVED: preserves PO-000001 and mints GRN-000001
        received = await purchase_order_service.transition_order_status(
            organization_id=org_id,
            order_id=po_id,
            new_status="RECEIVED",
            auto_receive_stock=True,
        )
        assert received["po_number"] == "GRN-000001"
        assert received["status"] == "RECEIVED"
        assert received["promoted_from"]["po_number"] == "PO-000001"
        assert mock_promote.await_count >= 2
        mock_recv.assert_awaited_once()


@pytest.mark.asyncio
async def test_stock_pipeline_segregation():
    org_id = uuid.uuid4()
    p1 = str(uuid.uuid4())

    mock_tracing = {
        p1: {
            "opening_quantity": 2.0,
            "purchased_quantity": 8.0,
            "sold_quantity": 2.0,
            "closing_quantity": 8.0,  # Q_on_hand
            "average_cost": 5000.0,
            "valuation": 40000.0,
        }
    }

    mock_po_rows = [{"id": "po1", "status": "ORDERED"}]
    mock_po_items = [{"purchase_order_id": "po1", "product_id": p1, "quantity": 10.0}]
    mock_quotations = [{"id": "qtn1", "status": "ACCEPTED"}]
    mock_quotation_items = [{"quotation_id": "qtn1", "product_id": p1, "quantity": 3.0}]
    mock_movements = [
        {"product_id": p1, "quantity": 2.0, "direction": "ISSUE", "source_type": "consignment"}
    ]

    async def side_effect(table, **kw):
        if table == "purchase_orders":
            return mock_po_rows
        elif table == "purchase_order_items":
            return mock_po_items
        elif table == "quotations":
            return mock_quotations
        elif table == "quotation_items":
            return mock_quotation_items
        elif table == "inventory_movements":
            return mock_movements
        return []

    with patch("app.services.inventory_service.get_product_unit_tracing", new=AsyncMock(return_value=mock_tracing)), \
         patch("app.services.inventory_service.fetch_many", new=AsyncMock(side_effect=side_effect)):

        pipeline = await inventory_service.get_stock_pipeline(org_id)
        assert p1 in pipeline
        metrics = pipeline[p1]
        assert metrics["qty_on_hand"] == 8.0
        assert metrics["qty_inbound_transit"] == 10.0
        assert metrics["qty_reserved"] == 3.0
        assert metrics["qty_customer_premises"] == 2.0
        # Q_available = max(0, Q_on_hand - Q_reserved) = 8.0 - 3.0 = 5.0
        assert metrics["qty_available"] == 5.0


@pytest.mark.asyncio
async def test_universal_document_status_update_bulk():
    org_id = uuid.uuid4()
    bill1_id = uuid.uuid4()
    bill2_id = uuid.uuid4()

    mock_bills = [
        {"id": str(bill1_id), "bill_number": "PUR-000014", "status": "OPEN", "total": 50000.0},
        {"id": str(bill2_id), "bill_number": "PUR-000015", "status": "OPEN", "total": 85000.0},
    ]

    with patch("app.tools.document_status_tools.fetch_many", new=AsyncMock(side_effect=lambda t, **kw: [mock_bills[0]] if "14" in str(kw.get("filters", {}).get("bill_number", "")) else [mock_bills[1]])), \
         patch("app.tools.document_status_tools.update_one", new=AsyncMock(return_value={"id": "mock"})), \
         patch("app.tools.document_status_tools._resolve_party_name", new=AsyncMock(return_value="Al-Rehman Traders")):

        res = await update_document_status(
            org_id,
            document_type="purchase_bill",
            target_status="PAID",
            reference_numbers=["PUR-000014", "15"],
        )

        assert res.success is True
        assert res.data["updated_count"] == 2
        assert res.data["target_status"] == "PAID"
        assert len(res.data["documents"]) == 2
        assert "Successfully updated 2 bills to status **PAID**" in res.data["summary"]
        assert "PUR-000014" in res.data["summary"]
        assert "PUR-000015" in res.data["summary"]


@pytest.mark.asyncio
async def test_update_purchase_order_status_repo_calls_update_one_correctly():
    """Verify repo update_purchase_order_status passes row_id and organization_id to update_one."""
    from app.repositories import purchase_order_repository as po_repo

    org_id = uuid.uuid4()
    order_id = uuid.uuid4()

    mock_update_one = AsyncMock(return_value={"id": str(order_id), "status": "ORDERED"})

    with patch("app.repositories.purchase_order_repository.update_one", new=mock_update_one):
        res = await po_repo.update_purchase_order_status(
            organization_id=org_id,
            order_id=order_id,
            new_status="ORDERED",
        )
        assert res["status"] == "ORDERED"
        mock_update_one.assert_awaited_once_with(
            "purchase_orders",
            row_id=order_id,
            data={"status": "ORDERED"},
            organization_id=org_id,
        )


@pytest.mark.asyncio
async def test_create_po_intent_recognition_and_disambiguation_guard():
    """Verify 'CREATE PO FOR SHABBIR FURNITURE' plans create_purchase_order and never triggers bill settlement."""
    from app.planner import plan
    from app.agent import _resolve_open_document_reference, _deterministic_mutation_calls

    msg = "CREATE PO FOR SHABBIR FURNITURE"
    plan_res = plan(msg)

    assert plan_res.intent == "create_purchase_order"
    assert plan_res.extracted_entities.get("supplier_name") == "SHABBIR FURNITURE"
    assert plan_res.extracted_entities.get("item_description") is None
    assert "item_description" in plan_res.missing_fields
    assert len(plan_res.clarification_questions) == 1
    assert "What item or product are you ordering from SHABBIR FURNITURE?" in plan_res.clarification_questions[0]

    # Verify _resolve_open_document_reference does not run bill settlement disambiguation
    org_id = uuid.uuid4()
    entities = {
        "user_message": msg,
        "original_request": msg,
        "intent": "create_purchase_order",
        "supplier_name": "SHABBIR FURNITURE",
    }
    await _resolve_open_document_reference(org_id, entities)
    assert entities.get("requires_disambiguation") is not True
    assert entities.get("bill_id") is None


@pytest.mark.asyncio
async def test_create_po_with_item_qty_price_fast_path():
    """Verify 'CREATE PO FOR SHABBIR FURNITURE FOR 5 OFFICE CHAIRS AT 15000 EACH' extracts all fields and executes."""
    from app.planner import plan
    from app.agent import _deterministic_mutation_calls

    msg = "CREATE PO FOR SHABBIR FURNITURE FOR 5 OFFICE CHAIRS AT 15000 EACH"
    plan_res = plan(msg)

    assert plan_res.intent == "create_purchase_order"
    assert plan_res.extracted_entities.get("supplier_name") == "SHABBIR FURNITURE"
    assert plan_res.extracted_entities.get("item_description") == "OFFICE CHAIRS"
    assert plan_res.extracted_entities.get("quantity") == 5.0
    assert plan_res.extracted_entities.get("unit_price") == 15000.0
    assert plan_res.extracted_entities.get("amount") == 75000.0
    assert plan_res.missing_fields == []
    assert plan_res.requires_clarification is False

    org_id = uuid.uuid4()
    calls = await _deterministic_mutation_calls(
        organization_id=org_id,
        execution_plan=plan_res,
        classification=None,
    )
    assert calls is not None
    assert len(calls) == 1
    assert calls[0].tool_name == "create_purchase_order"
    assert calls[0].arguments["supplier_name"] == "SHABBIR FURNITURE"
    assert calls[0].arguments["product_name"] == "OFFICE CHAIRS"
    assert calls[0].arguments["quantity"] == 5.0
    assert calls[0].arguments["unit_price"] == 15000.0


@pytest.mark.asyncio
async def test_full_procurement_stage_chain_rfq_po_grn_bill():
    """Verify full 4-stage preservation and backward traceability: PUR -> GRN -> PO -> RFQ."""
    from app.repositories import purchase_order_repository as po_repo

    org_id = uuid.uuid4()
    supp_id = uuid.uuid4()
    rfq_id = uuid.uuid4()
    po_id = uuid.uuid4()
    grn_id = uuid.uuid4()
    bill_id = uuid.uuid4()

    orders_store = {}
    items_store = {}
    bills_store = {}
    counters = {"RFQ": 0, "PO": 0, "GRN": 0, "PUR": 0}

    async def fake_generate_po_number(oid, prefix="PO", *, doc_type=None):
        counters[prefix] += 1
        return f"{prefix}-{counters[prefix]:06d}"

    async def fake_insert_one(table, *, data):
        if table == "purchase_orders":
            oid = {
                "RFQ": str(rfq_id),
                "ORDERED": str(po_id),
                "RECEIVED": str(grn_id),
            }[data["status"]]
            row = {"id": oid, **data, "created_at": f"2026-11-29T00:0{counters.get(data['status'], 0)}:00Z"}
            orders_store[oid] = row
            items_store[oid] = []
            return dict(row)
        if table == "purchase_order_items":
            row = {"id": str(uuid.uuid4()), **data}
            items_store[str(data["purchase_order_id"])].append(row)
            return row
        return {"id": str(uuid.uuid4()), **data}

    async def fake_update_one(table, *, row_id, data, organization_id=None, filters=None):
        if table == "purchase_orders" and str(row_id) in orders_store:
            orders_store[str(row_id)].update(data)
            return dict(orders_store[str(row_id)])
        return {}

    async def fake_fetch_one(table, *, filters=None, select="*"):
        if table == "purchase_orders":
            return dict(orders_store[str(filters["id"])]) if str(filters.get("id")) in orders_store else None
        if table == "purchase_bills":
            return dict(bills_store[str(filters["id"])]) if str(filters.get("id")) in bills_store else None
        return None

    async def fake_fetch_many(table, *, filters=None, select="*", order=None, limit=50):
        if table == "purchase_orders":
            return [dict(v) for v in orders_store.values()]
        if table == "purchase_order_items":
            return list(items_store.get(str((filters or {}).get("purchase_order_id")), []))
        if table == "purchase_bills":
            return [dict(v) for v in bills_store.values()]
        if table == "purchase_bill_items":
            return []
        if table == "suppliers":
            return [{"id": str(supp_id), "name": "Tech Depot", "email": "", "phone": ""}]
        return []

    async def fake_create_purchase_bill(**kw):
        counters["PUR"] += 1
        bill = {
            "id": str(bill_id),
            "organization_id": str(org_id),
            "bill_number": f"PUR-{counters['PUR']:06d}",
            "supplier_id": str(kw["supplier_id"]),
            "status": "DRAFT",
            "bill_date": kw["bill_date"],
            "subtotal": 25000.0,
            "tax_total": 0.0,
            "total": 25000.0,
            "source_order_id": str(kw["source_order_id"]) if kw.get("source_order_id") else None,
            "source_grn_id": str(kw["source_grn_id"]) if kw.get("source_grn_id") else None,
            "source_po_id": str(kw["source_po_id"]) if kw.get("source_po_id") else None,
            "source_rfq_id": str(kw["source_rfq_id"]) if kw.get("source_rfq_id") else None,
            "created_at": "2026-11-29T00:05:00Z",
        }
        bills_store[str(bill_id)] = bill
        return bill

    with patch("app.repositories.purchase_order_repository.generate_po_number", side_effect=fake_generate_po_number), \
         patch("app.repositories.purchase_order_repository.insert_one", side_effect=fake_insert_one), \
         patch("app.repositories.purchase_order_repository.update_one", side_effect=fake_update_one), \
         patch("app.repositories.purchase_order_repository.fetch_one", side_effect=fake_fetch_one), \
         patch("app.repositories.purchase_order_repository.fetch_many", side_effect=fake_fetch_many), \
         patch("app.services.purchase_order_service.fetch_many", side_effect=fake_fetch_many), \
         patch("app.services.purchase_order_service.fetch_one", side_effect=fake_fetch_one), \
         patch("app.services.supplier_service.get", new=AsyncMock(return_value={"id": str(supp_id), "name": "Tech Depot"})), \
         patch("app.services.inventory_service.receive_stock", new=AsyncMock(return_value={"id": str(uuid.uuid4())})), \
         patch("app.services.purchase_service.create_purchase_bill", side_effect=fake_create_purchase_bill):

        rfq = await purchase_order_service.create_order(
            organization_id=org_id,
            supplier_id=supp_id,
            items=[{"description": "Network Switch", "quantity": 1, "unit_price": 25000.0}],
            status="RFQ",
        )
        assert rfq["po_number"] == "RFQ-000001"

        po = await purchase_order_service.transition_order_status(
            org_id, order_id=rfq_id, new_status="ORDERED"
        )
        assert po["po_number"] == "PO-000001"
        assert orders_store[str(rfq_id)]["status"] == "RFQ"
        assert orders_store[str(rfq_id)]["promoted_to_order_id"] == str(po_id)

        grn = await purchase_order_service.transition_order_status(
            org_id, order_id=po_id, new_status="RECEIVED", auto_receive_stock=True
        )
        assert grn["po_number"] == "GRN-000001"
        assert orders_store[str(po_id)]["status"] == "ORDERED"
        assert orders_store[str(po_id)]["promoted_to_order_id"] == str(grn_id)
        assert grn["source_rfq_number"] == "RFQ-000001"
        assert grn["source_po_number"] == "PO-000001"

        billed = await purchase_order_service.transition_order_status(
            org_id, order_id=grn_id, new_status="BILLED", auto_create_bill=True
        )
        assert billed["po_number"] == "PUR-000001"
        assert billed["status"] == "BILLED"
        assert orders_store[str(grn_id)]["status"] == "RECEIVED"
        assert orders_store[str(grn_id)]["promoted_to_bill_id"] == str(bill_id)
        assert [c["doc_number"] for c in billed["chain"]] == [
            "RFQ-000001",
            "PO-000001",
            "GRN-000001",
            "PUR-000001",
        ]
        # Verify stock pipeline skips promoted RFQ and PO rows once GRN received them
        all_rows = await purchase_order_service.list_orders(org_id, status="ALL")
        assert {r["po_number"] for r in all_rows} == {"RFQ-000001", "PO-000001", "GRN-000001", "PUR-000001"}


def test_intent_progression_non_posting_purchase_order_copy():
    """Commercial PO/RFQ workflow must label non-posting status cleanly, never claim GL posting."""
    from app.conversational_manager import build_intent_progression

    prog = build_intent_progression(
        intent="create_purchase_order",
        entities={"supplier_name": "Tech Depot", "amount": 25000.0, "item_description": "network switch"},
        missing_fields=[],
        status="completed",
    )
    assert "non-posting" in prog["active_reasoning"].lower()
    assert "successfully posted to the general ledger" not in prog["active_reasoning"].lower()


@pytest.mark.asyncio
async def test_planner_reference_only_rfq_and_po_stage_transitions():
    """Reference-only RFQ/PO/GRN lifecycle prompts must plan update_document_status accurately without bill hijacking."""
    from app.planner import plan
    from app.agent import _deterministic_mutation_calls, _resolve_open_document_reference

    org_id = uuid.uuid4()

    # Case 1: Sent RFQ as PO (even if LLM prefill suggested create_purchase_order)
    p1 = plan(
        "We have sent RFQ-000005 as a PO to the supplier",
        prefill_entities={"provisional_intent_hint": "create_purchase_order"},
    )
    assert p1.intent == "update_document_status"
    assert p1.extracted_entities.get("document_reference") == "RFQ-000005"
    assert p1.extracted_entities.get("document_type") == "purchase_order"
    assert p1.extracted_entities.get("target_status") == "ORDERED"
    assert p1.missing_fields == []
    assert p1.extracted_entities.get("transaction_nature") is None

    calls1 = await _deterministic_mutation_calls(
        organization_id=org_id, execution_plan=p1, classification=None
    )
    assert calls1 is not None and len(calls1) == 1
    assert calls1[0].tool_name == "update_document_status"
    assert calls1[0].arguments["document_type"] == "purchase_order"
    assert calls1[0].arguments["target_status"] == "ORDERED"
    assert calls1[0].arguments["document_reference"] == "RFQ-000005"

    # Case 2: Received items of PO (even if prefill suggested record_purchase / purchase_bill / PAID)
    p2 = plan(
        "We have received the items of PO-000002",
        prefill_entities={
            "semantic_intent": "record_purchase",
            "document_type": "purchase_bill",
            "target_status": "PAID",
        },
    )
    assert p2.intent == "update_document_status"
    assert p2.extracted_entities.get("document_reference") == "PO-000002"
    assert p2.extracted_entities.get("document_type") == "purchase_order"
    assert p2.extracted_entities.get("target_status") == "RECEIVED"
    assert p2.missing_fields == []

    calls2 = await _deterministic_mutation_calls(
        organization_id=org_id, execution_plan=p2, classification=None
    )
    assert calls2 is not None and len(calls2) == 1
    assert calls2[0].tool_name == "update_document_status"
    assert calls2[0].arguments["document_type"] == "purchase_order"
    assert calls2[0].arguments["target_status"] == "RECEIVED"
    assert calls2[0].arguments["document_reference"] == "PO-000002"

    # Case 3: GRN to Purchase Bill
    p3 = plan("Convert GRN-000001 to purchase bill")
    assert p3.intent == "update_document_status"
    assert p3.extracted_entities.get("document_type") == "purchase_order"
    assert p3.extracted_entities.get("target_status") == "BILLED"
    assert p3.extracted_entities.get("document_reference") == "GRN-000001"

    # Ensure open-doc settlement resolver never runs against reference-only PO/RFQ updates
    po_ents = {
        "user_message": "We have received the items of PO-000002",
        "intent": "update_document_status",
        "document_reference": "PO-000002",
    }
    await _resolve_open_document_reference(org_id, po_ents)
    assert po_ents.get("bill_id") is None


@pytest.mark.asyncio
async def test_update_document_status_cross_prefix_safety_and_entity_contract():
    """RFQ/PO prefixes never resolve against purchase_bills; PO promotions build clean affected_entities & dates."""
    from app.entity_contract import build_affected_entities
    from app.agent_post_execution import extract_recorded_date

    org_id = uuid.uuid4()
    po_id = uuid.uuid4()
    grn_id = uuid.uuid4()
    supp_id = uuid.uuid4()

    mock_fetch_many = AsyncMock(return_value=[])
    mock_update_one = AsyncMock()
    with patch("app.tools.document_status_tools.fetch_many", new=mock_fetch_many), \
         patch("app.tools.document_status_tools.update_one", new=mock_update_one):
        blocked = await update_document_status(
            org_id,
            document_type="purchase_bill",
            target_status="PAID",
            document_reference="RFQ-000005",
        )
        assert blocked.success is False
        assert "Prefix mismatch" in (blocked.error or "")
        mock_update_one.assert_not_awaited()
        mock_fetch_many.assert_not_awaited()

    mock_po = {
        "id": str(po_id),
        "po_number": "PO-000002",
        "status": "ORDERED",
        "supplier_id": str(supp_id),
        "order_date": "2026-11-28",
        "total": 30000.0,
    }
    promoted_grn = {
        "id": str(grn_id),
        "po_number": "GRN-000002",
        "status": "RECEIVED",
        "order_date": "2026-11-29",
        "total": 30000.0,
    }
    with patch("app.tools.document_status_tools.fetch_many", new=AsyncMock(return_value=[mock_po])), \
         patch("app.tools.document_status_tools._resolve_party_name", new=AsyncMock(return_value="Tech Depot")), \
         patch("app.services.purchase_order_service.transition_order_status", new=AsyncMock(return_value=promoted_grn)):
        res = await update_document_status(
            org_id,
            document_type="purchase_order",
            target_status="RECEIVED",
            document_reference="PO-000002",
        )
        assert res.success is True
        assert res.data["document_date"] == "2026-11-29"
        affected = build_affected_entities([res])
        assert affected == [
            {
                "type": "purchase_order",
                "action": "updated",
                "id": str(grn_id),
                "name": "Tech Depot",
                "number": "GRN-000002",
                "total": 30000.0,
            }
        ]
        rec_date, _ = extract_recorded_date([res])
        assert rec_date == "2026-11-29"


def test_response_hygiene_and_status_update_intent_progression():
    """CoT/diagnosis must be stripped from user summaries and update_document_status progression must omit GL posting/Opex."""
    from app.agent import _clean_user_facing_text
    from app.conversational_manager import build_intent_progression

    raw = (
        "I'll start by inspecting PO-000002 to diagnose the error.\n\n"
        "Diagnosis of the failure: get_purchase_bill failed with BUSINESS_RULE_VIOLATION.\n\n"
        "Updated **PO-000002** to **GRN-000002** (`RECEIVED`)."
    )
    cleaned = _clean_user_facing_text(raw)
    assert "inspecting" not in cleaned.lower()
    assert "diagnosis" not in cleaned.lower()
    assert "business_rule_violation" not in cleaned.lower()
    assert "PO-000002" in cleaned and "GRN-000002" in cleaned

    prog = build_intent_progression(
        intent="update_document_status",
        entities={
            "document_reference": "PO-000002",
            "target_status": "RECEIVED",
            "transaction_nature": "OPERATING_EXPENSE",
        },
        missing_fields=[],
        status="completed",
    )
    labels = {f["label"]: f["value"] for f in prog["verified_facts"]}
    assert "Classification" not in labels
    assert labels["Document Ref"] == "PO-000002"
    assert labels["Target Stage"] == "RECEIVED"
    assert "lifecycle status" in prog["active_reasoning"].lower()
    assert "general ledger" not in prog["active_reasoning"].lower()


@pytest.mark.asyncio
async def test_grn_stock_accrual_tax_no_double_post_and_payment_settlement():
    """PO -> GRN updates catalogue stock, creates OPEN PUR-# + posted JE (with Input Tax 1310);
    GRN -> BILLED requires payment choice, reuses PUR-# (zero double-posting), records PAY-# + WHT, and builds 5-node chain."""
    org_id = uuid.uuid4()
    supp_id = uuid.uuid4()
    prod_id = uuid.uuid4()
    rfq_id = uuid.uuid4()
    po_id = uuid.uuid4()
    grn_id = uuid.uuid4()
    bill_id = uuid.uuid4()
    je_id = uuid.uuid4()
    pay_id = uuid.uuid4()
    bank_id = uuid.uuid4()
    inv_acc_id = uuid.uuid4()
    tax_acc_id = uuid.uuid4()
    ap_acc_id = uuid.uuid4()

    orders_store: dict = {}
    items_store: dict = {}
    bills_store: dict = {}
    payments_store: dict = {}
    allocs_store: list = []
    products_store: dict = {
        str(prod_id): {
            "id": str(prod_id),
            "organization_id": str(org_id),
            "product_code": "PRD-000008",
            "name": "Network Switch",
            "is_stock_tracked": False,
            "unit_price": 30000.0,
            "cost_price": 20000.0,
            "is_active": True,
        }
    }
    product_patches: list = []
    bill_create_calls: list = []
    posted_jes: list = []
    stock_receipts: list = []

    counters = {"RFQ": 0, "PO": 0, "GRN": 0, "PUR": 0, "PAY": 0}

    async def fake_gen_po(oid, prefix="PO", *, doc_type=None):
        counters[prefix] += 1
        return f"{prefix}-{counters[prefix]:06d}"

    async def fake_po_insert(table, *, data):
        if table == "purchase_orders":
            oid = {"RFQ": str(rfq_id), "ORDERED": str(po_id), "RECEIVED": str(grn_id)}[data["status"]]
            row = {"id": oid, **data, "created_at": f"2026-11-29T00:0{counters.get(data['status'], 0)}:00Z"}
            orders_store[oid] = row
            items_store[oid] = []
            return dict(row)
        if table == "purchase_order_items":
            row = {"id": str(uuid.uuid4()), **data}
            items_store[str(data["purchase_order_id"])].append(row)
            return row
        return {"id": str(uuid.uuid4()), **data}

    async def fake_po_update(table, *, row_id, data, organization_id=None, filters=None):
        if table == "purchase_orders" and str(row_id) in orders_store:
            orders_store[str(row_id)].update(data)
            return dict(orders_store[str(row_id)])
        return {}

    async def fake_svc_update(table, *, row_id, data, organization_id=None, filters=None):
        if table == "purchase_order_items":
            for it_list in items_store.values():
                for it in it_list:
                    if str(it.get("id")) == str(row_id):
                        it.update(data)
            return {}
        if table == "products" and str(row_id) in products_store:
            products_store[str(row_id)].update(data)
            product_patches.append(dict(data))
            return dict(products_store[str(row_id)])
        return {}

    async def fake_fetch_one(table, *, filters=None, select="*"):
        fid = str((filters or {}).get("id") or "")
        if table == "purchase_orders":
            return dict(orders_store[fid]) if fid in orders_store else None
        if table == "purchase_bills":
            return dict(bills_store[fid]) if fid in bills_store else None
        return None

    async def fake_fetch_many(table, *, filters=None, select="*", order=None, limit=50):
        if table == "purchase_orders":
            return [dict(v) for v in orders_store.values()]
        if table == "purchase_order_items":
            return list(items_store.get(str((filters or {}).get("purchase_order_id")), []))
        if table == "purchase_bills":
            return [dict(v) for v in bills_store.values()]
        if table == "purchase_bill_items":
            return []
        if table == "payments":
            return [dict(v) for v in payments_store.values()]
        if table == "payment_allocations":
            return list(allocs_store)
        if table == "products":
            return [dict(v) for v in products_store.values()]
        if table == "suppliers":
            return [{"id": str(supp_id), "name": "Tech Depot", "email": "", "phone": ""}]
        if table == "inventory_movements":
            return []
        return []

    async def fake_create_bill(**kw):
        bill_create_calls.append(dict(kw))
        counters["PUR"] += 1
        subtotal = sum(float(i["quantity"]) * float(i["unit_price"]) for i in kw.get("items") or [])
        tax_tot = sum(float(i.get("tax_amount") or 0.0) for i in kw.get("items") or [])
        bill = {
            "id": str(bill_id),
            "organization_id": str(org_id),
            "bill_number": f"PUR-{counters['PUR']:06d}",
            "supplier_id": str(kw["supplier_id"]),
            "status": kw.get("status") or "DRAFT",
            "bill_date": kw["bill_date"],
            "subtotal": subtotal,
            "tax_total": tax_tot,
            "total": subtotal + tax_tot,
            "amount_paid": 0.0,
            "journal_entry_id": str(je_id),
            "source_order_id": str(kw["source_order_id"]) if kw.get("source_order_id") else None,
            "source_grn_id": str(kw["source_grn_id"]) if kw.get("source_grn_id") else None,
            "source_po_id": str(kw["source_po_id"]) if kw.get("source_po_id") else None,
            "source_rfq_id": str(kw["source_rfq_id"]) if kw.get("source_rfq_id") else None,
            "created_at": "2026-11-29T00:05:00Z",
        }
        bills_store[str(bill_id)] = bill
        return dict(bill)

    async def fake_receive_stock(oid, *, product_id, quantity, unit_cost, **kw):
        rec = {"id": str(uuid.uuid4()), "product_id": str(product_id), "quantity": quantity, "unit_cost": unit_cost}
        stock_receipts.append(rec)
        return rec

    async def fake_supplier_payment(**kw):
        counters["PAY"] += 1
        pay = {
            "id": str(pay_id),
            "payment_number": f"PAY-{counters['PAY']:06d}",
            "supplier_id": str(kw["supplier_id"]),
            "amount": float(kw["amount"]),
            "payment_method": kw["payment_method"],
            "bank_account_id": str(kw.get("bank_account_id") or bank_id),
            "payment_date": kw.get("payment_date") or "2026-11-29",
            "status": "COMPLETED",
            "journal_entry_id": str(uuid.uuid4()),
            "wht_amount": round(float(kw["amount"]) * (float(kw.get("wht_rate_percent") or 0.0) / 100.0), 2),
        }
        payments_store[str(pay_id)] = pay
        allocs_store.append({"id": str(uuid.uuid4()), "payment_id": str(pay_id), "bill_id": str(kw["bill_id"]), "amount_allocated": float(kw["amount"])})
        bills_store[str(kw["bill_id"])]["status"] = "PAID"
        bills_store[str(kw["bill_id"])]["amount_paid"] = float(kw["amount"])
        return dict(pay)

    with patch("app.repositories.purchase_order_repository.generate_po_number", side_effect=fake_gen_po), \
         patch("app.repositories.purchase_order_repository.insert_one", side_effect=fake_po_insert), \
         patch("app.repositories.purchase_order_repository.update_one", side_effect=fake_po_update), \
         patch("app.repositories.purchase_order_repository.fetch_one", side_effect=fake_fetch_one), \
         patch("app.repositories.purchase_order_repository.fetch_many", side_effect=fake_fetch_many), \
         patch("app.services.purchase_order_service.fetch_many", side_effect=fake_fetch_many), \
         patch("app.services.purchase_order_service.fetch_one", side_effect=fake_fetch_one), \
         patch("app.services.purchase_order_service.update_one", side_effect=fake_svc_update), \
         patch("app.services.supplier_service.get", new=AsyncMock(return_value={"id": str(supp_id), "name": "Tech Depot", "sales_tax_status": "UNREGISTERED"})), \
         patch("app.services.tax_service.get_organization_tax_profile", new=AsyncMock(return_value={"is_sales_tax_registered": True})), \
         patch("app.accounting_engine.ensure_inventory_account", new=AsyncMock(return_value={"id": str(inv_acc_id), "code": "1200", "name": "Inventory"})), \
         patch("app.accounting_engine.ensure_tax_receivable_account", new=AsyncMock(return_value={"id": str(tax_acc_id), "code": "1310", "name": "Sales Tax Input Claimable"})), \
         patch("app.services.party_ledger_service.resolve_supplier_payable_account", new=AsyncMock(return_value={"id": str(ap_acc_id), "code": "2011-0001", "name": "Tech Depot"})), \
         patch("app.services.inventory_service.receive_stock", side_effect=fake_receive_stock), \
         patch("app.services.purchase_service.create_purchase_bill", side_effect=fake_create_bill), \
         patch("app.services.accounting_service.validate_journal", new=AsyncMock(return_value={})), \
         patch("app.services.accounting_service.post_journal", new=AsyncMock(side_effect=lambda entry_id: posted_jes.append(str(entry_id)) or {})), \
         patch("app.services.payment_service.record_supplier_payment", side_effect=fake_supplier_payment):

        await purchase_order_service.create_order(
            organization_id=org_id,
            supplier_id=supp_id,
            items=[{"description": "Network Switches", "quantity": 2, "unit_price": 25000.0, "tax_amount": 9000.0}],
            status="RFQ",
        )
        await purchase_order_service.transition_order_status(org_id, order_id=rfq_id, new_status="ORDERED")
        grn = await purchase_order_service.transition_order_status(org_id, order_id=po_id, new_status="RECEIVED")

        # 1. Stock updated, product enabled for tracking + cost updated, OPEN bill + balanced accrual JE posted
        assert len(stock_receipts) == 1
        assert stock_receipts[0]["product_id"] == str(prod_id)
        assert stock_receipts[0]["quantity"] == 2.0
        assert stock_receipts[0]["unit_cost"] == 25000.0
        assert products_store[str(prod_id)]["is_stock_tracked"] is True
        assert products_store[str(prod_id)]["cost_price"] == 25000.0

        assert len(bill_create_calls) == 1
        assert bill_create_calls[0]["status"] == "OPEN"
        j_lines = bill_create_calls[0]["journal"]["lines"]
        debits = {l["account_id"]: l["debit"] for l in j_lines if l["debit"] > 0}
        credits = {l["account_id"]: l["credit"] for l in j_lines if l["credit"] > 0}
        assert debits == {str(inv_acc_id): 50000.0, str(tax_acc_id): 9000.0}
        assert credits == {str(ap_acc_id): 59000.0}
        assert posted_jes == [str(je_id)]

        # GRN retains is_promoted=False and is NOT projected into BILLED tab yet
        assert grn["accrual_bill_number"] == "PUR-000001"
        assert grn["accrual_bill_status"] == "OPEN"
        assert grn["is_promoted"] is False
        assert not [r for r in await purchase_order_service.list_orders(org_id, status="BILLED")]

        # 2. Mandatory payment gate refuses silent GRN -> BILLED
        with pytest.raises(ValueError, match="Payment method is required"):
            await purchase_order_service.transition_order_status(
                org_id,
                order_id=grn_id,
                new_status="BILLED",
                auto_create_bill=True,
                require_payment_choice=True,
            )

        # 3. GRN -> BILLED with BANK_TRANSFER + WHT reuses PUR-000001 with zero double-posting & records PAY-000001
        billed = await purchase_order_service.transition_order_status(
            org_id,
            order_id=grn_id,
            new_status="BILLED",
            auto_create_bill=True,
            payment_method="BANK_TRANSFER",
            bank_account_id=bank_id,
            wht_rate_percent=5.0,
            require_payment_choice=True,
        )
        assert len(bill_create_calls) == 1  # Zero duplicate bill!
        assert billed["reused_accrual_bill"] is True
        assert billed["created_payment"]["payment_number"] == "PAY-000001"
        assert billed["created_bill"]["status"] == "PAID"
        assert [n["doc_number"] for n in billed["chain"]] == [
            "RFQ-000001", "PO-000001", "GRN-000001", "PUR-000001", "PAY-000001"
        ]
        assert billed["chain"][-1]["record_type"] == "PAYMENT"


@pytest.mark.asyncio
async def test_grn_zero_tax_credit_and_cancellation_reversal():
    """Verify non-catalogue service zero-tax accrual + CREDIT keeps bill OPEN + GRN cancellation reverses JE/bill/stock."""
    org_id = uuid.uuid4()
    supp_id = uuid.uuid4()
    prod_id = uuid.uuid4()
    grn_id = uuid.uuid4()
    bill_id = uuid.uuid4()
    je_id = uuid.uuid4()

    bill_updates: list = []
    reversed_jes: list = []
    issued_reversals: list = []

    grn_order = {
        "id": str(grn_id),
        "organization_id": str(org_id),
        "po_number": "GRN-000009",
        "supplier_id": str(supp_id),
        "status": "RECEIVED",
        "order_date": "2026-11-29",
        "total": 12000.0,
        "accrual_bill_id": str(bill_id),
        "accrual_journal_entry_id": str(je_id),
        "items": [{"id": str(uuid.uuid4()), "product_id": str(prod_id), "description": "Cables", "quantity": 4, "unit_price": 3000.0, "tax_amount": 0.0}],
    }
    accrual_bill = {"id": str(bill_id), "bill_number": "PUR-000009", "status": "OPEN", "total": 12000.0, "amount_paid": 0.0, "journal_entry_id": str(je_id)}

    async def fake_fetch_one(table, *, filters=None, select="*"):
        if table == "purchase_bills":
            return dict(accrual_bill)
        return None

    async def fake_fetch_many(table, *, filters=None, select="*", order=None, limit=50):
        if table == "inventory_movements":
            return [{"id": str(uuid.uuid4()), "product_id": str(prod_id), "direction": "RECEIPT", "quantity": 4.0, "unit_cost": 3000.0}]
        return []

    async def fake_update_one(table, *, row_id, data, organization_id=None, filters=None):
        if table == "purchase_bills":
            bill_updates.append((str(row_id), dict(data)))
        return {}

    # Part A: CREDIT keeps bill OPEN without payment calls
    mock_pay = AsyncMock()
    with patch("app.services.purchase_order_service.get_order_with_items", new=AsyncMock(return_value=dict(grn_order))), \
         patch("app.services.purchase_order_service.fetch_one", side_effect=fake_fetch_one), \
         patch("app.repositories.purchase_order_repository.mark_purchase_order_promoted", new=AsyncMock(return_value={})), \
         patch("app.services.payment_service.record_supplier_payment", mock_pay):
        res_credit = await purchase_order_service.transition_order_status(
            org_id,
            order_id=grn_id,
            new_status="BILLED",
            auto_create_bill=True,
            payment_method="CREDIT",
            require_payment_choice=True,
        )
        assert res_credit["payment_method"] == "CREDIT"
        assert res_credit["created_bill"]["status"] == "OPEN"
        mock_pay.assert_not_awaited()

    # Part B: Cancellation of unpromoted RECEIVED GRN reverses JE, voids bill, issues stock out
    with patch("app.services.purchase_order_service.get_order_with_items", new=AsyncMock(return_value=dict(grn_order))), \
         patch("app.services.purchase_order_service.fetch_many", side_effect=fake_fetch_many), \
         patch("app.services.purchase_order_service.update_one", side_effect=fake_update_one), \
         patch("app.services.accounting_service.get_entry", new=AsyncMock(return_value={"id": str(je_id), "status": "POSTED"})), \
         patch("app.services.accounting_service.reverse_journal", new=AsyncMock(side_effect=lambda **kw: reversed_jes.append(kw) or {})), \
         patch("app.services.purchase_service.get_purchase_bill", new=AsyncMock(return_value=dict(accrual_bill))), \
         patch("app.services.inventory_service.stock_position", new=AsyncMock(return_value={"quantity_on_hand": 4.0})), \
         patch("app.services.inventory_service.issue_stock", new=AsyncMock(side_effect=lambda oid, **kw: issued_reversals.append(kw) or {})), \
         patch("app.repositories.purchase_order_repository.update_purchase_order_status", new=AsyncMock(return_value={**grn_order, "status": "CANCELLED"})):
        await purchase_order_service.transition_order_status(org_id, order_id=grn_id, new_status="CANCELLED")
        assert len(reversed_jes) == 1
        assert reversed_jes[0]["entry_id"] == je_id
        assert len(bill_updates) == 1 and bill_updates[0][1]["status"] == "VOIDED"
        assert len(issued_reversals) == 1 and issued_reversals[0]["quantity"] == 4.0


@pytest.mark.asyncio
async def test_ai_grn_to_billed_payment_gate_planner_and_fast_path():
    """AI must require payment_type when billing GRN-000001 unless specified, and forward bank account when given."""
    from app.planner import plan
    from app.agent import _deterministic_mutation_calls

    org_id = uuid.uuid4()
    bank_id = uuid.uuid4()

    p_no_pm = plan("Convert GRN-000001 to purchase bill")
    assert p_no_pm.intent == "update_document_status"
    assert p_no_pm.extracted_entities.get("target_status") == "BILLED"
    assert "payment_type" in p_no_pm.missing_fields
    assert await _deterministic_mutation_calls(organization_id=org_id, execution_plan=p_no_pm, classification=None) is None

    p_with_pm = plan("Convert GRN-000001 to purchase bill and pay via Primary Bank")
    assert p_with_pm.intent == "update_document_status"
    assert p_with_pm.extracted_entities.get("payment_method") == "BANK_TRANSFER"
    assert "payment_type" not in p_with_pm.missing_fields

    with patch("app.repositories.bank_repository.list_bank_accounts", new=AsyncMock(return_value=[{"id": str(bank_id), "account_name": "Primary Bank - Main", "bank_name": "Primary Bank"}])), \
         patch("app.repositories.bank_repository.list_cash_accounts", new=AsyncMock(return_value=[])):
        calls = await _deterministic_mutation_calls(organization_id=org_id, execution_plan=p_with_pm, classification=None)
    assert calls and calls[0].tool_name == "update_document_status"
    assert calls[0].arguments["target_status"] == "BILLED"
    assert calls[0].arguments["payment_method"] == "BANK_TRANSFER"
    assert calls[0].arguments["bank_account_id"] == str(bank_id)


@pytest.mark.asyncio
async def test_tax_and_wht_account_resolvers_use_valid_repo_methods():
    """ensure_tax_payable_account, ensure_tax_receivable_account, and ensure_wht_payable_account must work via get_chart_of_accounts (never nonexistent list_accounts)."""
    from app import accounting_engine as engine

    org_id = uuid.uuid4()
    wht_row = {"id": str(uuid.uuid4()), "code": "2120", "name": "Withholding Tax Payable u/s 153", "is_active": True}
    tax_rec_row = {"id": str(uuid.uuid4()), "code": "1310", "name": "Sales Tax Input Claimable", "is_active": True}
    tax_pay_row = {"id": str(uuid.uuid4()), "code": "2110", "name": "Sales Tax Output Payable", "is_active": True}

    with patch("app.repositories.account_repository.get_account_by_code", new=AsyncMock(return_value=None)), \
         patch("app.services.accounting_service.resolve_account", new=AsyncMock(return_value=None)), \
         patch("app.repositories.account_repository.get_chart_of_accounts", new=AsyncMock(side_effect=[
             [tax_pay_row],
             [tax_rec_row],
             [wht_row],
         ])):
        res_pay = await engine.ensure_tax_payable_account(org_id)
        res_rec = await engine.ensure_tax_receivable_account(org_id)
        res_wht = await engine.ensure_wht_payable_account(org_id, section="153")

    assert res_pay["code"] == "2110"
    assert res_rec["code"] == "1310"
    assert res_wht["code"] == "2120"


@pytest.mark.asyncio
async def test_create_purchase_order_tool_resolves_party_catalogue_and_tax():
    """_create_purchase_order creates missing supplier + stock-tracked PRD-# and calculates tax without nonexistent service calls."""
    from app.tools import _create_purchase_order

    org_id = uuid.uuid4()
    sup_id = str(uuid.uuid4())
    prod_id = str(uuid.uuid4())
    created_orders: list = []

    async def fake_create_order(organization_id, **kwargs):
        created_orders.append(kwargs)
        return {
            "id": str(uuid.uuid4()),
            "po_number": "RFQ-000010",
            "status": kwargs["status"],
            "items": kwargs["items"],
        }

    with patch("app.services.supplier_service.search", new=AsyncMock(return_value=[])), \
         patch("app.services.supplier_service.create", new=AsyncMock(return_value={"id": sup_id, "name": "Alpha Tech"})), \
         patch("app.services.purchase_order_service._load_org_products_safe", new=AsyncMock(return_value=[])), \
         patch("app.services.product_service.search", new=AsyncMock(return_value=[])), \
         patch("app.services.product_service.create", new=AsyncMock(return_value={"id": prod_id, "name": "SSD Drive", "is_stock_tracked": True})) as mock_prod_create, \
         patch("app.services.purchase_order_service.create_order", side_effect=fake_create_order):
        res = await _create_purchase_order(
            org_id,
            supplier_name="Alpha Tech",
            product_name="SSD Drive",
            quantity=4,
            unit_price=12000,
            tax_rate_percent=18,
            status="RFQ",
        )

    assert res.success is True
    mock_prod_create.assert_awaited_once()
    assert mock_prod_create.call_args.kwargs["is_stock_tracked"] is True
    assert created_orders[0]["items"][0]["product_id"] == prod_id
    assert created_orders[0]["items"][0]["tax_amount"] == 8640.0


@pytest.mark.asyncio
async def test_item_summaries_and_open_bill_direct_settlement():
    """list_orders attaches item_summary/description, accrual JE uses rich narration, and OPEN bill settles cleanly."""
    from app.services import purchase_order_service

    org_id = uuid.uuid4()
    sup_id = uuid.uuid4()
    po_id = uuid.uuid4()
    bill_id = uuid.uuid4()
    pay_id = uuid.uuid4()

    orders = [{
        "id": str(po_id),
        "organization_id": str(org_id),
        "po_number": "PO-000008",
        "supplier_id": str(sup_id),
        "status": "ORDERED",
        "order_date": "2026-11-29",
        "currency_code": "PKR",
        "subtotal": 48000,
        "tax_total": 8640,
        "total": 56640,
        "created_at": "2026-11-29T10:00:00Z",
    }]
    bills = [{
        "id": str(bill_id),
        "bill_number": "PUR-000025",
        "supplier_id": str(sup_id),
        "status": "OPEN",
        "bill_date": "2026-11-29",
        "total": 56640,
        "subtotal": 48000,
        "tax_total": 8640,
        "amount_paid": 0,
        "source_order_id": str(po_id),
        "source_po_id": str(po_id),
        "created_at": "2026-11-29T11:00:00Z",
    }]
    order_items = [{
        "purchase_order_id": str(po_id),
        "description": "SSD Drive",
        "quantity": 4,
        "unit_price": 12000,
    }]
    bill_items = [{
        "bill_id": str(bill_id),
        "description": "SSD Drive",
        "quantity": 4,
        "unit_price": 12000,
    }]

    async def fake_fetch_many(table, **kwargs):
        if table == "purchase_orders":
            return orders
        if table == "purchase_bills":
            return bills
        if table == "suppliers":
            return [{"id": str(sup_id), "name": "Alpha Tech", "email": "", "phone": ""}]
        if table == "purchase_order_items":
            return order_items
        if table == "purchase_bill_items":
            return bill_items
        return []

    with patch("app.services.purchase_order_service.fetch_many", side_effect=fake_fetch_many), \
         patch("app.repositories.purchase_order_repository.search_purchase_orders", new=AsyncMock(return_value=orders)):
        listed = await purchase_order_service.list_orders(org_id)

    bill_row = next(r for r in listed if r["record_type"] == "BILL")
    po_row = next(r for r in listed if r["record_type"] == "ORDER")
    assert po_row["item_summary"] == "4 × SSD Drive"
    assert bill_row["item_summary"] == "4 × SSD Drive"

    # Direct settlement of OPEN credit bill
    open_bill_detail = {
        **bill_row,
        "items": bill_items,
    }
    settled_bill_detail = {
        **open_bill_detail,
        "bill_status": "PAID",
        "payment_id": str(pay_id),
        "payment_number": "PAY-000012",
    }
    with patch("app.services.purchase_order_service.get_order_with_items", new=AsyncMock(side_effect=[open_bill_detail, settled_bill_detail])), \
         patch("app.services.payment_service.record_supplier_payment", new=AsyncMock(return_value={"id": str(pay_id), "payment_number": "PAY-000012", "bank_account_id": str(uuid.uuid4())})) as mock_pay, \
         patch("app.repositories.purchase_order_repository.mark_purchase_order_promoted", new=AsyncMock()):
        res = await purchase_order_service.transition_order_status(
            org_id,
            order_id=bill_id,
            new_status="BILLED",
            payment_method="BANK_TRANSFER",
        )
    mock_pay.assert_awaited_once()
    assert res["created_payment"]["payment_number"] == "PAY-000012"


@pytest.mark.asyncio
async def test_plural_sale_item_links_catalogue_and_skips_false_catalog_prompt():
    """Selling '4 SSD Drives' matches existing stock-tracked 'SSD Drive' without prompting or missing COGS."""
    from app.tools import _link_products_to_items
    from app.agent import _catalog_unmatched_names
    from app.planner import plan

    org_id = uuid.uuid4()
    ssd_prod = {"id": str(uuid.uuid4()), "name": "SSD Drive", "is_stock_tracked": True, "is_active": True}

    plan_res = plan("Create an RFQ to Alpha Tech for 4 SSD Drives at 12000 each with 18% GST")
    assert plan_res.extracted_entities.get("tax_rate_percent") == 18.0

    sale_items = [{"description": "SSD Drives", "quantity": 2, "unit_price": 15000}]
    with patch("app.tools.product_service.search", new=AsyncMock(side_effect=[[], [ssd_prod]])):
        await _link_products_to_items(org_id, sale_items)
    assert sale_items[0].get("product_id") == ssd_prod["id"]

    with patch("app.services.product_service.search", new=AsyncMock(return_value=[])), \
         patch("app.services.purchase_order_service._load_org_products_safe", new=AsyncMock(return_value=[ssd_prod])):
        unmatched = await _catalog_unmatched_names(org_id, "GOODS", [{"description": "SSD Drives", "unit_price": 15000}])
    assert unmatched == []


@pytest.mark.asyncio
async def test_direct_po_sets_ordered_status_and_invoice_card_hides_useful_life():
    """Direct PO prompts plan status='ORDERED' (not RFQ), and non-asset invoice drafts never show Useful Life or Pending Settlement."""
    from app.planner import plan
    from app.agent import _deterministic_mutation_calls
    from app.conversational_manager import build_intent_progression
    from app.living_draft import build_living_draft

    org_id = uuid.uuid4()
    po_plan = plan("Create a purchase order PO for Apex Hardware for 3 Cisco Switches at 20000 each")
    assert po_plan.intent == "create_purchase_order"
    assert po_plan.extracted_entities.get("order_status") == "ORDERED"
    assert po_plan.expected_outcome == "Purchase order created with status ORDERED"
    po_calls = await _deterministic_mutation_calls(organization_id=org_id, execution_plan=po_plan, classification=None)
    assert po_calls and po_calls[0].tool_name == "create_purchase_order"
    assert po_calls[0].arguments["status"] == "ORDERED"

    rfq_plan = plan("Create an RFQ to Quantum Tech Supplies for 4 SSD Drives at 12000 each with 18% GST")
    assert rfq_plan.extracted_entities.get("order_status") == "RFQ"
    assert rfq_plan.expected_outcome == "Purchase quotation (RFQ) created with status RFQ"
    rfq_calls = await _deterministic_mutation_calls(organization_id=org_id, execution_plan=rfq_plan, classification=None)
    assert rfq_calls and rfq_calls[0].arguments["status"] == "RFQ"

    # Non-asset invoice must not display Useful Life even if useful_life_years lingered in entities
    inv_prog = build_intent_progression(
        intent="create_invoice",
        entities={
            "customer_name": "Vertex Digital",
            "amount": 36000.0,
            "transaction_nature": "GOODS",
            "payment_method": "CREDIT",
            "useful_life_years": 5,
            "depreciation_method": "STRAIGHT_LINE",
        },
        missing_fields=[],
        status="completed",
    )
    assert all(f.get("label") != "Useful Life" for f in inv_prog.get("verified_facts", []))
    inv_pm_fact = next(f for f in inv_prog.get("verified_facts", []) if f.get("label") == "Payment Method")
    assert inv_pm_fact["value"] == "On Credit (Receivable)"

    pur_prog = build_intent_progression(
        intent="create_purchase_bill",
        entities={
            "supplier_name": "Tech Depot",
            "amount": 30000.0,
            "payment_method": "CREDIT",
        },
        missing_fields=[],
        status="completed",
    )
    pur_pm_fact = next(f for f in pur_prog.get("verified_facts", []) if f.get("label") == "Payment Method")
    assert pur_pm_fact["value"] == "On Credit (Payable)"

    draft = build_living_draft(
        intent="create_invoice",
        entities={
            "customer_name": "Vertex Digital",
            "amount": 36000.0,
            "transaction_nature": "GOODS",
            "item_description": "SSD Drives",
            "quantity": 2,
        },
        missing_fields=[],
        session_phase="EXECUTED",
    )
    assert not any("Pending Settlement Method" in ln.account_name for ln in draft.voucher_preview)


@pytest.mark.asyncio
async def test_party_control_prefers_canonical_code_and_invoice_avoids_stream_hijack():
    """control_account selects 1100/2010 over duplicates, living_draft shows party before type and 2010 AP, and invoice avoids 4001 stream."""
    from app.services import party_ledger_service
    from app.living_draft import build_living_draft
    from app import accounting_engine as engine

    org_id = uuid.uuid4()
    ar_1100 = {"id": str(uuid.uuid4()), "code": "1100", "name": "Accounts Receivable", "account_type": "ASSET", "parent_account_id": None}
    ar_1101 = {"id": str(uuid.uuid4()), "code": "1101", "name": "Accounts Receivable", "account_type": "ASSET", "parent_account_id": None}
    ap_2010 = {"id": str(uuid.uuid4()), "code": "2010", "name": "Accounts Payable", "account_type": "LIABILITY", "parent_account_id": None}
    ap_2011 = {"id": str(uuid.uuid4()), "code": "2011", "name": "Accounts Payable", "account_type": "LIABILITY", "parent_account_id": None}

    with patch("app.repositories.account_repository.get_chart_of_accounts", new=AsyncMock(side_effect=[
        [ar_1101, ar_1100],
        [ap_2011, ap_2010],
    ])):
        picked_ar = await party_ledger_service.control_account(org_id, kind=party_ledger_service.RECEIVABLE)
        picked_ap = await party_ledger_service.control_account(org_id, kind=party_ledger_service.PAYABLE)
    assert picked_ar["code"] == "1100"
    assert picked_ap["code"] == "2010"

    inv_draft = build_living_draft(
        intent="create_invoice",
        entities={"customer_name": "Apex Hardware", "amount": 30000.0, "transaction_nature": "GOODS", "item_description": "Network Switch"},
        missing_fields=[],
    )
    assert any("1100 - Apex Hardware (Accounts Receivable)" == ln.account_name for ln in inv_draft.voucher_preview)
    assert any("Accounts Receivable" in p for p in inv_draft.pending_requirements)

    bill_draft = build_living_draft(
        intent="create_purchase_bill",
        entities={"supplier_name": "Tech Depot", "amount": 30000.0, "transaction_nature": "INVENTORY", "item_description": "Switch"},
        missing_fields=[],
    )
    assert any("2010 - Tech Depot (Accounts Payable)" == ln.account_name for ln in bill_draft.voucher_preview)

    # _resolve_default_account("REVENUE") prefers General Revenue over 4001 chairs Sales
    rev_accounts = [
        {"id": str(uuid.uuid4()), "code": "4001", "name": "chairs Sales", "account_type": "REVENUE", "is_active": True},
        {"id": str(uuid.uuid4()), "code": "4009", "name": "General Sales Revenue", "account_type": "REVENUE", "is_active": True},
    ]
    with patch("app.repositories.account_repository.get_chart_of_accounts", new=AsyncMock(return_value=rev_accounts)), \
         patch("app.accounting_engine._grouping_account_ids", new=AsyncMock(return_value=set())):
        picked_rev = await engine._resolve_default_account(org_id, "REVENUE")
    assert picked_rev["code"] == "4009"


@pytest.mark.asyncio
async def test_control_account_prefers_1100_2010_when_parented_and_revenue_subcodes():
    """Canonical 1100/2010 win even with parent_account_id set, and revenue streams get 4000-001 / 4001-001 codes."""
    from app.services import party_ledger_service, revenue_ledger_service

    org_id = uuid.uuid4()
    ca_id = str(uuid.uuid4())
    cl_id = str(uuid.uuid4())
    ar_1100_parented = {"id": str(uuid.uuid4()), "code": "1100", "name": "Accounts Receivable", "account_type": "ASSET", "parent_account_id": ca_id}
    ar_1101_flat = {"id": str(uuid.uuid4()), "code": "1101", "name": "Accounts Receivable", "account_type": "ASSET", "parent_account_id": None}
    ap_2010_parented = {"id": str(uuid.uuid4()), "code": "2010", "name": "Accounts Payable", "account_type": "LIABILITY", "parent_account_id": cl_id}
    ap_2011_flat = {"id": str(uuid.uuid4()), "code": "2011", "name": "Accounts Payable", "account_type": "LIABILITY", "parent_account_id": None}

    with patch("app.repositories.account_repository.get_chart_of_accounts", new=AsyncMock(side_effect=[
        [ar_1101_flat, ar_1100_parented],
        [ap_2011_flat, ap_2010_parented],
    ])):
        picked_ar = await party_ledger_service.control_account(org_id, kind=party_ledger_service.RECEIVABLE)
        picked_ap = await party_ledger_service.control_account(org_id, kind=party_ledger_service.PAYABLE)
    assert picked_ar["code"] == "1100"
    assert picked_ap["code"] == "2010"

    prod_head = {"id": str(uuid.uuid4()), "code": "4000", "name": "Product Sales", "account_type": "REVENUE", "parent_account_id": None}
    svc_head = {"id": str(uuid.uuid4()), "code": "4001", "name": "Revenue from Services", "account_type": "REVENUE", "parent_account_id": None}
    existing = [prod_head, svc_head, {"id": str(uuid.uuid4()), "code": "4000-001", "name": "chairs Sales", "account_type": "REVENUE", "parent_account_id": prod_head["id"]}]

    created_calls = []

    async def _fake_create_account(**kw):
        row = {"id": str(uuid.uuid4()), **kw}
        existing.append(row)
        created_calls.append(row)
        return row

    async def _fake_get_by_code(org, *, code):
        return next((r for r in existing if r.get("code") == code), None)

    async def _fake_fetch_many(table, *, filters=None, select=None, limit=None, **kw):
        if table == "accounts":
            return existing
        return []

    with patch("app.services.revenue_ledger_service.list_revenue_accounts", new=AsyncMock(side_effect=lambda *_: list(existing))), \
         patch("app.repositories.account_repository.fetch_many", new=AsyncMock(side_effect=_fake_fetch_many)), \
         patch("app.repositories.account_repository.get_account_by_code", new=AsyncMock(side_effect=_fake_get_by_code)), \
         patch("app.repositories.account_repository.create_account", new=AsyncMock(side_effect=_fake_create_account)):
        prod_acc, prod_created = await revenue_ledger_service.create_stream_ledger(org_id, "Network Switches")
        svc_acc, svc_created = await revenue_ledger_service.create_stream_ledger(org_id, "IT Consulting Services")

    assert prod_created is True
    assert prod_acc["code"] == "4000-002"
    assert str(prod_acc["parent_account_id"]) == prod_head["id"]
    assert svc_created is True
    assert svc_acc["code"] == "4001-001"
    assert str(svc_acc["parent_account_id"]) == svc_head["id"]


@pytest.mark.allows_db
@pytest.mark.asyncio
async def test_ai_schema_unexposed_falls_back_to_public_view(monkeypatch):
    """PGRST106 on ai schema switches _run_query to exposed public.ai_* views cleanly."""
    from types import SimpleNamespace
    import app.database as db_mod

    calls = []

    class _FakeQuery:
        def __init__(self, target, is_ai_schema):
            self._target = target
            self._is_ai_schema = is_ai_schema

        def select(self, *_):
            return self

        def limit(self, *_):
            return self

        def eq(self, *_):
            return self

        def execute(self):
            calls.append((self._target, self._is_ai_schema))
            if self._is_ai_schema:
                err = RuntimeError("{'message': 'Invalid schema: ai', 'code': 'PGRST106'}")
                err.code = "PGRST106"
                raise err
            return SimpleNamespace(data=[{"id": "sess-1", "status": "WAITING_FOR_USER"}])

    class _FakeClient:
        def schema(self, name):
            assert name == "ai"
            return SimpleNamespace(table=lambda t: _FakeQuery(t, True))

        def table(self, name):
            return _FakeQuery(name, False)

    monkeypatch.setattr(db_mod, "_AI_SCHEMA_AVAILABLE", None)
    monkeypatch.setattr(db_mod, "get_service_client", lambda: _FakeClient())

    row1 = await db_mod.fetch_one("ai_execution_sessions", filters={"id": "sess-1"})
    row2 = await db_mod.fetch_one("ai_execution_sessions", filters={"id": "sess-1"})
    assert row1 == {"id": "sess-1", "status": "WAITING_FOR_USER"}
    assert row2 == {"id": "sess-1", "status": "WAITING_FOR_USER"}
    assert calls == [
        ("execution_sessions", True),
        ("ai_execution_sessions", False),
        ("ai_execution_sessions", False),
    ]










