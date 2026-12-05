// ASTRA-X mission control front-end.
import { LineChart, drawGauge, drawOrbit } from "/static/charts.js";

const $ = id => document.getElementById(id);
const C = { accent: "#38bdf8", green: "#22c55e", amber: "#f59e0b", red: "#ef4444", violet: "#a78bfa",
  grey: "#7b879e", pink: "#f472b6", teal: "#2dd4bf", yellow: "#facc15", orange: "#fb923c" };
const STATUS_C = { nominal: C.green, warning: C.amber, critical: C.red };
const ECLIPSE_START = 0.64;
const S = { rows: [], state: null, meta: null, view: "overview", twin: null, twinLoading: false, decSig: "", histLoaded: false };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const f = (v, d = 1) => (v == null || !isFinite(v)) ? "–" : (+v).toFixed(d);

// ------------------------------------------------------------------ helpers
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 3200);
}
async function api(path, body, method = "POST") {
  try {
    const r = await fetch(path, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { toast("⚠ " + (j.detail || r.statusText)); return null; }
    return j;
  } catch (e) { toast("⚠ server unreachable"); return null; }
}
function eclipseRegions() {
  const out = []; let start = null;
  for (const r of S.rows) {
    if (r.eclipse && start == null) start = r.t;
    if (!r.eclipse && start != null) { out.push([start, r.t]); start = null; }
  }
  if (start != null) out.push([start, S.rows[S.rows.length - 1].t + 1]);
  return out;
}
const firstT = () => S.rows.length ? S.rows[0].t : 0;
const win = (s, w) => { const x0 = Math.max(firstT(), s.t - w); return [x0, Math.max(s.t, x0 + 30)]; };
const series = (key, x0, scale = 1) => S.rows.filter(r => r.t >= x0).map(r => [r.t, r[key] == null ? null : r[key] * scale]);
const fmtClock = t => { t = Math.max(0, Math.floor(t)); const h = Math.floor(t / 3600), m = Math.floor(t / 60) % 60, s = t % 60;
  return [h, m, s].map(x => String(x).padStart(2, "0")).join(":"); };

// ------------------------------------------------------------------ charts
const regions = eclipseRegions;
const LIM = {
  temp_payload: [{ y: 50, color: C.amber, label: "warn 50" }, { y: 65, color: C.red, label: "crit 65" }],
  temp_battery: [{ y: 32, color: C.amber, label: "warn 32" }, { y: 40, color: C.red, label: "crit 40" }],
  soc: [{ y: 40, color: C.amber, label: "warn 40" }, { y: 25, color: C.red, label: "crit 25" }],
  att_error: [{ y: 2, color: C.amber, label: "warn 2°" }, { y: 4, color: C.red, label: "crit 4°" }],
};
const ch = {
  thermal: new LineChart($("chThermal"), { hlines: LIM.temp_payload, regions }),
  power: new LineChart($("chPower"), { hlines: [{ y: 25, color: C.red, label: "SOC crit 25" }], regions, yFixed: [0, 100] }),
  anom: new LineChart($("chAnom"), { yFixed: [0, 100], hlines: [{ y: 40, color: C.amber, label: "warning" }, { y: 80, color: C.red, label: "critical" }], regions }),
  fcTp: new LineChart($("fcTp"), { hlines: LIM.temp_payload, minSpan: 10 }),
  fcTb: new LineChart($("fcTb"), { hlines: LIM.temp_battery, minSpan: 10 }),
  fcSoc: new LineChart($("fcSoc"), { hlines: LIM.soc, minSpan: 10 }),
  fcAtt: new LineChart($("fcAtt"), { hlines: LIM.att_error, minSpan: 1, yMin: 0 }),
  esn0: new LineChart($("chEsn0"), { regions, minSpan: 4 }),
  thr: new LineChart($("chThr"), { regions, yMin: 0 }),
  per: new LineChart($("chPer"), { yMin: 0, minSpan: 1 }),
};
const relX = t0 => v => (v - t0 >= 0 ? "+" : "") + Math.round(v - t0) + "s";
["wiTp", "wiTb", "wiSoc", "wiAtt", "dsTp", "dsTb", "dsSoc", "dsAtt"].forEach((id, i) => {
  const key = ["temp_payload", "temp_battery", "soc", "att_error"][i % 4];
  ch[id] = new LineChart($(id), { xTicks: 4, hlines: LIM[key], minSpan: key === "att_error" ? 1 : 10, yMin: key === "att_error" ? 0 : undefined });
});

// ------------------------------------------------------------------ navigation
document.querySelectorAll(".side a[data-view]").forEach(a => a.onclick = () => show(a.dataset.view));
function show(view) {
  S.view = view;
  document.querySelectorAll(".side a[data-view]").forEach(a => a.classList.toggle("active", a.dataset.view === view));
  document.querySelectorAll(".view").forEach(v => v.classList.toggle("active", v.id === "view-" + view));
  if (view === "twin") initTwin();
  if (view === "history") loadHistory();
  if (view === "decision") S.decSig = "";
  render();
}

// ------------------------------------------------------------------ controls
$("demoBtn").onclick = async () => { if (await api("/api/scenario/demo")) { toast("Demo scenario started: overheating, then RF degradation"); show("overview"); } };
$("pauseBtn").onclick = () => api("/api/control", { paused: !(S.state && S.state.paused) });
$("speedSel").onchange = e => api("/api/control", { speed: +e.target.value });
$("autoSel").onchange = e => api("/api/control", { autonomy: e.target.value });
$("sevIn").oninput = e => $("sevOut").textContent = (+e.target.value).toFixed(2);
$("rampIn").oninput = e => $("rampOut").textContent = e.target.value;
$("injectBtn").onclick = () => api("/api/fault", { name: $("faultSel").value, severity: +$("sevIn").value, ramp: +$("rampIn").value })
  .then(r => r && toast("Fault injected into the simulator"));
$("clearBtn").onclick = () => api("/api/clear").then(r => r && toast("Faults cleared, twin re-synchronised"));
$("scenBtn").onclick = () => api("/api/scenario/" + $("scenSel").value).then(r => r && toast("Scenario started"));
$("plantSel").onchange = e => api("/api/plant", { preset: e.target.value })
  .then(r => r && toast(e.target.value === "mismatch" ? "Spacecraft now differs from its model - twin is re-commissioning" : "Spacecraft matches its model again"));
$("recalBtn").onclick = () => api("/api/recalibrate").then(r => r && toast("Twin calibration restarted"));
$("adaptChk").onchange = e => api("/api/control", { adaptive_comms: e.target.checked });
$("wiHyp").onchange = e => { const c = e.target.value === "custom"; $("wiFaultL").classList.toggle("hidden", !c); $("wiSevL").classList.toggle("hidden", !c); };
$("wiRun").onclick = runWhatIf;
$("hRefresh").onclick = () => loadHistory();
$("hSession").onchange = () => loadHistory(); $("hKind").onchange = () => loadHistory();
$("resetBtn").onclick = async () => { if (confirm("Start a new session? The simulator is reset; history is kept.")) { await api("/api/reset"); S.rows = []; loadHistory(); } };

function initMeta(meta) {
  S.meta = meta;
  const opts = obj => Object.entries(obj).map(([k, v]) => `<option value="${k}">${esc(v.label || v)}</option>`).join("");
  $("faultSel").innerHTML = opts(meta.faults);
  $("wiFault").innerHTML = opts(meta.faults);
  $("scenSel").innerHTML = opts(meta.scenarios);
  const acts = Object.entries(meta.actions);
  $("wiAction").innerHTML = acts.map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  $("manualCmds").innerHTML = acts.filter(([k]) => k !== "monitor").map(([k, v]) =>
    `<button class="btn small" data-act="${k}">${esc(v)}</button>`).join("");
  $("manualCmds").querySelectorAll("button").forEach(b => b.onclick = () => {
    if (confirm(`Execute (in simulation): ${meta.actions[b.dataset.act]}?`)) api("/api/action", { action: b.dataset.act });
  });
  renderModelCard(meta.model_card);
}

// ------------------------------------------------------------------ start-up overlay
function showInit(m) {
  let o = $("initOverlay");
  if (!o) { o = document.createElement("div"); o.id = "initOverlay"; o.className = "init-overlay"; document.body.appendChild(o); }
  o.innerHTML = `<div class="init-box"><div class="spin${m.error ? " err" : ""}"></div><h3>${m.error ? "ASTRA-X failed to start" : "Initialising ASTRA-X"}</h3>
    <p>${esc(m.message)}</p><p class="fine">${m.error ? "Check the server console." : "First start trains the AI models (about 1-2 minutes); later starts load them instantly."}</p></div>`;
}
function hideInit() { const o = $("initOverlay"); if (o) o.remove(); }

// ------------------------------------------------------------------ websocket
function connect() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => { $("conn").className = "conn on"; };
  ws.onclose = () => { $("conn").className = "conn off"; setTimeout(connect, 2000); };
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.type === "status") { showInit(m); return; }
    if (m.type === "backlog") { hideInit(); S.rows = m.telemetry; initMeta(m.meta); return; }
    if (m.type !== "state") return;
    if (S.state && m.session !== S.state.session) { S.rows = []; S.decSig = ""; }
    S.state = m;
    const lastT = S.rows.length ? S.rows[S.rows.length - 1].t : -Infinity;
    (m.rows || []).forEach(r => { if (r.t > lastT) S.rows.push(r); });
    if (S.rows.length > 1500) S.rows.splice(0, S.rows.length - 1500);
    render();
  };
  setInterval(() => ws.readyState === 1 && ws.send("ping"), 20000);
}

