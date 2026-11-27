"""Road-network routing service: NetworkX (Dijkstra & A* Haversine) + OpenStreetMap OSRM geometry."""
import heapq
import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
import networkx as nx
from sqlalchemy.orm import Session

from backend.config import (
    DISABLE_EXTERNAL_OSM,
    OSRM_BASE_URL,
    OSRM_TIMEOUT_SECONDS,
    PROTOTYPE_AVG_SPEED_KMH,
)
from backend.models import RoadEdge, RoadNode


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two geographic coordinates."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def build_road_graph(db: Session) -> Tuple[nx.Graph, Dict[str, Dict[str, Any]]]:
    """Construct a weighted NetworkX graph from persisted RoadNode and RoadEdge records."""
    graph = nx.Graph()
    nodes_map: Dict[str, Dict[str, Any]] = {}

    for node in db.query(RoadNode).all():
        info = {
            "node_id": node.node_id,
            "label": node.label,
            "node_type": node.node_type,
            "lat": node.lat,
            "lon": node.lon,
        }
        nodes_map[node.node_id] = info
        graph.add_node(node.node_id, **info)

    for edge in db.query(RoadEdge).all():
        graph.add_edge(edge.source_node, edge.target_node, weight=float(edge.distance_km))

    return graph, nodes_map


def _connect_node_to_nearest_anchor(db: Session, node_id: str, label: str, node_type: str, lat: float, lon: float) -> str:
    existing = db.query(RoadNode).filter(RoadNode.node_id == node_id).first()
    if not existing:
        db.add(RoadNode(node_id=node_id, label=label, node_type=node_type, lat=lat, lon=lon))
        db.flush()
    else:
        existing.lat = lat
        existing.lon = lon
        existing.label = label
        db.flush()

    has_edge = (
        db.query(RoadEdge)
        .filter((RoadEdge.source_node == node_id) | (RoadEdge.target_node == node_id))
        .first()
    )
    if not has_edge:
        anchors = db.query(RoadNode).filter(RoadNode.node_type == "junction").all()
        if not anchors:
            anchors = db.query(RoadNode).filter(RoadNode.node_id != node_id).all()
        if anchors:
            nearest = min(anchors, key=lambda j: haversine_km(lat, lon, j.lat, j.lon))
            dist = max(0.8, round(haversine_km(lat, lon, nearest.lat, nearest.lon) * 1.25, 2))
            db.add(RoadEdge(source_node=node_id, target_node=nearest.node_id, distance_km=dist))
            db.flush()
    return node_id


def ensure_warehouse_connected_to_graph(
    db: Session,
    node_id: str,
    label: str,
    lat: float,
    lon: float,
) -> str:
    """Ensure a newly created warehouse node exists in RoadNode and connects to the nearest junction."""
    return _connect_node_to_nearest_anchor(db, node_id, label, "warehouse", lat, lon)


def ensure_supermarket_connected_to_graph(
    db: Session,
    node_id: str,
    label: str,
    lat: float,
    lon: float,
) -> str:
    """Ensure a custom retailer GPS location exists in RoadNode and connects to the nearest junction."""
    return _connect_node_to_nearest_anchor(db, node_id, label, "supermarket", lat, lon)


def _count_expanded_dijkstra(graph: nx.Graph, source: str, target: str) -> int:
    pq: List[Tuple[float, str]] = [(0.0, source)]
    visited: set[str] = set()
    expanded = 0
    while pq:
        d, u = heapq.heappop(pq)
        if u in visited:
            continue
        visited.add(u)
        expanded += 1
        if u == target:
            break
        for v, data in graph[u].items():
            if v not in visited:
                heapq.heappush(pq, (d + float(data.get("weight", 1.0)), v))
    return expanded


def _count_expanded_astar(graph: nx.Graph, source: str, target: str, heuristic) -> int:
    pq: List[Tuple[float, float, str]] = [(heuristic(source, target), 0.0, source)]
    visited: set[str] = set()
    expanded = 0
    while pq:
        _, g, u = heapq.heappop(pq)
        if u in visited:
            continue
        visited.add(u)
        expanded += 1
        if u == target:
            break
        for v, data in graph[u].items():
            if v not in visited:
                ng = g + float(data.get("weight", 1.0))
                heapq.heappush(pq, (ng + heuristic(v, target), ng, v))
    return expanded


def _fetch_osrm_geometry(
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
) -> Optional[Tuple[List[List[float]], float]]:
    """Fetch real street-level geometry from OpenStreetMap OSRM with strict timeout & silent fallback."""
    if DISABLE_EXTERNAL_OSM or os.getenv("PYTEST_CURRENT_TEST"):
        return None
    url = f"{OSRM_BASE_URL}/{origin_lon:.6f},{origin_lat:.6f};{dest_lon:.6f},{dest_lat:.6f}"
    try:
        with httpx.Client(timeout=OSRM_TIMEOUT_SECONDS) as client:
            resp = client.get(url, params={"overview": "full", "geometries": "geojson"})
            if resp.status_code != 200:
                return None
            data = resp.json()
            routes = data.get("routes") or []
            if not routes:
                return None
            r0 = routes[0]
            coords_lonlat = r0.get("geometry", {}).get("coordinates") or []
            if len(coords_lonlat) < 2:
                return None
            # Convert GeoJSON [lon, lat] -> Leaflet [lat, lon]
            geometry_coords = [[round(float(lat), 6), round(float(lon), 6)] for lon, lat in coords_lonlat]
            distance_km = round(float(r0.get("distance", 0.0)) / 1000.0, 2)
            return geometry_coords, distance_km
    except Exception:
        return None


