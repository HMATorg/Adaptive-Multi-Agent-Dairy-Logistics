/* System Admin & ML Model Evaluation Controller v2 */
const adminUser = API.requireRole(["admin"]);

document.addEventListener("DOMContentLoaded", () => {
  if (!adminUser) return;
  loadAdminData();
  LiveFeed.loadInitial();
  LiveSocket.connect((msg) => {
    if (msg.event === "batch.alert") {
      showToast(`HIGH RISK ALERT: ${msg.data.batch_code} (${msg.data.warehouse_code})`, "error");
    }
    if (["order.created", "order.adapted", "order.status_changed", "batch.alert"].includes(msg.event)) {
      loadAdminData();
    }
  });
});

async function loadAdminData() {
  try {
    const [users, reports, impact, health, logs] = await Promise.all([
      API.request("/api/admin/users"),
      API.request("/api/admin/model-reports"),
      API.request("/api/impact/summary"),
      API.request("/health"),
      API.request("/api/admin/audit-logs"),
    ]);
    renderHealth(health);
    renderUsers(users);
    renderMetrics(reports);
    renderImpact(impact);
    renderAuditLogs(logs);
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderHealth(h) {
  const banner = document.getElementById("admin-health-banner");
  if (!banner) return;
  const loadedCount = Object.values(h.ml_artifacts_loaded || {}).filter(Boolean).length;
  banner.innerHTML = `<strong>Live Production Health:</strong>
    Status: <span class="badge badge-success">${escapeHtml(h.status.toUpperCase())}</span> &bull;
    Env: <code>${escapeHtml(h.environment)}</code> &bull;
    Database: <strong>${h.database_connected ? "Connected" : "Offline"}</strong> &bull;
    ML Artifacts Loaded: <strong>${loadedCount}/3</strong> &bull;
    Active WebSockets: <strong>${h.active_websocket_connections}</strong>`;
}

function renderAuditLogs(logs) {
  const tbody = document.getElementById("audit-logs-tbody");
  if (!tbody) return;
  if (!logs.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="text-muted">No workflow runs recorded yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = logs
    .map((r) => {
      const s = r.summary || {};
      const ts = r.created_at ? new Date(r.created_at).toLocaleString() : "-";
      return `
        <tr>
          <td>#${r.id}</td>
          <td><strong>${escapeHtml(r.order_code || "-")}</strong></td>
          <td>${escapeHtml(r.trigger_reason)}</td>
          <td><code>${escapeHtml((r.routing_algorithm || "").toUpperCase())}</code></td>
          <td>${escapeHtml(s.allocation_status || "-")} | WH: <strong>${escapeHtml(s.warehouse_code || "-")}</strong> (${escapeHtml(s.batch_code || "-")}) | ${s.distance_km ?? "-"} km</td>
          <td class="text-muted">${escapeHtml(ts)}</td>
        </tr>`;
    })
    .join("");
}

function renderImpact(imp) {
  document.getElementById("adm-protected").textContent = `${imp.cartons_protected_from_spoilage} cartons`;
  document.getElementById("adm-waste").textContent = `Est. Waste Reduction: ${imp.estimated_waste_reduction_pct}%`;
  document.getElementById("adm-cost").textContent = `PKR ${Number(imp.estimated_cost_saved_pkr).toLocaleString()}`;
  document.getElementById("adm-cost-usd").textContent = `~$${imp.estimated_cost_saved_usd} USD equivalent`;
  document.getElementById("adm-adapt").textContent = imp.total_adaptive_reallocations;
  document.getElementById("adm-fefo").textContent = `FEFO Compliance: ${imp.fefo_compliance_rate_pct}%`;
  document.getElementById("adm-dist").textContent = `${imp.average_delivery_distance_km} km`;
  document.getElementById("adm-eff").textContent = `Route Efficiency Saved: ${imp.route_efficiency_saved_pct}%`;
}

function renderUsers(users) {
  const tbody = document.getElementById("users-tbody");
  tbody.innerHTML = users
    .map(
      (u) => `
      <tr>
        <td>${u.id}</td>
        <td><strong>${escapeHtml(u.full_name)}</strong></td>
        <td>${escapeHtml(u.email)}</td>
        <td><span class="badge badge-info">${escapeHtml(u.role)}</span></td>
        <td>${escapeHtml(u.company_name || u.retailer_name || "Platform")}</td>
        <td>${u.is_active ? `<span class="badge badge-success">Active</span>` : `<span class="badge badge-danger">Deactivated</span>`}</td>
        <td>
          ${
            u.id === adminUser.id
              ? `<span class="text-muted">Current Admin</span>`
              : `<button class="btn btn-outline btn-sm" onclick="toggleUser(${u.id})">${u.is_active ? "Deactivate" : "Activate"}</button>`
          }
        </td>
      </tr>`
    )
    .join("");
}

function renderMetrics(reports) {
  const s = reports.training_summary || {};
  const d = s.demand_agent || {};
  const ops = s.spoilage_track_b_operational || {};
  const lab = s.spoilage_track_a_authentic || {};

  document.getElementById("metric-demand-r2").textContent = `R² ${d.r2 ?? "-"} | MAPE ${d.mape_nonzero_pct ?? "-"}%`;
  document.getElementById("metric-demand-meta").textContent = `${d.model || "XGBRegressor"} | MAE: ${d.mae ?? "-"} | RMSE: ${d.rmse ?? "-"}`;

  document.getElementById("metric-ops-acc").textContent = `${((ops.accuracy || 0) * 100).toFixed(2)}% Acc`;
  document.getElementById("metric-ops-meta").innerHTML = `<span class="badge badge-telemetry">5-Category Cold-Chain</span> High-Risk F1: ${((ops.high_risk_f1 || 0) * 100).toFixed(2)}% | Recall: ${((ops.high_risk_recall || 0) * 100).toFixed(2)}%`;

  document.getElementById("metric-lab-acc").textContent = `${((lab.accuracy || 0) * 100).toFixed(2)}% Acc`;
  document.getElementById("metric-lab-meta").innerHTML = `<span class="badge badge-authentic">Physicochemical QC</span> High-Risk Recall: ${((lab.high_risk_recall || 0) * 100).toFixed(1)}% | Macro F1: ${((lab.macro_f1 || 0) * 100).toFixed(2)}%`;
}

async function toggleUser(userId) {
  try {
    const res = await API.request(`/api/admin/users/${userId}/toggle`, { method: "PATCH" });
    showToast(`Account ${res.email} is now ${res.is_active ? "Active" : "Deactivated"}.`, "success");
    loadAdminData();
  } catch (err) {
    showToast(err.message, "error");
  }
}
