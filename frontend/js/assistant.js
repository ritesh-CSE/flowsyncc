// Floating AI booking assistant.
(function () {
  const history = [];
  const fab = document.createElement("button");
  fab.className = "fab";
  fab.innerHTML = "💬 Book with AI";
  const box = document.createElement("div");
  box.className = "chat";
  box.innerHTML = `
    <div class="head">
      <div class="row between"><b>FlowSync Assistant</b><button class="sm ghost" style="color:#fff;border-color:rgba(255,255,255,.4)" id="chatClose">✕</button></div>
      <div class="tiny" id="chatMode">Books the least crowded slot for you · any language</div>
    </div>
    <div class="body" id="chatBody"></div>
    <div class="suggest">
      <span class="chip">Doctor appointment tomorrow morning</span>
      <span class="chip">Passport next week, my father is a senior citizen</span>
      <span class="chip">Open a bank account on Friday</span>
      <span class="chip">कल सुबह बैंक जाना है</span>
    </div>
    <form id="chatForm"><input id="chatInput" placeholder="e.g. I need a blood test this week" autocomplete="off"><button>Send</button></form>`;
  document.body.append(fab, box);
  const body = $("#chatBody", box);

  const add = (role, html) => {
    const m = document.createElement("div");
    m.className = `msg ${role}`;
    m.innerHTML = html;
    body.appendChild(m);
    body.scrollTop = body.scrollHeight;
    return m;
  };
  add("assistant", "Hi! Tell me what you need and when. I'll find the slot with the shortest predicted wait.");

  fab.onclick = () => { box.classList.toggle("open"); $("#chatInput", box).focus(); };
  $("#chatClose", box).onclick = () => box.classList.remove("open");
  $$(".suggest .chip", box).forEach((c) => (c.onclick = () => send(c.textContent)));
  $("#chatForm", box).onsubmit = (e) => { e.preventDefault(); const v = $("#chatInput", box).value.trim(); if (v) send(v); };

  async function send(text) {
    $("#chatInput", box).value = "";
    add("user", esc(text));
    history.push({ role: "user", content: text });
    const wait = add("assistant", "<span class='muted'>Thinking…</span>");
    try {
      const r = await api("/api/assistant/chat", { method: "POST", body: { messages: history.slice(-20) } });
      history.push({ role: "assistant", content: r.reply });
      $("#chatMode", box).textContent = r.mode === "claude" ? "Powered by Claude · any language" : "Built-in assistant (offline mode)";
      let html = esc(r.reply);
      if (r.note) html += `<div class="tiny muted" style="margin-top:.3rem">${esc(r.note)}</div>`;
      if (r.slots?.length) {
        html += `<div class="slots">${r.slots.map((s, i) => `
          <div class="slot"><div class="when">${esc(s.label)}</div>
          <div class="tiny muted">~${Math.round(s.expected_wait_minutes)} min wait · ${esc(s.crowd)} crowd · ${s.seats_left} left</div>
          <button class="sm" data-i="${i}" style="margin-top:.35rem">Book this</button></div>`).join("")}</div>`;
      }
      if (r.appointment) {
        rememberAppointment(r.appointment);
        html += `<div class="callout ok" style="margin-top:.5rem">✅ Appointment #${r.appointment.id} · ${esc(r.appointment.label)}</div>`;
      }
      wait.innerHTML = html;
      $$("button[data-i]", wait).forEach((b) => (b.onclick = () => bookFromChat(r.slots[+b.dataset.i], r.priority)));
    } catch (e) {
      wait.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`;
    }
    body.scrollTop = body.scrollHeight;
  }

  async function bookFromChat(slot, priority) {
    const name = prompt("Name for the booking:", store.get("name", ""));
    if (!name) return;
    store.set("name", name);
    try {
      const a = await api("/api/appointments", {
        method: "POST",
        body: { venue_id: slot.venue_id, service_id: slot.service_id, slot_start: slot.slot_start, name,
                priority: priority || "normal", channel: "assistant" },
      });
      rememberAppointment(a);
      add("assistant", `✅ Booked! Appointment #${a.id}: ${esc(a.service_name)} at ${esc(a.venue_name)}, ${esc(a.label)}.\nBring: ${esc(a.documents)}`);
      history.push({ role: "assistant", content: `Booked appointment #${a.id} for ${a.label}.` });
    } catch (e) { add("assistant", `<span style="color:var(--bad)">${esc(e.message)}</span>`); }
  }

  function rememberAppointment(a) {
    const list = store.get("appointments", []);
    if (!list.includes(a.id)) list.unshift(a.id);
    store.set("appointments", list.slice(0, 20));
    window.dispatchEvent(new CustomEvent("fs:appointments"));
  }
})();
