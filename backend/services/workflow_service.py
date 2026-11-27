"""LangGraph 4-Agent Workflow Coordinator & Adaptive Re-Execution Engine with Live Telemetry."""
import json
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, TypedDict

from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from backend.models import Batch, Company, Order, Product, Warehouse, WorkflowRun
from backend.services.ml_service import get_ml_service
from backend.services.realtime_service import realtime_manager
from backend.services.routing_service import compute_route


RISK_RANK = {"Low Risk": 0, "Medium Risk": 1, "High Risk": 2}


class LogisticsWorkflowState(TypedDict, total=False):
    order_id: Optional[int]
    order_code: Optional[str]
    company_id: int
    retailer_id: Optional[int]
    product_category: str
    quantity_cartons: int
    order_date: str
    destination_node: str
    routing_algorithm: str
    trigger_reason: str
    emit_live_events: bool
    candidate_batches_override: Optional[List[Dict[str, Any]]]
    demand_forecast: Dict[str, Any]
    spoilage_assessments: List[Dict[str, Any]]
    allocation_result: Dict[str, Any]
    route_result: Dict[str, Any]
    execution_trace: List[Dict[str, Any]]


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _emit_step(state: LogisticsWorkflowState, step_entry: Dict[str, Any]) -> None:
    if not state.get("emit_live_events", True):
        return
    rooms = [f"company:{state['company_id']}", "admin"]
    if state.get("retailer_id"):
        rooms.append(f"retailer:{state['retailer_id']}")
    realtime_manager.emit_sync(
        "agent.step",
        {
            "order_id": state.get("order_id"),
            "order_code": state.get("order_code"),
            "step": step_entry["step"],
            "agent": step_entry["agent"],
            "status": step_entry["status"],
            "summary": step_entry["summary"],
        },
        rooms=rooms,
    )


