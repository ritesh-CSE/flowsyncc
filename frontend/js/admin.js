// Admin dashboard: live overview, alerts, queue control, staffing, what-if, analytics.
let sel = null;
let live = null;
const charts = {};

function chart(id, config) {
  if (charts[id]) charts[id].destroy();
  charts[id] = new Chart($("#" + id), config);
}

async function loadOverview() {
  const o = await api("/api/admin/overview");
  $("#simToggle").checked = o.clock.simulator;
  $("#overview tbody").innerHTML = o.venues.map((v) => `
    <tr class="click ${sel === v.venue_id ? "sel" : ""}" data-id="${v.venue_id}">
      <td><b>${esc(v.name)}</b><div class="tiny muted">${esc(v.type)} · ${esc(v.area)}</div></td>
      <td>${v.open_now ? v.waiting : "–"}</td>
      <td>${v.open_now ? fmtMin(v.est_wait_minutes) : "closed"}</td>
      <td>${v.open_now ? crowdBadge(v.crowd) : `<span class="badge b-closed">closed</span>`}</td>
      <td>${v.counters}/${v.max_counters}</td>
      <td>${v.arrivals_last_hour} / ${v.predicted_arrivals_this_hour}</td>
    </tr>`).join("");
  $$("#overview tr.click").forEach((r) => (r.onclick = () => selectVenue(+r.dataset.id)));
  $("#alerts").innerHTML = o.alerts.length
    ? o.alerts.map((a) => `<div class="alert ${a.severity}"><b>${esc(a.venue)}</b><br>${esc(a.text)}</div>`).join("")
    : `<div class="empty">✅ All calm. No surges, safety or long-wait alerts.</div>`;
}

async function loadModel() {
  const m = await api("/api/admin/model");
  const f = m.forecast;
  $("#modelCard").innerHTML = `
    <div>Crowd forecast: <b>${esc(f.model)}</b></div>
    <div class="muted">MAE ${f.mae_arrivals_per_hour} arrivals/h vs baseline ${f.baseline_mae} (<b>${f.improvement_pct}% better</b>) on ${f.holdout_days}-day holdout</div>
    <div style="margin-top:.3rem">No-show model: <b>${esc(m.noshow.model)}</b> · AUC ${m.noshow.auc}</div>
    <div style="margin-top:.3rem">Assistant: <b>${esc(m.assistant.model)}</b> · ${m.assistant.claude_available ? "Claude enabled" : "offline fallback"}</div>
    <button class="sm ghost" id="retrain" style="margin-top:.5rem">Retrain forecast</button>`;
  $("#retrain").onclick = async () => { toast("Retraining…"); await api("/api/admin/model/retrain", { method: "POST" }); loadModel(); toast("Model retrained"); };
}

async function selectVenue(id) {
  sel = id;
  $("#detail").classList.remove("hidden");
  await loadOverview();
  await Promise.all([refreshLive(), loadStaffing(), loadPerf(), loadFeedback(), loadAppts()]);
  const v = live;
  $("#wCounters").max = v.max_counters;
  $("#wCounters").value = v.counters;
  runWhatIf();
  $("#detail").scrollIntoView({ behavior: "smooth" });
}

async function refreshLive() {
  if (!sel) return;
  live = await api(`/api/venues/${sel}/live`);
  const l = live;
  $("#dName").textContent = l.name;
  $("#dMeta").textContent = `${l.type} · ${l.area} · ${l.open_now ? "open" : "closed now"} · as of ${l.as_of.slice(11, 16)}`;
  $("#cNum").textContent = l.counters;
  $("#kW").textContent = l.waiting;
  $("#kE").textContent = fmtMin(l.est_wait_minutes);
  $("#kA").textContent = fmtMin(l.avg_actual_wait_last_hour);
  $("#kH").innerHTML = `${Math.round((100 * l.people_in_hall) / l.hall_capacity)}% ${crowdBadge(l.crowd)}`;
  const byCounter = Object.fromEntries(l.serving.map((s) => [s.counter, s]));
  let html = "";
  for (let c = 1; c <= l.counters; c++) {
    const s = byCounter[c];
    html += `<div class="counter"><div class="c">Counter ${c}</div><div class="t">${s ? esc(s.number) : "—"}</div>
      <div class="tiny muted">${s ? esc(s.name) : "free"}</div></div>`;
  }
  $("#counters").innerHTML = html;
  $("#nextUp").innerHTML = l.next_up.length
    ? l.next_up.map((t) => `<span class="badge ${t.priority !== "normal" ? "b-warning" : "b-type"}">${esc(t.number)}${t.priority !== "normal" ? " · " + esc(t.priority) : ""}${t.source === "appointment" ? " · appt" : ""}</span>`).join("")
    : `<span class="empty">Queue is empty</span>`;
}

