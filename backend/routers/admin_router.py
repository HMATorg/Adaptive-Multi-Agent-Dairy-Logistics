"""System Administrator, Audit Logs & ML Model Evaluation router."""
import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.auth import require_roles
from backend.database import get_db
from backend.models import User, WorkflowRun
from backend.services.ml_service import get_ml_service

router = APIRouter(prefix="/api/admin", tags=["Admin & ML Model Reports"])
admin_guard = require_roles(["admin"])


@router.get("/users")
def list_users(db: Session = Depends(get_db), user: User = Depends(admin_guard)):
    users = db.query(User).order_by(User.id.asc()).all()
    return [
        {
            "id": u.id,
            "email": u.email,
            "full_name": u.full_name,
            "role": u.role,
            "is_active": u.is_active,
            "company_name": u.company.name if u.company else None,
            "retailer_name": u.retailer_name,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in users
    ]


@router.patch("/users/{user_id}/toggle")
def toggle_user_active(user_id: int, db: Session = Depends(get_db), current_admin: User = Depends(admin_guard)):
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    if target.id == current_admin.id:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own administrator account.")
    target.is_active = not target.is_active
    db.commit()
    db.refresh(target)
    return {
        "id": target.id,
        "email": target.email,
        "is_active": target.is_active,
    }


@router.get("/model-reports")
def get_model_reports():
    """Return training_summary_report.json, metadata, and URLs to /reports/*.png."""
    ml = get_ml_service()
    return ml.get_model_reports()


@router.get("/audit-logs")
def get_workflow_audit_logs(limit: int = 40, db: Session = Depends(get_db), user: User = Depends(admin_guard)):
    """Return recent LangGraph workflow executions for system observability."""
    runs = db.query(WorkflowRun).order_by(WorkflowRun.created_at.desc()).limit(min(limit, 100)).all()
    return [
        {
            "id": r.id,
            "order_id": r.order_id,
            "order_code": r.order.order_code if r.order else None,
            "trigger_reason": r.trigger_reason,
            "routing_algorithm": r.routing_algorithm,
            "summary": json.loads(r.summary_json) if r.summary_json else {},
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in runs
    ]