def _build_workflow_graph(db: Session):
    """Compile the LangGraph StateGraph coordinating the 4 specialized agents."""
    ml = get_ml_service()

    def demand_prediction_agent(state: LogisticsWorkflowState) -> Dict[str, Any]:
        """Agent 1: Forecasts 7-day demand for the ordered dairy product category."""
        order_dt = date.fromisoformat(state["order_date"])
        forecast = ml.predict_demand_horizon(
            product_category=state["product_category"],
            start_date=order_dt,
            horizon_days=7,
        )
        entry = {
            "step": 1,
            "agent": "Agent 1: Demand Prediction Agent",
            "status": "completed",
            "timestamp": _utc_iso(),
            "summary": (
                f"Forecasted 7-day demand for {state['product_category']}: "
                f"avg {forecast['average_daily_demand']} units/day "
                f"({forecast['predicted_weekly_demand_units']} units/week) "
                f"using {forecast['model_used']}."
            ),
        }
        _emit_step(state, entry)
        trace = list(state.get("execution_trace", []))
        trace.append(entry)
        return {"demand_forecast": forecast, "execution_trace": trace}

    def spoilage_risk_agent(state: LogisticsWorkflowState) -> Dict[str, Any]:
        """Agent 2: Evaluates batch-level spoilage risk across the selected company's warehouses."""
        today = date.today()
        assessments: List[Dict[str, Any]] = []
        override = state.get("candidate_batches_override")

        if override is not None:
            for item in override:
                pred = ml.predict_spoilage_operational(
                    product_category=item["product_category"],
                    storage_temp_c=float(item["storage_temp_c"]),
                    storage_duration_days=int(item["storage_duration_days"]),
                    days_until_expiry=int(item["days_until_expiry"]),
                    shelf_life_days=int(item["shelf_life_days"]),
                    is_simulated_temp=bool(item.get("is_simulated_temp", True)),
                )
                assessments.append(
                    {
                        "batch_id": item.get("batch_id"),
                        "batch_code": item["batch_code"],
                        "warehouse_id": item.get("warehouse_id"),
                        "warehouse_code": item["warehouse_code"],
                        "warehouse_name": item["warehouse_name"],
                        "warehouse_node": item["warehouse_node"],
                        "warehouse_lat": item.get("warehouse_lat"),
                        "warehouse_lon": item.get("warehouse_lon"),
                        "quantity_cartons": int(item["quantity_cartons"]),
                        "expiry_date": item["expiry_date"],
                        "days_until_expiry": int(item["days_until_expiry"]),
                        "storage_duration_days": int(item["storage_duration_days"]),
                        "storage_temp_c": float(item["storage_temp_c"]),
                        "is_simulated_temp": bool(item.get("is_simulated_temp", True)),
                        "status": "Expired" if int(item["days_until_expiry"]) <= 0 else item.get("status", "Available"),
                        "risk_level": pred["risk_level"],
                        "probabilities": pred["probabilities"],
                        "temp_deviation_c": pred["temp_deviation_c"],
                        "model_used": pred["model_used"],
                    }
                )
        else:
            batches = (
                db.query(Batch)
                .join(Product, Batch.product_id == Product.id)
                .join(Warehouse, Batch.warehouse_id == Warehouse.id)
                .filter(
                    Batch.company_id == state["company_id"],
                    Product.category == state["product_category"],
                )
                .all()
            )
            for b in batches:
                storage_duration = max(0, (today - b.mfg_date).days)
                days_until_expiry = (b.expiry_date - today).days
                shelf_life = max(1, (b.expiry_date - b.mfg_date).days)
                pred = ml.predict_spoilage_operational(
                    product_category=b.product.category,
                    storage_temp_c=float(b.storage_temp_c),
                    storage_duration_days=storage_duration,
                    days_until_expiry=days_until_expiry,
                    shelf_life_days=shelf_life,
                    is_simulated_temp=bool(b.is_simulated_temp),
                )
                b.last_risk_level = pred["risk_level"]
                b.last_risk_probs_json = json.dumps(pred["probabilities"])
                if days_until_expiry <= 0 and b.status == "Available":
                    b.status = "Expired"
                assessments.append(
                    {
                        "batch_id": b.id,
                        "batch_code": b.batch_code,
                        "warehouse_id": b.warehouse_id,
                        "warehouse_code": b.warehouse.code,
                        "warehouse_name": b.warehouse.name,
                        "warehouse_node": b.warehouse.graph_node,
                        "warehouse_lat": b.warehouse.lat,
                        "warehouse_lon": b.warehouse.lon,
                        "quantity_cartons": int(b.quantity_cartons),
                        "expiry_date": b.expiry_date.isoformat(),
                        "days_until_expiry": days_until_expiry,
                        "storage_duration_days": storage_duration,
                        "storage_temp_c": float(b.storage_temp_c),
                        "is_simulated_temp": bool(b.is_simulated_temp),
                        "status": b.status,
                        "risk_level": pred["risk_level"],
                        "probabilities": pred["probabilities"],
                        "temp_deviation_c": pred["temp_deviation_c"],
                        "model_used": pred["model_used"],
                    }
                )
            db.flush()

        high_count = sum(1 for a in assessments if a["risk_level"] == "High Risk")
        med_count = sum(1 for a in assessments if a["risk_level"] == "Medium Risk")
        low_count = sum(1 for a in assessments if a["risk_level"] == "Low Risk")

        entry = {
            "step": 2,
            "agent": "Agent 2: Spoilage Risk Prediction Agent",
            "status": "completed",
            "timestamp": _utc_iso(),
            "summary": (
                f"Evaluated {len(assessments)} {state['product_category']} batch(es) "
                f"via Cold-Chain Telemetry: {low_count} Low Risk, {med_count} Medium Risk, {high_count} High Risk."
            ),
        }
        _emit_step(state, entry)
        trace = list(state.get("execution_trace", []))
        trace.append(entry)
        return {"spoilage_assessments": assessments, "execution_trace": trace}

    def order_allocation_agent(state: LogisticsWorkflowState) -> Dict[str, Any]:
        """Agent 3: Rule-based FEFO allocation subject to stock sufficiency and High-Risk exclusion."""
        qty_needed = int(state["quantity_cartons"])
        dest_node = state["destination_node"]
        algo = state.get("routing_algorithm", "dijkstra")
        assessments = state.get("spoilage_assessments", [])

        eligible: List[Dict[str, Any]] = []
        rejected_notes: List[str] = []
        warehouse_statuses: List[Dict[str, Any]] = []

        for a in assessments:
            status_tag = "other"
            if a["status"] != "Available":
                rejected_notes.append(f"{a['warehouse_code']} ({a['batch_code']}): excluded (status={a['status']}).")
                status_tag = "excluded"
            elif a["days_until_expiry"] <= 0:
                rejected_notes.append(f"{a['warehouse_code']} ({a['batch_code']}): excluded (expired).")
                status_tag = "high_risk"
            elif a["risk_level"] == "High Risk":
                rejected_notes.append(
                    f"{a['warehouse_code']} ({a['batch_code']}): disqualified due to High Spoilage Risk "
                    f"({a['storage_temp_c']}°C, {a['days_until_expiry']}d left)."
                )
                status_tag = "high_risk"
            elif a["quantity_cartons"] <= 0:
                rejected_notes.append(f"{a['warehouse_code']} ({a['batch_code']}): excluded (0 cartons available).")
                status_tag = "excluded"
            else:
                route_preview = compute_route(db, a["warehouse_node"], dest_node, algo, use_osm=False)
                dist_km = route_preview.get("total_distance_km")
                dist_sort = float(dist_km) if dist_km is not None else 999999.0
                candidate = dict(a)
                candidate["route_distance_km"] = dist_km
                candidate["_dist_sort"] = dist_sort
                eligible.append(candidate)

            warehouse_statuses.append(
                {
                    "warehouse_code": a["warehouse_code"],
                    "warehouse_name": a["warehouse_name"],
                    "batch_code": a["batch_code"],
                    "lat": a.get("warehouse_lat"),
                    "lon": a.get("warehouse_lon"),
                    "risk_level": a["risk_level"],
                    "quantity_cartons": a["quantity_cartons"],
                    "map_role": status_tag,
                }
            )

        eligible.sort(
            key=lambda x: (
                x["days_until_expiry"],
                RISK_RANK.get(x["risk_level"], 9),
                x["_dist_sort"],
            )
        )

        single_candidates = [c for c in eligible if c["quantity_cartons"] >= qty_needed]
        for c in eligible:
            if c["quantity_cartons"] < qty_needed:
                rejected_notes.append(
                    f"{c['warehouse_code']} ({c['batch_code']}): insufficient single-warehouse stock "
                    f"({c['quantity_cartons']} < {qty_needed} cartons)."
                )

        if single_candidates:
            winner = single_candidates[0]
            for ws in warehouse_statuses:
                if ws["warehouse_code"] == winner["warehouse_code"] and ws["batch_code"] == winner["batch_code"]:
                    ws["map_role"] = "selected"
            other_notes = " ".join(rejected_notes)
            explanation = (
                f"Selected {winner['warehouse_name']} ({winner['warehouse_code']}) — Batch {winner['batch_code']} "
                f"using FEFO rule: {winner['quantity_cartons']} cartons available (covers {qty_needed}), "
                f"expires in {winner['days_until_expiry']} day(s) ({winner['expiry_date']}), "
                f"spoilage risk is {winner['risk_level']} at {winner['storage_temp_c']}°C."
            )
            if other_notes:
                explanation += f" Other evaluations: {other_notes}"

            allocation = {
                "status": "ALLOCATED",
                "mode": "SINGLE_WAREHOUSE",
                "warehouse_id": winner["warehouse_id"],
                "warehouse_code": winner["warehouse_code"],
                "warehouse_name": winner["warehouse_name"],
                "warehouse_node": winner["warehouse_node"],
                "batch_id": winner["batch_id"],
                "batch_code": winner["batch_code"],
                "batch_expiry_date": winner["expiry_date"],
                "batch_risk_level": winner["risk_level"],
                "allocated_quantity": qty_needed,
                "split_plan": [
                    {
                        "warehouse_id": winner["warehouse_id"],
                        "warehouse_code": winner["warehouse_code"],
                        "warehouse_name": winner["warehouse_name"],
                        "warehouse_node": winner["warehouse_node"],
                        "batch_id": winner["batch_id"],
                        "batch_code": winner["batch_code"],
                        "quantity_cartons": qty_needed,
                        "expiry_date": winner["expiry_date"],
                        "risk_level": winner["risk_level"],
                    }
                ],
                "warehouse_map_markers": warehouse_statuses,
                "explanation": explanation,
                "rejected_notes": rejected_notes,
            }
        else:
            total_eligible_qty = sum(c["quantity_cartons"] for c in eligible)
            if total_eligible_qty >= qty_needed and eligible:
                remaining = qty_needed
                split_plan = []
                for c in eligible:
                    if remaining <= 0:
                        break
                    take = min(c["quantity_cartons"], remaining)
                    split_plan.append(
                        {
                            "warehouse_id": c["warehouse_id"],
                            "warehouse_code": c["warehouse_code"],
                            "warehouse_name": c["warehouse_name"],
                            "warehouse_node": c["warehouse_node"],
                            "batch_id": c["batch_id"],
                            "batch_code": c["batch_code"],
                            "quantity_cartons": take,
                            "expiry_date": c["expiry_date"],
                            "risk_level": c["risk_level"],
                        }
                    )
                    for ws in warehouse_statuses:
                        if ws["warehouse_code"] == c["warehouse_code"] and ws["batch_code"] == c["batch_code"]:
                            ws["map_role"] = "selected"
                    remaining -= take

                primary = split_plan[0]
                legs_desc = ", ".join(
                    f"{leg['warehouse_code']}/{leg['batch_code']} ({leg['quantity_cartons']} cartons)"
                    for leg in split_plan
                )
                explanation = (
                    f"No single warehouse held {qty_needed} safe cartons. Computed FEFO Split Allocation Plan: "
                    f"{legs_desc}. Primary dispatch from {primary['warehouse_name']} ({primary['warehouse_code']})."
                )
                if rejected_notes:
                    explanation += f" Notes: {' '.join(rejected_notes)}"

                allocation = {
                    "status": "ALLOCATED_SPLIT",
                    "mode": "SPLIT_WAREHOUSE",
                    "warehouse_id": primary["warehouse_id"],
                    "warehouse_code": primary["warehouse_code"],
                    "warehouse_name": primary["warehouse_name"],
                    "warehouse_node": primary["warehouse_node"],
                    "batch_id": primary["batch_id"],
                    "batch_code": primary["batch_code"],
                    "batch_expiry_date": primary["expiry_date"],
                    "batch_risk_level": primary["risk_level"],
                    "allocated_quantity": qty_needed,
                    "split_plan": split_plan,
                    "warehouse_map_markers": warehouse_statuses,
                    "explanation": explanation,
                    "rejected_notes": rejected_notes,
                }
            else:
                explanation = (
                    f"INSUFFICIENT_STOCK: Requested {qty_needed} cartons of {state['product_category']}, "
                    f"but only {total_eligible_qty} safe (non-High-Risk, non-expired) cartons exist across "
                    f"all company warehouses. Manual replenishment or review required."
                )
                if rejected_notes:
                    explanation += f" Details: {' '.join(rejected_notes)}"
                allocation = {
                    "status": "INSUFFICIENT_STOCK",
                    "mode": "NONE",
                    "warehouse_id": None,
                    "warehouse_code": None,
                    "warehouse_name": None,
                    "warehouse_node": None,
                    "batch_id": None,
                    "batch_code": None,
                    "batch_expiry_date": None,
                    "batch_risk_level": None,
                    "allocated_quantity": 0,
                    "split_plan": [],
                    "warehouse_map_markers": warehouse_statuses,
                    "explanation": explanation,
                    "rejected_notes": rejected_notes,
                }

        entry = {
            "step": 3,
            "agent": "Agent 3: Order Allocation Agent (FEFO)",
            "status": "completed" if allocation["status"] != "INSUFFICIENT_STOCK" else "needs_review",
            "timestamp": _utc_iso(),
            "summary": allocation["explanation"],
        }
        _emit_step(state, entry)
        trace = list(state.get("execution_trace", []))
        trace.append(entry)
        return {"allocation_result": allocation, "execution_trace": trace}

    def route_optimization_agent(state: LogisticsWorkflowState) -> Dict[str, Any]:
        """Agent 4: Computes shortest delivery path via NetworkX (Dijkstra/A*) + OSM street geometry."""
        allocation = state.get("allocation_result", {})
        origin_node = allocation.get("warehouse_node")
        dest_node = state["destination_node"]
        algo = state.get("routing_algorithm", "dijkstra")

        if not origin_node:
            route = {
                "status": "SKIPPED",
                "route_source": "networkx_graph",
                "algorithm": algo,
                "message": "Route calculation skipped because no eligible warehouse could be allocated.",
                "path_nodes": [],
                "coordinates": [],
                "geometry_coords": [],
                "node_details": [],
                "distance_km": None,
                "total_distance_km": None,
                "estimated_travel_minutes": None,
            }
            summary = "Skipped routing — order requires stock review."
        else:
            route = compute_route(db, origin_node, dest_node, algo)
            if allocation.get("mode") == "SPLIT_WAREHOUSE" and len(allocation.get("split_plan", [])) > 1:
                route["split_routes"] = [
                    {
                        "warehouse_code": leg["warehouse_code"],
                        "batch_code": leg["batch_code"],
                        "quantity_cartons": leg["quantity_cartons"],
                        "route": compute_route(db, leg["warehouse_node"], dest_node, algo),
                    }
                    for leg in allocation["split_plan"]
                ]
            summary = (
                f"Computed {route.get('algorithm_label', algo)} path ({route.get('route_source')}) "
                f"from {origin_node} to {dest_node}: "
                f"{' -> '.join(route.get('path_nodes', []))} "
                f"({route.get('total_distance_km')} km, ~{route.get('estimated_travel_minutes')} min at 40 km/h; no live traffic)."
            )

        entry = {
            "step": 4,
            "agent": "Agent 4: Route Optimization Agent",
            "status": "completed" if route.get("status") == "OK" else "skipped",
            "timestamp": _utc_iso(),
            "summary": summary,
        }
        _emit_step(state, entry)
        trace = list(state.get("execution_trace", []))
        trace.append(entry)
        return {"route_result": route, "execution_trace": trace}

    graph = StateGraph(LogisticsWorkflowState)
    graph.add_node("demand_prediction_agent", demand_prediction_agent)
    graph.add_node("spoilage_risk_agent", spoilage_risk_agent)
    graph.add_node("order_allocation_agent", order_allocation_agent)
    graph.add_node("route_optimization_agent", route_optimization_agent)

    graph.set_entry_point("demand_prediction_agent")
    graph.add_edge("demand_prediction_agent", "spoilage_risk_agent")
    graph.add_edge("spoilage_risk_agent", "order_allocation_agent")
    graph.add_edge("order_allocation_agent", "route_optimization_agent")
    graph.add_edge("route_optimization_agent", END)

    return graph.compile()


