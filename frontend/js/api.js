/* DairyFlow AI — Shared API Client, Live WebSocket Sync, Activity Feed, Account Settings & Print Engine */
const API = {
  getToken() {
    return localStorage.getItem("dairy_jwt_token");
  },
  getUser() {
    const raw = localStorage.getItem("dairy_user");
    try {
      return raw ? JSON.parse(raw) : null;
    } catch {
      return null;
    }
  },
  setSession(token, user) {
    localStorage.setItem("dairy_jwt_token", token);
    localStorage.setItem("dairy_user", JSON.stringify(user));
  },
  clearSession() {
    localStorage.removeItem("dairy_jwt_token");
    localStorage.removeItem("dairy_user");
  },
  logout() {
    this.clearSession();
    window.location.href = "/index.html";
  },
  async request(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (!(options.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const token = this.getToken();
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
    const res = await fetch(path, Object.assign({}, options, { headers }));
    let data = null;
    const text = await res.text();
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = { detail: text };
    }
    if (!res.ok) {
      if (res.status === 401 && !path.includes("/api/auth/login")) {
        this.clearSession();
        window.location.href = "/index.html";
      }
      const msg = (data && (data.detail || data.message)) || `Request failed (${res.status})`;
      throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    }
    return data;
  },
  requireRole(allowedRoles) {
    const user = this.getUser();
    const token = this.getToken();
    if (!user || !token) {
      window.location.href = "/index.html";
      return null;
    }
    if (!allowedRoles.includes(user.role)) {
      const target =
        user.role === "company"
          ? "/company.html"
          : user.role === "retailer"
          ? "/retailer.html"
          : "/admin.html";
      window.location.href = target;
      return null;
    }
    return user;
  },
};

/* Real-Time WebSocket Client with heartbeat ping/pong & auto-reconnect */
const LiveSocket = {
  ws: null,
  heartbeatTimer: null,
  reconnectTimer: null,
  listeners: [],
  connect(onEvent) {
    if (onEvent) this.listeners.push(onEvent);
    const token = API.getToken();
    if (!token) return;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/ws/live?token=${encodeURIComponent(token)}`;
    try {
      this.ws = new WebSocket(url);
    } catch {
      this.updateStatus(false);
      return;
    }
    this.ws.onopen = () => {
      this.updateStatus(true);
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = setInterval(() => {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
          this.ws.send("ping");
        }
      }, 25000);
    };
    this.ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.event === "pong" || msg.event === "connected") return;
        LiveFeed.push(msg);
        this.listeners.forEach((fn) => fn(msg));
      } catch {
        // ignore malformed frame
      }
    };
    this.ws.onclose = () => {
      this.updateStatus(false);
      clearInterval(this.heartbeatTimer);
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = setTimeout(() => this.connect(), 3000);
    };
    this.ws.onerror = () => {
      this.updateStatus(false);
    };
  },
  updateStatus(online) {
    const pill = document.getElementById("ws-status-pill");
    if (!pill) return;
    pill.classList.toggle("offline", !online);
    pill.innerHTML = `<span class="ws-dot"></span> ${online ? "Live Sync Active" : "Reconnecting..."}`;
  },
};

/* Live Activity Feed Drawer */
const LiveFeed = {
  items: [],
  toggle() {
    const el = document.getElementById("activity-drawer");
    if (el) el.classList.toggle("open");
  },
  async loadInitial() {
    try {
      const res = await API.request("/api/impact/recent-events");
      this.items = (res.events || []).reverse();
      this.render();
    } catch {
      // optional
    }
  },
  push(msg) {
    this.items.unshift(msg);
    if (this.items.length > 40) this.items.pop();
    this.render();
  },
  render() {
    const body = document.getElementById("activity-feed-body");
    if (!body) return;
    if (!this.items.length) {
      body.innerHTML = `<p class="text-muted">Listening for live autonomous logistics events...</p>`;
      return;
    }
    body.innerHTML = this.items
      .map((m) => {
        const cls = m.event === "batch.alert" ? "alert" : m.event === "order.adapted" ? "adapted" : "";
        const ts = m.timestamp ? new Date(m.timestamp).toLocaleTimeString() : "just now";
        const d = m.data || {};
        let desc = "";
        if (m.event === "order.created") {
          desc = `New order ${d.order_code}: ${d.quantity_cartons} cartons ${d.product_category} from ${d.retailer_name}`;
        } else if (m.event === "agent.step") {
          desc = `${d.agent}: ${d.summary}`;
        } else if (m.event === "order.adapted") {
          desc = `${d.order_code} re-optimized (${d.trigger_reason || "live telemetry update"})`;
        } else if (m.event === "batch.alert") {
          desc = `THERMAL RISK ALERT: ${d.batch_code} (${d.warehouse_code}) at ${d.storage_temp_c}°C`;
        } else if (m.event === "order.status_changed") {
          desc = `${d.order_code} status -> ${d.order_status} | Payment -> ${d.payment_status}`;
        } else {
          desc = JSON.stringify(d);
        }
        return `
          <div class="feed-item ${cls}">
            <div class="flex-between">
              <strong>${escapeHtml(m.event)}</strong>
              <span class="feed-time">${escapeHtml(ts)}</span>
            </div>
            <div class="mt-1">${escapeHtml(desc)}</div>
          </div>`;
      })
      .join("");
  },
};

/* Account Profile & Password Settings Modal (Shared across all roles) */
const AccountModal = {
  open() {
    let modal = document.getElementById("account-settings-modal");
    const user = API.getUser();
    if (!user) return;
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "account-settings-modal";
      modal.className = "modal-backdrop";
      modal.innerHTML = `
        <div class="modal-card">
          <div class="card-header">
            <div>
              <h3 class="card-title">Account &amp; Security Settings</h3>
              <p class="card-subtitle">${escapeHtml(user.email)} (${escapeHtml(user.role.toUpperCase())})</p>
            </div>
            <button class="btn btn-outline btn-sm" onclick="AccountModal.close()">Close</button>
          </div>
          <form id="account-settings-form">
            <div class="form-group">
              <label>Full Name</label>
              <input id="acct-fullname" class="form-control" required />
            </div>
            ${
              user.role === "retailer"
                ? `<div class="form-group"><label>Store / Supermarket Name</label><input id="acct-retailer" class="form-control" /></div>`
                : ""
            }
            <hr style="border:none;border-top:1px solid var(--border);margin:0.9rem 0;" />
            <div class="form-group">
              <label>Current Password (only if changing password)</label>
              <input id="acct-cur-pass" type="password" class="form-control" placeholder="Leave blank to keep current password" />
            </div>
            <div class="form-group">
              <label>New Password (min 6 chars)</label>
              <input id="acct-new-pass" type="password" class="form-control" minlength="6" placeholder="Optional new password" />
            </div>
            <div class="flex-gap mt-2">
              <button type="submit" class="btn btn-primary">Save Account Changes</button>
              <button type="button" class="btn btn-outline" onclick="AccountModal.close()">Cancel</button>
            </div>
          </form>
        </div>`;
      document.body.appendChild(modal);
      document.getElementById("account-settings-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const body = { full_name: document.getElementById("acct-fullname").value.trim() };
        const retEl = document.getElementById("acct-retailer");
        if (retEl) body.retailer_name = retEl.value.trim();
        const newPass = document.getElementById("acct-new-pass").value;
        if (newPass) {
          body.current_password = document.getElementById("acct-cur-pass").value;
          body.new_password = newPass;
        }
        try {
          const updated = await API.request("/api/auth/me", { method: "PATCH", body: JSON.stringify(body) });
          API.setSession(API.getToken(), updated);
          showToast("Account settings updated.", "success");
          AccountModal.close();
          window.location.reload();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
    document.getElementById("acct-fullname").value = user.full_name || "";
    const retEl = document.getElementById("acct-retailer");
    if (retEl) retEl.value = user.retailer_name || "";
    document.getElementById("acct-cur-pass").value = "";
    document.getElementById("acct-new-pass").value = "";
    modal.classList.add("open");
  },
  close() {
    const modal = document.getElementById("account-settings-modal");
    if (modal) modal.classList.remove("open");
  },
};

/* Printable B2B Cold-Chain Dispatch Manifest */
function printDispatchManifest(order) {
  let sheet = document.getElementById("print-manifest-sheet");
  if (!sheet) {
    sheet = document.createElement("div");
    sheet.id = "print-manifest-sheet";
    document.body.appendChild(sheet);
  }
  const route = order.route || {};
  sheet.innerHTML = `
    <div style="border:2px solid #0b1120;padding:1.6rem;border-radius:10px;font-family:Inter,Segoe UI,sans-serif;">
      <div style="display:flex;justify-content:space-between;align-items:center;border-bottom:2px solid #0b1120;padding-bottom:0.85rem;margin-bottom:1.1rem;">
        <div>
          <h2 style="margin:0;letter-spacing:-0.02em;">DAIRYFLOW AI — COLD-CHAIN DISPATCH MANIFEST</h2>
          <small style="color:#475569;">Autonomous Multi-Agent Cold-Chain Logistics &amp; FEFO Fulfillment</small>
        </div>
        <div style="text-align:right;">
          <strong style="font-size:1.1rem;">${escapeHtml(order.order_code)}</strong><br/>
          <small>Date: ${escapeHtml(order.order_date)}</small>
        </div>
      </div>
      <table style="width:100%;border-collapse:collapse;margin-bottom:1.1rem;">
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Supplier</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.company_name)}</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Retailer / Consignee</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.retailer_name)}</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Product &amp; Quantity</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.product_category)} — ${order.quantity_cartons} cartons (PKR ${Number(order.total_amount || 0).toLocaleString()})</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Allocated Facility &amp; FEFO Batch</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.allocated_warehouse_name || "-")} (${escapeHtml(order.allocated_warehouse_code || "-")}) | Batch: <strong>${escapeHtml(order.allocated_batch_code || "-")}</strong></td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Cold-Chain Telemetry &amp; Expiry</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">Expiry: ${escapeHtml(order.allocated_batch_expiry || "-")} | Risk: <strong>${escapeHtml(order.allocated_batch_risk || "Low Risk")}</strong> | Logged Temp: ${order.allocated_batch_temp_c ?? "-"}°C</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Optimized Delivery Route</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${(route.path_nodes || []).join(" -> ")} | <strong>${route.total_distance_km ?? "-"} km</strong> (~${route.estimated_travel_minutes ?? "-"} min)</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Order / Settlement Status</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.order_status)} / <strong>${escapeHtml(order.payment_status)}</strong> (B2B Invoice Settlement)</td></tr>
      </table>
      <p style="font-size:0.82rem;color:#334155;"><strong>FEFO Allocation Rationale:</strong> ${escapeHtml(order.allocation_reason || "")}</p>
    </div>
  `;
  window.print();
}

/* Printable Retailer Order Receipt (Strictly Warehouse-Abstracted) */
function printRetailerReceipt(order) {
  let sheet = document.getElementById("print-manifest-sheet");
  if (!sheet) {
    sheet = document.createElement("div");
    sheet.id = "print-manifest-sheet";
    document.body.appendChild(sheet);
  }
  const est = order.delivery_estimate || {};
  sheet.innerHTML = `
    <div style="border:2px solid #0b1120;padding:1.6rem;border-radius:10px;font-family:Inter,Segoe UI,sans-serif;">
      <div style="display:flex;justify-content:space-between;align-items:center;border-bottom:2px solid #0b1120;padding-bottom:0.85rem;margin-bottom:1.1rem;">
        <div>
          <h2 style="margin:0;letter-spacing:-0.02em;">DAIRYFLOW AI — ORDER CONFIRMATION RECEIPT</h2>
          <small style="color:#475569;">Verified Cold-Chain B2B Supply Network</small>
        </div>
        <div style="text-align:right;">
          <strong style="font-size:1.1rem;">${escapeHtml(order.order_code)}</strong><br/>
          <small>Order Date: ${escapeHtml(order.order_date)}</small>
        </div>
      </div>
      <table style="width:100%;border-collapse:collapse;margin-bottom:1.1rem;">
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Dairy Supplier</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.company_name)}</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Product Category &amp; Quantity</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.product_category)} — ${order.quantity_cartons} cartons</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Order Total</strong></td><td style="padding:7px;border:1px solid #cbd5e1;"><strong>PKR ${Number(order.total_amount || 0).toLocaleString()}</strong> (PKR ${Number(order.unit_price_snapshot || 0).toLocaleString()} / carton)</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Delivery Destination</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.delivery_node)} (${est.distance_km ?? "-"} km, ~${est.estimated_travel_minutes ?? "-"} min)</td></tr>
        <tr><td style="padding:7px;border:1px solid #cbd5e1;"><strong>Order / Payment Status</strong></td><td style="padding:7px;border:1px solid #cbd5e1;">${escapeHtml(order.order_status)} / <strong>${escapeHtml(order.payment_status)}</strong></td></tr>
      </table>
      <p style="font-size:0.76rem;color:#64748b;">Cold-chain quality verification and FEFO batch selection are managed autonomously by the supplier network.</p>
    </div>
  `;
  window.print();
}

function showToast(message, type = "info") {
  let container = document.getElementById("toast-container");
  if (!container) {
    container = document.createElement("div");
    container.id = "toast-container";
    document.body.appendChild(container);
  }
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 5400);
}

function riskBadgeHtml(risk) {
  if (risk === "High Risk") return `<span class="badge badge-high">High Risk</span>`;
  if (risk === "Medium Risk") return `<span class="badge badge-medium">Medium Risk</span>`;
  return `<span class="badge badge-low">Low Risk</span>`;
}

function statusBadgeHtml(status) {
  const map = {
    Allocated: "badge-info",
    Dispatched: "badge-warn",
    Delivered: "badge-success",
    "Needs Review": "badge-danger",
    Cancelled: "badge-danger",
    Pending: "badge-neutral",
    Paid: "badge-success",
    Unpaid: "badge-danger",
  };
  return `<span class="badge ${map[status] || "badge-neutral"}">${status}</span>`;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/* Global Keyboard Accessibility: Close open modals and drawers on Escape */
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  document.querySelectorAll(".modal-backdrop.open, .activity-drawer.open").forEach((el) => {
    el.classList.remove("open");
  });
});
