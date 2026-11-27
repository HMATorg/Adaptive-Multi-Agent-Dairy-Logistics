/* Dairy Company Dashboard Controller v2 — Real-Time WebSocket, OSM Maps, CSV Import & Manifests */
const currentUser = API.requireRole(["company", "admin"]);

let ordersCache = [];
let batchesCache = [];
let warehousesCache = [];
let productsCache = [];
let selectedOrderId = null;
let leafletMap = null;
let whPickerMap = null;
let whPickerMarker = null;
let demandChart = null;

document.addEventListener("DOMContentLoaded", () => {
  if (!currentUser) return;
  document.getElementById("user-badge").textContent = currentUser.full_name;
  setDefaultBatchDates();
  bindForms();
  loadCompanyData();
  LiveFeed.loadInitial();
  LiveSocket.connect(handleLiveEvent);
});

function handleLiveEvent(msg) {
  const ev = msg.event;
  const d = msg.data || {};
  if (ev === "order.created") {
    showToast(`New Order ${d.order_code}: ${d.quantity_cartons} cartons ${d.product_category} from ${d.retailer_name}`, "success");
    loadCompanyData();
  } else if (ev === "batch.alert") {
    showToast(`THERMAL RISK ALERT: ${d.batch_code} (${d.warehouse_code}) at ${d.storage_temp_c}°C`, "error");
  } else if (ev === "order.adapted") {
    if (d.changed && d.before && d.after) {
      const banner = document.getElementById("adaptive-banner");
      banner.style.display = "block";
      banner.innerHTML = `<strong>Live Adaptive LangGraph Re-Allocation (${escapeHtml(d.order_code)}):</strong>
        ${escapeHtml(d.trigger_reason || "")} &mdash;
        Warehouse: <code>${escapeHtml(d.before.warehouse_code || "None")} &rarr; ${escapeHtml(d.after.warehouse_code || "Needs Review")}</code>`;
    }
    loadCompanyData();
  } else if (ev === "order.status_changed") {
    loadCompanyData();
  }
}

function setDefaultBatchDates() {
  const today = new Date();
  const exp = new Date(today.getTime() + 14 * 86400000);
  document.getElementById("batch-mfg").value = today.toISOString().slice(0, 10);
  document.getElementById("batch-exp").value = exp.toISOString().slice(0, 10);
}

function switchTab(tabName) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  if (tabName === "analytics") {
    loadDemandForecast();
  }
  if (tabName === "inventory") {
    setTimeout(initWarehousePickerMap, 120);
  }
  if (tabName === "orders" && leafletMap) {
    setTimeout(() => leafletMap.invalidateSize(), 150);
  }
}

function initWarehousePickerMap() {
  const el = document.getElementById("wh-picker-map");
  if (!el || typeof L === "undefined") return;
  if (whPickerMap) {
    whPickerMap.invalidateSize();
    return;
  }
  const initLat = parseFloat(document.getElementById("wh-lat").value) || 28.435;
  const initLon = parseFloat(document.getElementById("wh-lon").value) || 70.322;
  whPickerMap = L.map("wh-picker-map").setView([initLat, initLon], 12);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap",
  }).addTo(whPickerMap);

  whPickerMarker = L.marker([initLat, initLon]).addTo(whPickerMap);
  whPickerMap.on("click", (e) => {
    const { lat, lng } = e.latlng;
    document.getElementById("wh-lat").value = lat.toFixed(5);
    document.getElementById("wh-lon").value = lng.toFixed(5);
    whPickerMarker.setLatLng([lat, lng]);
  });
}

function useMyLocationForWarehouse() {
  if (!navigator.geolocation) {
    showToast("Geolocation unavailable in this browser.", "warn");
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      const lat = pos.coords.latitude;
      const lon = pos.coords.longitude;
      document.getElementById("wh-lat").value = lat.toFixed(5);
      document.getElementById("wh-lon").value = lon.toFixed(5);
      if (whPickerMap && whPickerMarker) {
        whPickerMarker.setLatLng([lat, lon]);
        whPickerMap.setView([lat, lon], 13);
      }
      showToast("Warehouse GPS set to your current location.", "success");
    },
    () => showToast("Location permission denied.", "warn")
  );
}

