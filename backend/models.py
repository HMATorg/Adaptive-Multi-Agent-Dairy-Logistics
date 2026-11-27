"""SQLAlchemy ORM models for the Dairy Cold Chain Logistics platform."""
from datetime import date, datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from backend.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Company(Base):
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(40), unique=True, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, default="")
    city = Column(String(80), default="Rahim Yar Khan")
    created_at = Column(DateTime(timezone=True), default=utcnow)

    warehouses = relationship("Warehouse", back_populates="company", cascade="all, delete-orphan")
    products = relationship("Product", back_populates="company", cascade="all, delete-orphan")
    batches = relationship("Batch", back_populates="company", cascade="all, delete-orphan")
    users = relationship("User", back_populates="company")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(160), unique=True, nullable=False, index=True)
    full_name = Column(String(120), nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(30), nullable=False, index=True)  # company, retailer, admin
    is_active = Column(Boolean, default=True, nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    retailer_name = Column(String(120), nullable=True)
    lat = Column(Float, nullable=True)
    lon = Column(Float, nullable=True)
    graph_node = Column(String(60), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    company = relationship("Company", back_populates="users")
    orders = relationship("Order", back_populates="retailer", foreign_keys="Order.retailer_id")


class Warehouse(Base):
    __tablename__ = "warehouses"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(40), unique=True, nullable=False, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)
    graph_node = Column(String(60), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    company = relationship("Company", back_populates="warehouses")
    batches = relationship("Batch", back_populates="warehouse", cascade="all, delete-orphan")


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    category = Column(String(40), nullable=False, index=True)  # Milk, Yogurt, Butter, Ice Cream, Cheese
    name = Column(String(120), nullable=False)
    unit_price = Column(Float, nullable=False)
    typical_shelf_days = Column(Integer, nullable=False, default=14)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    company = relationship("Company", back_populates="products")
    batches = relationship("Batch", back_populates="product", cascade="all, delete-orphan")


class Batch(Base):
    __tablename__ = "batches"

    id = Column(Integer, primary_key=True, index=True)
    batch_code = Column(String(60), unique=True, nullable=False, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    warehouse_id = Column(Integer, ForeignKey("warehouses.id"), nullable=False, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False, index=True)
    quantity_cartons = Column(Integer, nullable=False, default=0)
    mfg_date = Column(Date, nullable=False, default=date.today)
    expiry_date = Column(Date, nullable=False)
    storage_temp_c = Column(Float, nullable=False, default=3.5)
    is_simulated_temp = Column(Boolean, nullable=False, default=True)
    last_risk_level = Column(String(30), nullable=True)
    last_risk_probs_json = Column(Text, nullable=True)
    status = Column(String(30), nullable=False, default="Available")  # Available, Depleted, Expired, Quarantined
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    company = relationship("Company", back_populates="batches")
    warehouse = relationship("Warehouse", back_populates="batches")
    product = relationship("Product", back_populates="batches")


class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    order_code = Column(String(60), unique=True, nullable=False, index=True)
    retailer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    product_category = Column(String(40), nullable=False)
    quantity_cartons = Column(Integer, nullable=False)
    order_date = Column(Date, nullable=False, default=date.today)
    delivery_node = Column(String(60), nullable=False, default="SUPERMARKET_1")
    delivery_lat = Column(Float, nullable=False, default=28.445)
    delivery_lon = Column(Float, nullable=False, default=70.342)
    order_status = Column(String(30), nullable=False, default="Pending")
    payment_status = Column(String(30), nullable=False, default="Pending")
    unit_price_snapshot = Column(Float, nullable=True)
    total_amount = Column(Float, nullable=True)
    stock_deducted = Column(Boolean, nullable=False, default=False)
    allocated_warehouse_id = Column(Integer, ForeignKey("warehouses.id"), nullable=True)
    allocated_batch_id = Column(Integer, ForeignKey("batches.id"), nullable=True)
    allocation_reason = Column(Text, nullable=True)
    allocation_plan_json = Column(Text, nullable=True)
    demand_prediction_json = Column(Text, nullable=True)
    route_json = Column(Text, nullable=True)
    workflow_trace_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    retailer = relationship("User", back_populates="orders", foreign_keys=[retailer_id])
    company = relationship("Company")
    allocated_warehouse = relationship("Warehouse", foreign_keys=[allocated_warehouse_id])
    allocated_batch = relationship("Batch", foreign_keys=[allocated_batch_id])
    workflow_runs = relationship("WorkflowRun", back_populates="order", cascade="all, delete-orphan")


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=True, index=True)
    trigger_reason = Column(String(160), nullable=False)
    routing_algorithm = Column(String(20), nullable=False, default="dijkstra")
    summary_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    order = relationship("Order", back_populates="workflow_runs")


class RoadNode(Base):
    __tablename__ = "road_nodes"

    id = Column(Integer, primary_key=True, index=True)
    node_id = Column(String(60), unique=True, nullable=False, index=True)
    label = Column(String(120), nullable=False)
    node_type = Column(String(30), nullable=False)  # warehouse, junction, supermarket
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)


class RoadEdge(Base):
    __tablename__ = "road_edges"

    id = Column(Integer, primary_key=True, index=True)
    source_node = Column(String(60), nullable=False, index=True)
    target_node = Column(String(60), nullable=False, index=True)
    distance_km = Column(Float, nullable=False)
