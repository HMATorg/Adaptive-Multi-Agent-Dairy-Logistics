"""Pydantic v2 request and response schemas."""
from datetime import date
from typing import Literal, Optional
from pydantic import BaseModel, Field

DairyCategory = Literal["Milk", "Yogurt", "Butter", "Ice Cream", "Cheese"]
OrderStatusType = Literal["Pending", "Allocated", "Dispatched", "Delivered", "Needs Review", "Cancelled"]
PaymentStatusType = Literal["Pending", "Paid", "Unpaid"]
RoutingAlgoType = Literal["dijkstra", "astar"]


# ---------- Auth ----------
class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=4, max_length=160)
    full_name: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=6, max_length=128)
    role: Literal["company", "retailer", "admin"]
    company_name: Optional[str] = None
    company_city: Optional[str] = "Rahim Yar Khan"
    retailer_name: Optional[str] = None
    delivery_node: Optional[str] = "SUPERMARKET_1"
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lon: Optional[float] = Field(None, ge=-180, le=180)


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(None, min_length=2, max_length=120)
    retailer_name: Optional[str] = Field(None, min_length=2, max_length=120)
    current_password: Optional[str] = None
    new_password: Optional[str] = Field(None, min_length=6, max_length=128)


class UserResponse(BaseModel):
    id: int
    email: str
    full_name: str
    role: str
    is_active: bool
    company_id: Optional[int] = None
    company_name: Optional[str] = None
    retailer_name: Optional[str] = None
    graph_node: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


# ---------- Company / Warehouse / Product / Batch ----------
class CompanyProfileUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    description: Optional[str] = None
    city: Optional[str] = None


class WarehouseCreate(BaseModel):
    code: str = Field(..., min_length=2, max_length=40)
    name: str = Field(..., min_length=2, max_length=120)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    graph_node: Optional[str] = None


class WarehouseUpdate(BaseModel):
    name: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


class ProductCreate(BaseModel):
    category: DairyCategory
    name: str = Field(..., min_length=2, max_length=120)
    unit_price: float = Field(..., gt=0)
    typical_shelf_days: int = Field(14, ge=1, le=365)


class ProductUpdate(BaseModel):
    name: Optional[str] = None
    unit_price: Optional[float] = Field(None, gt=0)
    typical_shelf_days: Optional[int] = Field(None, ge=1, le=365)


class BatchCreate(BaseModel):
    batch_code: str = Field(..., min_length=2, max_length=60)
    warehouse_id: int
    product_id: int
    quantity_cartons: int = Field(..., ge=0)
    mfg_date: date
    expiry_date: date
    storage_temp_c: float = Field(3.5, ge=-35.0, le=45.0)
    is_simulated_temp: bool = True


class BatchUpdate(BaseModel):
    quantity_cartons: Optional[int] = Field(None, ge=0)
    storage_temp_c: Optional[float] = Field(None, ge=-35.0, le=45.0)
    expiry_date: Optional[date] = None
    status: Optional[Literal["Available", "Depleted", "Expired", "Quarantined"]] = None
    is_simulated_temp: Optional[bool] = None


class SimulateTempRequest(BaseModel):
    storage_temp_c: float = Field(..., ge=-35.0, le=45.0)
    quantity_cartons: Optional[int] = Field(None, ge=0)
    routing_algorithm: RoutingAlgoType = "dijkstra"


# ---------- Orders & Custom Destinations ----------
class CustomDestinationRequest(BaseModel):
    label: str = Field(..., min_length=2, max_length=120)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)


class OrderCreateRequest(BaseModel):
    company_id: int
    product_category: DairyCategory
    quantity_cartons: int = Field(..., ge=1, le=10000)
    delivery_node: Optional[str] = "SUPERMARKET_1"
    delivery_lat: Optional[float] = Field(None, ge=-90, le=90)
    delivery_lon: Optional[float] = Field(None, ge=-180, le=180)
    routing_algorithm: RoutingAlgoType = "dijkstra"


class OrderModifyRequest(BaseModel):
    quantity_cartons: Optional[int] = Field(None, ge=1, le=10000)
    delivery_node: Optional[str] = None
    routing_algorithm: RoutingAlgoType = "dijkstra"


class OrderStatusUpdateRequest(BaseModel):
    order_status: Optional[OrderStatusType] = None
    payment_status: Optional[PaymentStatusType] = None


# ---------- Agents ----------
class DemandForecastRequest(BaseModel):
    product_category: DairyCategory
    start_date: Optional[date] = None
    horizon_days: int = Field(7, ge=1, le=30)


class SpoilageScanRequest(BaseModel):
    company_id: Optional[int] = None
    product_category: Optional[DairyCategory] = None


class SpoilageLabRequest(BaseModel):
    pH: float = Field(6.6, ge=3.0, le=9.5)
    Temperature: float = Field(36.0, ge=0.0, le=100.0)
    Taste: int = Field(1, ge=0, le=1)
    Odor: int = Field(0, ge=0, le=1)
    Fat: int = Field(1, ge=0, le=1)
    Turbidity: int = Field(0, ge=0, le=1)
    Color: int = Field(255, ge=240, le=255)


class RerunWorkflowRequest(BaseModel):
    routing_algorithm: RoutingAlgoType = "dijkstra"
    trigger_reason: str = "Manual workflow re-execution"
