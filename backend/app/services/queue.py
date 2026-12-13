"""Digital tokens, priority-aware ordering, live status, ETAs and 'leave now' guidance."""
import datetime as dt
import math

from .. import db
from ..clock import clock, iso, parse
from ..ml.forecast import forecaster
from ..ml.queueing import crowd_level

# Priority boosts are expressed as "minutes of waiting credit". Seniors etc. move ahead, but a
# normal visitor who has waited 20+ minutes longer is still served first: priority without starvation.
PRIORITY_CREDIT = {"normal": 0, "senior": 20, "pregnant": 20, "disabled": 20, "emergency": 600}
APPOINTMENT_CREDIT = 15
PRIORITIES = list(PRIORITY_CREDIT)


class QueueError(ValueError):
    pass


def venue(venue_id: int) -> dict:
    v = db.query_one("SELECT * FROM venues WHERE id=?", (venue_id,))
    if not v:
        raise QueueError(f"Venue {venue_id} not found")
    return v


def service(service_id: int) -> dict:
    s = db.query_one("SELECT * FROM services WHERE id=?", (service_id,))
    if not s:
        raise QueueError(f"Service {service_id} not found")
    return s


def notify(message: str, token_id: int | None = None, appointment_id: int | None = None,
           phone: str = ""):
    now = iso(clock.now())
    with db.tx() as c:
        c.execute("INSERT INTO notifications(token_id,appointment_id,channel,message,created_at) VALUES (?,?,?,?,?)",
                  (token_id, appointment_id, "in_app", message, now))
        if phone:
            # SMS / WhatsApp gateway stub: plug Twilio or WhatsApp Business API in here.
            c.execute("INSERT INTO notifications(token_id,appointment_id,channel,message,created_at) VALUES (?,?,?,?,?)",
                      (token_id, appointment_id, "sms", message, now))


def _next_number(venue_id: int, service_id: int) -> str:
    services = db.query("SELECT id FROM services WHERE venue_id=? ORDER BY id", (venue_id,))
    prefix = "ABCDEFGH"[[s["id"] for s in services].index(service_id)]
    day = clock.today().isoformat()
    n = db.query_one("SELECT COUNT(*) n FROM tokens WHERE venue_id=? AND service_id=? AND substr(created_at,1,10)=?",
                     (venue_id, service_id, day))["n"]
    return f"{prefix}-{n + 1:03d}"


def issue_token(venue_id: int, service_id: int, name: str, phone: str = "", priority: str = "normal",
                source: str = "walkin", travel_minutes: int | None = None) -> dict:
    v = venue(venue_id)
    s = service(service_id)
    if s["venue_id"] != venue_id:
        raise QueueError("Service does not belong to this venue")
    if priority not in PRIORITY_CREDIT:
        raise QueueError(f"priority must be one of {PRIORITIES}")
    now = clock.now()
    if not (v["open_hour"] <= now.hour < v["close_hour"]):
        raise QueueError(f"{v['name']} is closed now (open {v['open_hour']}:00–{v['close_hour']}:00). "
                         "Book an appointment instead.")
    number = _next_number(venue_id, service_id)
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO tokens(venue_id,service_id,number,name,phone,priority,source,travel_minutes,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (venue_id, service_id, number, name.strip() or "Guest", phone, priority, source,
             travel_minutes, iso(now)))
        tid = cur.lastrowid
    notify(f"Token {number} issued at {v['name']} for {s['name']}.", token_id=tid, phone=phone)
    return token_status(tid)


def _ordered_waiting(venue_id: int) -> list[dict]:
    rows = db.query("SELECT * FROM tokens WHERE venue_id=? AND status='waiting'", (venue_id,))
    now = clock.now()

    def score(t):
        waited = (now - parse(t["created_at"])).total_seconds() / 60
        credit = PRIORITY_CREDIT.get(t["priority"], 0) + (APPOINTMENT_CREDIT if t["source"] == "appointment" else 0)
        return -(waited + credit)

    return sorted(rows, key=lambda t: (score(t), t["id"]))


