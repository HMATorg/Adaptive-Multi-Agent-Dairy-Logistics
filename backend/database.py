"""SQLAlchemy database engine, session management, and idempotent column migrations."""
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from backend.config import DATABASE_URL

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


class Base(DeclarativeBase):
    pass


def ensure_schema_migrations() -> None:
    """Safely add newly introduced columns on existing SQLite or PostgreSQL databases."""
    inspector = inspect(engine)
    if "orders" not in inspector.get_table_names():
        return
    existing_cols = {c["name"] for c in inspector.get_columns("orders")}
    alter_stmts = []
    if "unit_price_snapshot" not in existing_cols:
        alter_stmts.append("ALTER TABLE orders ADD COLUMN unit_price_snapshot FLOAT")
    if "total_amount" not in existing_cols:
        alter_stmts.append("ALTER TABLE orders ADD COLUMN total_amount FLOAT")
    if "stock_deducted" not in existing_cols:
        alter_stmts.append("ALTER TABLE orders ADD COLUMN stock_deducted BOOLEAN DEFAULT 0 NOT NULL")
    if alter_stmts:
        with engine.begin() as conn:
            for stmt in alter_stmts:
                conn.execute(text(stmt))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
