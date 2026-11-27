"""Application configuration, environment loading, and production constants."""
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

ARTIFACTS_DIR = BASE_DIR / "dairy_logistics_artifacts"
REPORTS_DIR = ARTIFACTS_DIR / "reports"
FRONTEND_DIR = BASE_DIR / "frontend"

ENV = os.getenv("ENV", "development").strip().lower()

_raw_db_url = os.getenv("DATABASE_URL", f"sqlite:///{(BASE_DIR / 'dairy_logistics.db').as_posix()}")
# Normalize Heroku/Railway postgres:// URLs for SQLAlchemy 2.x
if _raw_db_url.startswith("postgres://"):
    _raw_db_url = _raw_db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif _raw_db_url.startswith("postgresql://") and "+psycopg" not in _raw_db_url:
    _raw_db_url = _raw_db_url.replace("postgresql://", "postgresql+psycopg://", 1)
DATABASE_URL = _raw_db_url

SECRET_KEY = os.getenv("SECRET_KEY") or os.getenv("JWT_SECRET") or "fyp-adaptive-dairy-cold-chain-secret-2026"
JWT_SECRET = SECRET_KEY
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "24"))

ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000").split(",")
    if o.strip()
]

SUPPORTED_CATEGORIES = ["Milk", "Yogurt", "Butter", "Ice Cream", "Cheese"]
ORDER_STATUSES = ["Pending", "Allocated", "Dispatched", "Delivered", "Needs Review", "Cancelled"]
PAYMENT_STATUSES = ["Pending", "Paid", "Unpaid"]
VALID_ROLES = ["company", "retailer", "admin"]

# Documented prototype speed assumption (no live traffic integration)
PROTOTYPE_AVG_SPEED_KMH = 40.0

# OSRM public endpoint (3s strict timeout, silent fallback to NetworkX)
OSRM_BASE_URL = os.getenv("OSRM_BASE_URL", "https://router.project-osrm.org/route/v1/driving")
OSRM_TIMEOUT_SECONDS = float(os.getenv("OSRM_TIMEOUT_SECONDS", "3.0"))
DISABLE_EXTERNAL_OSM = os.getenv("DISABLE_EXTERNAL_OSM", "0").strip() in ("1", "true", "True")
# Set SEED_INITIAL_WORKSPACE=false for a blank production database without starter accounts
SEED_INITIAL_WORKSPACE = os.getenv("SEED_INITIAL_WORKSPACE", "true").strip().lower() in ("1", "true", "yes")