def _service_minutes(venue_id: int) -> dict:
    return {s["id"]: s["avg_minutes"] for s in db.query("SELECT id, avg_minutes FROM services WHERE venue_id=?", (venue_id,))}


def token_status(token_id: int) -> dict:
    t = db.query_one("SELECT * FROM tokens WHERE id=?", (token_id,))
    if not t:
        raise QueueError("Token not found")
    v = venue(t["venue_id"])
    s = service(t["service_id"])
    out = {**t, "venue_name": v["name"], "service_name": s["name"], "documents": s["documents"]}
    if t["status"] == "waiting":
        order = _ordered_waiting(t["venue_id"])
        mins = _service_minutes(t["venue_id"])
        pos = next(i for i, x in enumerate(order) if x["id"] == token_id)
        ahead_work = sum(mins[x["service_id"]] for x in order[:pos])
        serving = db.query("SELECT * FROM tokens WHERE venue_id=? AND status='serving'", (t["venue_id"],))
        busy = sum(mins[x["service_id"]] * 0.5 for x in serving)  # half-done on average
        eta = (ahead_work + busy) / max(v["counters"], 1)
        out.update({
            "position": pos + 1,
            "people_ahead": pos,
            "eta_minutes": round(eta),
            "eta_range": [max(0, round(eta * 0.75)), round(eta * 1.3 + 2)],
            "expected_call_at": iso(clock.now() + dt.timedelta(minutes=eta)),
        })
        if t["travel_minutes"] is not None:
            leave_in = eta - t["travel_minutes"] - 5
            out["leave_in_minutes"] = round(leave_in)
            out["leave_advice"] = ("Leave now – it's almost your turn." if leave_in <= 0 else
                                   f"Relax. Leave in about {round(leave_in)} min to arrive just in time.")
    return out


def call_next(venue_id: int, counter: int | None = None) -> dict | None:
    v = venue(venue_id)
    order = _ordered_waiting(venue_id)
    if not order:
        return None
    if counter is None:
        busy = {r["counter"] for r in db.query("SELECT counter FROM tokens WHERE venue_id=? AND status='serving'", (venue_id,))}
        free = [i for i in range(1, v["counters"] + 1) if i not in busy]
        counter = free[0] if free else 1
    t = order[0]
    with db.tx() as c:
        c.execute("UPDATE tokens SET status='serving', counter=?, called_at=? WHERE id=?",
                  (counter, iso(clock.now()), t["id"]))
    notify(f"Token {t['number']}: please proceed to counter {counter}.", token_id=t["id"], phone=t["phone"])
    # warn the people who are now close to the front
    for nxt in order[1:4]:
        already = db.query_one("SELECT 1 FROM notifications WHERE token_id=? AND message LIKE 'Almost your turn%'", (nxt["id"],))
        if not already:
            notify(f"Almost your turn: token {nxt['number']} will be called in a few minutes.",
                   token_id=nxt["id"], phone=nxt["phone"])
    return token_status(t["id"])


def complete(token_id: int, status: str = "done") -> dict:
    if status not in ("done", "no_show", "cancelled"):
        raise QueueError("bad status")
    with db.tx() as c:
        c.execute("UPDATE tokens SET status=?, completed_at=? WHERE id=?", (status, iso(clock.now()), token_id))
    return token_status(token_id)


