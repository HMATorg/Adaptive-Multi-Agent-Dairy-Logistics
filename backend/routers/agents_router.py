"""Multi-Agent & ML standalone endpoints (Demand, Spoilage, Track A Lab, LangGraph, Experiment)."""
import json
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.database import get_db
from backend.models import Batch, Order, Product, User
from backend.schemas import (
    DemandForecastRequest,
    RerunWorkflowRequest,
    SpoilageLabRequest,
    SpoilageScanRequest,
)
from backend.seed import seed_database
from backend.services.ml_service import get_ml_service
from backend.services.workflow_service import run_integrated_experiment, run_order_workflow

router = APIRouter(prefix="/api/agents", tags=["Multi-Agent & ML Engine"])


@router.post("/demand-forecast")
def demand_forecast(payload: DemandForecastRequest, user: User = Depends(get_current_user)):
    """Agent 1: Standalone Demand Prediction across any of the 5 dairy categories."""
    ml = get_ml_service()
    return ml.predict_demand_horizon(
        product_category=payload.product_category,
        start_date=payload.start_date,
        horizon_days=payload.horizon_days,
    )


@router.post("/spoilage-scan")
def spoilage_scan(
    payload: SpoilageScanRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Agent 2: Re-evaluate operational cold-chain spoilage risk for company batches."""
    ml = get_ml_service()
    company_id = payload.company_id or user.company_id
    query = db.query(Batch).join(Product, Batch.product_id == Product.id)
    if company_id:
        query = query.filter(Batch.company_id == company_id)
    if payload.product_category:
        query = query.filter(Product.category == payload.product_category)

    today = date.today()
    results = []
    for b in query.all():
        storage_days = max(0, (today - b.mfg_date).days)
        days_left = (b.expiry_date - today).days
        shelf_life = max(1, (b.expiry_date - b.mfg_date).days)
        pred = ml.predict_spoilage_operational(
            product_category=b.product.category,
            storage_temp_c=float(b.storage_temp_c),
            storage_duration_days=storage_days,
            days_until_expiry=days_left,
            shelf_life_days=shelf_life,
            is_simulated_temp=bool(b.is_simulated_temp),
        )
        b.last_risk_level = pred["risk_level"]
        b.last_risk_probs_json = json.dumps(pred["probabilities"])
        results.append(
            {
                "batch_id": b.id,
                "batch_code": b.batch_code,
                "warehouse_code": b.warehouse.code,
                "product_category": b.product.category,
                "storage_temp_c": b.storage_temp_c,
                "days_until_expiry": days_left,
                "risk_level": pred["risk_level"],
                "probabilities": pred["probabilities"],
                "is_simulated_data": True,
            }
        )
    db.commit()
    return {"scanned_count": len(results), "is_simulated_data": True, "results": results}


@router.post("/spoilage-lab-predict")
def spoilage_lab_predict(payload: SpoilageLabRequest, user: User = Depends(get_current_user)):
    """Track A: Authentic Kaggle Milk Quality physicochemical lab benchmark classifier."""
    ml = get_ml_service()
    return ml.predict_spoilage_lab(
        pH=payload.pH,
        Temperature=payload.Temperature,
        Taste=payload.Taste,
        Odor=payload.Odor,
        Fat=payload.Fat,
        Turbidity=payload.Turbidity,
        Color=payload.Color,
    )


@router.post("/orders/{order_id}/rerun")
def rerun_order_workflow(
    order_id: int,
    payload: RerunWorkflowRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Re-run the LangGraph 4-Agent Coordinator for an order (e.g., switching Dijkstra vs A*)."""
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")
    if user.role == "company" and order.company_id != user.company_id:
        raise HTTPException(status_code=403, detail="Access denied to another company's order.")
    if user.role == "retailer" and order.retailer_id != user.id:
        raise HTTPException(status_code=403, detail="Access denied to another retailer's order.")

    return run_order_workflow(
        db,
        order,
        routing_algorithm=payload.routing_algorithm,
        trigger_reason=f"{payload.trigger_reason} ({payload.routing_algorithm.upper()})",
    )


@router.post("/integrated-experiment")
def integrated_experiment(
    routing_algorithm: str = "dijkstra",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Execute Proposal Section 4.11 Integrated Adaptive Experiment (non-destructive)."""
    return run_integrated_experiment(db, routing_algorithm=routing_algorithm)


@router.post("/reset-demo")
def reset_demo_data(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Reset the database to the clean Proposal Section 3.5 seeded state."""
    if user.role not in ("company", "admin"):
        raise HTTPException(status_code=403, detail="Only company managers or admins can reset demo data.")
    seed_database(db, force_reset=True)
    return {"reset": True, "message": "Demo database restored to clean Proposal Section 3.5 seed state."}