def run_order_workflow(
    db: Session,
    order: Order,
    routing_algorithm: str = "dijkstra",
    trigger_reason: str = "New order placed",
    emit_live_events: bool = True,
) -> Dict[str, Any]:
    """Execute the 4-Agent LangGraph Workflow Coordinator for a persisted Order."""
    compiled = _build_workflow_graph(db)
    initial_state: LogisticsWorkflowState = {
        "order_id": order.id,
        "order_code": order.order_code,
        "company_id": order.company_id,
        "retailer_id": order.retailer_id,
        "product_category": order.product_category,
        "quantity_cartons": order.quantity_cartons,
        "order_date": order.order_date.isoformat(),
        "destination_node": order.delivery_node,
        "routing_algorithm": routing_algorithm,
        "trigger_reason": trigger_reason,
        "emit_live_events": emit_live_events,
        "execution_trace": [
            {
                "step": 0,
                "agent": "LangGraph Workflow Coordinator",
                "status": "started",
                "timestamp": _utc_iso(),
                "summary": f"Orchestrating 4 specialized agents for {order.order_code} ({trigger_reason}).",
            }
        ],
    }
    final_state = compiled.invoke(initial_state)

    alloc = final_state["allocation_result"]
    route = final_state["route_result"]
    demand = final_state["demand_forecast"]
    trace = final_state["execution_trace"]

    order.allocated_warehouse_id = alloc.get("warehouse_id")
    order.allocated_batch_id = alloc.get("batch_id")
    order.allocation_reason = alloc.get("explanation")
    order.allocation_plan_json = json.dumps(alloc)
    order.demand_prediction_json = json.dumps(demand)
    order.route_json = json.dumps(route)
    order.workflow_trace_json = json.dumps(trace)

    if order.order_status not in ("Dispatched", "Delivered"):
        order.order_status = "Allocated" if alloc["status"] in ("ALLOCATED", "ALLOCATED_SPLIT") else "Needs Review"

    run_record = WorkflowRun(
        order_id=order.id,
        trigger_reason=trigger_reason,
        routing_algorithm=routing_algorithm,
        summary_json=json.dumps(
            {
                "allocation_status": alloc["status"],
                "warehouse_code": alloc.get("warehouse_code"),
                "batch_code": alloc.get("batch_code"),
                "distance_km": route.get("total_distance_km"),
            }
        ),
    )
    db.add(run_record)
    db.commit()
    db.refresh(order)

    return {
        "coordinator": "LangGraph StateGraph (Workflow Coordinator)",
        "order_id": order.id,
        "order_code": order.order_code,
        "order_status": order.order_status,
        "trigger_reason": trigger_reason,
        "demand_forecast": demand,
        "spoilage_assessments": final_state["spoilage_assessments"],
        "allocation_result": alloc,
        "route_result": route,
        "execution_trace": trace,
    }


