"""Authentication & user registration router with custom GPS onboarding."""
import re
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.auth import create_access_token, get_current_user, hash_password, verify_password
from backend.database import get_db
from backend.models import Company, Product, RoadNode, User, Warehouse
from backend.schemas import LoginRequest, ProfileUpdateRequest, RegisterRequest, TokenResponse, UserResponse
from backend.services.routing_service import (
    ensure_supermarket_connected_to_graph,
    ensure_warehouse_connected_to_graph,
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


def _serialize_user(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        is_active=user.is_active,
        company_id=user.company_id,
        company_name=user.company.name if user.company else None,
        retailer_name=user.retailer_name,
        graph_node=user.graph_node,
        lat=user.lat,
        lon=user.lon,
    )


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Email is already registered.")

    company_id = None
    if payload.role == "company":
        comp_name = (payload.company_name or f"{payload.full_name} Dairy").strip()
        slug = re.sub(r"[^A-Z0-9]+", "", comp_name.upper())[:8] or "DAIRY"
        code = f"COMP-{slug}-{db.query(Company).count() + 1}"
        comp = Company(
            code=code,
            name=comp_name,
            description=f"{comp_name} cold-chain dairy supplier.",
            city=payload.company_city or "Rahim Yar Khan",
        )
        db.add(comp)
        db.flush()
        company_id = comp.id

        # Create initial default warehouse at custom GPS if provided
        wh_lat = payload.lat if payload.lat is not None else 28.4250
        wh_lon = payload.lon if payload.lon is not None else 70.3100
        wh_code = f"WH-{slug[:4]}-{comp.id}"
        node_id = f"WH_{slug[:4]}_{comp.id}"
        ensure_warehouse_connected_to_graph(db, node_id, f"{comp_name} Main Hub", wh_lat, wh_lon)
        db.add(
            Warehouse(
                code=wh_code,
                company_id=comp.id,
                name=f"{comp_name} Main Cold Hub",
                lat=wh_lat,
                lon=wh_lon,
                graph_node=node_id,
            )
        )
        # Seed default 5 dairy product catalog entries for quick real-world onboarding
        default_products = [
            ("Milk", f"{comp_name} Fresh Milk (1L)", 75.0, 10),
            ("Yogurt", f"{comp_name} Fresh Yogurt (500g)", 35.0, 21),
            ("Butter", f"{comp_name} Dairy Butter (250g)", 65.0, 60),
            ("Ice Cream", f"{comp_name} Vanilla Ice Cream (1L)", 55.0, 90),
            ("Cheese", f"{comp_name} Cheddar Cheese (400g)", 60.0, 45),
        ]
        for cat, pname, price, shelf in default_products:
            db.add(Product(company_id=comp.id, category=cat, name=pname, unit_price=price, typical_shelf_days=shelf))

    dest_node = payload.delivery_node or "SUPERMARKET_1"
    lat = payload.lat
    lon = payload.lon
    if payload.role == "retailer" and lat is not None and lon is not None:
        r_slug = re.sub(r"[^A-Z0-9]+", "", (payload.retailer_name or payload.full_name).upper())[:8] or "STORE"
        dest_node = f"STORE_{r_slug}_{db.query(User).count() + 1}"
        ensure_supermarket_connected_to_graph(
            db,
            dest_node,
            (payload.retailer_name or payload.full_name).strip(),
            lat,
            lon,
        )
    else:
        rn = db.query(RoadNode).filter(RoadNode.node_id == dest_node).first()
        lat = rn.lat if rn else 28.4450
        lon = rn.lon if rn else 70.3420

    user = User(
        email=email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=True,
        company_id=company_id,
        retailer_name=(payload.retailer_name or payload.full_name).strip() if payload.role == "retailer" else None,
        graph_node=dest_node if payload.role == "retailer" else None,
        lat=lat if payload.role == "retailer" else None,
        lon=lon if payload.role == "retailer" else None,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token(user)
    return TokenResponse(access_token=token, user=_serialize_user(user))


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="This account has been deactivated by an administrator.")
    token = create_access_token(user)
    return TokenResponse(access_token=token, user=_serialize_user(user))


@router.get("/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)):
    return _serialize_user(current_user)


@router.patch("/me", response_model=UserResponse)
def update_me(
    payload: ProfileUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if payload.full_name is not None:
        current_user.full_name = payload.full_name.strip()
    if payload.retailer_name is not None and current_user.role == "retailer":
        current_user.retailer_name = payload.retailer_name.strip()
    if payload.new_password:
        if not payload.current_password or not verify_password(payload.current_password, current_user.password_hash):
            raise HTTPException(status_code=400, detail="Current password is incorrect.")
        current_user.password_hash = hash_password(payload.new_password)
    db.commit()
    db.refresh(current_user)
    return _serialize_user(current_user)


@router.get("/demo-accounts")
def get_demo_accounts():
    return {
        "accounts": [
            {
                "role": "company",
                "label": "Dairy Company Manager (ABC Dairy)",
                "email": "manager@abcdairy.com",
                "password": "Dairy123!",
                "redirect": "/company.html",
            },
            {
                "role": "retailer",
                "label": "Supermarket Retailer (FreshMart)",
                "email": "buyer@freshmart.com",
                "password": "Retail123!",
                "redirect": "/retailer.html",
            },
            {
                "role": "admin",
                "label": "System Administrator & ML Reports",
                "email": "admin@coldchain.local",
                "password": "Admin123!",
                "redirect": "/admin.html",
            },
        ]
    }