def compute_route(
    db: Session,
    origin_node: str,
    destination_node: str,
    algorithm: str = "dijkstra",
    use_osm: bool = True,
) -> Dict[str, Any]:
    """Compute shortest delivery path using Dijkstra/A* + optional OpenStreetMap OSRM street geometry."""
    algo = algorithm.lower().strip()
    if algo not in ("dijkstra", "astar"):
        algo = "dijkstra"

    graph, nodes_map = build_road_graph(db)

    if origin_node not in graph or destination_node not in graph:
        return {
            "status": "NO_PATH",
            "error": f"Unknown graph node: origin={origin_node}, destination={destination_node}",
            "algorithm": algo,
            "route_source": "networkx_graph",
            "path_nodes": [],
            "coordinates": [],
            "geometry_coords": [],
            "node_details": [],
            "distance_km": None,
            "total_distance_km": None,
            "estimated_travel_minutes": None,
            "speed_assumption_kmh": PROTOTYPE_AVG_SPEED_KMH,
            "traffic_disclaimer": "Estimated transit time at 40 km/h urban cold-truck speed.",
        }

    def heuristic(u: str, v: str) -> float:
        nu = nodes_map.get(u)
        nv = nodes_map.get(v)
        if not nu or not nv:
            return 0.0
        return haversine_km(nu["lat"], nu["lon"], nv["lat"], nv["lon"])

    try:
        t0 = time.perf_counter()
        dijk_path = nx.dijkstra_path(graph, origin_node, destination_node, weight="weight")
        dijk_dist = float(nx.dijkstra_path_length(graph, origin_node, destination_node, weight="weight"))
        dijk_ms = (time.perf_counter() - t0) * 1000.0
        dijk_expanded = _count_expanded_dijkstra(graph, origin_node, destination_node)

        t1 = time.perf_counter()
        astar_path = nx.astar_path(graph, origin_node, destination_node, heuristic=heuristic, weight="weight")
        astar_dist = float(nx.astar_path_length(graph, origin_node, destination_node, heuristic=heuristic, weight="weight"))
        astar_ms = (time.perf_counter() - t1) * 1000.0
        astar_expanded = _count_expanded_astar(graph, origin_node, destination_node, heuristic)
    except nx.NetworkXNoPath:
        return {
            "status": "NO_PATH",
            "error": f"No navigable road path between {origin_node} and {destination_node}.",
            "algorithm": algo,
            "route_source": "networkx_graph",
            "path_nodes": [],
            "coordinates": [],
            "geometry_coords": [],
            "node_details": [],
            "distance_km": None,
            "total_distance_km": None,
            "estimated_travel_minutes": None,
            "speed_assumption_kmh": PROTOTYPE_AVG_SPEED_KMH,
            "traffic_disclaimer": "Estimated transit time at 40 km/h urban cold-truck speed.",
        }

    chosen_path = dijk_path if algo == "dijkstra" else astar_path
    graph_dist = round(dijk_dist if algo == "dijkstra" else astar_dist, 2)
    node_details = [nodes_map[n] for n in chosen_path if n in nodes_map]
    graph_coords = [[d["lat"], d["lon"]] for d in node_details]

    # Try real OpenStreetMap street-level geometry with strict 3s timeout & silent fallback
    route_source = "networkx_graph"
    geometry_coords = graph_coords
    final_dist_km = graph_dist

    if use_osm and len(node_details) >= 2:
        start_nd = node_details[0]
        end_nd = node_details[-1]
        osm_res = _fetch_osrm_geometry(start_nd["lat"], start_nd["lon"], end_nd["lat"], end_nd["lon"])
        if osm_res is not None:
            osm_coords, osm_dist_km = osm_res
            route_source = "osm_road_geometry"
            geometry_coords = osm_coords
            if osm_dist_km > 0:
                final_dist_km = osm_dist_km

    est_minutes = round((final_dist_km / PROTOTYPE_AVG_SPEED_KMH) * 60.0, 1)

    comparison = {
        "dijkstra_distance_km": round(dijk_dist, 2),
        "astar_distance_km": round(astar_dist, 2),
        "dijkstra_path": dijk_path,
        "astar_path": astar_path,
        "dijkstra_expanded_nodes": dijk_expanded,
        "astar_expanded_nodes": astar_expanded,
        "dijkstra_runtime_ms": round(dijk_ms, 4),
        "astar_runtime_ms": round(astar_ms, 4),
        "distances_equal": abs(dijk_dist - astar_dist) < 1e-6,
        "paths_identical": dijk_path == astar_path,
    }

    return {
        "status": "OK",
        "route_source": route_source,
        "origin_node": origin_node,
        "destination_node": destination_node,
        "algorithm": algo,
        "algorithm_label": "Dijkstra's Algorithm" if algo == "dijkstra" else "A* Search (Haversine Heuristic)",
        "path_nodes": chosen_path,
        "coordinates": geometry_coords,
        "geometry_coords": geometry_coords,
        "graph_coordinates": graph_coords,
        "node_details": node_details,
        "distance_km": final_dist_km,
        "total_distance_km": final_dist_km,
        "graph_distance_km": graph_dist,
        "estimated_travel_minutes": est_minutes,
        "speed_assumption_kmh": PROTOTYPE_AVG_SPEED_KMH,
        "traffic_disclaimer": "Estimated transit time at 40 km/h urban cold-truck speed.",
        "comparison": comparison,
        "algorithm_comparison": comparison,
    }


def get_delivery_destinations(db: Session) -> List[Dict[str, Any]]:
    nodes = db.query(RoadNode).filter(RoadNode.node_type == "supermarket").all()
    return [
        {
            "node_id": n.node_id,
            "label": n.label,
            "lat": n.lat,
            "lon": n.lon,
        }
        for n in nodes
    ]
