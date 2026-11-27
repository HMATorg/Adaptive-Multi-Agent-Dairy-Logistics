"""Live Cold-Chain Impact Analytics & Recent Real-Time Events router."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.database import get_db
from backend.models import User
from backend.services.impact_service import compute_impact_summary
from backend.services.realtime_service import realtime_manager

router = APIRouter(prefix="/api/impact", tags=["Impact & Real-Time Activity"])


@router.get("/summary")
def get_impact_summary(db: Session = Depends(get_db)):
    """Public live operational impact KPIs (cartons protected, waste reduction, cost saved, FEFO rate)."""
    return compute_impact_summary(db)


@router.get("/recent-events")
def get_recent_events(user: User = Depends(get_current_user)):
    """Return recent WebSocket events for the live activity drawer."""
    events = realtime_manager.get_recent_events(limit=25)
    # Strip internal warehouse codes if requested by retailer
    if user.role == "retailer":
        sanitized = []
        for ev in events:
            data = dict(ev.get("data") or {})
            data.pop("allocated_warehouse_code", None)
            data.pop("allocated_batch_code", None)
            sanitized.append({"event": ev["event"], "timestamp": ev["timestamp"], "data": data})
        return {"events": sanitized}
    return {"events": events}
