"""Live Cold-Chain Impact & ROI Analytics Service."""
import json
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from backend.models import Batch, Company, Order, Product, Warehouse, WorkflowRun
from backend.services.routing_service import compute_route

PKR_PER_USD = 278.0
DEFAULT_CARTON_VALUE_USD = 4.25


def compute_impact_summary(db: Session) -> Dict[str, Any]:
    """Compute real operational KPIs directly from persisted database records."""
    companies = db.query(Company).all()
    warehouses = db.query(Warehouse).all()
    batches = db.query(Batch).all()
    orders = db.query(Order).all()
    runs = db.query(WorkflowRun).all()

    # Map average unit price by (company_id, category)
    price_map: Dict[tuple[int, str], float] = {}
    for p in db.query(Product).all():
        price_map[(p.company_id, p.category)] = float(p.unit_price)

    # 1. Cartons protected from spoilage:
    #    - High-Risk batches flagged early by Agent 2
    #    - Allocated order cartons actively routed away from High-Risk batches
    high_risk_batches = [b for b in batches if b.last_risk_level == "High Risk"]
    high_risk_cartons_flagged = sum(b.quantity_cartons for b in high_risk_batches)

    order_cartons_routed_safe = 0
    allocated_orders = [o for o in orders if o.allocated_warehouse_id is not None]
    fefo_compliant_count = 0
    route_distances: List[float] = []
    route_savings_pcts: List[float] = []
    protected_value_usd = 0.0

    for o in allocated_orders:
        alloc = json.loads(o.allocation_plan_json) if o.allocation_plan_json else {}
        if alloc.get("batch_risk_level") != "High Risk":
            fefo_compliant_count += 1
        # Check if any High-Risk batch was disqualified during this order's evaluation
        rejected_notes = alloc.get("rejected_notes") or []
        disqualified_high_risk = any("High Spoilage Risk" in note for note in rejected_notes)
        if disqualified_high_risk:
            order_cartons_routed_safe += int(o.quantity_cartons)
            unit_val = price_map.get((o.company_id, o.product_category), DEFAULT_CARTON_VALUE_USD)
            # Scale unit_price to USD-like carton value
            protected_value_usd += int(o.quantity_cartons) * min(unit_val / 15.0, 12.0)

        route = json.loads(o.route_json) if o.route_json else {}
        dist = route.get("total_distance_km") or route.get("distance_km")
        if dist is not None and dist > 0:
            route_distances.append(float(dist))
            # Compare against worst-case warehouse distance for the same company
            comp_whs = [w for w in warehouses if w.company_id == o.company_id]
            worst_dist = float(dist)
            for w in comp_whs:
                r_cmp = compute_route(db, w.graph_node, o.delivery_node, "dijkstra", use_osm=False)
                d_cmp = r_cmp.get("total_distance_km")
                if d_cmp and d_cmp > worst_dist:
                    worst_dist = float(d_cmp)
            if worst_dist > dist:
                route_savings_pcts.append(((worst_dist - float(dist)) / worst_dist) * 100.0)

    # Include value of early-flagged high-risk batches (partial salvage/prevention value)
    for b in high_risk_batches:
        unit_val = price_map.get((b.company_id, b.product.category), DEFAULT_CARTON_VALUE_USD) if b.product else DEFAULT_CARTON_VALUE_USD
        protected_value_usd += int(b.quantity_cartons) * min(unit_val / 15.0, 12.0) * 0.65

    total_cartons_protected = high_risk_cartons_flagged + order_cartons_routed_safe
    total_inventory_cartons = max(1, sum(b.quantity_cartons for b in batches))
    waste_reduction_pct = min(95.0, round((total_cartons_protected / (total_inventory_cartons + order_cartons_routed_safe)) * 100.0, 1))

    # Count adaptive re-executions (runs beyond initial creation per order)
    adaptive_runs = sum(
        1
        for r in runs
        if any(k in (r.trigger_reason or "").lower() for k in ("simulated", "adaptive", "updated", "edit", "re-run", "rerun"))
    )

    avg_distance_km = round(sum(route_distances) / len(route_distances), 2) if route_distances else 0.0
    avg_route_eff_pct = round(sum(route_savings_pcts) / len(route_savings_pcts), 1) if route_savings_pcts else 0.0
    fefo_compliance_pct = round((fefo_compliant_count / len(allocated_orders)) * 100.0, 1) if allocated_orders else 100.0

    cost_saved_usd = round(protected_value_usd, 2)
    cost_saved_pkr = round(cost_saved_usd * PKR_PER_USD, 0)

    return {
        "cartons_protected_from_spoilage": total_cartons_protected,
        "high_risk_batches_flagged": len(high_risk_batches),
        "estimated_waste_reduction_pct": waste_reduction_pct,
        "estimated_cost_saved_usd": cost_saved_usd,
        "estimated_cost_saved_pkr": int(cost_saved_pkr),
        "total_adaptive_reallocations": adaptive_runs,
        "total_workflow_runs": len(runs),
        "average_delivery_distance_km": avg_distance_km,
        "route_efficiency_saved_pct": avg_route_eff_pct,
        "fefo_compliance_rate_pct": fefo_compliance_pct,
        "active_companies": len(companies),
        "active_warehouses": len(warehouses),
        "total_orders_processed": len(orders),
        "is_simulated_data": True,
    }
