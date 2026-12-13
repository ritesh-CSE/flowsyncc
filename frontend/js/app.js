// Visitor app: venues, live queue, tokens, best-time heatmap, forecast and booking.
let venues = [];
let current = null;
let typeFilter = "all";
let fcChart = null;
const TYPES = { all: "All", hospital: "🏥 Hospitals", bank: "🏦 Banks", railway: "🚆 Railway", government: "🏛 Government", college: "🎓 Colleges" };

async function loadVenues() {
  venues = await api("/api/venues");
  renderVenues();
  if (current) {
    current = venues.find((v) => v.id === current.id) || current;
  }
}

function renderVenues() {
  $("#typeChips").innerHTML = Object.entries(TYPES)
    .map(([k, v]) => `<span class="chip ${k === typeFilter ? "active" : ""}" data-t="${k}">${v}</span>`).join("");
  $$("#typeChips .chip").forEach((c) => (c.onclick = () => { typeFilter = c.dataset.t; renderVenues(); }));
  const list = venues.filter((v) => typeFilter === "all" || v.type === typeFilter);
  $("#venueList").innerHTML = list.map((v) => `
    <div class="card venue ${current?.id === v.id ? "selected" : ""}" data-id="${v.id}">
      <div class="row between"><span class="badge b-type">${esc(v.type)}</span>
        ${v.live.open_now ? crowdBadge(v.live.crowd) : `<span class="badge b-closed">Closed</span>`}</div>
      <div class="name" style="margin-top:.4rem">${esc(v.name)}</div>
      <div class="small muted">${esc(v.area)} · ${hh(v.open_hour)}–${hh(v.close_hour)}</div>
      <div class="meta"><div><span class="big">${v.live.open_now ? v.live.est_wait_minutes : "–"}</span> <span class="muted small">min wait</span></div>
        <div class="small muted">${v.live.waiting} in queue</div></div>
    </div>`).join("");
  $$(".venue").forEach((el) => (el.onclick = () => selectVenue(+el.dataset.id)));
}

async function selectVenue(id) {
  current = venues.find((v) => v.id === id);
  renderVenues();
  $("#venuePanel").classList.remove("hidden");
  $("#vName").textContent = current.name;
  $("#vMeta").textContent = `${current.area}, ${current.city} · open ${hh(current.open_hour)}–${hh(current.close_hour)}`;
  $$(".svcSelect").forEach((s) => (s.innerHTML = current.services.map((x) => `<option value="${x.id}">${esc(x.name)} (~${x.avg_minutes} min)</option>`).join("")));
  updateDocs();
  const today = (await api("/api/clock")).now.slice(0, 10);
  const f = $("#slotForm");
  f.date_from.value = today;
  const end = new Date(today); end.setDate(end.getDate() + 6);
  f.date_to.value = end.toISOString().slice(0, 10);
  $("#slotList").innerHTML = "";
  await Promise.all([refreshLive(), loadHeatmap(), loadForecast(), loadAlternatives()]);
  $("#venuePanel").scrollIntoView({ behavior: "smooth", block: "start" });
}

function updateDocs() {
  const sid = +$("#tokenForm").service_id.value;
  const s = current.services.find((x) => x.id === sid);
  $("#docsHint").textContent = s ? `📄 Bring: ${s.documents}` : "";
}

async function refreshLive() {
  if (!current) return;
  const l = await api(`/api/venues/${current.id}/live`);
  $("#kWaiting").textContent = l.waiting;
  $("#kWait").textContent = l.open_now ? fmtMin(l.est_wait_minutes) : "Closed";
  $("#kCounters").textContent = `${l.counters}/${l.max_counters}`;
  $("#kArr").textContent = l.predicted_arrivals_this_hour;
  $("#vBadges").innerHTML = `<span class="badge b-type">${esc(l.type)}</span>` +
    (l.open_now ? crowdBadge(l.crowd) + `<span class="badge b-closed">${l.people_in_hall}/${l.hall_capacity} in hall</span>` : `<span class="badge b-closed">Closed now</span>`);
}

async function loadAlternatives() {
  const a = await api(`/api/venues/${current.id}/alternatives`);
  $("#altBox").innerHTML = a.suggestion
    ? `<div class="callout warn">💡 ${esc(a.suggestion)} <a href="#" data-id="${a.options[0].venue_id}" id="altGo">Switch →</a></div>`
    : "";
  const go = $("#altGo");
  if (go) go.onclick = (e) => { e.preventDefault(); selectVenue(+go.dataset.id); };
}