async function loadStaffing() {
  const s = await api(`/api/admin/venues/${sel}/staffing`);
  $("#advice").innerHTML = s.advice.length
    ? s.advice.map((a) => `<li>${a.kind === "add" ? "➕" : "➖"} ${esc(a.text)}</li>`).join("")
    : `<li>✅ Current staffing meets the ${s.target_wait}-minute target all day.</li>`;
  const hours = s.hours.filter((h) => h.arrivals >= 0.5);
  chart("staffChart", {
    data: {
      labels: hours.map((h) => hh(h.hour)),
      datasets: [
        { type: "bar", label: "Counters needed", data: hours.map((h) => h.counters_needed), backgroundColor: "rgba(36,86,214,.35)", borderRadius: 4 },
        { type: "line", label: "Counters open", data: hours.map((h) => h.counters_open), borderColor: "#1e8e5a", stepped: true, pointRadius: 0 },
      ],
    },
    options: { plugins: { legend: { labels: { boxWidth: 12 } } }, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } },
  });
}

let wTimer = null;
function scheduleWhatIf() { clearTimeout(wTimer); wTimer = setTimeout(runWhatIf, 200); }
async function runWhatIf() {
  const body = { counters: +$("#wCounters").value, online_shift_pct: +$("#wShift").value, service_change_pct: +$("#wSvc").value };
  $("#wCountersV").textContent = body.counters;
  $("#wShiftV").textContent = body.online_shift_pct + "%";
  $("#wSvcV").textContent = (body.service_change_pct > 0 ? "+" : "") + body.service_change_pct + "%";
  const w = await api(`/api/admin/venues/${sel}/whatif`, { method: "POST", body });
  if (w.closed) { $("#wSummary").innerHTML = `<div class="empty">Closed today.</div>`; return; }
  const k = (label, a, b, unit) => `<div class="kpi"><div class="label">${label}</div>
    <div class="value">${b}${unit}</div><div class="tiny ${b <= a ? "" : "muted"}" style="color:${b < a ? "var(--ok)" : b > a ? "var(--bad)" : "var(--muted)"}">was ${a}${unit}</div></div>`;
  $("#wSummary").innerHTML = k("Avg wait", w.baseline.avg_wait, w.projected.avg_wait, " min") +
    k("Peak wait", w.baseline.peak_wait, w.projected.peak_wait, " min") +
    k("Person-hours waiting", w.baseline.person_hours_waiting, w.projected.person_hours_waiting, " h");
  chart("whatifChart", {
    type: "line",
    data: {
      labels: w.hours.map((h) => hh(h.hour)),
      datasets: [
        { label: "Current wait (min)", data: w.hours.map((h) => h.baseline_wait), borderColor: "#c53030", tension: .3 },
        { label: "Scenario wait (min)", data: w.hours.map((h) => h.projected_wait), borderColor: "#1e8e5a", tension: .3, borderDash: [5, 4] },
      ],
    },
    options: { aspectRatio: 2.2, plugins: { legend: { labels: { boxWidth: 12 } } }, scales: { y: { beginAtZero: true, title: { display: true, text: "wait (min)" } } } },
  });
}
["wCounters", "wShift", "wSvc"].forEach((id) => ($("#" + id).oninput = scheduleWhatIf));