def live_status(venue_id: int) -> dict:
    v = venue(venue_id)
    now = clock.now()
    waiting = _ordered_waiting(venue_id)
    serving = db.query("SELECT * FROM tokens WHERE venue_id=? AND status='serving' ORDER BY counter", (venue_id,))
    mins = _service_minutes(venue_id)
    work = sum(mins[t["service_id"]] for t in waiting) + sum(mins[t["service_id"]] * 0.5 for t in serving)
    est_wait = work / max(v["counters"], 1)
    hour_ago = iso(now - dt.timedelta(hours=1))
    quarter_ago = iso(now - dt.timedelta(minutes=15))
    arrivals_hr = db.query_one("SELECT COUNT(*) n FROM tokens WHERE venue_id=? AND created_at>=?", (venue_id, hour_ago))["n"]
    arrivals_15 = db.query_one("SELECT COUNT(*) n FROM tokens WHERE venue_id=? AND created_at>=?", (venue_id, quarter_ago))["n"]
    served = db.query("SELECT created_at, called_at FROM tokens WHERE venue_id=? AND called_at>=?", (venue_id, hour_ago))
    waits = [(parse(r["called_at"]) - parse(r["created_at"])).total_seconds() / 60 for r in served]
    open_now = v["open_hour"] <= now.hour < v["close_hour"]
    predicted = forecaster.predict_arrivals(v, now.date(), now.hour) if open_now else 0
    people = len(waiting) + len(serving)
    return {
        "venue_id": venue_id,
        "name": v["name"],
        "type": v["type"],
        "area": v["area"],
        "open_now": open_now,
        "counters": v["counters"],
        "max_counters": v["max_counters"],
        "waiting": len(waiting),
        "serving": [{"number": t["number"], "counter": t["counter"], "name": t["name"]} for t in serving],
        "next_up": [{"number": t["number"], "priority": t["priority"], "source": t["source"]} for t in waiting[:6]],
        "est_wait_minutes": round(est_wait),
        "arrivals_last_hour": arrivals_hr,
        "arrivals_last_15min": arrivals_15,
        "predicted_arrivals_this_hour": round(predicted, 1),
        "served_last_hour": len(waits),
        "avg_actual_wait_last_hour": round(sum(waits) / len(waits), 1) if waits else None,
        "people_in_hall": people,
        "hall_capacity": v["hall_capacity"],
        "crowd": crowd_level(people, v["hall_capacity"]),
        "as_of": iso(now),
    }


def set_counters(venue_id: int, counters: int) -> dict:
    v = venue(venue_id)
    counters = max(1, min(int(counters), v["max_counters"]))
    with db.tx() as c:
        c.execute("UPDATE venues SET counters=? WHERE id=?", (counters, venue_id))
    forecaster._venues.pop(venue_id, None)
    return live_status(venue_id)


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    r = 6371
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def nearby_alternatives(venue_id: int, lat: float | None = None, lng: float | None = None,
                        city_kmph: float = 20.0) -> dict:
    """Cross-branch load balancing: compare total time (travel + wait) across branches of the same type."""
    v = venue(venue_id)
    lat = v["lat"] if lat is None else lat
    lng = v["lng"] if lng is None else lng
    options = []
    for o in db.query("SELECT * FROM venues WHERE type=?", (v["type"],)):
        st = live_status(o["id"])
        km = haversine_km(lat, lng, o["lat"], o["lng"])
        travel = round(km / city_kmph * 60)
        options.append({"venue_id": o["id"], "name": o["name"], "area": o["area"],
                        "distance_km": round(km, 1), "travel_minutes": travel,
                        "wait_minutes": st["est_wait_minutes"], "crowd": st["crowd"],
                        "open_now": st["open_now"],
                        "total_minutes": travel + st["est_wait_minutes"]})
    options.sort(key=lambda x: (not x["open_now"], x["total_minutes"]))
    here = next(x for x in options if x["venue_id"] == venue_id)
    best = options[0]
    suggestion = None
    if best["venue_id"] != venue_id and here["total_minutes"] - best["total_minutes"] >= 10:
        suggestion = (f"{best['name']} ({best['distance_km']} km away) has a {best['wait_minutes']}-minute wait "
                      f"instead of {here['wait_minutes']}. You'd save about {here['total_minutes'] - best['total_minutes']} min.")
    return {"options": options, "suggestion": suggestion}
