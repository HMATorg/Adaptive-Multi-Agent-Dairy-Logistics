# Adaptive Multi-Agent Dairy Logistics Management System

A real-time, production-ready AI/ML decision-support platform for dairy cold-chain logistics, orchestrating **4 specialized agents** via **LangGraph (`StateGraph` Workflow Coordinator)** across the 5 supported dairy categories (**Milk, Yogurt, Butter, Ice Cream, Cheese**).

## Architecture & Key Capabilities

- **4 Specialized Agents + 1 Workflow Coordinator:**
  1. **Agent 1 — Demand Prediction Agent:** Weekly-aggregated `XGBRegressor` / `RandomForestRegressor` pipeline (`Test R² = 0.988`, `MAPE = 2.60%`) forecasting daily & weekly demand across all 5 categories.
  2. **Agent 2 — Spoilage Risk Prediction Agent:** Track B 5-product operational cold-chain classifier (`RandomForestClassifier`, clearly labeled **Simulated Data**) + Track A authentic Kaggle Milk Quality lab benchmark (`100%` High-Risk Recall).
  3. **Agent 3 — Order Allocation Agent (FEFO):** Deterministic First Expiry, First Out selection excluding High-Risk & expired batches, with split-warehouse fallback. Retailers select only the **Dairy Company** and never see internal warehouse structure.
  4. **Agent 4 — Route Optimization Agent:** NetworkX road graph comparing **Dijkstra** vs **A\*** (Haversine heuristic, expanded nodes & ms) + real street-level geometry via OpenStreetMap OSRM (3s timeout, silent fallback to NetworkX; documented 40 km/h speed assumption, no live traffic).
  - **LangGraph (`StateGraph`):** Strictly the **Workflow Coordinator** (not a 5th agent), managing shared state and automatic adaptive re-execution.
- **Real-Time Multi-User Sync:** Authenticated WebSocket (`/ws/live?token=<jwt>`) pushing `order.created`, `agent.step`, `order.adapted`, `batch.alert`, and `order.status_changed` events live to Company, Retailer, and Admin dashboards.
- **Distributor & Retailer Production Tools:** Click-on-Map GPS location pickers, Bulk CSV batch import + downloadable CSV template, Printable Cold-Chain Dispatch Manifests, Live Cold-Chain Impact & ROI Analytics (`/api/impact/summary`), and `/health` monitoring.

---

## 1. Local Windows Launch

Double-click **`start.bat`**, or run in PowerShell:

```powershell
.\.venv\Scripts\uvicorn.exe backend.main:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000** (Swagger API docs at **http://127.0.0.1:8000/docs**, Health check at **http://127.0.0.1:8000/health**).

### Pre-Seeded Demo Accounts
| Role | Email | Password | Dashboard |
| :--- | :--- | :--- | :--- |
| Dairy Company Manager (ABC Dairy) | `manager@abcdairy.com` | `Dairy123!` | `/company.html` |
| Supermarket Retailer (FreshMart) | `buyer@freshmart.com` | `Retail123!` | `/retailer.html` |
| System Administrator & ML Reports | `admin@coldchain.local` | `Admin123!` | `/admin.html` |

---

## 2. Self-Hosted Docker VPS Deployment (PostgreSQL + Optional Free HTTPS)

```bash
cp .env.example .env
# Edit .env to set a strong SECRET_KEY and ALLOWED_ORIGINS
docker compose up -d --build
```

To enable automatic free Let's Encrypt HTTPS with Caddy on a public domain:

```bash
DOMAIN=dairy.yourdomain.com docker compose --profile https up -d --build
```

---

## 3. One-Click Cloud Deployment (Railway / Render)

- **Railway:** Push this repository to GitHub, create a new Railway project from the repo, attach a Railway PostgreSQL plugin (`DATABASE_URL` auto-injected), and set `SECRET_KEY`. Railway automatically detects `railway.json` + `Dockerfile` and monitors `/health`.
- **Render:** Create a new Web Service from the repo (Docker runtime or `Procfile`), link a Render PostgreSQL database, set `DATABASE_URL` and `SECRET_KEY`, and set Health Check Path to `/health`.

---

## 4. 5-Minute FYP Live Defense Demo Script (Dual-Window Real-Time Walkthrough)

1. **Landing Page & Impact (0:00–0:45):** Open `http://127.0.0.1:8000` to show the Live Impact Hero Banner (Cartons Protected, Est. Cost Saved in PKR/USD, FEFO Compliance Rate) and the 4-Agent + LangGraph Coordinator overview.
2. **Side-by-Side Live Windows (0:45–1:30):** Open two browser windows side by side:
   - **Window A:** Click **Dairy Company Manager (ABC Dairy)** -> verify green `Live Sync Connected` pill.
   - **Window B (Incognito):** Click **Supermarket Retailer (FreshMart)** -> verify green `Live Sync Connected` pill.
3. **Retailer Places Order -> Real-Time Push (1:30–2:30):** In Window B, select **ABC Dairy Company** (note: zero warehouse visibility), order **100 cartons of Milk**, and submit. Watch **Window A** immediately receive the live WebSocket toast, auto-add the order, and allocate **WH-B (`MILK-B01`)** via FEFO while disqualifying **WH-C (`MILK-C01`)** (High Risk) and **WH-A** (insufficient stock).
4. **Live Adaptive Cooling Excursion (2:30–3:45):** In Window A -> Tab 2 (*Warehouses, CSV Import & Batches*), click **Simulate Temp / Stock** on `MILK-A01` (restock to `130`), then on `MILK-B01` slide temperature to **`15.0°C`** (*Simulated Data*). Watch:
   - `batch.alert` High-Risk toast fire in real time,
   - LangGraph automatically re-allocate the order from **`WH-B` -> `WH-A` (`MILK-A01`)**,
   - **Window B (Retailer)** receive the live `order.adapted` banner and updated delivery ETA without refreshing!
5. **Routing, Print Manifest & Model Reports (3:45–5:00):** Toggle **Dijkstra vs A\*** on the Leaflet map, click **Print Manifest** for the printable dispatch slip, and open `/admin.html` to show upgraded Demand metrics (`R² = 0.988`, `MAPE = 2.60%`) and Track A/B Confusion Matrices.

---

## Running Automated Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```
