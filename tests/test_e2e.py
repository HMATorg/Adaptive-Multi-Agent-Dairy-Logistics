"""Comprehensive E2E, WebSocket, CSV Import, Impact, Routing & Health pytest suite."""
from datetime import date, timedelta
import pytest
from fastapi.testclient import TestClient

from backend.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, email: str, password: str) -> str:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_01_health_and_upgraded_demand_model_metrics(client: TestClient):
    # /health verification
    h = client.get("/health")
    assert h.status_code == 200
    hdata = h.json()
    assert hdata["status"] == "ok"
    assert hdata["database_connected"] is True
    assert all(hdata["ml_artifacts_loaded"].values())

    # Upgraded Demand model positive R² (> 0.65) and low MAPE (< 18%)
    rep = client.get("/api/admin/model-reports")
    assert rep.status_code == 200
    demand_metrics = rep.json()["training_summary"]["demand_agent"]
    assert demand_metrics["r2"] > 0.65, f"Expected R² > 0.65, got {demand_metrics}"
    assert demand_metrics["mape_nonzero_pct"] < 18.0, f"Expected MAPE < 18%, got {demand_metrics}"


def test_02_auth_and_role_guards(client: TestClient):
    company_token = _login(client, "manager@abcdairy.com", "Dairy123!")
    retailer_token = _login(client, "buyer@freshmart.com", "Retail123!")
    admin_token = _login(client, "admin@coldchain.local", "Admin123!")

    assert client.post("/api/agents/reset-demo", headers=_auth(admin_token)).status_code == 200

    assert client.get("/api/company/warehouses", headers=_auth(retailer_token)).status_code == 403
    assert client.get("/api/admin/users", headers=_auth(retailer_token)).status_code == 403
    assert client.get("/api/admin/users", headers=_auth(company_token)).status_code == 403
    assert client.get("/api/admin/users", headers=_auth(admin_token)).status_code == 200


def test_03_retailer_browse_no_warehouse_leakage(client: TestClient):
    token = _login(client, "buyer@freshmart.com", "Retail123!")
    comps = client.get("/api/retailer/companies", headers=_auth(token))
    assert comps.status_code == 200
    abc = next(c for c in comps.json() if c["code"] == "COMP-ABC")

    cat = client.get(f"/api/retailer/companies/{abc['id']}/products", headers=_auth(token))
    assert cat.status_code == 200
    payload_str = str(cat.json())
    for forbidden in ("WH-A", "WH-B", "WH-C", "MILK-A01", "MILK-B01", "MILK-C01", "warehouse_id"):
        assert forbidden not in payload_str


def test_04_websocket_live_order_created_and_adaptive_shift(client: TestClient):
    company_token = _login(client, "manager@abcdairy.com", "Dairy123!")
    assert client.post("/api/agents/reset-demo", headers=_auth(company_token)).status_code == 200
    company_token = _login(client, "manager@abcdairy.com", "Dairy123!")
    retailer_token = _login(client, "buyer@freshmart.com", "Retail123!")

    comps = client.get("/api/retailer/companies", headers=_auth(retailer_token)).json()
    abc = next(c for c in comps if c["code"] == "COMP-ABC")

    with client.websocket_connect(f"/ws/live?token={company_token}") as ws:
        conn_msg = ws.receive_json()
        assert conn_msg["event"] == "connected"

        # Ping/pong heartbeat check
        ws.send_text("ping")
        pong = ws.receive_json()
        assert pong["event"] == "pong"

        # Retailer places 100 cartons Milk order -> Company WS receives agent.step + order.created
        order_res = client.post(
            "/api/retailer/orders",
            headers=_auth(retailer_token),
            json={
                "company_id": abc["id"],
                "product_category": "Milk",
                "quantity_cartons": 100,
                "delivery_node": "SUPERMARKET_1",
                "routing_algorithm": "dijkstra",
            },
        )
        assert order_res.status_code == 201, order_res.text
        order_id = order_res.json()["order"]["id"]

        seen_events = []
        for _ in range(10):
            ev = ws.receive_json()
            seen_events.append(ev["event"])
            if ev["event"] == "order.created":
                break
        assert "order.created" in seen_events
        assert "agent.step" in seen_events

        # Verify Proposal Section 3.5 allocation: WH-B / MILK-B01
        orders = client.get("/api/company/orders", headers=_auth(company_token)).json()
        order = next(o for o in orders if o["id"] == order_id)
        assert order["allocated_warehouse_code"] == "WH-B"
        assert order["allocated_batch_code"] == "MILK-B01"
        path_before = order["route"]["path_nodes"]

        # Adaptive trigger: restock WH-A to 130, spike WH-B temp to 15.0°C
        batches = client.get("/api/company/batches", headers=_auth(company_token)).json()
        batch_a = next(b for b in batches if b["batch_code"] == "MILK-A01")
        batch_b = next(b for b in batches if b["batch_code"] == "MILK-B01")

        client.patch(
            f"/api/company/batches/{batch_a['id']}/simulate-temp",
            headers=_auth(company_token),
            json={"storage_temp_c": 3.0, "quantity_cartons": 130},
        )
        res_b = client.patch(
            f"/api/company/batches/{batch_b['id']}/simulate-temp",
            headers=_auth(company_token),
            json={"storage_temp_c": 15.0},
        )
        assert res_b.status_code == 200
        assert res_b.json()["risk_change"]["after"] == "High Risk"

        # Collect live WebSocket events until order.adapted arrives
        adapt_events = []
        for _ in range(25):
            ev = ws.receive_json()
            adapt_events.append(ev["event"])
            if ev["event"] == "order.adapted":
                break
        assert "order.adapted" in adapt_events

    # Verify DB shifted to WH-A / MILK-A01 with updated route
    orders_after = client.get("/api/company/orders", headers=_auth(company_token)).json()
    order_after = next(o for o in orders_after if o["id"] == order_id)
    assert order_after["allocated_warehouse_code"] == "WH-A"
    assert order_after["allocated_batch_code"] == "MILK-A01"
    assert order_after["route"]["path_nodes"] != path_before