async function loadHeatmap() {
  const h = await api(`/api/venues/${current.id}/heatmap`);
  const hours = [];
  for (let x = h.open_hour; x < h.close_hour; x++) hours.push(x);
  let html = `<div></div>` + hours.map((x) => `<div class="hd">${x}</div>`).join("");
  for (const d of h.days) {
    html += `<div class="day">${esc(d.label)}</div>`;
    for (const c of d.hours) {
      const closed = d.closed || c.arrivals < 0.5;
      html += `<div class="cell" style="background:${waitColor(c.wait.mean, closed)}" title="${esc(d.label)} ${hh(c.hour)} · ${closed ? "closed" : `~${Math.round(c.wait.mean)} min wait (${c.wait.low}–${c.wait.high}) · ${c.crowd} crowd · ${c.arrivals} arrivals/h`}">${closed ? "" : Math.round(c.wait.mean)}</div>`;
    }
  }
  const el = $("#heatmap");
  el.style.gridTemplateColumns = `auto repeat(${hours.length}, 1fr)`;
  el.innerHTML = html;
  $("#bestTime").innerHTML = h.best
    ? `🟢 Calmest time: <b>${esc(h.best.label)}, ${hh(h.best.hour)}</b> (~${Math.round(h.best.wait)} min predicted wait)`
    : "Closed all week.";
}

async function loadForecast() {
  const f = await api(`/api/venues/${current.id}/forecast`);
  const labels = f.hours.map((h) => hh(h.hour));
  const data = {
    labels,
    datasets: [
      { type: "bar", label: "Predicted arrivals/hour", data: f.hours.map((h) => h.arrivals), backgroundColor: "rgba(36,86,214,.25)", borderRadius: 4, yAxisID: "y" },
      { type: "line", label: "Predicted wait (min)", data: f.hours.map((h) => h.wait.mean), borderColor: "#c53030", backgroundColor: "#c53030", tension: .35, yAxisID: "y1" },
    ],
  };
  const reasons = f.hours.map((h) => h.reasons.map((r) => `${r.effect_pct > 0 ? "+" : ""}${r.effect_pct}% ${r.factor}`));
  if (fcChart) fcChart.destroy();
  fcChart = new Chart($("#fcChart"), {
    data,
    options: {
      responsive: true, interaction: { mode: "index", intersect: false },
      plugins: { tooltip: { callbacks: { afterBody: (items) => reasons[items[0].dataIndex].length ? ["Why:", ...reasons[items[0].dataIndex]] : [] } } },
      scales: { y: { beginAtZero: true, title: { display: true, text: "arrivals" } },
                y1: { beginAtZero: true, position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "wait (min)" } } },
    },
  });
}

// ---------- tokens ----------
$("#tokenForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    if ("Notification" in window && Notification.permission === "default") Notification.requestPermission();
    const t = await api("/api/tokens", {
      method: "POST",
      body: { venue_id: current.id, service_id: +f.service_id.value, name: f.name.value, phone: f.phone.value,
              priority: f.priority.value, travel_minutes: f.travel_minutes.value ? +f.travel_minutes.value : null },
    });
    store.set("name", f.name.value);
    const list = store.get("tokens", []);
    list.unshift(t.id);
    store.set("tokens", list.slice(0, 10));
    toast(`Token ${t.number} issued – you're #${t.position} in line`);
    renderTokens();
  } catch (err) { toast("⚠️ " + err.message); }
};
$("#tokenForm").service_id.onchange = updateDocs;

$("#useLoc").onclick = () => {
  if (!navigator.geolocation) return toast("Location not available");
  navigator.geolocation.getCurrentPosition(async (pos) => {
    const a = await api(`/api/venues/${current.id}/alternatives?lat=${pos.coords.latitude}&lng=${pos.coords.longitude}`);
    const here = a.options.find((o) => o.venue_id === current.id);
    $("#tokenForm").travel_minutes.value = Math.min(here.travel_minutes, 600);
    toast(`~${here.distance_km} km away, about ${here.travel_minutes} min by road`);
  }, () => toast("Couldn't get your location"));
};