// ------------------------------------------------------------------ render
function render() {
  const s = S.state; if (!s) return;
  renderHeader(s);
  renderSimPanel(s);
  ({ overview: renderOverview, ai: renderAI, twin: renderTwin, comms: renderComms, decision: renderDecision, history: () => {} })[S.view](s);
}

function renderHeader(s) {
  const t = s.telemetry, ai = s.ai;
  $("clock").textContent = fmtClock(s.t);
  const sb = $("sunBadge"); sb.textContent = t.in_eclipse ? "ECLIPSE" : "SUNLIT"; sb.className = "badge " + (t.in_eclipse ? "ecl" : "sun");
  const lb = $("linkBadge"); lb.textContent = t.link_visible ? `LINK ${s.comms.modcod}` : "NO LINK"; lb.className = "badge " + (t.link_visible ? "up" : "down");
  const sp = $("statusPill"); sp.textContent = ai.status.toUpperCase(); sp.className = "pill " + ai.status;
  $("healthTop").textContent = Math.round(ai.health); $("healthTop").style.color = STATUS_C[ai.status];
  $("pauseBtn").textContent = s.paused ? "Resume" : "Pause";
  if (document.activeElement !== $("speedSel")) $("speedSel").value = s.speed;
  if (document.activeElement !== $("autoSel")) $("autoSel").value = s.autonomy;
  const pend = s.decisions.filter(d => d.status === "pending").length;
  $("pendBadge").textContent = pend; $("pendBadge").classList.toggle("hidden", !pend);
}

