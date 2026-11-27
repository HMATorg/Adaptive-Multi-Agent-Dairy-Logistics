"""Supermarket / Retailer router with real-time WebSocket sync & custom GPS delivery support.

STRICT PRIVACY & ABSTRACTION RULE:
Retailers select a Dairy Company only and must NEVER see internal warehouse IDs,
warehouse names, or batch codes while browsing products or placing orders.
"""
import json
import re
from datetime import date
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.auth import require_roles
from backend.database import get_db
from backend.models import Batch, Company, Order, Product, RoadNode, User
from backend.schemas import CustomDestinationRequest, OrderCreateRequest, OrderModifyRequest
from backend.services.realtime_service import realtime_manager
from backend.services.routing_service import (
    ensure_supermarket_connected_to_graph,
    get_delivery_destinations,
)
from backend.services.workflow_service import run_order_workflow

router = APIRouter(prefix="/api/retailer", tags=["Supermarket / Retailer"])
retailer_guard = require_roles(["retailer", "admin"])


def _serialize_retailer_order(o: Order) -> Dict[str, Any]:
    """Retailer-facing order view: hides internal warehouse IDs/codes/batch codes."""
    route = json.loads(o.route_json) if o.route_json else {}
    return {
        "id": o.id,
        "order_code": o.order_code,
        "company_id": o.company_id,
        "company_name": o.company.name if o.company else "",
        "product_category": o.product_category,
        "quantity_cartons": o.quantity_cartons,
        "order_date": o.order_date.isoformat(),
        "delivery_node": o.delivery_node,
        "delivery_lat": o.delivery_lat,
        "delivery_lon": o.delivery_lon,
        "order_status": o.order_status,
        "payment_status": o.payment_status,
        "unit_price_snapshot": o.unit_price_snapshot,
        "total_amount": o.total_amount,
        "delivery_estimate": {
            "distance_km": route.get("total_distance_km"),
            "estimated_travel_minutes": route.get("estimated_travel_minutes"),
            "route_source": route.get("route_source", "networkx_graph"),
            "algorithm_label": route.get("algorithm_label"),
            "traffic_disclaimer": route.get(
                "traffic_disclaimer",
                "Prototype estimate assuming 40 km/h average speed; no live traffic integration.",
            ),
        },
        "updated_at": o.updated_at.isoformat() if o.updated_at else None,
    }


@router.get("/companies")
def browse_companies(db: Session = Depends(get_db), user: User = Depends(retailer_guard)):
    companies = db.query(Company).all()
    return [
        {
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "description": c.description,
            "city": c.city,
            "product_categories": sorted(list({p.category for p in c.products})),
        }
        for c in companies
    ]


@router.get("/destinations")
def list_destinations(db: Session = Depends(get_db), user: User = Depends(retailer_guard)):
    return get_delivery_destinations(db)


@router.post("/destinations/custom", status_code=status.HTTP_201_CREATED)
def add_custom_destination(
    payload: CustomDestinationRequest,
    db: Session = Depends(get_db),
    user: User = Depends(retailer_guard),
):
    """Register a real-world GPS delivery location picked on the interactive map."""
    slug = re.sub(r"[^A-Z0-9]+", "", payload.label.upper())[:10] or "DEST"
    node_id = f"STORE_{slug}_{db.query(RoadNode).count() + 1}"
    ensure_supermarket_connected_to_graph(db, node_id, payload.label.strip(), payload.lat, payload.lon)
    user.graph_node = node_id
    user.lat = payload.lat
    user.lon = payload.lon
    db.commit()
    return {"node_id": node_id, "label": payload.label.strip(), "lat": payload.lat, "lon": payload.lon}


