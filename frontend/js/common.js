// Shared helpers for the user app and the admin dashboard.
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = data.detail || res.statusText;
    if (Array.isArray(msg)) msg = msg.map((d) => `${d.loc?.slice(-1)[0]}: ${d.msg}`).join("; ");
    throw new Error(msg);
  }
  return data;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function toast(msg, ms = 3500) {
  let wrap = $(".toast-wrap");
  if (!wrap) { wrap = document.createElement("div"); wrap.className = "toast-wrap"; document.body.appendChild(wrap); }
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = msg;
  wrap.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

const crowdBadge = (c) => `<span class="badge b-${esc(c)}">${esc(c)}</span>`;
const hh = (h) => `${String(h).padStart(2, "0")}:00`;
const fmtMin = (m) => (m == null ? "–" : m < 60 ? `${Math.round(m)} min` : `${Math.floor(m / 60)} h ${Math.round(m % 60)} min`);

// colour scale for predicted waits (green -> amber -> red)
function waitColor(w, closed) {
  if (closed) return "#eef0f4";
  const stops = [[0, [214, 242, 226]], [10, [167, 224, 190]], [20, [253, 230, 160]], [35, [251, 186, 120]], [60, [239, 118, 118]]];
  for (let i = 1; i < stops.length; i++) {
    if (w <= stops[i][0]) {
      const [a, ca] = stops[i - 1], [b, cb] = stops[i];
      const t = (w - a) / (b - a);
      const c = ca.map((v, k) => Math.round(v + (cb[k] - v) * t));
      return `rgb(${c.join(",")})`;
    }
  }
  return "rgb(220,80,80)";
}

async function startClock() {
  const el = $("#clock");
  const tick = async () => {
    try {
      const c = await api("/api/clock");
      el.innerHTML = `<b>${esc(c.label)}</b>${c.demo ? ` · demo clock ×${c.speed}` : ""}`;
    } catch { el.textContent = "offline"; }
  };
  await tick();
  setInterval(tick, 5000);
}

const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem("fs_" + k)) ?? d; } catch { return d; } },
  set(k, v) { localStorage.setItem("fs_" + k, JSON.stringify(v)); },
};

function notifyBrowser(title, body) {
  if (!("Notification" in window)) return;
  if (Notification.permission === "granted") new Notification(title, { body });
}
