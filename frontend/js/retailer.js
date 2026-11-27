/* Supermarket / Retailer Dashboard Controller v2 — Live WebSocket Sync & Interactive GPS Picker */
const retailerUser = API.requireRole(["retailer", "admin"]);

let companiesCache = [];
let destinationsCache = [];
let catalogProductsCache = [];
let retailerOrdersCache = [];
let selectedCompanyId = null;
let retailerMap = null;
let retailerMarker = null;
let customDeliveryLat = null;
let customDeliveryLon = null;

document.addEventListener("DOMContentLoaded", () => {
  if (!retailerUser) return;
  document.getElementById("retailer-user-badge").textContent = retailerUser.retailer_name || retailerUser.full_name;
  bindRetailerForms();
  initRetailerDashboard();
  initRetailerPickerMap();
  LiveFeed.loadInitial();
  LiveSocket.connect(handleRetailerLiveEvent);
});

function handleRetailerLiveEvent(msg) {
  const ev = msg.event;
  const d = msg.data || {};
  if (ev === "order.status_changed") {
    showToast(`Order ${d.order_code}: Status -> ${d.order_status} | Payment -> ${d.payment_status}`, "success");
    loadRetailerOrders();
  } else if (ev === "order.adapted") {
    const banner = document.getElementById("retailer-adaptive-banner");
    banner.style.display = "block";
    const after = d.after || {};
    banner.innerHTML = `<strong>Live Cold-Chain Update (${escapeHtml(d.order_code)}):</strong>
      ${escapeHtml(d.trigger_reason || "Supplier adaptively updated fulfillment")} &mdash;
      Status: <strong>${escapeHtml(after.order_status || "Allocated")}</strong> |
      ETA Distance: <strong>${after.route_distance_km ?? (after.delivery_estimate && after.delivery_estimate.distance_km) ?? "-"} km</strong>`;
    showToast(`Order ${d.order_code} adaptively updated in real time!`, "warn");
    loadRetailerOrders();
  }
}

function initRetailerPickerMap() {
  const el = document.getElementById("retailer-picker-map");
  if (!el || typeof L === "undefined") return;
  const lat = retailerUser.lat || 28.445;
  const lon = retailerUser.lon || 70.342;
  retailerMap = L.map("retailer-picker-map").setView([lat, lon], 12);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "&copy; OpenStreetMap",
  }).addTo(retailerMap);

  retailerMap.on("click", (e) => {
    customDeliveryLat = parseFloat(e.latlng.lat.toFixed(5));
    customDeliveryLon = parseFloat(e.latlng.lng.toFixed(5));
    if (!retailerMarker) {
      retailerMarker = L.marker([customDeliveryLat, customDeliveryLon]).addTo(retailerMap);
    } else {
      retailerMarker.setLatLng([customDeliveryLat, customDeliveryLon]);
    }
    document.getElementById("custom-gps-note").innerHTML =
      `Pinned custom GPS delivery: <strong>${customDeliveryLat}, ${customDeliveryLon}</strong> (will auto-route via OSM / road graph).`;
  });
}

function useMyLocationForDelivery() {
  if (!navigator.geolocation) {
    showToast("Geolocation unavailable in this browser.", "warn");
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      customDeliveryLat = parseFloat(pos.coords.latitude.toFixed(5));
      customDeliveryLon = parseFloat(pos.coords.longitude.toFixed(5));
      if (retailerMap) {
        if (!retailerMarker) {
          retailerMarker = L.marker([customDeliveryLat, customDeliveryLon]).addTo(retailerMap);
        } else {
          retailerMarker.setLatLng([customDeliveryLat, customDeliveryLon]);
        }
        retailerMap.setView([customDeliveryLat, customDeliveryLon], 13);
      }
      document.getElementById("custom-gps-note").innerHTML =
        `Pinned your live GPS: <strong>${customDeliveryLat}, ${customDeliveryLon}</strong>.`;
      showToast("Delivery GPS pinned to your current location.", "success");
    },
    () => showToast("Location permission denied.", "warn")
  );
}