function renderSimPanel(s) {
  renderCalib(s);
  const fl = Object.entries(s.faults_injected);
  $("activeFaults").innerHTML = fl.length ? fl.map(([k, v]) =>
    `<div><span>${esc(S.meta ? S.meta.faults[k].label : k)}</span><b>${f(v, 2)}</b></div>`).join("")
    : '<span class="hint">No faults injected</span>';
}

function pendingFor(s) {
  return s.decisions.find(d => d.status === "pending");
}

function recommendationText(s) {
  const ai = s.ai, d = pendingFor(s);
  if (d) {
    const top = d.candidates.find(c => c.action === d.recommended) || d.candidates[0];
    const sm = top.summary, vs = top.vs_no_action;
    let txt = `<b>${esc(top.description)}</b> — decision #${d.id}, awaiting operator approval. `;
    txt += `Predicted (${180} s): payload peak ${f(sm.peak_temp_payload)} °C, battery SOC ≥ ${f(sm.min_soc, 0)} %, `;
    txt += top.violations.length ? `<span class="viol">${top.violations.length} constraint violation(s)</span>.` : `<span class="okv">no constraint violations</span>.`;
    if (vs) txt += ` vs no action: Δ payload peak ${f(vs.peak_temp_payload)} °C, Δ min SOC ${f(vs.min_soc)} %.`;
    return txt;
  }
  const ex = s.decisions.find(x => x.status === "executed" || x.status === "auto-executed");
  if (ai.status === "nominal") return ex && ex.outcome ? `Last action outcome: <b>${esc(ex.outcome.result)}</b>. Continue nominal operations.` : "Continue nominal operations.";
  if (ex && !ex.outcome) return `Action <b>${esc(S.meta.actions[ex.executed_action])}</b> executed (decision #${ex.id}); verifying outcome…`;
  return "Collecting evidence — the decision engine opens a decision once the root cause is confirmed.";
}

function renderOverview(s) {
  const t = s.telemetry, ai = s.ai;
  drawGauge($("gauge"), ai.health, STATUS_C[ai.status], "health score / 100");
  $("anomOv").textContent = f(ai.anomaly_score, 0);
  const alerts = Object.values(ai.subsystems).filter(x => x.status !== "nominal").length + s.edge.length;
  $("alertCount").textContent = alerts;
  // alert card
  $("alertCard").className = "card alert-card " + ai.status;
  $("alertStatus").textContent = ai.status.toUpperCase(); $("alertStatus").className = "pill " + ai.status;
  const maxRisk = Math.max(...Object.values(ai.subsystems).map(x => x.risk));
  $("alertRisk").textContent = Math.round(maxRisk); $("alertRisk").style.color = STATUS_C[ai.status];
  $("alertIssue").textContent = ai.issue || "No anomalies detected. Telemetry matches the digital twin.";
  $("alertObs").innerHTML = (ai.observations.length ? ai.observations : ["All channels within 3σ of the digital-twin expectation."])
    .map(o => `<li>${esc(o)}</li>`).join("");
  $("alertRec").innerHTML = recommendationText(s);
  drawOrbit($("orbit"), t.phase, ECLIPSE_START, t.elevation, t.link_visible);
  $("phaseOv").textContent = `${Math.round(t.phase * 100)} % ${t.in_eclipse ? "· eclipse" : "· sun"}`;
  $("elevOv").textContent = t.link_visible ? f(t.elevation, 0) + "°" : "below mask";
  // subsystem cards
  $("subCards").innerHTML = Object.entries(ai.subsystems).map(([k, v]) => `
    <div class="card sub"><div class="name">${esc(v.label)}<span class="dot bg-${v.status}"></span></div>
    <div class="riskv c-${v.status}">${Math.round(v.risk)}<small> risk</small></div>
    <div class="bar"><i class="bg-${v.status}" style="width:${Math.min(100, v.risk)}%"></i></div></div>`).join("");
  // KPIs
  const k = (label, val, unit, cls = "") => `<div class="card kpi ${cls}"><span>${label}</span><b>${val}</b><em>${unit}</em></div>`;
  const lvl = (v, w, c, dir) => dir === "high" ? (v >= c ? "crit" : v >= w ? "warn" : "") : (v <= c ? "crit" : v <= w ? "warn" : "");
  $("kpis").innerHTML = [
    k("Battery SOC", f(t.soc, 1), "%", lvl(t.soc, 40, 25, "low")),
    k("Bus voltage", f(t.battery_voltage, 2), "V", lvl(t.battery_voltage, 7.0, 6.8, "low")),
    k("Bus current", f(t.bus_current, 2), "A", lvl(t.bus_current, 7.5, 8.5, "high")),
    k("Payload temp", f(t.temp_payload, 1), "°C", lvl(t.temp_payload, 50, 65, "high")),
    k("Battery temp", f(t.temp_battery, 1), "°C", lvl(t.temp_battery, 32, 40, "high")),
    k("Attitude error", f(t.att_error, 2), "°", lvl(t.att_error, 2, 4, "high")),
    k("Downlink C/N0", t.link_visible ? f(t.cn0, 1) : "—", "dB-Hz"),
    k("Throughput", f(s.comms.throughput, 2), "Mbps"),
  ].join("");
  const xr = win(s, 300), x0 = xr[0];
  ch.thermal.draw([
    { name: "Payload", color: C.orange, data: series("temp_payload", x0) },
    { name: "Payload (twin)", color: C.grey, dash: [4, 3], data: series("exp_temp_payload", x0) },
    { name: "Battery", color: C.violet, data: series("temp_battery", x0) },
    { name: "Battery (twin)", color: "#5b5f8a", dash: [4, 3], data: series("exp_temp_battery", x0) },
    { name: "OBC", color: C.teal, data: series("temp_obc", x0), width: 1 },
  ], [], xr);
  ch.power.draw([
    { name: "SOC %", color: C.green, data: series("soc", x0), width: 2 },
    { name: "Solar W", color: C.yellow, data: series("solar_power", x0), width: 1.2 },
    { name: "Load W", color: C.pink, data: series("load_power", x0), width: 1.2 },
  ], [], xr);
  renderFeed($("feedOv"), s.events.slice(-14).reverse());
  renderHIL(s);
}