def _order_snapshot(order: Order) -> Dict[str, Any]:
    route = json.loads(order.route_json) if order.route_json else {}
    alloc = json.loads(order.allocation_plan_json) if order.allocation_plan_json else {}
    return {
        "order_status": order.order_status,
        "warehouse_code": alloc.get("warehouse_code"),
        "warehouse_name": alloc.get("warehouse_name"),
        "batch_code": alloc.get("batch_code"),
        "allocation_mode": alloc.get("mode"),
        "route_path": route.get("path_nodes", []),
        "route_distance_km": route.get("total_distance_km"),
        "estimated_travel_minutes": route.get("estimated_travel_minutes"),
    }


def trigger_adaptive_reexecution_for_batch(
    db: Session,
    batch: Batch,
    trigger_reason: str,
    routing_algorithm: str = "dijkstra",
) -> List[Dict[str, Any]]:
    """Automatically re-run LangGraph for active orders affected by a batch change & emit WebSocket events."""
    product_category = batch.product.category
    active_orders = (
        db.query(Order)
        .filter(
            Order.company_id == batch.company_id,
            Order.product_category == product_category,
            Order.order_status.in_(["Pending", "Allocated", "Needs Review"]),
        )
        .all()
    )

    updates: List[Dict[str, Any]] = []
    for order in active_orders:
        before = _order_snapshot(order)
        run_order_workflow(
            db,
            order,
            routing_algorithm=routing_algorithm,
            trigger_reason=trigger_reason,
            emit_live_events=True,
        )
        after = _order_snapshot(order)
        changed = (
            before["warehouse_code"] != after["warehouse_code"]
            or before["batch_code"] != after["batch_code"]
            or before["order_status"] != after["order_status"]
            or before["route_distance_km"] != after["route_distance_km"]
        )
        item = {
            "order_id": order.id,
            "order_code": order.order_code,
            "before": before,
            "after": after,
            "changed": changed,
        }
        updates.append(item)

        # Emit real-time order.adapted event to Company + Admin (full diff) and Retailer (warehouse-abstracted diff)
        realtime_manager.emit_sync(
            "order.adapted",
            {
                "order_id": order.id,
                "order_code": order.order_code,
                "trigger_reason": trigger_reason,
                "changed": changed,
                "before": before,
                "after": after,
            },
            rooms=[f"company:{order.company_id}", "admin"],
        )
        realtime_manager.emit_sync(
            "order.adapted",
            {
                "order_id": order.id,
                "order_code": order.order_code,
                "trigger_reason": "Cold-chain supplier inventory & route updated adaptively",
                "changed": changed,
                "before": {
                    "order_status": before["order_status"],
                    "route_distance_km": before["route_distance_km"],
                    "estimated_travel_minutes": before["estimated_travel_minutes"],
                },
                "after": {
                    "order_status": after["order_status"],
                    "route_distance_km": after["route_distance_km"],
                    "estimated_travel_minutes": after["estimated_travel_minutes"],
                },
            },
            rooms=[f"retailer:{order.retailer_id}"],
        )

    return updates