def test_05_real_world_self_registration_csv_import_and_ordering(client: TestClient):
    # 1. Self-register a brand new Dairy Company with custom GPS
    reg_comp = client.post(
        "/api/auth/register",
        json={
            "email": "ops@indusdairy.pk",
            "full_name": "Tariq Mahmood",
            "password": "StrongPassword1!",
            "role": "company",
            "company_name": "Indus Valley Dairy",
            "company_city": "Multan",
            "lat": 28.4510,
            "lon": 70.3120,
        },
    )
    assert reg_comp.status_code == 201, reg_comp.text
    comp_token = reg_comp.json()["access_token"]
    comp_id = reg_comp.json()["user"]["company_id"]

    # 2. Add a custom GPS Warehouse
    wh_res = client.post(
        "/api/company/warehouses",
        headers=_auth(comp_token),
        json={"code": "WH-INDUS2", "name": "Indus South Chiller", "lat": 28.4420, "lon": 70.3350},
    )
    assert wh_res.status_code == 201, wh_res.text

    # 3. Bulk upload batches via CSV
    today = date.today()
    csv_content = (
        "batch_code,warehouse_code,product_category,quantity_cartons,mfg_date,expiry_date,storage_temp_c\n"
        f"IND-MILK-01,WH-INDUS2,Milk,200,{(today - timedelta(days=1)).isoformat()},{(today + timedelta(days=8)).isoformat()},3.0\n"
        f"IND-CHE-01,WH-INDUS2,Cheese,120,{(today - timedelta(days=3)).isoformat()},{(today + timedelta(days=35)).isoformat()},4.5\n"
    )
    csv_res = client.post(
        "/api/company/batches/import-csv",
        headers=_auth(comp_token),
        files={"file": ("batches.csv", csv_content.encode("utf-8"), "text/csv")},
    )
    assert csv_res.status_code == 201, csv_res.text
    assert csv_res.json()["imported_count"] == 2
    assert csv_res.json()["error_count"] == 0

    # 4. Self-register a brand new Supermarket with custom GPS & order from Indus Valley Dairy
    reg_ret = client.post(
        "/api/auth/register",
        json={
            "email": "buyer@metrofresh.pk",
            "full_name": "Sana Iqbal",
            "password": "StrongPassword1!",
            "role": "retailer",
            "retailer_name": "MetroFresh Hypermarket",
            "lat": 28.4590,
            "lon": 70.3490,
        },
    )
    assert reg_ret.status_code == 201, reg_ret.text
    ret_token = reg_ret.json()["access_token"]

    ord_res = client.post(
        "/api/retailer/orders",
        headers=_auth(ret_token),
        json={
            "company_id": comp_id,
            "product_category": "Milk",
            "quantity_cartons": 80,
            "delivery_node": reg_ret.json()["user"]["graph_node"],
            "routing_algorithm": "astar",
        },
    )
    assert ord_res.status_code == 201, ord_res.text
    assert ord_res.json()["order"]["order_status"] == "Allocated"
    assert ord_res.json()["order"]["delivery_estimate"]["distance_km"] > 0