function renderFeed(el, evs) {
  el.innerHTML = evs.map(e => `<div class="lv-${e.level}"><span class="t">T+${Math.round(e.t)}</span><span class="k">${esc(e.kind)}</span><span>${esc(e.message)}</span></div>`).join("")
    || '<div class="empty">No events yet</div>';
}

function renderHIL(s) {
  const h = s.hil;
  if (!h.active) {
    $("hilBox").innerHTML = `<p class="muted">No hardware node connected. Flash <code>firmware/esp32_astra</code> to an ESP32 with DS18B20 / INA219 / MPU6050,
      or run <code>python tools/esp32_emulator.py</code>. Readings POSTed to <code>/api/ingest</code> are blended into the OBC temperature and gyro-Z channels.</p>
      ${h.samples ? `<p class="muted">Last device: ${esc(h.device)} (${h.samples} samples, link lost)</p>` : ""}`;
    return;
  }
  const r = h.raw;
  $("hilBox").innerHTML = `<p><span class="pill nominal">LIVE</span> <b>${esc(h.device)}</b> · ${h.samples} samples ·
    ${h.baseline ? "calibrated" : "calibrating…"} · blending ${h.enabled ? "ON" : "OFF"}</p>
    <table class="tbl"><tr><th>Sensor</th><th class="num">Reading</th><th class="num">Baseline</th></tr>
    ${Object.entries(r).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="num">${f(v, 2)}</td><td class="num">${h.baseline ? f(h.baseline[k], 2) : "–"}</td></tr>`).join("")}</table>
    <p><button class="btn small" id="hilCal">Re-calibrate</button> <button class="btn small" id="hilTog">${h.enabled ? "Disable" : "Enable"} blending</button></p>`;
  $("hilCal").onclick = () => api("/api/hil/calibrate");
  $("hilTog").onclick = () => api("/api/control", { hil_enabled: !h.enabled });
}

// ------------------------------------------------------------------ AI view
function renderAI(s) {
  const ai = s.ai, x0 = win(s, 400)[0];
  ch.anom.draw([
    { name: "Anomaly score", color: C.red, data: series("anomaly", x0), width: 1.8 },
    { name: "Health", color: C.green, data: series("health", x0) },
  ], [], win(s, 400));
  const ds = ai.diagnoses || (ai.diagnosis ? [ai.diagnosis] : []);
  $("diagBox").innerHTML = ds.length
    ? `<div class="lbl">${ds.length > 1 ? `${ds.length} concurrent root causes` : "Probable root cause"}</div>` + ds.map(d => `
       <div class="diag-item"><b class="c-${ai.status}">${esc(d.label)}</b>
       <div>Subsystem: ${esc(d.subsystem)} · ${d.source === "classifier" ? "classifier confidence" : "signature fit"} ${f(d.probability * 100, 0)} % · est. severity ${f(d.severity_est, 2)}
       ${d.severity_slope > 0 ? `(growing ${f(d.severity_slope * 60, 2)}/min)` : ""} <span class="muted">· ${esc(d.source)}</span></div></div>`).join("")
    : `<div class="lbl">Probable root cause</div><b class="c-nominal">None</b><div class="muted">Classifier reports nominal behaviour or evidence is insufficient.</div>`;
  $("probBars").innerHTML = Object.entries(ai.probabilities).map(([k, p]) => {
    const lab = k === "nominal" ? "Nominal" : (S.meta ? S.meta.faults[k].label : k);
    const col = k === "nominal" ? C.green : p > 0.45 ? C.red : C.accent;
    return `<div class="b"><span title="${esc(lab)}">${esc(lab.length > 24 ? lab.slice(0, 23) + "…" : lab)}</span>
      <div class="bar"><i style="width:${p * 100}%;background:${col}"></i></div><span class="num">${f(p * 100, 0)}%</span></div>`;
  }).join("");
  $("resTable").innerHTML = `<table class="tbl"><tr><th>Channel</th><th class="num">Measured</th><th class="num">Twin expected</th><th class="num">Residual</th><th class="num">z</th><th>Deviation</th></tr>
    ${ai.residuals.map(r => {
      const z = r.z, w = Math.min(Math.abs(z), 12) / 12 * 50, col = Math.abs(z) > 6 ? C.red : Math.abs(z) > 3 ? C.amber : C.accent;
      return `<tr${Math.abs(z) > 3 ? ' class="hl"' : ""}><td>${esc(r.label)}</td><td class="num">${f(r.measured, 2)} ${esc(r.unit)}</td>
        <td class="num">${f(r.expected, 2)}</td><td class="num">${r.residual >= 0 ? "+" : ""}${f(r.residual, 2)}</td><td class="num">${f(z, 1)}</td>
        <td><div class="zbar"><i style="background:${col};${z >= 0 ? `left:50%;width:${w}%` : `left:${50 - w}%;width:${w}%`}"></i></div></td></tr>`;
    }).join("")}</table>`;
  const fc = s.forecast;
  const hyp = fc ? [].concat(fc.hypothesis || []) : [];
  $("fcHyp").textContent = !fc ? "" : (hyp.length ? `— physics: twin + fault hypothesis (${hyp.map(h => S.meta ? S.meta.faults[h].label : h).join(" + ")})` : "— physics: nominal twin propagation")
    + (fc.lstm ? " · data-driven: twin + LSTM residual forecast" : "");
  const plotFc = (chart, key, live) => {
    const hx0 = Math.max(firstT(), s.t - 120);
    const ser = [{ name: "Measured", color: C.accent, data: series(live, hx0), width: 1.8 }];
    const bands = [];
    if (fc) {
      ser.push({ name: "Physics forecast", color: C.amber, dash: [5, 3], data: fc.traj.t.map((t, i) => [t, fc.traj[key][i]]), width: 1.8 });
      bands.push({ color: "rgba(245,158,11,0.13)", data: fc.traj.t.map((t, i) => [t, fc.bands[key].lo[i], fc.bands[key].hi[i]]) });
      if (fc.lstm && fc.lstm[key]) ser.push({ name: "LSTM", color: C.violet, dash: [2, 3], data: fc.lstm.t.map((t, i) => [t, fc.lstm[key][i]]), width: 1.6 });
    }
    chart.draw(ser, bands, [hx0, s.t + 120], [{ x: s.t, label: "now" }]);
    const el = $("ttl-" + key); if (!el) return;
    const ttl = fc && fc.ttl[key];
    el.innerHTML = !ttl ? "" : ttl.crit === 0 ? `<span class="c-critical"><b>Critical limit exceeded now</b></span>`
      : ttl.warn === 0 && ttl.crit == null ? `<span class="c-warning"><b>Warning limit exceeded</b> · no critical crossing forecast</span>` : ttl.crit != null ? `<span class="c-critical">Critical limit forecast in <b>${f(ttl.crit, 0)} s</b></span>`
      : ttl.warn != null ? `<span class="c-warning">Warning limit forecast in <b>${f(ttl.warn, 0)} s</b></span>` : "No limit crossing forecast within 120 s";
  };
  plotFc(ch.fcTp, "temp_payload", "temp_payload"); plotFc(ch.fcTb, "temp_battery", "temp_battery");
  plotFc(ch.fcSoc, "soc", "soc"); plotFc(ch.fcAtt, "att_error", "att_error");
  const det = Object.entries(s.detection);
  $("detTable").innerHTML = det.length ? `<table class="tbl"><tr><th>Injected fault</th><th class="num">AI flag</th><th class="num">AI root cause</th><th class="num">Threshold alarm</th><th class="num">AI lead</th></tr>
    ${det.map(([k, v]) => `<tr><td>${esc(S.meta ? S.meta.faults[k].label : k)}</td><td class="num">${v.ai_detect != null ? v.ai_detect + " s" : "…"}</td>
      <td class="num">${v.ai_diag != null ? v.ai_diag + " s" : "…"}</td><td class="num">${v.edge_detect != null ? v.edge_detect + " s" : "not yet"}</td>
      <td class="num">${v.ai_detect != null ? (v.edge_detect != null ? f(v.edge_detect - v.ai_detect, 0) + " s" : `≥ ${f(s.t - v.t - v.ai_detect, 0)} s`) : "–"}</td></tr>`).join("")}</table>
      <p class="fine">Seconds after fault onset (simulated). Run <code>python evaluate.py</code> for the multi-run benchmark.</p>`
    : '<div class="empty">Inject a fault or run a scenario to measure detection lead time.</div>';
}

function renderModelCard(mc) {
  if (!mc) return;
  const fc = mc.fault_classifier || {}, ifo = mc.isolation_forest || {};
  $("modelCard").innerHTML = `<table class="tbl">
    <tr><td>Training data</td><td>${esc(mc.data)}</td></tr>
    <tr><td>Anomaly detector</td><td>Isolation Forest, ${ifo.trees} trees, ${ifo.nominal_samples} nominal samples</td></tr>
    <tr><td>Fault classifier</td><td>${esc(fc.model)}</td></tr>
    <tr><td>Hold-out accuracy / macro-F1</td><td><b>${f(fc.holdout_accuracy * 100, 1)} %</b> / ${f(fc.holdout_macro_f1, 3)}</td></tr>
    <tr><td>Per-class F1</td><td>${Object.entries(fc.per_class_f1 || {}).map(([k, v]) => `${esc(k)} ${f(v, 2)}`).join(" · ")}</td></tr>
    <tr><td>Forecaster</td><td>${esc(mc.forecaster)}</td></tr>
    ${mc.lstm ? `<tr><td>LSTM residual forecaster</td><td>${esc(mc.lstm.model)}</td></tr>
    <tr><td>LSTM vs persistence, fault-growth windows (MAE)</td><td>${["temp_payload@60s", "temp_payload@120s", "temp_battery@60s", "att_error@60s"].filter(k => mc.lstm.holdout_residual_change[k]).map(k => {
      const r = mc.lstm.holdout_residual_change[k]; return `${esc(k)}: <b>${f(r.transient_lstm_mae, 2)}</b> vs ${f(r.transient_persistence_mae, 2)}`; }).join("<br>")}</td></tr>` : ""}
    <tr><td>Trained</td><td>${esc(mc.trained_at)} (${mc.train_seconds} s)${mc.loaded_from_cache ? " · loaded from cache" : ""}</td></tr></table>
    <p class="fine">${esc(fc.note || "")} Do not read these as real-spacecraft accuracy.</p>`;
}

// ------------------------------------------------------------------ twin view
async function initTwin() {
  if (S.twin || S.twinLoading) return;
  S.twinLoading = true;
  try {
    const mod = await Promise.race([import("/static/twin.js"),
      new Promise((_, rej) => setTimeout(() => rej(new Error("Three.js CDN timeout")), 6000))]);
    S.twin = mod.initTwin($("twin3d"));
  } catch (e) {
    console.warn("3D twin unavailable, using offline renderer:", e);
    const mod = await import("/static/twin2d.js");
    S.twin = mod.initTwin($("twin3d"));
  }
  const fb = $("twinFallback"); if (fb) fb.remove();
  S.twinLoading = false;
}
function renderTwin(s) {
  const t = s.telemetry;
  if (S.twin) S.twin.update({ att: t.att_error, phase: t.phase, eclipse: t.in_eclipse, link: t.link_visible, subs: s.ai.subsystems });
  const c = s.config;
  $("twinCfg").innerHTML = `<div><span class="muted">Payload</span><b>${c.payload_on ? "ON" : "OFF"}</b></div>
    <div><span class="muted">ADCS mode</span><b>${c.adcs_mode.toUpperCase()}</b></div>
    <div><span class="muted">Transmitter</span><b>${c.tx_power.toUpperCase()}</b></div>
    <div><span class="muted">Battery heater</span><b>${c.heater_enabled ? (c.heater_on ? "ON (heating)" : "ARMED") : "DISABLED"}</b></div>`;
  $("twinTable").innerHTML = `<table class="tbl"><tr><th>Channel</th><th class="num">Spacecraft</th><th class="num">Twin</th><th class="num">Δ</th></tr>
    ${s.ai.residuals.map(r => `<tr${Math.abs(r.z) > 3 ? ' class="hl"' : ""}><td>${esc(r.label)}</td><td class="num">${f(r.measured, 2)}</td>
      <td class="num">${f(r.expected, 2)}</td><td class="num ${Math.abs(r.z) > 6 ? "c-critical" : Math.abs(r.z) > 3 ? "c-warning" : ""}">${r.residual >= 0 ? "+" : ""}${f(r.residual, 2)}</td></tr>`).join("")}</table>`;
}
function plotPair(charts, sets, t0) {
  const keys = ["temp_payload", "temp_battery", "soc", "att_error"];
  const names = ["Payload temp °C", "Battery temp °C", "SOC %", "Attitude error °"];
  keys.forEach((k, i) => {
    charts[i].o.xfmt = relX(t0);
    charts[i].draw(sets.map(st => ({ name: st.name, color: st.color, dash: st.dash, width: st.width || 1.7,
      data: st.traj.t.map((t, j) => [t, st.traj[k][j]]) })), [], null);
    charts[i].c.title = names[i];
  });
}
async function runWhatIf() {
  const hyp = $("wiHyp").value;
  const body = { action: $("wiAction").value, horizon: +$("wiH").value, use_diagnosis: hyp === "diag" };
  if (hyp === "custom") { body.fault = $("wiFault").value; body.severity = +$("wiSev").value; body.use_diagnosis = false; }
  const r = await api("/api/whatif", body); if (!r) return;
  $("wiInfo").textContent = `Hypothesis: ${r.hypothesis.length ? r.hypothesis.join(", ") : "none"} · from T+${Math.round(r.t0)} s`;
  plotPair([ch.wiTp, ch.wiTb, ch.wiSoc, ch.wiAtt], [
    { name: "No action", color: C.grey, dash: [5, 3], traj: r.no_action },
    { name: S.meta.actions[r.action], color: C.accent, traj: r.with_action },
  ], r.t0);
}

// ------------------------------------------------------------------ comms view
function renderComms(s) {
  const c = s.comms;
  const k = (label, val, unit, cls = "") => `<div class="card kpi ${cls}"><span>${label}</span><b>${val}</b><em>${unit}</em></div>`;
  $("commKpis").innerHTML = [
    k("Link condition", c.link_class.toUpperCase(), "", c.link_class === "poor" ? "crit" : c.link_class === "moderate" ? "warn" : ""),
    k("ModCod", c.modcod, ""), k("Symbol rate", f(c.rs_msps, 1), "Msps"),
    k("Es/N0", f(c.esn0, 1), "dB"), k("Link margin", f(c.margin, 1), "dB", c.margin != null && c.margin < 0 ? "crit" : ""),
    k("BER", c.ber != null ? c.ber.toExponential(1) : "–", ""), k("Throughput", f(c.throughput, 2), "Mbps"),
    k("Onboard buffer", f(c.buffer_mb, 0), "Mbit", c.buffer_mb > 200 ? "warn" : ""),
  ].join("");
  const xr = win(s, 300), x0 = xr[0];
  ch.esn0.draw([
    { name: "Es/N0 (current Rs)", color: C.accent, data: series("esn0", x0), width: 1.8 },
    { name: "C/N0 − 60 (1 Msps ref)", color: C.violet, data: S.rows.filter(r => r.t >= x0).map(r => [r.t, r.elevation > 5 ? r.cn0 - 60 : null]) },
  ], [], xr);
  ch.thr.draw([
    { name: c.adaptive ? "Adaptive" : "Live (fixed)", color: C.green, data: series("thr", x0), width: 1.8 },
    { name: "Fixed 8PSK 2/3", color: C.grey, dash: [4, 3], data: series("thr_fixed", x0) },
  ], [], xr);
  ch.per.draw([
    { name: "Frame error % (live)", color: C.green, data: series("per", x0, 100) },
    { name: "Frame error % (fixed)", color: C.red, data: series("per_fixed", x0, 100) },
  ], [], xr);
  const maxM = 16;
  $("ladder").innerHTML = c.ladder.map(l => {
    const m = l.margin, w = m == null ? 0 : Math.max(0, Math.min(1, (m + 4) / (maxM + 4))) * 100;
    const col = m == null ? C.grey : m >= 1 ? C.green : m >= 0 ? C.amber : C.red;
    return `<div class="l ${l.modcod === c.modcod ? "cur" : ""}"><span>${l.modcod === c.modcod ? "▶ " : ""}${l.modcod}</span>
      <div class="bar"><i style="width:${w}%;background:${col}"></i></div><span class="num">${m == null ? "–" : (m >= 0 ? "+" : "") + f(m, 1) + " dB"}</span></div>`;
  }).join("") + `<p class="fine">Required Es/N0 per DVB-S2 QEF thresholds (approx.). Target margin ≥ 1 dB at the predicted C/N0 (${f(c.cn0_pred, 1)} dB-Hz).</p>`;
  if (document.activeElement !== $("adaptChk")) $("adaptChk").checked = c.adaptive;
  const da = c.delivered_mb.adaptive || 0, df = c.delivered_mb.fixed || 0;
  $("commCompare").innerHTML = `<div><span class="muted">Delivered (adaptive)</span><b class="c-nominal">${f(da, 0)} Mbit</b><span class="muted">frame loss ${f((c.frame_loss.adaptive || 0) * 100, 2)} %</span></div>
    <div><span class="muted">Delivered (fixed baseline)</span><b>${f(df, 0)} Mbit</b><span class="muted">frame loss ${f((c.frame_loss.fixed || 0) * 100, 2)} %</span></div>
    <div style="grid-column:span 2"><span class="muted">Adaptations</span> <b style="display:inline">${c.switches}</b> &nbsp; <span class="muted">Recommended now:</span>
    ${c.recommended ? `<b style="display:inline">${esc(c.recommended.modcod)} @ ${c.recommended.rs_msps} Msps</b>` : "<b style='display:inline'>buffer data</b>"}</div>`;
  const adv = { excellent: "Higher-order modulation", moderate: "More robust modulation", poor: "Lower data rate and stronger coding", unavailable: "Buffer data and retry when link returns" };
  $("adviceTbl").innerHTML = `<tr><th>Link condition</th><th>AI recommendation</th></tr>` + Object.entries(adv).map(([k, v]) =>
    `<tr class="${k === c.link_class ? "hl" : ""}"><td>${k[0].toUpperCase() + k.slice(1)}</td><td>${v}</td></tr>`).join("");
}

// ------------------------------------------------------------------ decision view
function renderDecision(s) {
  const pend = s.decisions.filter(d => d.status === "pending");
  const sig = pend.map(d => d.id + ":" + d.revisions + ":" + d.status).join("|") + "#" + s.autonomy;
  if (sig !== S.decSig) {
    S.decSig = sig;
    $("decPending").innerHTML = pend.length ? pend.map(decisionCard).join("") :
      `<div class="card"><div class="empty">No decisions awaiting approval. The engine opens one when the AI confirms a root cause.</div></div>`;
    $("decPending").querySelectorAll("[data-approve]").forEach(b => b.onclick = async () => {
      const [id, act] = b.dataset.approve.split(":");
      if (b.dataset.crit === "1" && !confirm(`Approve critical action (simulation): ${S.meta.actions[act]}?`)) return;
      if (await api(`/api/decision/${id}/approve`, { action: act })) toast("Action approved and executed in simulation");
    });
    $("decPending").querySelectorAll("[data-reject]").forEach(b => b.onclick = () => api(`/api/decision/${b.dataset.reject}/reject`));
    $("decPending").querySelectorAll("[data-resim]").forEach(b => b.onclick = () => api(`/api/decision/${b.dataset.resim}/resimulate`));
    $("decPending").querySelectorAll("[data-view]").forEach(b => b.onclick = () => viewDecision(+b.dataset.view));
    if (pend.length && !S.decViewed) viewDecision(pend[0].id);
  }
  $("decLog").innerHTML = s.decisions.length ? `<table class="tbl"><tr><th>#</th><th>Issue</th><th>Recommended</th><th>Status</th><th>Outcome</th></tr>
    ${s.decisions.map(d => `<tr><td>${d.id}</td><td>${esc(d.issue)}</td><td>${esc(S.meta.actions[d.executed_action || d.recommended])}</td>
      <td>${esc(d.status)}${d.approved_by ? ` <span class="muted">(${esc(d.approved_by)})</span>` : ""}</td>
      <td>${d.outcome ? `<span class="${d.outcome.result === "not effective" ? "c-critical" : d.outcome.result === "contained" ? "c-warning" : "c-nominal"}">${esc(d.outcome.result)}</span> <span class="muted">${Math.round(d.outcome.risk_before)}→${Math.round(d.outcome.risk_after)}</span>` : d.status.includes("executed") ? "verifying…" : "–"}</td></tr>`).join("")}</table>`
    : '<div class="empty">No decisions yet</div>';
}

function decisionCard(d) {
  const rows = d.candidates.map((c, i) => `<tr class="${c.action === d.recommended ? "hl" : ""}">
    <td>${i + 1}</td><td>${esc(c.description)} ${c.action === d.recommended ? '<span class="rec-tag">RECOMMENDED</span>' : ""} ${c.critical ? '<span class="crit-tag">CRITICAL · approval</span>' : ""}</td>
    <td class="num">${f(c.summary.peak_temp_payload)}</td><td class="num">${f(c.summary.peak_temp_battery)}</td><td class="num">${f(c.summary.min_soc)}</td>
    <td class="num">${f(c.summary.peak_att_error, 2)}</td><td class="num">${f(c.summary.data_return_mbps, 2)}</td>
    <td>${c.violations.length ? c.violations.map(v => `<div class="viol">✕ ${esc(v.constraint)} (${v.worst} at +${v.at_s}s)</div>`).join("") : '<span class="okv">✓ none</span>'}</td>
    <td class="num">${f(c.safety_score, 0)}</td><td class="num">${c.mission_impact}</td><td class="num"><b>${f(c.score, 1)}</b></td>
    <td><button class="btn small ok" data-approve="${d.id}:${c.action}" data-crit="${c.critical ? 1 : 0}">Approve</button></td></tr>`).join("");
  return `<div class="card decision ${d.severity}">
    <div class="dh"><b>Decision #${d.id}: ${esc(d.issue)}</b>
      ${d.concurrent && d.concurrent.length ? `<span class="crit-tag">concurrent: ${esc(d.concurrent.join(", "))}</span>` : ""}
      <span>Subsystem <b>${esc(d.subsystem)}</b></span>
      ${d.probability != null ? `<span>Confidence <b>${f(d.probability * 100, 0)} %</b></span>` : ""}
      ${d.severity_est != null ? `<span>Est. severity <b>${f(d.severity_est, 2)}</b></span>` : ""}
      <span class="muted">opened T+${Math.round(d.created)} s · simulation rev ${d.revisions}</span></div>
    <table class="tbl"><tr><th>#</th><th>Candidate action</th><th class="num">Peak payload °C</th><th class="num">Peak batt °C</th><th class="num">Min SOC %</th>
      <th class="num">Peak att °</th><th class="num">Data Mbps</th><th>Constraint check (180 s)</th><th class="num">Safety</th><th class="num">Impact</th><th class="num">Score</th><th></th></tr>${rows}</table>
    <p style="margin:10px 0 0;display:flex;gap:8px"><button class="btn small" data-view="${d.id}">View simulation</button>
      <button class="btn small" data-resim="${d.id}">Re-simulate now</button><button class="btn small danger" data-reject="${d.id}">Reject</button></p></div>`;
}

const PALETTE = [C.accent, C.green, C.violet, C.amber, C.pink, C.teal];
async function viewDecision(id) {
  S.decViewed = id;
  const d = await api(`/api/decision/${id}`, null, "GET"); if (!d) return;
  $("decSimInfo").textContent = `decision #${id} — each candidate propagated on the digital twin with the fault hypothesis`;
  plotPair([ch.dsTp, ch.dsTb, ch.dsSoc, ch.dsAtt], d.candidates.map((c, i) => ({
    name: c.action, color: c.action === "monitor" ? C.grey : PALETTE[i % PALETTE.length], dash: c.action === "monitor" ? [5, 3] : undefined, traj: c.trajectory,
  })), d.t0);
}

