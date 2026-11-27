"""Idempotent database seeder using dairy_logistics_artifacts/app_seed_data.json."""
import json
from datetime import date, timedelta
from sqlalchemy.orm import Session

from backend.auth import hash_password
from backend.config import ARTIFACTS_DIR
from backend.models import (
    Batch,
    Company,
    Order,
    Product,
    RoadEdge,
    RoadNode,
    User,
    Warehouse,
    WorkflowRun,
)
from backend.services.ml_service import get_ml_service
from backend.services.workflow_service import run_order_workflow


def seed_database(db: Session, force_reset: bool = False) -> None:
    """Seed companies, warehouses, products, batches, road graph, demo users, and sample order."""
    if force_reset:
        db.query(WorkflowRun).delete()
        db.query(Order).delete()
        db.query(Batch).delete()
        db.query(Product).delete()
        db.query(Warehouse).delete()
        db.query(User).delete()
        db.query(Company).delete()
        db.query(RoadEdge).delete()
        db.query(RoadNode).delete()
        db.commit()

    if db.query(Company).first() is not None:
        return

    seed_path = ARTIFACTS_DIR / "app_seed_data.json"
    with open(seed_path, "r", encoding="utf-8") as f:
        seed_json = json.load(f)

    today = date.today()

    # 1. Road Network Nodes (Rahim Yar Khan sample city grid)
    road_nodes = [
        RoadNode(node_id="WH_A", label="Warehouse A (North Hub)", node_type="warehouse", lat=28.4212, lon=70.2989),
        RoadNode(node_id="WH_B", label="Warehouse B (Central Cold Hub)", node_type="warehouse", lat=28.4310, lon=70.3150),
        RoadNode(node_id="WH_C", label="Warehouse C (South Depot)", node_type="warehouse", lat=28.4050, lon=70.3300),
        RoadNode(node_id="WH_GV1", label="GreenValley East Chiller", node_type="warehouse", lat=28.4380, lon=70.2920),
        RoadNode(node_id="WH_GV2", label="GreenValley West Cold Store", node_type="warehouse", lat=28.4120, lon=70.3480),
        RoadNode(node_id="JUNC_1", label="Canal Road Junction", node_type="junction", lat=28.4280, lon=70.3070),
        RoadNode(node_id="JUNC_2", label="Shahi Road Junction", node_type="junction", lat=28.4190, lon=70.3240),
        RoadNode(node_id="JUNC_3", label="Model Town Intersection", node_type="junction", lat=28.4370, lon=70.3310),
        RoadNode(node_id="JUNC_4", label="Airport Bypass Junction", node_type="junction", lat=28.4290, lon=70.3460),
        RoadNode(node_id="SUPERMARKET_1", label="FreshMart Supermarket (Main Branch)", node_type="supermarket", lat=28.4450, lon=70.3420),
        RoadNode(node_id="SUPERMARKET_2", label="FreshMart City Mall Branch", node_type="supermarket", lat=28.4160, lon=70.3560),
    ]
    db.add_all(road_nodes)

    # 2. Road Network Edges (from app_seed_data.json + extended grid)
    edges_data = list(seed_json.get("sample_road_network_edges", [])) + [
        ["WH_GV1", "JUNC_1", 2.9],
        ["WH_GV1", "JUNC_3", 4.6],
        ["WH_GV2", "JUNC_4", 2.5],
        ["WH_GV2", "JUNC_2", 3.2],
        ["JUNC_3", "JUNC_4", 2.7],
        ["JUNC_4", "SUPERMARKET_1", 2.3],
        ["JUNC_4", "SUPERMARKET_2", 1.9],
        ["JUNC_2", "SUPERMARKET_2", 4.1],
    ]
    for src, dst, dist in edges_data:
        db.add(RoadEdge(source_node=src, target_node=dst, distance_km=float(dist)))
    db.flush()

    # 3. Companies
    abc = Company(
        code=seed_json["company"]["company_id"],
        name=seed_json["company"]["name"],
        description="Premier multi-warehouse dairy cold-chain supplier covering fresh milk, yogurt, butter, ice cream, and cheese.",
        city="Rahim Yar Khan",
    )
    gv = Company(
        code="COMP-GVF",
        name="GreenValley Farms",
        description="Regional pasture-fed dairy producer with automated cold-storage hubs.",
        city="Rahim Yar Khan",
    )
    db.add_all([abc, gv])
    db.flush()

    # 4. Warehouses
    wh_map = {}
    for w in seed_json["company"]["warehouses"]:
        wh = Warehouse(
            code=w["warehouse_id"],
            company_id=abc.id,
            name=w["name"],
            lat=w["lat"],
            lon=w["lon"],
            graph_node=w["node"],
        )
        db.add(wh)
        wh_map[w["warehouse_id"]] = wh

    gv_wh1 = Warehouse(code="WH-GV1", company_id=gv.id, name="GreenValley East Chiller", lat=28.4380, lon=70.2920, graph_node="WH_GV1")
    gv_wh2 = Warehouse(code="WH-GV2", company_id=gv.id, name="GreenValley West Cold Store", lat=28.4120, lon=70.3480, graph_node="WH_GV2")
    db.add_all([gv_wh1, gv_wh2])
    db.flush()

    # 5. Products (strictly 5 dairy categories)
    abc_products_spec = [
        ("Milk", "ABC Fresh Pasteurized Milk (1L Carton)", 75.0, 10),
        ("Yogurt", "ABC Probiotic Set Yogurt (500g Cup)", 32.0, 21),
        ("Butter", "ABC Cultured Salted Butter (250g)", 64.0, 60),
        ("Ice Cream", "ABC Creamy Vanilla Tub (1L)", 52.0, 90),
        ("Cheese", "ABC Aged Cheddar Block (400g)", 58.0, 45),
    ]
    abc_prods = {}
    for cat, name, price, shelf in abc_products_spec:
        p = Product(company_id=abc.id, category=cat, name=name, unit_price=price, typical_shelf_days=shelf)
        db.add(p)
        abc_prods[cat] = p

    gv_products_spec = [
        ("Milk", "GreenValley Farm Whole Milk (1L)", 78.0, 10),
        ("Yogurt", "GreenValley Greek Yogurt (450g)", 36.0, 21),
        ("Butter", "GreenValley Unsalted Butter (250g)", 66.0, 60),
        ("Ice Cream", "GreenValley Pistachio Scoop (1L)", 55.0, 90),
        ("Cheese", "GreenValley Mozzarella Loaf (400g)", 60.0, 45),
    ]
    gv_prods = {}
    for cat, name, price, shelf in gv_products_spec:
        p = Product(company_id=gv.id, category=cat, name=name, unit_price=price, typical_shelf_days=shelf)
        db.add(p)
        gv_prods[cat] = p
    db.flush()

    # 6. Batches — Proposal Section 3.5 / app_seed_data.json exact scenario (dates relative to today)
    batches_to_add = []
    for b in seed_json["batches"]:
        mfg = today - timedelta(days=int(b["storage_duration_days"]))
        exp = today + timedelta(days=int(b["days_until_expiry"]))
        batches_to_add.append(
            Batch(
                batch_code=b["batch_id"],
                company_id=abc.id,
                warehouse_id=wh_map[b["warehouse_id"]].id,
                product_id=abc_prods[b["product_category"]].id,
                quantity_cartons=int(b["quantity_cartons"]),
                mfg_date=mfg,
                expiry_date=exp,
                storage_temp_c=float(b["storage_temp_c"]),
                is_simulated_temp=True,
                status="Available",
            )
        )

    # Additional multi-product batches for ABC Dairy Company
    extra_abc_batches = [
        ("YOG-A01", wh_map["WH-A"].id, abc_prods["Yogurt"].id, 140, 3, 14, 3.4),
        ("YOG-B01", wh_map["WH-B"].id, abc_prods["Yogurt"].id, 90, 5, 8, 3.8),
        ("BUT-A01", wh_map["WH-A"].id, abc_prods["Butter"].id, 200, 10, 45, 3.5),
        ("BUT-C01", wh_map["WH-C"].id, abc_prods["Butter"].id, 110, 20, 25, 4.2),
        ("ICE-B01", wh_map["WH-B"].id, abc_prods["Ice Cream"].id, 180, 12, 75, -18.0),
        ("ICE-C01", wh_map["WH-C"].id, abc_prods["Ice Cream"].id, 75, 15, 60, -6.5),  # High Risk excursion
        ("CHE-A01", wh_map["WH-A"].id, abc_prods["Cheese"].id, 130, 8, 30, 5.0),
        ("CHE-B01", wh_map["WH-B"].id, abc_prods["Cheese"].id, 160, 4, 38, 4.5),
    ]
    for code, wh_id, prod_id, qty, age_d, left_d, temp in extra_abc_batches:
        batches_to_add.append(
            Batch(
                batch_code=code,
                company_id=abc.id,
                warehouse_id=wh_id,
                product_id=prod_id,
                quantity_cartons=qty,
                mfg_date=today - timedelta(days=age_d),
                expiry_date=today + timedelta(days=left_d),
                storage_temp_c=temp,
                is_simulated_temp=True,
                status="Available",
            )
        )

    # Batches for GreenValley Farms
    gv_batches = [
        ("GV-MILK-01", gv_wh1.id, gv_prods["Milk"].id, 160, 2, 8, 2.8),
        ("GV-MILK-02", gv_wh2.id, gv_prods["Milk"].id, 110, 4, 5, 3.5),
        ("GV-YOG-01", gv_wh1.id, gv_prods["Yogurt"].id, 120, 3, 16, 3.2),
        ("GV-BUT-01", gv_wh2.id, gv_prods["Butter"].id, 150, 7, 50, 3.8),
        ("GV-ICE-01", gv_wh1.id, gv_prods["Ice Cream"].id, 140, 10, 78, -18.5),
        ("GV-CHE-01", gv_wh2.id, gv_prods["Cheese"].id, 125, 6, 36, 4.8),
    ]
    for code, wh_id, prod_id, qty, age_d, left_d, temp in gv_batches:
        batches_to_add.append(
            Batch(
                batch_code=code,
                company_id=gv.id,
                warehouse_id=wh_id,
                product_id=prod_id,
                quantity_cartons=qty,
                mfg_date=today - timedelta(days=age_d),
                expiry_date=today + timedelta(days=left_d),
                storage_temp_c=temp,
                is_simulated_temp=True,
                status="Available",
            )
        )

    db.add_all(batches_to_add)
    db.flush()

    # Pre-score all seeded batches with Agent 2 (Spoilage Risk Prediction Agent)
    ml = get_ml_service()
    for b in batches_to_add:
        storage_duration = max(0, (today - b.mfg_date).days)
        days_left = (b.expiry_date - today).days
        shelf_life = max(1, (b.expiry_date - b.mfg_date).days)
        pred = ml.predict_spoilage_operational(
            product_category=b.product.category,
            storage_temp_c=float(b.storage_temp_c),
            storage_duration_days=storage_duration,
            days_until_expiry=days_left,
            shelf_life_days=shelf_life,
            is_simulated_temp=True,
        )
        b.last_risk_level = pred["risk_level"]
        b.last_risk_probs_json = json.dumps(pred["probabilities"])

    # 7. Demo User Accounts
    abc_manager = User(
        email="manager@abcdairy.com",
        full_name="Usman Tariq (ABC Dairy Manager)",
        password_hash=hash_password("Dairy123!"),
        role="company",
        is_active=True,
        company_id=abc.id,
    )
    gv_manager = User(
        email="manager@greenvalley.com",
        full_name="Ayesha Khan (GreenValley Manager)",
        password_hash=hash_password("Dairy123!"),
        role="company",
        is_active=True,
        company_id=gv.id,
    )
    retailer = User(
        email="buyer@freshmart.com",
        full_name="Bilal Ahmed (FreshMart Buyer)",
        password_hash=hash_password("Retail123!"),
        role="retailer",
        is_active=True,
        retailer_name=seed_json["retailer"]["name"],
        lat=seed_json["retailer"]["lat"],
        lon=seed_json["retailer"]["lon"],
        graph_node=seed_json["retailer"]["node"],
    )
    admin = User(
        email="admin@coldchain.local",
        full_name="System Administrator",
        password_hash=hash_password("Admin123!"),
        role="admin",
        is_active=True,
    )
    db.add_all([abc_manager, gv_manager, retailer, admin])
    db.commit()

    # 8. Seed initial Proposal Section 3.5 Demo Order (100 cartons Milk -> allocates WH-B MILK-B01)
    demo_order = Order(
        order_code="ORD-1001",
        retailer_id=retailer.id,
        company_id=abc.id,
        product_category="Milk",
        quantity_cartons=100,
        order_date=today,
        delivery_node="SUPERMARKET_1",
        delivery_lat=28.4450,
        delivery_lon=70.3420,
        order_status="Pending",
        payment_status="Pending",
        unit_price_snapshot=75.0,
        total_amount=7500.0,
    )
    db.add(demo_order)
    db.commit()
    db.refresh(demo_order)

    run_order_workflow(
        db,
        demo_order,
        routing_algorithm="dijkstra",
        trigger_reason="Initial B2B cold-chain order allocation (100 cartons Milk)",
    )
