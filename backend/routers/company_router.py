"""Dairy Company / Warehouse Manager CRUD, CSV Bulk Import, Simulated Temp & Order Management router."""
import csv
import io
import json
from datetime import date, timedelta
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from backend.auth import require_roles
from backend.config import SUPPORTED_CATEGORIES
from backend.database import get_db
from backend.models import Batch, Company, Order, Product, User, Warehouse
from backend.schemas import (
    BatchCreate,
    BatchUpdate,
    CompanyProfileUpdate,
    OrderStatusUpdateRequest,
    ProductCreate,
    ProductUpdate,
    SimulateTempRequest,
    WarehouseCreate,
    WarehouseUpdate,
)
from backend.services.ml_service import get_ml_service
from backend.services.realtime_service import realtime_manager
from backend.services.routing_service import ensure_warehouse_connected_to_graph
from backend.services.workflow_service import trigger_adaptive_reexecution_for_batch

router = APIRouter(prefix="/api/company", tags=["Dairy Company & Warehouses"])
company_guard = require_roles(["company", "admin"])


def _get_user_company(db: Session, user: User) -> Company:
    if user.company_id:
        comp = db.query(Company).filter(Company.id == user.company_id).first()
        if comp:
            return comp
    if user.role == "admin":
        comp = db.query(Company).first()
        if comp:
            return comp
    raise HTTPException(status_code=404, detail="No associated dairy company found for this account.")


def _serialize_batch(b: Batch) -> Dict[str, Any]:
    today = date.today()
    days_left = (b.expiry_date - today).days
    storage_days = max(0, (today - b.mfg_date).days)
    probs = json.loads(b.last_risk_probs_json) if b.last_risk_probs_json else {}
    return {
        "id": b.id,
        "batch_code": b.batch_code,
        "warehouse_id": b.warehouse_id,
        "warehouse_code": b.warehouse.code,
        "warehouse_name": b.warehouse.name,
        "product_id": b.product_id,
        "product_name": b.product.name,
        "product_category": b.product.category,
        "quantity_cartons": b.quantity_cartons,
        "mfg_date": b.mfg_date.isoformat(),
        "expiry_date": b.expiry_date.isoformat(),
        "storage_duration_days": storage_days,
        "days_until_expiry": days_left,
        "storage_temp_c": b.storage_temp_c,
        "is_simulated_temp": b.is_simulated_temp,
        "last_risk_level": b.last_risk_level or "Low Risk",
        "risk_probabilities": probs,
        "status": b.status,
    }


def _score_batch(batch: Batch, product_category: str) -> Dict[str, Any]:
    today = date.today()
    ml = get_ml_service()
    storage_duration = max(0, (today - batch.mfg_date).days)
    days_left = (batch.expiry_date - today).days
    shelf_life = max(1, (batch.expiry_date - batch.mfg_date).days)
    pred = ml.predict_spoilage_operational(
        product_category=product_category,
        storage_temp_c=float(batch.storage_temp_c),
        storage_duration_days=storage_duration,
        days_until_expiry=days_left,
        shelf_life_days=shelf_life,
        is_simulated_temp=bool(batch.is_simulated_temp),
    )
    batch.last_risk_level = pred["risk_level"]
    batch.last_risk_probs_json = json.dumps(pred["probabilities"])
    if days_left <= 0 and batch.status == "Available":
        batch.status = "Expired"
    return pred


def _serialize_company_order(o: Order) -> Dict[str, Any]:
    return {
        "id": o.id,
        "order_code": o.order_code,
        "company_id": o.company_id,
        "company_name": o.company.name if o.company else "",
        "retailer_id": o.retailer_id,
        "retailer_name": o.retailer.retailer_name or o.retailer.full_name if o.retailer else "",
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
        "stock_deducted": bool(o.stock_deducted),
        "allocated_warehouse_id": o.allocated_warehouse_id,
        "allocated_warehouse_code": o.allocated_warehouse.code if o.allocated_warehouse else None,
        "allocated_warehouse_name": o.allocated_warehouse.name if o.allocated_warehouse else None,
        "allocated_batch_id": o.allocated_batch_id,
        "allocated_batch_code": o.allocated_batch.batch_code if o.allocated_batch else None,
        "allocated_batch_expiry": o.allocated_batch.expiry_date.isoformat() if o.allocated_batch else None,
        "allocated_batch_temp_c": o.allocated_batch.storage_temp_c if o.allocated_batch else None,
        "allocated_batch_risk": o.allocated_batch.last_risk_level if o.allocated_batch else None,
        "allocation_reason": o.allocation_reason,
        "allocation_plan": json.loads(o.allocation_plan_json) if o.allocation_plan_json else None,
        "demand_prediction": json.loads(o.demand_prediction_json) if o.demand_prediction_json else None,
        "route": json.loads(o.route_json) if o.route_json else None,
        "workflow_trace": json.loads(o.workflow_trace_json) if o.workflow_trace_json else [],
        "updated_at": o.updated_at.isoformat() if o.updated_at else None,
    }


