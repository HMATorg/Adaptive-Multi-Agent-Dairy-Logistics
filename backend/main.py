"""FastAPI application entrypoint with WebSocket /ws/live, Security Headers, Rate Limiter & /health."""
import asyncio
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Deque, Dict

import jwt
from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from backend.config import (
    ALLOWED_ORIGINS,
    ENV,
    FRONTEND_DIR,
    JWT_ALGORITHM,
    JWT_SECRET,
    REPORTS_DIR,
    SEED_INITIAL_WORKSPACE,
)
from backend.database import Base, SessionLocal, engine, ensure_schema_migrations
from backend.models import User
from backend.routers import (
    admin_router,
    agents_router,
    auth_router,
    company_router,
    impact_router,
    retailer_router,
)
from backend.seed import seed_database
from backend.services.ml_service import get_ml_service
from backend.services.realtime_service import realtime_manager

# Lightweight in-memory sliding-window rate limiter (disabled under pytest)
_rate_buckets: Dict[str, Deque[float]] = defaultdict(deque)
RATE_LIMIT_MAX_REQUESTS = 90
RATE_LIMIT_WINDOW_SEC = 60.0


@asynccontextmanager
async def lifespan(app: FastAPI):
    realtime_manager.set_loop(asyncio.get_running_loop())
    Base.metadata.create_all(bind=engine)
    ensure_schema_migrations()
    get_ml_service()
    if SEED_INITIAL_WORKSPACE:
        db = SessionLocal()
        try:
            seed_database(db)
        finally:
            db.close()
    yield


app = FastAPI(
    title="Adaptive Multi-Agent Dairy Logistics Management System",
    description=(
        "Production-ready AI/ML Decision Support System for Dairy Cold Chain Operations. "
        "Coordinates 4 specialized agents (Demand Prediction, Spoilage Risk, "
        "FEFO Order Allocation, Route Optimization) via LangGraph Workflow Coordinator "
        "with real-time WebSocket synchronization."
    ),
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_and_rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    # Rate limit /api/auth/* and /api/agents/* outside pytest
    if not os.getenv("PYTEST_CURRENT_TEST") and ENV != "test":
        if path.startswith("/api/auth/") or path.startswith("/api/agents/"):
            client_ip = request.client.host if request.client else "unknown"
            key = f"{client_ip}:{path.split('/')[2]}"
            now = time.monotonic()
            bucket = _rate_buckets[key]
            while bucket and now - bucket[0] > RATE_LIMIT_WINDOW_SEC:
                bucket.popleft()
            if len(bucket) >= RATE_LIMIT_MAX_REQUESTS:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Please wait a moment and try again."},
                )
            bucket.append(now)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


# Register API routers
app.include_router(auth_router.router)
app.include_router(company_router.router)
app.include_router(retailer_router.router)
app.include_router(agents_router.router)
app.include_router(admin_router.router)
app.include_router(impact_router.router)

# Serve ML evaluation report charts directly from dairy_logistics_artifacts/reports
if REPORTS_DIR.exists():
    app.mount("/reports", StaticFiles(directory=str(REPORTS_DIR)), name="reports")

# Serve frontend CSS/JS assets
if (FRONTEND_DIR / "css").exists():
    app.mount("/css", StaticFiles(directory=str(FRONTEND_DIR / "css")), name="css")
if (FRONTEND_DIR / "js").exists():
    app.mount("/js", StaticFiles(directory=str(FRONTEND_DIR / "js")), name="js")


@app.websocket("/ws/live")
async def websocket_live(websocket: WebSocket, token: str = Query(default="")):
    """Authenticated real-time WebSocket endpoint with room subscriptions and ping/pong heartbeat."""
    if not token:
        await websocket.close(code=4401)
        return
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload["sub"])
    except Exception:
        await websocket.close(code=4401)
        return

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id, User.is_active == True).first()  # noqa: E712
        if not user:
            await websocket.close(code=4403)
            return
        rooms = ["global"]
        if user.role == "company" and user.company_id:
            rooms.append(f"company:{user.company_id}")
        elif user.role == "retailer":
            rooms.append(f"retailer:{user.id}")
        elif user.role == "admin":
            rooms.append("admin")
    finally:
        db.close()

    await realtime_manager.connect(websocket, rooms)
    try:
        await websocket.send_json({"event": "connected", "data": {"rooms": rooms}})
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"event": "pong", "data": {"status": "ok"}})
    except WebSocketDisconnect:
        realtime_manager.disconnect(websocket)
    except Exception:
        realtime_manager.disconnect(websocket)


@app.get("/health", tags=["System"])
@app.get("/api/health", tags=["System"])
def health_check():
    """Production health check verifying DB connectivity, all 3 ML artifacts, and WebSocket status."""
    db_ok = False
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
            db_ok = True
        finally:
            db.close()
    except Exception:
        db_ok = False

    ml = get_ml_service()
    artifacts_loaded = {
        "demand_model": ml.artifacts.demand_model is not None,
        "spoilage_operational_model": ml.artifacts.spoilage_ops_model is not None,
        "spoilage_lab_model": ml.artifacts.spoilage_lab_model is not None,
    }
    all_ok = db_ok and all(artifacts_loaded.values())
    return {
        "status": "ok" if all_ok else "degraded",
        "environment": ENV,
        "database_connected": db_ok,
        "ml_artifacts_loaded": artifacts_loaded,
        "active_websocket_connections": realtime_manager.active_connections_count,
        "coordinator": "LangGraph StateGraph (Workflow Coordinator)",
        "agents": [
            "Demand Prediction Agent",
            "Spoilage Risk Prediction Agent",
            "Order Allocation Agent (FEFO)",
            "Route Optimization Agent (Dijkstra / A* + OSM)",
        ],
    }


@app.get("/", include_in_schema=False)
def serve_index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/index.html", include_in_schema=False)
def serve_index_html():
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/company.html", include_in_schema=False)
def serve_company():
    return FileResponse(str(FRONTEND_DIR / "company.html"))


@app.get("/retailer.html", include_in_schema=False)
def serve_retailer():
    return FileResponse(str(FRONTEND_DIR / "retailer.html"))


@app.get("/admin.html", include_in_schema=False)
def serve_admin():
    return FileResponse(str(FRONTEND_DIR / "admin.html"))