def run_integrated_experiment(db: Session, routing_algorithm: str = "dijkstra") -> Dict[str, Any]:
    """Execute Proposal Section 4.11 Integrated Adaptive Experiment non-destructively."""
    today = date.today()
    company = db.query(Company).filter(Company.code == "COMP-ABC").first()
    company_id = company.id if company else 1
    compiled = _build_workflow_graph(db)

    baseline_batches = [
        {
            "batch_id": None,
            "batch_code": "MILK-A01",
            "warehouse_id": None,
            "warehouse_code": "WH-A",
            "warehouse_name": "Warehouse A (North Hub)",
            "warehouse_node": "WH_A",
            "warehouse_lat": 28.4212,
            "warehouse_lon": 70.2989,
            "product_category": "Milk",
            "quantity_cartons": 60,
            "storage_temp_c": 3.0,
            "storage_duration_days": 2,
            "days_until_expiry": 15,
            "shelf_life_days": 17,
            "expiry_date": (today.fromordinal(today.toordinal() + 15)).isoformat(),
            "is_simulated_temp": True,
            "status": "Available",
        },
        {
            "batch_id": None,
            "batch_code": "MILK-B01",
            "warehouse_id": None,
            "warehouse_code": "WH-B",
            "warehouse_name": "Warehouse B (Central Cold Hub)",
            "warehouse_node": "WH_B",
            "warehouse_lat": 28.4310,
            "warehouse_lon": 70.3150,
            "product_category": "Milk",
            "quantity_cartons": 150,
            "storage_temp_c": 3.2,
            "storage_duration_days": 3,
            "days_until_expiry": 7,
            "shelf_life_days": 10,
            "expiry_date": (today.fromordinal(today.toordinal() + 7)).isoformat(),
            "is_simulated_temp": True,
            "status": "Available",
        },
        {
            "batch_id": None,
            "batch_code": "MILK-C01",
            "warehouse_id": None,
            "warehouse_code": "WH-C",
            "warehouse_name": "Warehouse C (South Depot)",
            "warehouse_node": "WH_C",
            "warehouse_lat": 28.4050,
            "warehouse_lon": 70.3300,
            "product_category": "Milk",
            "quantity_cartons": 120,
            "storage_temp_c": 14.5,
            "storage_duration_days": 8,
            "days_until_expiry": 2,
            "shelf_life_days": 10,
            "expiry_date": (today.fromordinal(today.toordinal() + 2)).isoformat(),
            "is_simulated_temp": True,
            "status": "Available",
        },
    ]

    adaptive_batches = [
        dict(baseline_batches[0], quantity_cartons=130),
        dict(baseline_batches[1], storage_temp_c=15.0),
        dict(baseline_batches[2]),
    ]

    run1 = compiled.invoke(
        {
            "order_id": None,
            "company_id": company_id,
            "product_category": "Milk",
            "quantity_cartons": 100,
            "order_date": today.isoformat(),
            "destination_node": "SUPERMARKET_1",
            "routing_algorithm": routing_algorithm,
            "trigger_reason": "Integrated Experiment — Run 1 (Baseline)",
            "emit_live_events": False,
            "candidate_batches_override": baseline_batches,
            "execution_trace": [],
        }
    )

    run2 = compiled.invoke(
        {
            "order_id": None,
            "company_id": company_id,
            "product_category": "Milk",
            "quantity_cartons": 100,
            "order_date": today.isoformat(),
            "destination_node": "SUPERMARKET_1",
            "routing_algorithm": routing_algorithm,
            "trigger_reason": "Integrated Experiment — Run 2 (Cooling Failure on WH-B + WH-A Restock)",
            "emit_live_events": False,
            "candidate_batches_override": adaptive_batches,
            "execution_trace": [],
        }
    )

    return {
        "experiment_title": "Proposal Integrated Adaptive Multi-Agent Experiment (100 Cartons Milk)",
        "is_simulated_data": True,
        "coordinator": "LangGraph StateGraph (Workflow Coordinator)",
        "run_1_baseline": {
            "scenario": "Baseline: WH-A (60 cartons, 3.0°C, 15d), WH-B (150 cartons, 3.2°C, 7d), WH-C (120 cartons, 14.5°C, 2d)",
            "demand_forecast": run1["demand_forecast"],
            "spoilage_assessments": run1["spoilage_assessments"],
            "allocation_result": run1["allocation_result"],
            "route_result": run1["route_result"],
            "execution_trace": run1["execution_trace"],
        },
        "run_2_adaptive": {
            "scenario": "Adaptive Trigger: WH-B cooling failure (15.0°C -> High Risk) & WH-A restocked to 130 cartons",
            "demand_forecast": run2["demand_forecast"],
            "spoilage_assessments": run2["spoilage_assessments"],
            "allocation_result": run2["allocation_result"],
            "route_result": run2["route_result"],
            "execution_trace": run2["execution_trace"],
        },
        "diff": {
            "warehouse_shifted": f"{run1['allocation_result']['warehouse_code']} -> {run2['allocation_result']['warehouse_code']}",
            "batch_shifted": f"{run1['allocation_result']['batch_code']} -> {run2['allocation_result']['batch_code']}",
            "distance_change_km": round(
                (run2["route_result"]["total_distance_km"] or 0) - (run1["route_result"]["total_distance_km"] or 0),
                2,
            ),
            "route_run_1": run1["route_result"]["path_nodes"],
            "route_run_2": run2["route_result"]["path_nodes"],
        },
    }