const notified = new Set(store.get("notified", []));
async function renderTokens() {
  const ids = store.get("tokens", []);
  if (!ids.length) return;
  const items = [];
  for (const id of ids) {
    try { items.push(await api(`/api/tokens/${id}`)); } catch {}
  }
  const active = items.filter((t) => ["waiting", "serving"].includes(t.status));
  const recent = items.filter((t) => !["waiting", "serving"].includes(t.status)).slice(0, 3);
  $("#myTokens").innerHTML = (active.concat(recent)).map((t) => {
    for (const n of t.notifications || []) {
      const key = `${t.id}:${n.message}`;
      if (!notified.has(key)) { notified.add(key); if (active.includes(t)) { toast("🔔 " + n.message); notifyBrowser("FlowSync", n.message); } }
    }
    let state = "";
    if (t.status === "waiting") {
      const pct = Math.max(5, Math.min(95, 100 - t.people_ahead * 6));
      state = `<div class="row between" style="margin:.4rem 0"><span>#${t.position} in line · ${t.people_ahead} ahead</span>
                 <b>${t.eta_range[0]}–${t.eta_range[1]} min</b></div>
               <div class="progress"><div style="width:${pct}%"></div></div>
               ${t.leave_advice ? `<div class="callout ${t.leave_in_minutes <= 0 ? "bad" : ""}" style="margin-top:.6rem">🚗 ${esc(t.leave_advice)}</div>` : ""}
               <div class="row" style="margin-top:.6rem"><button class="sm ghost" data-cancel="${t.id}">Cancel token</button></div>`;
    } else if (t.status === "serving") {
      state = `<div class="callout ok" style="margin-top:.4rem">🔔 It's your turn – please go to <b>counter ${t.counter}</b>.</div>`;
    } else if (t.status === "done") {
      state = `<div class="row" style="margin-top:.4rem"><span class="small muted">Done. How was it?</span>
               ${[1, 2, 3, 4, 5].map((r) => `<button class="sm ghost" data-fb="${t.id}" data-v="${t.venue_id}" data-r="${r}">${"★".repeat(r)}</button>`).join("")}</div>`;
    } else state = `<div class="small muted">${esc(t.status.replace("_", " "))}</div>`;
    return `<div class="card flat token" style="margin-bottom:.6rem">
      <div class="row between"><span class="num">${esc(t.number)}</span><span class="small muted">${esc(t.venue_name)}<br>${esc(t.service_name)}</span></div>
      ${t.priority !== "normal" ? `<span class="badge b-warning">${esc(t.priority)} priority</span>` : ""}
      ${state}</div>`;
  }).join("") || `<div class="empty">No active tokens.</div>`;
  store.set("notified", [...notified].slice(-200));
  $$("[data-cancel]").forEach((b) => (b.onclick = async () => { await api(`/api/tokens/${b.dataset.cancel}/cancel`, { method: "POST" }); renderTokens(); }));
  $$("[data-fb]").forEach((b) => (b.onclick = async () => {
    const text = prompt("Anything to add? (optional)") || "";
    const r = await api("/api/feedback", { method: "POST", body: { venue_id: +b.dataset.v, token_id: +b.dataset.fb, rating: +b.dataset.r, text } });
    toast(`Thanks for the feedback!${r.topics.length ? " Noted: " + r.topics.join(", ") : ""}`);
    store.set("tokens", store.get("tokens", []).filter((x) => x !== +b.dataset.fb));
    renderTokens();
  }));
}

// ---------- booking ----------
$$(".tab").forEach((t) => (t.onclick = () => {
  $$(".tab").forEach((x) => x.classList.toggle("active", x === t));
  ["tToken", "tBook"].forEach((id) => $("#" + id).classList.toggle("hidden", id !== t.dataset.tab));
}));

$("#slotForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = e.target;
  const qs = new URLSearchParams({ venue_id: current.id, service_id: f.service_id.value, date_from: f.date_from.value,
    date_to: f.date_to.value, window: f.window.value, priority: f.priority.value, limit: 9 });
  try {
    const slots = await api(`/api/slots?${qs}`);
    $("#slotList").innerHTML = slots.length ? slots.map((s, i) => `
      <div class="slot"><div class="when">${esc(s.label)}</div>
        <div class="tiny muted">~${Math.round(s.expected_wait_minutes)} min wait · ${esc(s.crowd)} crowd</div>
        <div class="tiny muted">${s.seats_left} seats left</div>
        <button class="sm" data-i="${i}" style="margin-top:.4rem">Book</button></div>`).join("")
      : `<div class="empty">No free slots in this range.</div>`;
    $$("#slotList [data-i]").forEach((b) => (b.onclick = () => bookSlot(slots[+b.dataset.i], +f.service_id.value, f.priority.value)));
  } catch (err) { toast("⚠️ " + err.message); }
};