@router.get("/companies/{company_id}/products")
def get_company_catalog(company_id: int, db: Session = Depends(get_db), user: User = Depends(retailer_guard)):
    """Aggregated safe stock per product ONLY — zero internal warehouse or batch leakage."""
    company = db.query(Company).filter(Company.id == company_id).first()
    if not company:
        raise HTTPException(status_code=404, detail="Dairy company not found.")

    today = date.today()
    products = db.query(Product).filter(Product.company_id == company_id).all()
    catalog = []

    for prod in products:
        safe_batches = (
            db.query(Batch)
            .filter(
                Batch.company_id == company_id,
                Batch.product_id == prod.id,
                Batch.status == "Available",
                Batch.expiry_date > today,
                Batch.quantity_cartons > 0,
            )
            .all()
        )
        safe_qty = sum(
            b.quantity_cartons for b in safe_batches if (b.last_risk_level or "Low Risk") != "High Risk"
        )
        availability = "In Stock" if safe_qty >= 50 else ("Low Stock" if safe_qty > 0 else "Out of Stock")
        catalog.append(
            {
                "id": prod.id,
                "category": prod.category,
                "name": prod.name,
                "unit_price": prod.unit_price,
                "typical_shelf_days": prod.typical_shelf_days,
                "available_cartons": safe_qty,
                "availability_status": availability,
            }
        )

    return {
        "company": {"id": company.id, "code": company.code, "name": company.name, "city": company.city},
        "products": catalog,
    }