// ------------------------------------------------------------------ history
async function loadHistory() {
  const sess = $("hSession").value, kind = $("hKind").value;
  const q = new URLSearchParams({ limit: 800 }); if (sess) q.set("session", sess); if (kind) q.set("kind", kind);
  const r = await api("/api/history?" + q, null, "GET"); if (!r) return;
  const cur = $("hSession").value;
  $("hSession").innerHTML = `<option value="">All sessions</option>` + r.sessions.map(x =>
    `<option value="${x.session}">${x.session} (${x.events} events)</option>`).join("");
  $("hSession").value = cur;
  $("hTable").innerHTML = r.events.map(e => `<div class="ev lv-${e.level}"><span class="t">${esc(e.wall)}</span><span class="t">T+${Math.round(e.t)}</span>
    <span class="k">${esc(e.kind)}</span><span>${esc(e.message)}</span></div>`).join("") || '<div class="empty">No events</div>';
}

connect();

function renderCalib(s) {
  const c = (s.ai && s.ai.calibration) || {}, mism = Object.keys(s.plant_params || {}).length > 0;
  if (document.activeElement !== $("plantSel")) $("plantSel").value = mism ? "mismatch" : "matched";
  $("calibBox").innerHTML = c.commissioning
    ? `<span class="pill warning">COMMISSIONING</span> twin learning bias/gain/lag · ${f(c.remaining_s, 0)} s left (only gross deviations alarm)`
    : `<span class="pill nominal">CALIBRATED</span> ${c.updates ? `${c.updates} calibration updates` : "factory model"}${c.rebaselined ? " · anomaly baseline re-learned" : ""}${c.active === false ? " · noise tracking frozen (anomaly)" : ""}`;
}