async function initRetailerDashboard() {
  try {
    const [companies, destinations] = await Promise.all([
      API.request("/api/retailer/companies"),
      API.request("/api/retailer/destinations"),
    ]);
    companiesCache = companies;
    destinationsCache = destinations;

    renderDestinations();
    renderCompanies();
    if (companiesCache.length > 0) {
      selectCompany(companiesCache[0].id);
    }
    await loadRetailerOrders();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderDestinations() {
  const optionsHtml = destinationsCache
    .map((d) => `<option value="${escapeHtml(d.node_id)}">${escapeHtml(d.label)} (${escapeHtml(d.node_id)})</option>`)
    .join("");
  document.getElementById("order-destination").innerHTML = optionsHtml;
  document.getElementById("edit-order-dest").innerHTML = optionsHtml;
}

function renderCompanies() {
  const grid = document.getElementById("companies-grid");
  grid.innerHTML = companiesCache
    .map(
      (c) => `
      <div class="supplier-card ${c.id === selectedCompanyId ? "selected" : ""}" onclick="selectCompany(${c.id})">
        <div class="flex-between">
          <strong>${escapeHtml(c.name)}</strong>
          <span class="badge badge-info">${escapeHtml(c.city)}</span>
        </div>
        <p class="text-muted mt-1" style="font-size:0.82rem;">${escapeHtml(c.description || "")}</p>
        <div class="flex-gap mt-1">
          ${(c.product_categories || []).map((cat) => `<span class="badge badge-neutral">${escapeHtml(cat)}</span>`).join("")}
        </div>
      </div>`
    )
    .join("");
}

async function selectCompany(companyId) {
  selectedCompanyId = companyId;
  renderCompanies();
  const comp = companiesCache.find((c) => c.id === companyId);
  if (comp) {
    document.getElementById("order-company-display").value = comp.name;
    document.getElementById("catalog-title").textContent = `Step 2: ${comp.name} — Available Dairy Products`;
  }
  try {
    const data = await API.request(`/api/retailer/companies/${companyId}/products`);
    catalogProductsCache = data.products || [];
    updateOrderTotalPreview();
    const tbody = document.getElementById("catalog-tbody");
    tbody.innerHTML = data.products
      .map((p) => {
        const availClass =
          p.availability_status === "In Stock"
            ? "badge-success"
            : p.availability_status === "Low Stock"
            ? "badge-warn"
            : "badge-danger";
        return `
          <tr>
            <td><strong>${escapeHtml(p.category)}</strong></td>
            <td>${escapeHtml(p.name)}</td>
            <td>PKR ${Number(p.unit_price).toLocaleString()}</td>
            <td><span class="badge ${availClass}">${escapeHtml(p.availability_status)}</span> (${p.available_cartons})</td>
            <td><button class="btn btn-outline btn-sm" onclick="pickCategory('${escapeHtml(p.category)}')">Order</button></td>
          </tr>`;
      })
      .join("");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function pickCategory(category) {
  document.getElementById("order-category").value = category;
  updateOrderTotalPreview();
  document.getElementById("order-qty").focus();
}

function updateOrderTotalPreview() {
  const cat = document.getElementById("order-category").value;
  const qty = parseInt(document.getElementById("order-qty").value, 10) || 0;
  const prod = catalogProductsCache.find((p) => p.category === cat);
  const price = prod ? Number(prod.unit_price) : 60.0;
  const el = document.getElementById("order-total-preview");
  if (el) el.textContent = `PKR ${(price * qty).toLocaleString()} (PKR ${price.toLocaleString()}/carton)`;
}

async function loadRetailerOrders() {
  try {
    retailerOrdersCache = await API.request("/api/retailer/orders");
    renderRetailerOrders();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderRetailerOrders() {
  const tbody = document.getElementById("retailer-orders-tbody");
  const filterEl = document.getElementById("retailer-order-filter");
  const filterVal = filterEl ? filterEl.value : "ALL";
  const orders = filterVal === "ALL" ? retailerOrdersCache : retailerOrdersCache.filter((o) => o.order_status === filterVal);

  if (!orders.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="text-muted">No orders matching filter.</td></tr>`;
    return;
  }
  tbody.innerHTML = orders
    .map((o) => {
      const est = o.delivery_estimate || {};
      const etaText =
        est.distance_km != null
          ? `<strong>${est.distance_km} km</strong> (~${est.estimated_travel_minutes} min)`
          : `<span class="text-muted">Pending allocation</span>`;
      const canEdit = !["Dispatched", "Delivered", "Cancelled"].includes(o.order_status);
      return `
        <tr>
          <td><strong>${escapeHtml(o.order_code)}</strong></td>
          <td>${escapeHtml(o.company_name)}</td>
          <td>${escapeHtml(o.product_category)} &bull; <strong>${o.quantity_cartons}</strong></td>
          <td><strong>PKR ${Number(o.total_amount || 0).toLocaleString()}</strong></td>
          <td><code>${escapeHtml(o.delivery_node)}</code></td>
          <td>${statusBadgeHtml(o.order_status)}</td>
          <td>${statusBadgeHtml(o.payment_status)}</td>
          <td>${etaText}</td>
          <td>
            <div class="flex-gap">
              ${
                canEdit
                  ? `<button class="btn btn-outline btn-sm" onclick="openEditModal(${o.id}, '${escapeHtml(o.order_code)}', ${o.quantity_cartons}, '${escapeHtml(o.delivery_node)}')">Edit</button>
                     <button class="btn btn-danger btn-sm" onclick="cancelRetailerOrder(${o.id}, '${escapeHtml(o.order_code)}')">Cancel</button>`
                  : ""
              }
              <button class="btn btn-outline btn-sm" onclick="printRetailerOrderById(${o.id})">Receipt</button>
            </div>
          </td>
        </tr>`;
    })
    .join("");
}

function printRetailerOrderById(orderId) {
  const order = retailerOrdersCache.find((o) => o.id === orderId);
  if (order) printRetailerReceipt(order);
}

async function cancelRetailerOrder(orderId, code) {
  if (!confirm(`Cancel order ${code}?`)) return;
  try {
    await API.request(`/api/retailer/orders/${orderId}/cancel`, { method: "POST" });
    showToast(`Order ${code} cancelled.`, "warn");
    loadRetailerOrders();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openEditModal(orderId, code, qty, dest) {
  document.getElementById("edit-order-id").value = orderId;
  document.getElementById("edit-order-title").textContent = `Adaptive Update — ${code}`;
  document.getElementById("edit-order-qty").value = qty;
  document.getElementById("edit-order-dest").value = dest;
  document.getElementById("edit-order-modal").classList.add("open");
}

function closeEditModal() {
  document.getElementById("edit-order-modal").classList.remove("open");
}

function bindRetailerForms() {
  document.getElementById("order-category").addEventListener("change", updateOrderTotalPreview);
  document.getElementById("order-qty").addEventListener("input", updateOrderTotalPreview);
  document.getElementById("place-order-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!selectedCompanyId) {
      showToast("Please select a dairy company first.", "warn");
      return;
    }
    try {
      const body = {
        company_id: selectedCompanyId,
        product_category: document.getElementById("order-category").value,
        quantity_cartons: parseInt(document.getElementById("order-qty").value, 10),
        delivery_node: document.getElementById("order-destination").value,
        routing_algorithm: document.getElementById("order-algo").value,
      };
      if (customDeliveryLat !== null && customDeliveryLon !== null) {
        body.delivery_lat = customDeliveryLat;
        body.delivery_lon = customDeliveryLon;
      }
      const res = await API.request("/api/retailer/orders", {
        method: "POST",
        body: JSON.stringify(body),
      });
      showToast(`Order ${res.order.order_code} submitted (${res.order.order_status}).`, "success");
      loadRetailerOrders();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("edit-order-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const orderId = document.getElementById("edit-order-id").value;
    try {
      const res = await API.request(`/api/retailer/orders/${orderId}`, {
        method: "PATCH",
        body: JSON.stringify({
          quantity_cartons: parseInt(document.getElementById("edit-order-qty").value, 10),
          delivery_node: document.getElementById("edit-order-dest").value,
        }),
      });
      closeEditModal();
      const banner = document.getElementById("retailer-adaptive-banner");
      banner.style.display = "block";
      banner.innerHTML = `<strong>Adaptive Recalculation Complete for ${escapeHtml(res.order.order_code)}:</strong>
        Status: ${escapeHtml(res.order.order_status)} |
        Delivery Estimate: <strong>${res.order.delivery_estimate.distance_km ?? "-"} km</strong>
        (~${res.order.delivery_estimate.estimated_travel_minutes ?? "-"} min).`;
      showToast("Order adaptively recalculated!", "success");
      loadRetailerOrders();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}