async function loadCompanyData() {
  try {
    const [summary, profile, warehouses, products, batches, orders, impact] = await Promise.all([
      API.request("/api/company/dashboard-summary"),
      API.request("/api/company/profile"),
      API.request("/api/company/warehouses"),
      API.request("/api/company/products"),
      API.request("/api/company/batches"),
      API.request("/api/company/orders"),
      API.request("/api/impact/summary"),
    ]);

    warehousesCache = warehouses;
    productsCache = products;
    batchesCache = batches;
    ordersCache = orders;

    document.getElementById("company-header-name").textContent = `${summary.company.name} — Operations Dashboard`;
    document.getElementById("prof-name").value = profile.name || "";
    document.getElementById("prof-city").value = profile.city || "";
    document.getElementById("prof-desc").value = profile.description || "";
    document.getElementById("kpi-warehouses").textContent = summary.kpis.total_warehouses;
    document.getElementById("kpi-batches").textContent = summary.kpis.active_batches;
    document.getElementById("kpi-cartons").textContent = `${summary.kpis.total_available_cartons} cartons available`;
    document.getElementById("kpi-high-risk").textContent = summary.kpis.high_risk_batches;
    document.getElementById("kpi-protected").textContent = `${impact.cartons_protected_from_spoilage} cartons`;
    document.getElementById("kpi-roi-meta").textContent = `Saved PKR ${Number(impact.estimated_cost_saved_pkr).toLocaleString()} | FEFO ${impact.fefo_compliance_rate_pct}%`;

    renderWarehouses();
    renderProductDropdown();
    renderProductsTable();
    renderBatches();
    renderOrdersList();

    if (ordersCache.length > 0) {
      const stillExists = ordersCache.find((o) => o.id === selectedOrderId);
      selectOrder(stillExists ? stillExists.id : ordersCache[0].id);
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderWarehouses() {
  const tbody = document.getElementById("warehouses-tbody");
  tbody.innerHTML = warehousesCache
    .map(
      (w) => `
      <tr>
        <td><strong>${escapeHtml(w.code)}</strong></td>
        <td>${escapeHtml(w.name)}</td>
        <td><code>${escapeHtml(w.graph_node)}</code></td>
        <td>${w.batch_count}</td>
        <td>${w.total_cartons}</td>
        <td><button class="btn btn-outline btn-sm" onclick="deleteWarehouse(${w.id}, '${escapeHtml(w.code)}')">Delete</button></td>
      </tr>`
    )
    .join("");

  const select = document.getElementById("batch-warehouse");
  select.innerHTML = warehousesCache
    .map((w) => `<option value="${w.id}">${escapeHtml(w.code)} — ${escapeHtml(w.name)}</option>`)
    .join("");
}

function renderProductsTable() {
  const tbody = document.getElementById("products-tbody");
  if (!tbody) return;
  tbody.innerHTML = productsCache
    .map(
      (p) => `
      <tr>
        <td><span class="badge badge-info">${escapeHtml(p.category)}</span></td>
        <td><strong>${escapeHtml(p.name)}</strong></td>
        <td>PKR ${Number(p.unit_price).toLocaleString()}</td>
        <td>${p.typical_shelf_days}d</td>
        <td><button class="btn btn-outline btn-sm" onclick="deleteProduct(${p.id}, '${escapeHtml(p.name)}')">Delete</button></td>
      </tr>`
    )
    .join("");
}

async function deleteWarehouse(id, code) {
  if (!confirm(`Delete warehouse ${code} and its batches?`)) return;
  try {
    await API.request(`/api/company/warehouses/${id}`, { method: "DELETE" });
    showToast(`Warehouse ${code} deleted.`, "success");
    loadCompanyData();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function deleteProduct(id, name) {
  if (!confirm(`Delete product "${name}"?`)) return;
  try {
    await API.request(`/api/company/products/${id}`, { method: "DELETE" });
    showToast(`Product "${name}" deleted.`, "success");
    loadCompanyData();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function deleteBatch(id, code) {
  if (!confirm(`Delete batch ${code}?`)) return;
  try {
    await API.request(`/api/company/batches/${id}`, { method: "DELETE" });
    showToast(`Batch ${code} deleted.`, "success");
    loadCompanyData();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderProductDropdown() {
  const select = document.getElementById("batch-product");
  select.innerHTML = productsCache
    .map((p) => `<option value="${p.id}">[${escapeHtml(p.category)}] ${escapeHtml(p.name)}</option>`)
    .join("");
}

function renderBatches() {
  const tbody = document.getElementById("batches-tbody");
  tbody.innerHTML = batchesCache
    .map(
      (b) => `
      <tr>
        <td><strong>${escapeHtml(b.batch_code)}</strong></td>
        <td>${escapeHtml(b.warehouse_code)}</td>
        <td><span class="badge badge-info">${escapeHtml(b.product_category)}</span> ${escapeHtml(b.product_name)}</td>
        <td><strong>${b.quantity_cartons}</strong> cartons</td>
        <td>${escapeHtml(b.expiry_date)} <span class="text-muted">(${b.days_until_expiry}d)</span></td>
        <td><strong>${b.storage_temp_c}°C</strong></td>
        <td>${riskBadgeHtml(b.last_risk_level)}</td>
        <td>
          <div class="flex-gap">
            <button class="btn btn-amber btn-sm" onclick="openSimModal(${b.id})">Update Temp / Stock</button>
            <button class="btn btn-outline btn-sm" onclick="deleteBatch(${b.id}, '${escapeHtml(b.batch_code)}')">Delete</button>
          </div>
        </td>
      </tr>`
    )
    .join("");
}

function renderOrdersList() {
  const container = document.getElementById("orders-list");
  const filterEl = document.getElementById("company-order-filter");
  const filterVal = filterEl ? filterEl.value : "ALL";
  const filtered = filterVal === "ALL" ? ordersCache : ordersCache.filter((o) => o.order_status === filterVal);

  if (!filtered.length) {
    container.innerHTML = `<p class="text-muted">No orders matching filter.</p>`;
    return;
  }
  container.innerHTML = filtered
    .map(
      (o) => `
      <div class="order-item ${o.id === selectedOrderId ? "selected" : ""}" onclick="selectOrder(${o.id})">
        <div class="flex-between">
          <strong>${escapeHtml(o.order_code)} &bull; ${escapeHtml(o.product_category)} (${o.quantity_cartons})</strong>
          ${statusBadgeHtml(o.order_status)}
        </div>
        <div class="text-muted mt-1" style="font-size:0.8rem;">
          Retailer: ${escapeHtml(o.retailer_name)} &bull; Total: <strong>PKR ${Number(o.total_amount || 0).toLocaleString()}</strong>
        </div>
        <div class="flex-between mt-1" style="font-size:0.8rem;">
          <span>WH: <strong>${escapeHtml(o.allocated_warehouse_code || "Review")}</strong> (${escapeHtml(o.allocated_batch_code || "-")}) ${o.stock_deducted ? '<span class="badge badge-success">Deducted</span>' : ""}</span>
          ${statusBadgeHtml(o.payment_status)}
        </div>
      </div>`
    )
    .join("");
}

function printSelectedOrderManifest() {
  const order = ordersCache.find((o) => o.id === selectedOrderId);
  if (!order) {
    showToast("Select an order first.", "warn");
    return;
  }
  printDispatchManifest(order);
}

function selectOrder(orderId) {
  selectedOrderId = orderId;
  renderOrdersList();
  const order = ordersCache.find((o) => o.id === orderId);
  if (!order) return;

  document.getElementById("detail-order-title").textContent =
    `${order.order_code}: ${order.quantity_cartons} cartons ${order.product_category} (${order.retailer_name})`;
  document.getElementById("detail-order-sub").textContent =
    `LangGraph Workflow Coordinator -> 4 Specialized Agents | Destination: ${order.delivery_node}`;

  const route = order.route || {};
  const demand = order.demand_prediction || {};
  const alloc = order.allocation_plan || {};
  const trace = order.workflow_trace || [];
  if (route.algorithm) {
    document.getElementById("algo-select").value = route.algorithm;
  }

  const splitHtml =
    alloc.split_plan && alloc.split_plan.length > 1
      ? `<div class="mt-1"><strong>Split Allocation Plan:</strong> ${alloc.split_plan
          .map((s) => `${s.warehouse_code}/${s.batch_code} (${s.quantity_cartons} cartons)`)
          .join(" + ")}</div>`
      : "";

  const cmp = route.algorithm_comparison || route.comparison || {};
  const sourceBadge =
    route.route_source === "osm_road_geometry"
      ? `<span class="badge badge-success">OSM Street Geometry</span>`
      : `<span class="badge badge-info">NetworkX Road Graph</span>`;

  const comparisonHtml = cmp.dijkstra_distance_km != null
    ? `<div class="text-muted mt-1" style="font-size:0.78rem;">
         Dijkstra: <strong>${cmp.dijkstra_distance_km} km</strong> (${cmp.dijkstra_expanded_nodes ?? "-"} nodes, ${cmp.dijkstra_runtime_ms} ms) |
         A* (Haversine): <strong>${cmp.astar_distance_km} km</strong> (${cmp.astar_expanded_nodes ?? "-"} nodes, ${cmp.astar_runtime_ms} ms) |
         Parity: <strong>${cmp.distances_equal ? "Exact Match" : "Differs"}</strong>
       </div>`
    : "";

  document.getElementById("order-detail-body").innerHTML = `
    <div class="flex-between mb-2" style="background:var(--surface-alt);padding:0.85rem;border-radius:8px;border:1px solid var(--border);">
      <div class="flex-gap">
        <span>Order Status:</span>
        <select id="status-order-select" class="form-control" style="width:auto;" onchange="updateOrderStatus(${order.id})">
          ${["Pending", "Allocated", "Dispatched", "Delivered", "Needs Review", "Cancelled"]
            .map((s) => `<option value="${s}" ${order.order_status === s ? "selected" : ""}>${s}</option>`)
            .join("")}
        </select>
        <span>Payment Status:</span>
        <select id="status-payment-select" class="form-control" style="width:auto;" onchange="updateOrderStatus(${order.id})">
          ${["Pending", "Paid", "Unpaid"]
            .map((s) => `<option value="${s}" ${order.payment_status === s ? "selected" : ""}>${s}</option>`)
            .join("")}
        </select>
      </div>
      <div class="flex-gap">
        ${sourceBadge}
        <span class="badge badge-telemetry">Live Cold-Chain</span>
      </div>
    </div>

    <div class="grid-2 mb-2">
      <div style="border:1px solid var(--border);border-radius:8px;padding:0.9rem;">
        <h4 class="mb-1">Agent 3: FEFO Allocation Decision</h4>
        <div>Warehouse: <strong>${escapeHtml(order.allocated_warehouse_name || "Unallocated")}</strong> (${escapeHtml(order.allocated_warehouse_code || "-")})</div>
        <div>Batch: <strong>${escapeHtml(order.allocated_batch_code || "-")}</strong> &bull; Mode: <span class="badge badge-info">${escapeHtml(alloc.mode || "NONE")}</span></div>
        ${splitHtml}
        <p class="text-muted mt-1" style="font-size:0.81rem;">${escapeHtml(order.allocation_reason || "")}</p>
      </div>
      <div style="border:1px solid var(--border);border-radius:8px;padding:0.9rem;">
        <h4 class="mb-1">Agent 1 &amp; Agent 4 Summary</h4>
        <div>7-Day Avg Demand (${escapeHtml(order.product_category)}): <strong>${demand.average_daily_demand ?? "-"} /day</strong> (${demand.predicted_weekly_demand_units ?? "-"} /wk)</div>
        <div>Route (${escapeHtml(route.algorithm_label || "-")}): <strong>${route.total_distance_km ?? "-"} km</strong> (~${route.estimated_travel_minutes ?? "-"} min)</div>
        <div class="text-muted" style="font-size:0.78rem;">Graph Nodes: <code>${(route.path_nodes || []).join(" -> ") || "N/A"}</code></div>
        <div class="text-muted mt-1" style="font-size:0.75rem;">${escapeHtml(route.traffic_disclaimer || "")}</div>
        ${comparisonHtml}
      </div>
    </div>

    <div class="mb-2">
      <div class="flex-between mb-1">
        <h4>Interactive Cold-Chain Delivery Route Map (Leaflet.js)</h4>
        <div class="flex-gap" style="font-size:0.75rem;">
          <span class="badge badge-low">Green: Selected WH</span>
          <span class="badge badge-high">Red: High-Risk WH</span>
          <span class="badge badge-neutral">Grey: Other WH</span>
          <span class="badge badge-info">Blue: Supermarket</span>
        </div>
      </div>
      <div id="route-map" class="map-container"></div>
    </div>

    <div>
      <h4 class="mb-1">LangGraph Workflow Coordinator — Execution Trace</h4>
      <div class="trace-list">
        ${trace
          .map(
            (t) => `
          <div class="trace-step ${t.step === 0 ? "coordinator" : ""} ${t.status === "needs_review" ? "needs_review" : ""}">
            <div class="trace-step-header">
              <span>${escapeHtml(t.agent)}</span>
              <span class="badge ${t.status === "needs_review" ? "badge-danger" : "badge-info"}">${escapeHtml(t.status)}</span>
            </div>
            <p>${escapeHtml(t.summary)}</p>
          </div>`
          )
          .join("")}
      </div>
    </div>
  `;

  renderRouteMap(route, alloc.warehouse_map_markers || []);
}

function renderRouteMap(route, warehouseMarkers) {
  const mapEl = document.getElementById("route-map");
  if (!mapEl || typeof L === "undefined") return;
  if (leafletMap) {
    leafletMap.remove();
    leafletMap = null;
  }
  const coords = (route && (route.geometry_coords || route.coordinates)) || [[28.428, 70.32]];
  leafletMap = L.map("route-map").setView(coords[0] || [28.428, 70.32], 13);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap contributors",
  }).addTo(leafletMap);

  const boundsPts = [];
  if (coords.length > 1) {
    const poly = L.polyline(coords, { color: "#0284c7", weight: 5, opacity: 0.92 }).addTo(leafletMap);
    boundsPts.push(...coords);
    const details = route.node_details || [];
    if (details.length) {
      const dest = details[details.length - 1];
      L.circleMarker([dest.lat, dest.lon], {
        radius: 10, fillColor: "#0284c7", color: "#fff", weight: 2.5, fillOpacity: 1,
      })
        .bindPopup(`<strong>Supermarket Destination</strong><br/>${escapeHtml(dest.label)} (${escapeHtml(dest.node_id)})`)
        .addTo(leafletMap);
    }
    leafletMap.fitBounds(poly.getBounds(), { padding: [32, 32] });
  }

  // Render color-coded warehouse markers (Green = Selected, Red = High Risk, Grey = Other)
  (warehouseMarkers || []).forEach((wm) => {
    if (wm.lat == null || wm.lon == null) return;
    const color = wm.map_role === "selected" ? "#059669" : wm.map_role === "high_risk" ? "#dc2626" : "#64748b";
    L.circleMarker([wm.lat, wm.lon], {
      radius: wm.map_role === "selected" ? 10 : 7,
      fillColor: color,
      color: "#fff",
      weight: 2,
      fillOpacity: 1,
    })
      .bindPopup(
        `<strong>${escapeHtml(wm.warehouse_name)} (${escapeHtml(wm.warehouse_code)})</strong><br/>` +
        `Batch: ${escapeHtml(wm.batch_code)} | Stock: ${wm.quantity_cartons}<br/>` +
        `Risk: ${escapeHtml(wm.risk_level)} (${escapeHtml(wm.map_role)})`
      )
      .addTo(leafletMap);
    boundsPts.push([wm.lat, wm.lon]);
  });

  if (boundsPts.length > 1) {
    leafletMap.fitBounds(L.latLngBounds(boundsPts), { padding: [30, 30] });
  }
}

async function updateOrderStatus(orderId) {
  try {
    await API.request(`/api/company/orders/${orderId}/status`, {
      method: "PATCH",
      body: JSON.stringify({
        order_status: document.getElementById("status-order-select").value,
        payment_status: document.getElementById("status-payment-select").value,
      }),
    });
    showToast("Order & payment status updated (pushed live to retailer).", "success");
    loadCompanyData();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function rerunSelectedOrder() {
  if (!selectedOrderId) return;
  const algo = document.getElementById("algo-select").value;
  try {
    await API.request(`/api/agents/orders/${selectedOrderId}/rerun`, {
      method: "POST",
      body: JSON.stringify({ routing_algorithm: algo, trigger_reason: "Dashboard manual re-run" }),
    });
    showToast(`LangGraph re-executed with ${algo.toUpperCase()}.`, "success");
    await loadCompanyData();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openSimModal(batchId) {
  const b = batchesCache.find((x) => x.id === batchId);
  if (!b) return;
  document.getElementById("sim-batch-id").value = b.id;
  document.getElementById("sim-modal-title").textContent = `Update Telemetry — ${b.batch_code} (${b.warehouse_code} / ${b.product_category})`;
  document.getElementById("sim-temp-slider").value = b.storage_temp_c;
  document.getElementById("sim-temp-display").textContent = `${b.storage_temp_c}°C`;
  document.getElementById("sim-qty").value = b.quantity_cartons;
  document.getElementById("sim-modal").classList.add("open");
}

function closeSimModal() {
  document.getElementById("sim-modal").classList.remove("open");
}

async function downloadCsvTemplate() {
  try {
    const token = API.getToken();
    const res = await fetch("/api/company/batches/csv-template", {
      headers: { Authorization: `Bearer ${token}` },
    });
    const text = await res.text();
    const blob = new Blob([text], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "dairy_batches_template.csv";
    a.click();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function bindForms() {
  document.getElementById("sim-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const batchId = document.getElementById("sim-batch-id").value;
    const temp = parseFloat(document.getElementById("sim-temp-slider").value);
    const qty = parseInt(document.getElementById("sim-qty").value, 10);
    try {
      const res = await API.request(`/api/company/batches/${batchId}/simulate-temp`, {
        method: "PATCH",
        body: JSON.stringify({ storage_temp_c: temp, quantity_cartons: qty }),
      });
      closeSimModal();
      const changedOrders = (res.adaptive_updates || []).filter((u) => u.changed);
      if (changedOrders.length > 0) {
        const msg = changedOrders
          .map(
            (u) =>
              `${u.order_code}: ${u.before.warehouse_code || "None"}/${u.before.batch_code || "-"} -> ${u.after.warehouse_code || "Needs Review"}/${u.after.batch_code || "-"}`
          )
          .join(" | ");
        const banner = document.getElementById("adaptive-banner");
        banner.style.display = "block";
        banner.innerHTML = `<strong>Adaptive LangGraph Re-Allocation Triggered!</strong> Risk changed (${res.risk_change.before} &rarr; ${res.risk_change.after}). Updated orders: <strong>${escapeHtml(msg)}</strong>`;
        showToast(`Adaptive shift: ${msg}`, "warn");
      } else {
        showToast(`Batch updated (${res.risk_change.after}). Active orders re-verified.`, "success");
      }
      await loadCompanyData();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("csv-import-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fileInput = document.getElementById("csv-file-input");
    if (!fileInput.files || !fileInput.files.length) return;
    const fd = new FormData();
    fd.append("file", fileInput.files[0]);
    try {
      const res = await API.request("/api/company/batches/import-csv", {
        method: "POST",
        body: fd,
      });
      showToast(`Imported ${res.imported_count} batch(es) (${res.error_count} errors).`, res.error_count ? "warn" : "success");
      fileInput.value = "";
      loadCompanyData();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("add-warehouse-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await API.request("/api/company/warehouses", {
        method: "POST",
        body: JSON.stringify({
          code: document.getElementById("wh-code").value.trim(),
          name: document.getElementById("wh-name").value.trim(),
          lat: parseFloat(document.getElementById("wh-lat").value),
          lon: parseFloat(document.getElementById("wh-lon").value),
        }),
      });
      document.getElementById("wh-code").value = "";
      document.getElementById("wh-name").value = "";
      showToast("Warehouse added and connected to road graph.", "success");
      loadCompanyData();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("add-product-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await API.request("/api/company/products", {
        method: "POST",
        body: JSON.stringify({
          category: document.getElementById("prod-category").value,
          name: document.getElementById("prod-name").value.trim(),
          unit_price: parseFloat(document.getElementById("prod-price").value),
          typical_shelf_days: 14,
        }),
      });
      document.getElementById("prod-name").value = "";
      showToast("Dairy product added to catalog.", "success");
      loadCompanyData();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("add-batch-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await API.request("/api/company/batches", {
        method: "POST",
        body: JSON.stringify({
          batch_code: document.getElementById("batch-code").value.trim(),
          warehouse_id: parseInt(document.getElementById("batch-warehouse").value, 10),
          product_id: parseInt(document.getElementById("batch-product").value, 10),
          quantity_cartons: parseInt(document.getElementById("batch-qty").value, 10),
          storage_temp_c: parseFloat(document.getElementById("batch-temp").value),
          mfg_date: document.getElementById("batch-mfg").value,
          expiry_date: document.getElementById("batch-exp").value,
          is_simulated_temp: true,
        }),
      });
      document.getElementById("batch-code").value = "";
      showToast("Batch registered & evaluated by Agent 2.", "success");
      loadCompanyData();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("company-profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await API.request("/api/company/profile", {
        method: "PUT",
        body: JSON.stringify({
          name: document.getElementById("prof-name").value.trim(),
          city: document.getElementById("prof-city").value.trim(),
          description: document.getElementById("prof-desc").value.trim(),
        }),
      });
      showToast("Company profile updated.", "success");
      loadCompanyData();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("lab-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await API.request("/api/agents/spoilage-lab-predict", {
        method: "POST",
        body: JSON.stringify({
          pH: parseFloat(document.getElementById("lab-ph").value),
          Temperature: parseFloat(document.getElementById("lab-temp").value),
          Taste: parseInt(document.getElementById("lab-taste").value, 10),
          Odor: parseInt(document.getElementById("lab-odor").value, 10),
          Fat: parseInt(document.getElementById("lab-fat").value, 10),
          Turbidity: parseInt(document.getElementById("lab-turbidity").value, 10),
          Color: parseInt(document.getElementById("lab-color").value, 10),
        }),
      });
      const probs = Object.entries(res.probabilities)
        .map(([k, v]) => `${k}: ${(v * 100).toFixed(1)}%`)
        .join(" | ");
      document.getElementById("lab-result").innerHTML = `
        <div class="alert-banner">
          <div><strong>Track A Prediction:</strong> ${riskBadgeHtml(res.risk_level)} <span class="badge badge-authentic">${escapeHtml(res.dataset_source)}</span></div>
          <div class="mt-1">Probabilities: ${escapeHtml(probs)}</div>
        </div>`;
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

async function scanAllBatches() {
  try {
    const res = await API.request("/api/agents/spoilage-scan", {
      method: "POST",
      body: JSON.stringify({}),
    });
    showToast(`Agent 2 scanned ${res.scanned_count} batches.`, "success");
    loadCompanyData();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadDemandForecast() {
  const category = document.getElementById("forecast-category").value;
  try {
    const res = await API.request("/api/agents/demand-forecast", {
      method: "POST",
      body: JSON.stringify({ product_category: category, horizon_days: 7 }),
    });
    const labels = res.daily_forecast.map((d) => d.target_date);
    const values = res.daily_forecast.map((d) => d.predicted_demand_units);
    const ctx = document.getElementById("demand-chart").getContext("2d");
    if (demandChart) demandChart.destroy();
    demandChart = new Chart(ctx, {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: `${category} Predicted Daily Demand (units)`,
            data: values,
            borderColor: "#0284c7",
            backgroundColor: "rgba(2, 132, 199, 0.15)",
            fill: true,
            tension: 0.3,
          },
        ],
      },
      options: {
        responsive: true,
        plugins: { legend: { display: true } },
        scales: { y: { beginAtZero: true } },
      },
    });
    document.getElementById("forecast-stats").innerHTML =
      `Model: <strong>${escapeHtml(res.model_used)}</strong> &bull; Weekly Total: <strong>${res.predicted_weekly_demand_units}</strong> units &bull; Avg/Day: <strong>${res.average_daily_demand}</strong> &bull; Peak: <strong>${res.peak_demand_units}</strong> (${res.peak_day})`;
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function runIntegratedExperiment() {
  try {
    const res = await API.request("/api/agents/integrated-experiment", { method: "POST" });
    const r1 = res.run_1_baseline;
    const r2 = res.run_2_adaptive;
    document.getElementById("experiment-output").innerHTML = `
      <div class="alert-banner adaptive">
        <strong>Adaptive Shift Verified:</strong> Warehouse <code>${escapeHtml(res.diff.warehouse_shifted)}</code> |
        Batch <code>${escapeHtml(res.diff.batch_shifted)}</code> |
        Route Distance Delta: <strong>${res.diff.distance_change_km >= 0 ? "+" : ""}${res.diff.distance_change_km} km</strong>
      </div>
      <div class="grid-2">
        <div class="card" style="background:var(--surface-alt);">
          <h4 class="mb-1">Scenario A: Baseline Optimal Dispatch</h4>
          <p class="text-muted mb-1">${escapeHtml(r1.scenario)}</p>
          <div>Selected Hub: <strong>${escapeHtml(r1.allocation_result.warehouse_code)}</strong> / <strong>${escapeHtml(r1.allocation_result.batch_code)}</strong></div>
          <div>Route: <code>${r1.route_result.path_nodes.join(" -> ")}</code> (${r1.route_result.total_distance_km} km, ~${r1.route_result.estimated_travel_minutes} min)</div>
          <p class="text-muted mt-1" style="font-size:0.8rem;">${escapeHtml(r1.allocation_result.explanation)}</p>
        </div>
        <div class="card" style="background:#fffbeb;border-color:#fcd34d;">
          <h4 class="mb-1">Scenario B: Post-Excursion Autonomous Failover</h4>
          <p class="text-muted mb-1">${escapeHtml(r2.scenario)}</p>
          <div>Failover Hub: <strong>${escapeHtml(r2.allocation_result.warehouse_code)}</strong> / <strong>${escapeHtml(r2.allocation_result.batch_code)}</strong></div>
          <div>Route: <code>${r2.route_result.path_nodes.join(" -> ")}</code> (${r2.route_result.total_distance_km} km, ~${r2.route_result.estimated_travel_minutes} min)</div>
          <p class="text-muted mt-1" style="font-size:0.8rem;">${escapeHtml(r2.allocation_result.explanation)}</p>
        </div>
      </div>`;
    showToast("Cold-chain resilience stress test completed.", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function resetDemoDatabase() {
  try {
    await API.request("/api/agents/reset-demo", { method: "POST" });
    document.getElementById("adaptive-banner").style.display = "none";
    showToast("Workspace baseline restored.", "success");
    loadCompanyData();
  } catch (err) {
    showToast(err.message, "error");
  }
}