@router.post("/orders", status_code=status.HTTP_201_CREATED)
def place_order(payload: OrderCreateRequest, db: Session = Depends(get_db), user: User = Depends(retailer_guard)):
    company = db.query(Company).filter(Company.id == payload.company_id).first()
    if not company:
        raise HTTPException(status_code=404, detail="Selected dairy company not found.")

    dest_node = payload.delivery_node or user.graph_node or "SUPERMARKET_1"
    if payload.delivery_lat is not None and payload.delivery_lon is not None:
        custom_node = f"STORE_GPS_{user.id}_{db.query(RoadNode).count() + 1}"
        ensure_supermarket_connected_to_graph(
            db,
            custom_node,
            f"{user.retailer_name or user.full_name} (Custom GPS)",
            payload.delivery_lat,
            payload.delivery_lon,
        )
        dest_node = custom_node
        dest_lat, dest_lon = payload.delivery_lat, payload.delivery_lon
    else:
        rn = db.query(RoadNode).filter(RoadNode.node_id == dest_node).first()
        dest_lat = rn.lat if rn else (user.lat or 28.4450)
        dest_lon = rn.lon if rn else (user.lon or 70.3420)

    next_num = db.query(Order).count() + 1001
    order_code = f"ORD-{next_num}"
    while db.query(Order).filter(Order.order_code == order_code).first():
        next_num += 1
        order_code = f"ORD-{next_num}"

    prod = (
        db.query(Product)
        .filter(Product.company_id == company.id, Product.category == payload.product_category)
        .first()
    )
    unit_price = float(prod.unit_price) if prod else 60.0
    total_amount = round(unit_price * payload.quantity_cartons, 2)

    order = Order(
        order_code=order_code,
        retailer_id=user.id,
        company_id=company.id,
        product_category=payload.product_category,
        quantity_cartons=payload.quantity_cartons,
        order_date=date.today(),
        delivery_node=dest_node,
        delivery_lat=dest_lat,
        delivery_lon=dest_lon,
        order_status="Pending",
        payment_status="Pending",
        unit_price_snapshot=unit_price,
        total_amount=total_amount,
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    wf_result = run_order_workflow(
        db,
        order,
        routing_algorithm=payload.routing_algorithm,
        trigger_reason=f"Retailer order placed ({order.quantity_cartons} cartons {order.product_category})",
    )
    serialized = _serialize_retailer_order(order)

    # Broadcast order.created to Company & Admin live dashboards
    realtime_manager.emit_sync(
        "order.created",
        {
            "order_id": order.id,
            "order_code": order.order_code,
            "company_id": order.company_id,
            "retailer_name": user.retailer_name or user.full_name,
            "product_category": order.product_category,
            "quantity_cartons": order.quantity_cartons,
            "order_status": order.order_status,
            "allocated_warehouse_code": wf_result["allocation_result"].get("warehouse_code"),
            "allocated_batch_code": wf_result["allocation_result"].get("batch_code"),
            "distance_km": wf_result["route_result"].get("total_distance_km"),
        },
        rooms=[f"company:{order.company_id}", "admin"],
    )

    return {
        "message": "Order submitted and processed by the LangGraph 4-Agent Coordinator.",
        "order": serialized,
    }


@router.patch("/orders/{order_id}")
def modify_order(
    order_id: int,
    payload: OrderModifyRequest,
    db: Session = Depends(get_db),
    user: User = Depends(retailer_guard),
):
    """Modify order quantity or delivery destination and automatically trigger adaptive LangGraph re-run."""
    query = db.query(Order).filter(Order.id == order_id)
    if user.role != "admin":
        query = query.filter(Order.retailer_id == user.id)
    order = query.first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")
    if order.order_status in ("Dispatched", "Delivered", "Cancelled"):
        raise HTTPException(status_code=400, detail="Cannot modify an order that has already been dispatched, delivered, or cancelled.")

    before = _serialize_retailer_order(order)
    reasons = []
    if payload.quantity_cartons is not None and payload.quantity_cartons != order.quantity_cartons:
        reasons.append(f"quantity changed {order.quantity_cartons} -> {payload.quantity_cartons}")
        order.quantity_cartons = payload.quantity_cartons
        if order.unit_price_snapshot is not None:
            order.total_amount = round(order.unit_price_snapshot * order.quantity_cartons, 2)
    if payload.delivery_node is not None and payload.delivery_node != order.delivery_node:
        rn = db.query(RoadNode).filter(RoadNode.node_id == payload.delivery_node).first()
        if not rn:
            raise HTTPException(status_code=400, detail=f"Unknown delivery destination '{payload.delivery_node}'.")
        reasons.append(f"destination changed {order.delivery_node} -> {payload.delivery_node}")
        order.delivery_node = rn.node_id
        order.delivery_lat = rn.lat
        order.delivery_lon = rn.lon

    db.commit()
    db.refresh(order)

    trigger_msg = f"Retailer adaptive edit: {', '.join(reasons) or 'recalculation requested'}"
    wf_result = run_order_workflow(
        db,
        order,
        routing_algorithm=payload.routing_algorithm,
        trigger_reason=trigger_msg,
    )
    after = _serialize_retailer_order(order)

    realtime_manager.emit_sync(
        "order.adapted",
        {
            "order_id": order.id,
            "order_code": order.order_code,
            "trigger_reason": trigger_msg,
            "changed": True,
            "before": before,
            "after": after,
            "allocated_warehouse_code": wf_result["allocation_result"].get("warehouse_code"),
        },
        rooms=[f"company:{order.company_id}", "admin"],
    )
    realtime_manager.emit_sync(
        "order.adapted",
        {
            "order_id": order.id,
            "order_code": order.order_code,
            "trigger_reason": trigger_msg,
            "changed": True,
            "before": before,
            "after": after,
        },
        rooms=[f"retailer:{order.retailer_id}"],
    )

    return {
        "message": "Order updated and recommendations adaptively recalculated.",
        "before": before,
        "after": after,
        "order": after,
    }


@router.get("/orders")
def list_retailer_orders(db: Session = Depends(get_db), user: User = Depends(retailer_guard)):
    query = db.query(Order)
    if user.role != "admin":
        query = query.filter(Order.retailer_id == user.id)
    orders = query.order_by(Order.created_at.desc()).all()
    return [_serialize_retailer_order(o) for o in orders]


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, db: Session = Depends(get_db), user: User = Depends(retailer_guard)):
    """Cancel an active order before dispatch and notify the dairy company in real time."""
    query = db.query(Order).filter(Order.id == order_id)
    if user.role != "admin":
        query = query.filter(Order.retailer_id == user.id)
    order = query.first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")
    if order.order_status in ("Dispatched", "Delivered", "Cancelled"):
        raise HTTPException(status_code=400, detail=f"Cannot cancel order in status '{order.order_status}'.")

    prev = order.order_status
    order.order_status = "Cancelled"
    db.commit()
    db.refresh(order)

    realtime_manager.emit_sync(
        "order.status_changed",
        {
            "order_id": order.id,
            "order_code": order.order_code,
            "order_status": "Cancelled",
            "previous_order_status": prev,
            "payment_status": order.payment_status,
        },
        rooms=[f"company:{order.company_id}", f"retailer:{order.retailer_id}", "admin"],
    )
    return {"message": f"Order {order.order_code} cancelled.", "order": _serialize_retailer_order(order)}