async function loadPerf() {
  const p = await api(`/api/admin/venues/${sel}/performance`);
  $("#perf").innerHTML = `
    <div class="grid g2">
      <div class="kpi"><div class="label">Tokens today</div><div class="value">${p.tokens_today}</div></div>
      <div class="kpi"><div class="label">Served</div><div class="value">${p.served_today}</div></div>
      <div class="kpi"><div class="label">Avg / P90 wait</div><div class="value" style="font-size:1.1rem">${fmtMin(p.avg_wait_today)} / ${fmtMin(p.p90_wait_today)}</div></div>
      <div class="kpi"><div class="label">No-shows</div><div class="value">${p.no_shows_today}</div></div>
    </div>
    <div style="margin-top:.5rem">Historic peak hours: ${p.historic_peak_hours.map((h) => `<b>${hh(h.hour)}</b> (${h.avg_arrivals}/h)`).join(", ")}</div>
    <div class="muted">Sources: ${Object.entries(p.token_sources).map(([k, v]) => `${esc(k)} ${v}`).join(" · ") || "–"}</div>`;
  chart("weekdayChart", {
    type: "bar",
    data: { labels: p.historic_by_weekday.map((d) => d.day), datasets: [{ label: "Avg arrivals/hour by weekday", data: p.historic_by_weekday.map((d) => d.avg_arrivals_per_hour), backgroundColor: "rgba(36,86,214,.45)", borderRadius: 4 }] },
    options: { plugins: { legend: { labels: { boxWidth: 12 } } } },
  });
}

async function loadFeedback() {
  const f = await api(`/api/admin/venues/${sel}/feedback`);
  if (!f.count) { $("#feedback").innerHTML = `<div class="empty">No feedback yet.</div>`; return; }
  const mood = f.avg_sentiment >= 0.2 ? "😊" : f.avg_sentiment <= -0.2 ? "😟" : "😐";
  $("#feedback").innerHTML = `
    <div class="row"><span class="big">${f.avg_rating}★</span><span class="muted">${f.count} reviews · sentiment ${mood} ${f.avg_sentiment}</span></div>
    <div style="margin:.5rem 0">${f.topics.map((t) => `<span class="badge ${t.avg_sentiment < 0 ? "b-High" : "b-ok"}" style="margin:0 .2rem .2rem 0">${esc(t.topic)} · ${t.mentions}</span>`).join("")}</div>
    <ul class="list">${f.recent.slice(0, 5).map((r) => `<li>${"★".repeat(r.rating)} <span class="muted">${esc(r.text || "(no comment)")}</span></li>`).join("")}</ul>`;
}

async function loadAppts() {
  const rows = await api(`/api/admin/venues/${sel}/appointments`);
  $("#appts").innerHTML = rows.length ? `<table><thead><tr><th>#</th><th>When</th><th>Who</th><th>No-show risk</th></tr></thead><tbody>
    ${rows.map((a) => `<tr><td>${a.id}</td><td>${esc(a.slot_start.slice(5, 16).replace("T", " "))}</td>
      <td>${esc(a.name)}${a.priority !== "normal" ? ` <span class="badge b-warning">${esc(a.priority)}</span>` : ""}<div class="tiny muted">${esc(a.service_name)} · ${esc(a.status)}</div></td>
      <td><span class="badge ${a.noshow_prob >= 0.35 ? "b-High" : a.noshow_prob >= 0.2 ? "b-Moderate" : "b-ok"}">${Math.round(a.noshow_prob * 100)}%</span></td></tr>`).join("")}
    </tbody></table>` : `<div class="empty">No upcoming appointments.</div>`;
}

$("#callNext").onclick = async () => {
  try { const t = await api(`/api/admin/venues/${sel}/call-next`, { method: "POST" }); toast(`Calling ${t.number} to counter ${t.counter}`); refreshLive(); }
  catch (e) { toast(e.message); }
};
const setCounters = async (d) => {
  await api(`/api/admin/venues/${sel}/counters`, { method: "PUT", body: { counters: live.counters + d } });
  await refreshLive(); loadStaffing(); $("#wCounters").value = live.counters; runWhatIf();
};
$("#cMinus").onclick = () => setCounters(-1);
$("#cPlus").onclick = () => setCounters(1);
$("#simToggle").onchange = (e) => api("/api/admin/simulator", { method: "POST", body: { enabled: e.target.checked } });
$("#surgeBtn").onclick = async () => {
  const id = sel || 5;
  await api("/api/admin/simulator", { method: "POST", body: { surge_venue_id: id } });
  toast("Surge started: arrivals ×4 for 20 simulated minutes. Watch the alerts.");
};

(async function () {
  await startClock();
  await Promise.all([loadOverview(), loadModel()]);
  selectVenue(1);
  setInterval(() => { loadOverview(); refreshLive(); }, 3000);
  setInterval(() => { if (sel) { loadPerf(); loadFeedback(); loadAppts(); } }, 15000);
})();