@router.get("/profile")
def get_profile(db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    return {
        "id": comp.id,
        "code": comp.code,
        "name": comp.name,
        "description": comp.description,
        "city": comp.city,
    }


@router.put("/profile")
def update_profile(payload: CompanyProfileUpdate, db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    if payload.name is not None:
        comp.name = payload.name.strip()
    if payload.description is not None:
        comp.description = payload.description.strip()
    if payload.city is not None:
        comp.city = payload.city.strip()
    db.commit()
    db.refresh(comp)
    return {"id": comp.id, "code": comp.code, "name": comp.name, "description": comp.description, "city": comp.city}


@router.get("/dashboard-summary")
def get_dashboard_summary(db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    warehouses = db.query(Warehouse).filter(Warehouse.company_id == comp.id).all()
    batches = db.query(Batch).filter(Batch.company_id == comp.id).all()
    orders = db.query(Order).filter(Order.company_id == comp.id).all()

    high_risk_batches = [b for b in batches if b.last_risk_level == "High Risk" and b.status == "Available"]
    med_risk_batches = [b for b in batches if b.last_risk_level == "Medium Risk" and b.status == "Available"]
    active_orders = [o for o in orders if o.order_status not in ("Delivered", "Cancelled")]
    total_cartons = sum(b.quantity_cartons for b in batches if b.status == "Available")

    return {
        "company": {"id": comp.id, "code": comp.code, "name": comp.name, "city": comp.city},
        "kpis": {
            "total_warehouses": len(warehouses),
            "active_batches": len([b for b in batches if b.status == "Available"]),
            "high_risk_batches": len(high_risk_batches),
            "medium_risk_batches": len(med_risk_batches),
            "active_orders": len(active_orders),
            "total_orders": len(orders),
            "total_available_cartons": total_cartons,
        },
        "is_simulated_data": True,
    }


# ---------- Warehouses CRUD ----------
@router.get("/warehouses")
def list_warehouses(db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    whs = db.query(Warehouse).filter(Warehouse.company_id == comp.id).all()
    return [
        {
            "id": w.id,
            "code": w.code,
            "name": w.name,
            "lat": w.lat,
            "lon": w.lon,
            "graph_node": w.graph_node,
            "batch_count": len(w.batches),
            "total_cartons": sum(b.quantity_cartons for b in w.batches if b.status == "Available"),
        }
        for w in whs
    ]


@router.post("/warehouses", status_code=status.HTTP_201_CREATED)
def create_warehouse(payload: WarehouseCreate, db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    code = payload.code.strip().upper()
    if db.query(Warehouse).filter(Warehouse.code == code).first():
        raise HTTPException(status_code=400, detail=f"Warehouse code '{code}' already exists.")
    node_id = (payload.graph_node or code.replace("-", "_")).strip().upper()
    ensure_warehouse_connected_to_graph(db, node_id, payload.name.strip(), payload.lat, payload.lon)
    wh = Warehouse(
        code=code,
        company_id=comp.id,
        name=payload.name.strip(),
        lat=payload.lat,
        lon=payload.lon,
        graph_node=node_id,
    )
    db.add(wh)
    db.commit()
    db.refresh(wh)
    return {
        "id": wh.id,
        "code": wh.code,
        "name": wh.name,
        "lat": wh.lat,
        "lon": wh.lon,
        "graph_node": wh.graph_node,
    }


@router.put("/warehouses/{warehouse_id}")
def update_warehouse(
    warehouse_id: int,
    payload: WarehouseUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(company_guard),
):
    comp = _get_user_company(db, user)
    wh = db.query(Warehouse).filter(Warehouse.id == warehouse_id, Warehouse.company_id == comp.id).first()
    if not wh:
        raise HTTPException(status_code=404, detail="Warehouse not found.")
    if payload.name is not None:
        wh.name = payload.name.strip()
    if payload.lat is not None:
        wh.lat = payload.lat
    if payload.lon is not None:
        wh.lon = payload.lon
    db.commit()
    db.refresh(wh)
    return {"id": wh.id, "code": wh.code, "name": wh.name, "lat": wh.lat, "lon": wh.lon, "graph_node": wh.graph_node}


@router.delete("/warehouses/{warehouse_id}")
def delete_warehouse(warehouse_id: int, db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    wh = db.query(Warehouse).filter(Warehouse.id == warehouse_id, Warehouse.company_id == comp.id).first()
    if not wh:
        raise HTTPException(status_code=404, detail="Warehouse not found.")
    db.delete(wh)
    db.commit()
    return {"deleted": True, "warehouse_id": warehouse_id}


# ---------- Products CRUD ----------
@router.get("/products")
def list_products(db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    prods = db.query(Product).filter(Product.company_id == comp.id).all()
    return [
        {
            "id": p.id,
            "category": p.category,
            "name": p.name,
            "unit_price": p.unit_price,
            "typical_shelf_days": p.typical_shelf_days,
        }
        for p in prods
    ]


@router.post("/products", status_code=status.HTTP_201_CREATED)
def create_product(payload: ProductCreate, db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    p = Product(
        company_id=comp.id,
        category=payload.category,
        name=payload.name.strip(),
        unit_price=payload.unit_price,
        typical_shelf_days=payload.typical_shelf_days,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return {
        "id": p.id,
        "category": p.category,
        "name": p.name,
        "unit_price": p.unit_price,
        "typical_shelf_days": p.typical_shelf_days,
    }


@router.put("/products/{product_id}")
def update_product(
    product_id: int,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(company_guard),
):
    comp = _get_user_company(db, user)
    p = db.query(Product).filter(Product.id == product_id, Product.company_id == comp.id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Product not found.")
    if payload.name is not None:
        p.name = payload.name.strip()
    if payload.unit_price is not None:
        p.unit_price = payload.unit_price
    if payload.typical_shelf_days is not None:
        p.typical_shelf_days = payload.typical_shelf_days
    db.commit()
    db.refresh(p)
    return {
        "id": p.id,
        "category": p.category,
        "name": p.name,
        "unit_price": p.unit_price,
        "typical_shelf_days": p.typical_shelf_days,
    }


@router.delete("/products/{product_id}")
def delete_product(product_id: int, db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    p = db.query(Product).filter(Product.id == product_id, Product.company_id == comp.id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Product not found.")
    db.delete(p)
    db.commit()
    return {"deleted": True, "product_id": product_id}


# ---------- Batches CRUD, CSV Bulk Import & Simulated Temp Adaptive Trigger ----------
@router.get("/batches/csv-template")
def download_csv_template(db: Session = Depends(get_db), user: User = Depends(company_guard)):
    """Return a ready-to-use CSV template for bulk batch import."""
    comp = _get_user_company(db, user)
    first_wh = db.query(Warehouse).filter(Warehouse.company_id == comp.id).first()
    wh_code = first_wh.code if first_wh else "WH-A"
    today = date.today()
    sample = (
        "batch_code,warehouse_code,product_category,quantity_cartons,mfg_date,expiry_date,storage_temp_c\n"
        f"CSV-MILK-01,{wh_code},Milk,140,{(today - timedelta(days=1)).isoformat()},{(today + timedelta(days=9)).isoformat()},3.1\n"
        f"CSV-YOG-01,{wh_code},Yogurt,95,{(today - timedelta(days=2)).isoformat()},{(today + timedelta(days=18)).isoformat()},3.5\n"
    )
    return PlainTextResponse(
        content=sample,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=dairy_batches_template.csv"},
    )


@router.post("/batches/import-csv", status_code=status.HTTP_201_CREATED)
async def import_batches_csv(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(company_guard),
):
    """Bulk-import dairy batches from a CSV file, score each with Agent 2, and trigger adaptive re-allocation."""
    comp = _get_user_company(db, user)
    raw_bytes = await file.read()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except Exception:
        raise HTTPException(status_code=400, detail="CSV file must be UTF-8 encoded.")

    reader = csv.DictReader(io.StringIO(text))
    required = {"batch_code", "warehouse_code", "product_category", "quantity_cartons", "mfg_date", "expiry_date", "storage_temp_c"}
    if not reader.fieldnames or not required.issubset({f.strip() for f in reader.fieldnames}):
        raise HTTPException(
            status_code=400,
            detail=f"CSV must include columns: {', '.join(sorted(required))}",
        )

    wh_by_code = {w.code.upper(): w for w in db.query(Warehouse).filter(Warehouse.company_id == comp.id).all()}
    prod_by_cat = {p.category: p for p in db.query(Product).filter(Product.company_id == comp.id).all()}

    imported: List[Dict[str, Any]] = []
    errors: List[str] = []
    affected_batches: List[Batch] = []

    for row_num, row in enumerate(reader, start=2):
        try:
            bcode = (row.get("batch_code") or "").strip().upper()
            wcode = (row.get("warehouse_code") or "").strip().upper()
            cat = (row.get("product_category") or "").strip()
            qty = int(row.get("quantity_cartons") or 0)
            mfg = date.fromisoformat((row.get("mfg_date") or "").strip())
            exp = date.fromisoformat((row.get("expiry_date") or "").strip())
            temp = float(row.get("storage_temp_c") or 3.5)

            if not bcode:
                raise ValueError("Missing batch_code")
            if cat not in SUPPORTED_CATEGORIES:
                raise ValueError(f"Unsupported category '{cat}' (must be one of {SUPPORTED_CATEGORIES})")
            if wcode not in wh_by_code:
                raise ValueError(f"Warehouse '{wcode}' not found for your company")
            if exp <= mfg:
                raise ValueError("expiry_date must be after mfg_date")
            if db.query(Batch).filter(Batch.batch_code == bcode).first():
                raise ValueError(f"Duplicate batch_code '{bcode}'")

            prod = prod_by_cat.get(cat)
            if not prod:
                prod = Product(company_id=comp.id, category=cat, name=f"{comp.name} {cat}", unit_price=55.0, typical_shelf_days=14)
                db.add(prod)
                db.flush()
                prod_by_cat[cat] = prod

            batch = Batch(
                batch_code=bcode,
                company_id=comp.id,
                warehouse_id=wh_by_code[wcode].id,
                product_id=prod.id,
                quantity_cartons=qty,
                mfg_date=mfg,
                expiry_date=exp,
                storage_temp_c=temp,
                is_simulated_temp=True,
                status="Available" if qty > 0 else "Depleted",
            )
            db.add(batch)
            db.flush()
            pred = _score_batch(batch, cat)
            imported.append(_serialize_batch(batch))
            affected_batches.append(batch)

            if pred["risk_level"] == "High Risk":
                realtime_manager.emit_sync(
                    "batch.alert",
                    {
                        "batch_code": batch.batch_code,
                        "warehouse_code": wcode,
                        "product_category": cat,
                        "storage_temp_c": temp,
                        "risk_level": "High Risk",
                        "is_simulated_data": True,
                    },
                    rooms=[f"company:{comp.id}", "admin"],
                )
        except Exception as exc:
            errors.append(f"Row {row_num}: {exc}")

    db.commit()

    adaptive_updates: List[Dict[str, Any]] = []
    seen_cats = set()
    for b in affected_batches:
        if b.product.category not in seen_cats:
            seen_cats.add(b.product.category)
            adaptive_updates.extend(
                trigger_adaptive_reexecution_for_batch(
                    db, b, trigger_reason=f"CSV bulk import added {b.product.category} batches"
                )
            )

    return {
        "imported_count": len(imported),
        "error_count": len(errors),
        "imported_batches": imported,
        "errors": errors,
        "adaptive_updates": adaptive_updates,
        "is_simulated_data": True,
    }


@router.get("/batches")
def list_batches(db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    batches = (
        db.query(Batch)
        .filter(Batch.company_id == comp.id)
        .order_by(Batch.expiry_date.asc())
        .all()
    )
    return [_serialize_batch(b) for b in batches]


@router.post("/batches", status_code=status.HTTP_201_CREATED)
def create_batch(payload: BatchCreate, db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    code = payload.batch_code.strip().upper()
    if db.query(Batch).filter(Batch.batch_code == code).first():
        raise HTTPException(status_code=400, detail=f"Batch code '{code}' already exists.")
    wh = db.query(Warehouse).filter(Warehouse.id == payload.warehouse_id, Warehouse.company_id == comp.id).first()
    if not wh:
        raise HTTPException(status_code=404, detail="Warehouse not found for your company.")
    prod = db.query(Product).filter(Product.id == payload.product_id, Product.company_id == comp.id).first()
    if not prod:
        raise HTTPException(status_code=404, detail="Product not found for your company.")
    if payload.expiry_date <= payload.mfg_date:
        raise HTTPException(status_code=400, detail="Expiry date must be after manufacturing date.")

    batch = Batch(
        batch_code=code,
        company_id=comp.id,
        warehouse_id=wh.id,
        product_id=prod.id,
        quantity_cartons=payload.quantity_cartons,
        mfg_date=payload.mfg_date,
        expiry_date=payload.expiry_date,
        storage_temp_c=payload.storage_temp_c,
        is_simulated_temp=payload.is_simulated_temp,
        status="Available" if payload.quantity_cartons > 0 else "Depleted",
    )
    db.add(batch)
    db.flush()
    pred = _score_batch(batch, prod.category)
    db.commit()
    db.refresh(batch)

    if pred["risk_level"] == "High Risk":
        realtime_manager.emit_sync(
            "batch.alert",
            {
                "batch_code": batch.batch_code,
                "warehouse_code": wh.code,
                "product_category": prod.category,
                "storage_temp_c": batch.storage_temp_c,
                "risk_level": "High Risk",
                "is_simulated_data": True,
            },
            rooms=[f"company:{comp.id}", "admin"],
        )

    adaptive_updates = trigger_adaptive_reexecution_for_batch(
        db,
        batch,
        trigger_reason=f"New batch {batch.batch_code} added to {wh.code}",
    )
    return {"batch": _serialize_batch(batch), "adaptive_updates": adaptive_updates}


@router.put("/batches/{batch_id}")
def update_batch(
    batch_id: int,
    payload: BatchUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(company_guard),
):
    comp = _get_user_company(db, user)
    batch = db.query(Batch).filter(Batch.id == batch_id, Batch.company_id == comp.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found.")

    reasons: List[str] = []
    if payload.quantity_cartons is not None:
        batch.quantity_cartons = payload.quantity_cartons
        if batch.quantity_cartons == 0:
            batch.status = "Depleted"
        elif batch.status == "Depleted":
            batch.status = "Available"
        reasons.append(f"stock updated to {batch.quantity_cartons} cartons")
    if payload.storage_temp_c is not None:
        batch.storage_temp_c = payload.storage_temp_c
        reasons.append(f"temperature updated to {batch.storage_temp_c}°C (Simulated Data)")
    if payload.expiry_date is not None:
        batch.expiry_date = payload.expiry_date
        reasons.append(f"expiry updated to {batch.expiry_date.isoformat()}")
    if payload.status is not None:
        batch.status = payload.status
        reasons.append(f"status changed to {batch.status}")
    if payload.is_simulated_temp is not None:
        batch.is_simulated_temp = payload.is_simulated_temp

    pred = _score_batch(batch, batch.product.category)
    db.commit()
    db.refresh(batch)

    if pred["risk_level"] == "High Risk":
        realtime_manager.emit_sync(
            "batch.alert",
            {
                "batch_code": batch.batch_code,
                "warehouse_code": batch.warehouse.code,
                "product_category": batch.product.category,
                "storage_temp_c": batch.storage_temp_c,
                "risk_level": "High Risk",
                "is_simulated_data": True,
            },
            rooms=[f"company:{comp.id}", "admin"],
        )

    adaptive_updates = trigger_adaptive_reexecution_for_batch(
        db,
        batch,
        trigger_reason=f"Batch {batch.batch_code} updated: {', '.join(reasons) or 'manual edit'}",
    )
    return {"batch": _serialize_batch(batch), "adaptive_updates": adaptive_updates}


@router.patch("/batches/{batch_id}/simulate-temp")
def simulate_batch_temperature(
    batch_id: int,
    payload: SimulateTempRequest,
    db: Session = Depends(get_db),
    user: User = Depends(company_guard),
):
    """Simulate a cold-chain temperature excursion or stock change, emit alerts, and auto-re-run LangGraph."""
    comp = _get_user_company(db, user)
    batch = db.query(Batch).filter(Batch.id == batch_id, Batch.company_id == comp.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found.")

    old_temp = batch.storage_temp_c
    old_qty = batch.quantity_cartons
    old_risk = batch.last_risk_level

    batch.storage_temp_c = payload.storage_temp_c
    batch.is_simulated_temp = True
    if payload.quantity_cartons is not None:
        batch.quantity_cartons = payload.quantity_cartons
        batch.status = "Available" if payload.quantity_cartons > 0 else "Depleted"

    spoilage_pred = _score_batch(batch, batch.product.category)
    db.commit()
    db.refresh(batch)

    if spoilage_pred["risk_level"] == "High Risk":
        realtime_manager.emit_sync(
            "batch.alert",
            {
                "batch_code": batch.batch_code,
                "warehouse_code": batch.warehouse.code,
                "product_category": batch.product.category,
                "storage_temp_c": batch.storage_temp_c,
                "risk_level": "High Risk",
                "previous_risk": old_risk,
                "is_simulated_data": True,
            },
            rooms=[f"company:{comp.id}", "admin"],
        )

    trigger_msg = (
        f"Simulated temp update on {batch.batch_code} ({batch.warehouse.code}): "
        f"{old_temp}°C -> {batch.storage_temp_c}°C"
    )
    if payload.quantity_cartons is not None and payload.quantity_cartons != old_qty:
        trigger_msg += f", stock {old_qty} -> {batch.quantity_cartons} cartons"

    adaptive_updates = trigger_adaptive_reexecution_for_batch(
        db,
        batch,
        trigger_reason=trigger_msg,
        routing_algorithm=payload.routing_algorithm,
    )
    return {
        "is_simulated_data": True,
        "batch": _serialize_batch(batch),
        "risk_change": {"before": old_risk, "after": spoilage_pred["risk_level"]},
        "spoilage_prediction": spoilage_pred,
        "adaptive_updates": adaptive_updates,
    }


@router.delete("/batches/{batch_id}")
def delete_batch(batch_id: int, db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    batch = db.query(Batch).filter(Batch.id == batch_id, Batch.company_id == comp.id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found.")
    db.delete(batch)
    db.commit()
    return {"deleted": True, "batch_id": batch_id}


# ---------- Company Orders ----------
@router.get("/orders")
def list_company_orders(db: Session = Depends(get_db), user: User = Depends(company_guard)):
    comp = _get_user_company(db, user)
    orders = (
        db.query(Order)
        .filter(Order.company_id == comp.id)
        .order_by(Order.created_at.desc())
        .all()
    )
    return [_serialize_company_order(o) for o in orders]


@router.patch("/orders/{order_id}/status")
def update_order_status(
    order_id: int,
    payload: OrderStatusUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(company_guard),
):
    comp = _get_user_company(db, user)
    order = db.query(Order).filter(Order.id == order_id, Order.company_id == comp.id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")
    old_status = order.order_status
    old_payment = order.payment_status
    if payload.order_status is not None:
        order.order_status = payload.order_status
    if payload.payment_status is not None:
        order.payment_status = payload.payment_status

    # Automatic idempotent cold-chain stock deduction upon Dispatch / Delivery
    deducted_batches: List[Batch] = []
    if order.order_status in ("Dispatched", "Delivered") and not order.stock_deducted:
        alloc = json.loads(order.allocation_plan_json) if order.allocation_plan_json else {}
        split_plan = alloc.get("split_plan") or []
        if split_plan:
            for leg in split_plan:
                bid = leg.get("batch_id")
                take = int(leg.get("quantity_cartons") or 0)
                if bid and take > 0:
                    b = db.query(Batch).filter(Batch.id == bid).first()
                    if b:
                        b.quantity_cartons = max(0, b.quantity_cartons - take)
                        if b.quantity_cartons == 0:
                            b.status = "Depleted"
                        deducted_batches.append(b)
        elif order.allocated_batch_id:
            b = db.query(Batch).filter(Batch.id == order.allocated_batch_id).first()
            if b:
                b.quantity_cartons = max(0, b.quantity_cartons - order.quantity_cartons)
                if b.quantity_cartons == 0:
                    b.status = "Depleted"
                deducted_batches.append(b)
        if deducted_batches:
            order.stock_deducted = True

    db.commit()
    db.refresh(order)

    # Re-evaluate other active orders if dispatch reduced batch inventory
    for b in deducted_batches:
        trigger_adaptive_reexecution_for_batch(
            db,
            b,
            trigger_reason=f"Inventory deducted on dispatch of {order.order_code} ({b.batch_code} now {b.quantity_cartons} cartons)",
        )

    realtime_manager.emit_sync(
        "order.status_changed",
        {
            "order_id": order.id,
            "order_code": order.order_code,
            "order_status": order.order_status,
            "previous_order_status": old_status,
            "payment_status": order.payment_status,
            "previous_payment_status": old_payment,
            "stock_deducted": bool(order.stock_deducted),
        },
        rooms=[f"company:{order.company_id}", f"retailer:{order.retailer_id}", "admin"],
    )
    return _serialize_company_order(order)