async function bookSlot(slot, serviceId, priority) {
  const name = prompt("Name for the booking:", store.get("name", ""));
  if (!name) return;
  store.set("name", name);
  try {
    const a = await api("/api/appointments", { method: "POST", body: { venue_id: current.id, service_id: serviceId, slot_start: slot.slot_start, name, priority } });
    const list = store.get("appointments", []);
    list.unshift(a.id);
    store.set("appointments", list.slice(0, 20));
    toast(`✅ Appointment #${a.id} booked for ${a.label}`);
    renderAppointments();
    $("#slotForm").requestSubmit();
  } catch (err) { toast("⚠️ " + err.message); }
}

async function renderAppointments() {
  const ids = store.get("appointments", []);
  if (!ids.length) return;
  const items = [];
  for (const id of ids) { try { items.push(await api(`/api/appointments/${id}`)); } catch {} }
  $("#myAppts").innerHTML = items.filter((a) => a.status !== "rescheduled").slice(0, 6).map((a) => {
    const offer = (a.notifications || []).find((n) => n.message.startsWith("Heavy delay"));
    return `<div class="card flat" style="margin-bottom:.6rem">
      <div class="row between"><b>#${a.id} · ${esc(a.service_name)}</b><span class="badge ${a.status === "booked" ? "b-ok" : "b-closed"}">${esc(a.status.replace("_", " "))}</span></div>
      <div class="small">${esc(a.venue_name)}</div>
      <div class="small muted">${esc(a.label)} · no-show risk ${(a.noshow_prob * 100).toFixed(0)}%</div>
      <div class="tiny muted">📄 ${esc(a.documents)}</div>
      ${offer && a.status === "booked" ? `<div class="callout warn" style="margin-top:.5rem">${esc(offer.message)}</div>` : ""}
      ${a.status === "booked" ? `<div class="row" style="margin-top:.5rem">
        <button class="sm ok" data-ci="${a.id}">Check in</button>
        <button class="sm ghost" data-rs="${a.id}">Move to calmer slot</button>
        <button class="sm ghost" data-cx="${a.id}">Cancel</button></div>` : ""}
      ${a.token_id ? `<div class="tiny muted">Token issued on check-in – see My tokens.</div>` : ""}
    </div>`;
  }).join("");
  $$("[data-ci]").forEach((b) => (b.onclick = async () => {
    try {
      const t = await api(`/api/appointments/${b.dataset.ci}/checkin`, { method: "POST" });
      const list = store.get("tokens", []); list.unshift(t.id); store.set("tokens", list);
      toast(`Checked in – token ${t.number}`); renderAppointments(); renderTokens();
    } catch (err) { toast("⚠️ " + err.message); }
  }));
  $$("[data-cx]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Cancel this appointment?")) return;
    await api(`/api/appointments/${b.dataset.cx}/cancel`, { method: "POST" }); renderAppointments();
  }));
  $$("[data-rs]").forEach((b) => (b.onclick = async () => {
    const a = items.find((x) => x.id === +b.dataset.rs);
    const slots = await api(`/api/slots?venue_id=${a.venue_id}&service_id=${a.service_id}&priority=${a.priority}&limit=1`);
    if (!slots.length) return toast("No better slot found");
    if (!confirm(`Move to ${slots[0].label} (~${Math.round(slots[0].expected_wait_minutes)} min predicted wait)?`)) return;
    const n = await api(`/api/appointments/${a.id}/reschedule`, { method: "POST", body: { new_slot_start: slots[0].slot_start } });
    const list = store.get("appointments", []).map((x) => (x === a.id ? n.id : x));
    store.set("appointments", list);
    toast(`Moved to ${n.label}`); renderAppointments();
  }));
}
window.addEventListener("fs:appointments", renderAppointments);

// ---------- boot ----------
(async function () {
  await startClock();
  await loadVenues();
  renderTokens();
  renderAppointments();
  setInterval(async () => { await loadVenues(); refreshLive(); renderTokens(); }, 4000);
  setInterval(() => { if (current) loadAlternatives(); renderAppointments(); }, 15000);
})();