def test_06_impact_summary_dijkstra_vs_astar_and_standalone_agents(client: TestClient):
    # Impact analytics verification
    imp = client.get("/api/impact/summary")
    assert imp.status_code == 200
    imp_data = imp.json()
    assert imp_data["cartons_protected_from_spoilage"] > 0
    assert imp_data["fefo_compliance_rate_pct"] > 0
    assert imp_data["estimated_cost_saved_pkr"] > 0

    company_token = _login(client, "manager@abcdairy.com", "Dairy123!")
    orders = client.get("/api/company/orders", headers=_auth(company_token)).json()
    order_id = orders[0]["id"]

    dijk = client.post(
        f"/api/agents/orders/{order_id}/rerun",
        headers=_auth(company_token),
        json={"routing_algorithm": "dijkstra"},
    )
    astar = client.post(
        f"/api/agents/orders/{order_id}/rerun",
        headers=_auth(company_token),
        json={"routing_algorithm": "astar"},
    )
    assert dijk.status_code == 200 and astar.status_code == 200
    cmp = dijk.json()["route_result"]["algorithm_comparison"]
    assert cmp["distances_equal"] is True
    assert cmp["dijkstra_expanded_nodes"] >= 1
    assert cmp["astar_expanded_nodes"] >= 1
    assert dijk.json()["route_result"]["route_source"] in ("networkx_graph", "osm_road_geometry")

    # 7-day + weekly Demand Forecast
    fc = client.post(
        "/api/agents/demand-forecast",
        headers=_auth(company_token),
        json={"product_category": "Milk", "horizon_days": 7},
    )
    assert fc.status_code == 200
    assert len(fc.json()["daily_forecast"]) == 7
    assert fc.json()["predicted_weekly_demand_units"] > 0

    # Track A Authentic Milk Quality Lab Tester
    lab = client.post(
        "/api/agents/spoilage-lab-predict",
        headers=_auth(company_token),
        json={"pH": 6.6, "Temperature": 36.0, "Taste": 1, "Odor": 0, "Fat": 1, "Turbidity": 0, "Color": 255},
    )
    assert lab.status_code == 200
    assert lab.json()["is_simulated_data"] is False


def test_07_stock_deduction_on_dispatch_cancel_profile_and_audit_logs(client: TestClient):
    company_token = _login(client, "manager@abcdairy.com", "Dairy123!")
    assert client.post("/api/agents/reset-demo", headers=_auth(company_token)).status_code == 200
    company_token = _login(client, "manager@abcdairy.com", "Dairy123!")
    retailer_token = _login(client, "buyer@freshmart.com", "Retail123!")
    admin_token = _login(client, "admin@coldchain.local", "Admin123!")

    # 1. Verify initial MILK-B01 stock is 150 and ORD-1001 is allocated to MILK-B01 for 100 cartons
    batches_before = client.get("/api/company/batches", headers=_auth(company_token)).json()
    b01_before = next(b for b in batches_before if b["batch_code"] == "MILK-B01")
    assert b01_before["quantity_cartons"] == 150

    orders = client.get("/api/company/orders", headers=_auth(company_token)).json()
    ord1 = orders[0]
    assert ord1["total_amount"] == 7500.0
    assert ord1["stock_deducted"] is False

    # 2. Mark ORD-1001 Dispatched -> MILK-B01 MUST deduct 100 cartons (150 -> 50) idempotently
    disp = client.patch(
        f"/api/company/orders/{ord1['id']}/status",
        headers=_auth(company_token),
        json={"order_status": "Dispatched", "payment_status": "Paid"},
    )
    assert disp.status_code == 200
    assert disp.json()["stock_deducted"] is True

    batches_after = client.get("/api/company/batches", headers=_auth(company_token)).json()
    b01_after = next(b for b in batches_after if b["batch_code"] == "MILK-B01")
    assert b01_after["quantity_cartons"] == 50

    # Marking Delivered afterwards MUST NOT double-deduct
    deliv = client.patch(
        f"/api/company/orders/{ord1['id']}/status",
        headers=_auth(company_token),
        json={"order_status": "Delivered"},
    )
    assert deliv.status_code == 200
    batches_after2 = client.get("/api/company/batches", headers=_auth(company_token)).json()
    b01_after2 = next(b for b in batches_after2 if b["batch_code"] == "MILK-B01")
    assert b01_after2["quantity_cartons"] == 50

    # 3. Retailer places and cancels a new order before dispatch
    comps = client.get("/api/retailer/companies", headers=_auth(retailer_token)).json()
    abc = next(c for c in comps if c["code"] == "COMP-ABC")
    new_ord = client.post(
        "/api/retailer/orders",
        headers=_auth(retailer_token),
        json={"company_id": abc["id"], "product_category": "Yogurt", "quantity_cartons": 20},
    )
    assert new_ord.status_code == 201
    assert new_ord.json()["order"]["total_amount"] > 0
    cancel_res = client.post(
        f"/api/retailer/orders/{new_ord.json()['order']['id']}/cancel",
        headers=_auth(retailer_token),
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["order"]["order_status"] == "Cancelled"

    # 4. Profile update via PATCH /api/auth/me
    prof = client.patch(
        "/api/auth/me",
        headers=_auth(retailer_token),
        json={"full_name": "Bilal Ahmed (Verified Buyer)"},
    )
    assert prof.status_code == 200
    assert prof.json()["full_name"] == "Bilal Ahmed (Verified Buyer)"

    # 5. Admin workflow audit logs
    logs = client.get("/api/admin/audit-logs", headers=_auth(admin_token))
    assert logs.status_code == 200
    assert len(logs.json()) >= 1

    # Restore clean seed state after tests
    assert client.post("/api/agents/reset-demo", headers=_auth(company_token)).status_code == 200
