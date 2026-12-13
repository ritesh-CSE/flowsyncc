"""Appointment booking driven by crowd predictions.

* Slots are recommended by *predicted wait*, not by first-free.
* Each booking gets a no-show probability; slots may be safely overbooked by the expected
  number of no-shows (as airlines do).
* When a delay builds up, upcoming appointments are offered a better slot automatically.
"""
import datetime as dt
import math

from .. import db
from ..calendar_signals import rain_flag
from ..clock import clock, iso, parse
from ..ml.forecast import forecaster
from ..ml.noshow import noshow_model
from . import queue as q

SLOT_MINUTES = 30
APPOINTMENT_SHARE = 0.5  # half of capacity stays free for walk-ins
WINDOWS = {"morning": (0, 12), "afternoon": (12, 16), "evening": (16, 24), "any": (0, 24)}


class BookingError(ValueError):
    pass


def _capacity(venue: dict, service_minutes: float) -> int:
    return max(1, math.floor(venue["counters"] * SLOT_MINUTES / service_minutes * APPOINTMENT_SHARE))


def _slot_load(venue_id: int, start: dt.datetime) -> tuple[int, float]:
    rows = db.query("SELECT noshow_prob FROM appointments WHERE venue_id=? AND slot_start=? AND status='booked'",
                    (venue_id, iso(start)))
    return len(rows), sum(r["noshow_prob"] for r in rows)


def find_slots(venue_id: int, service_id: int, date_from: dt.date | None = None,
               date_to: dt.date | None = None, window: str = "any", limit: int = 5,
               priority: str = "normal") -> list[dict]:
    v = q.venue(venue_id)
    s = q.service(service_id)
    if s["venue_id"] != venue_id:
        raise BookingError("Service does not belong to this venue")
    now = clock.now()
    date_from = max(date_from or now.date(), now.date())
    date_to = date_to or date_from + dt.timedelta(days=6)
    if (date_to - date_from).days > 30:
        date_to = date_from + dt.timedelta(days=30)
    lo, hi = WINDOWS.get(window, WINDOWS["any"])
    cap = _capacity(v, s["avg_minutes"])
    slots = []
    d = date_from
    while d <= date_to:
        hours = forecaster.day_forecast(venue_id, d)
        if all(h["arrivals"] < 0.5 for h in hours):  # closed that day
            d += dt.timedelta(days=1)
            continue
        by_hour = {h["hour"]: h for h in hours}
        for hour in range(max(v["open_hour"], lo), min(v["close_hour"], hi)):
            for minute in range(0, 60, SLOT_MINUTES):
                start = dt.datetime.combine(d, dt.time(hour, minute))
                if start <= now + dt.timedelta(minutes=15):
                    continue
                booked, expected_noshows = _slot_load(venue_id, start)
                allowance = cap + math.floor(expected_noshows)  # safe overbooking
                if booked >= allowance:
                    continue
                outlook = by_hour[hour]
                # appointments skip most of the walk-in line, so they wait a fraction of it
                wait = outlook["wait"]["mean"] * 0.35 + booked / cap * s["avg_minutes"]
                slots.append({
                    "_arrivals": outlook["arrivals"],
                    "slot_start": iso(start),
                    "label": start.strftime("%a %d %b, %I:%M %p"),
                    "expected_wait_minutes": round(wait, 1),
                    "crowd": outlook["crowd"],
                    "seats_left": allowance - booked,
                    "noshow_risk": noshow_model.predict((start - now).total_seconds() / 86400, hour,
                                                        start.weekday(), priority,
                                                        rain=rain_flag(d, hour, v["city"])),
                })
        d += dt.timedelta(days=1)
    slots.sort(key=lambda x: (round(x["expected_wait_minutes"]), x["_arrivals"], x["slot_start"]))
    for x in slots:
        x.pop("_arrivals")
    return slots[:limit]


def book(venue_id: int, service_id: int, slot_start: str, name: str, phone: str = "",
         priority: str = "normal", channel: str = "web") -> dict:
    v = q.venue(venue_id)
    s = q.service(service_id)
    if s["venue_id"] != venue_id:
        raise BookingError("Service does not belong to this venue")
    if priority not in q.PRIORITY_CREDIT:
        raise BookingError(f"priority must be one of {q.PRIORITIES}")
    try:
        start = parse(slot_start)
    except ValueError:
        raise BookingError("slot_start must be ISO format, e.g. 2026-12-15T10:30:00")
    now = clock.now()
    if start <= now:
        raise BookingError("That slot is in the past")
    if start.minute % SLOT_MINUTES or not (v["open_hour"] <= start.hour < v["close_hour"]):
        raise BookingError("Not a valid slot for this venue")
    if not name.strip():
        raise BookingError("Name is required")
    booked, exp = _slot_load(venue_id, start)
    if booked >= _capacity(v, s["avg_minutes"]) + math.floor(exp):
        raise BookingError("That slot just filled up – please pick another")
    prior = db.query_one("SELECT COUNT(*) n FROM appointments WHERE phone=? AND phone!='' AND status='no_show'",
                         (phone,))["n"]
    p = noshow_model.predict((start - now).total_seconds() / 86400, start.hour, start.weekday(),
                             priority, prior, rain_flag(start.date(), start.hour, v["city"]))
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO appointments(venue_id,service_id,name,phone,priority,slot_start,noshow_prob,channel,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (venue_id, service_id, name.strip(), phone, priority, iso(start), p, channel, iso(now)))
        aid = cur.lastrowid
    q.notify(f"Appointment #{aid} confirmed: {s['name']} at {v['name']} on {start.strftime('%a %d %b, %I:%M %p')}. "
             f"Bring: {s['documents']}.", appointment_id=aid, phone=phone)
    return get(aid)


def get(appointment_id: int) -> dict:
    a = db.query_one(
        "SELECT a.*, v.name venue_name, s.name service_name, s.documents FROM appointments a "
        "JOIN venues v ON v.id=a.venue_id JOIN services s ON s.id=a.service_id WHERE a.id=?",
        (appointment_id,))
    if not a:
        raise BookingError("Appointment not found")
    a["label"] = parse(a["slot_start"]).strftime("%a %d %b, %I:%M %p")
    return a


def cancel(appointment_id: int) -> dict:
    a = get(appointment_id)
    if a["status"] != "booked":
        raise BookingError(f"Appointment is already {a['status']}")
    with db.tx() as c:
        c.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (appointment_id,))
    q.notify(f"Appointment #{appointment_id} cancelled.", appointment_id=appointment_id, phone=a["phone"])
    return get(appointment_id)


def reschedule(appointment_id: int, new_slot_start: str) -> dict:
    a = get(appointment_id)
    if a["status"] != "booked":
        raise BookingError(f"Appointment is already {a['status']}")
    new = book(a["venue_id"], a["service_id"], new_slot_start, a["name"], a["phone"], a["priority"], a["channel"])
    with db.tx() as c:
        c.execute("UPDATE appointments SET status='rescheduled' WHERE id=?", (appointment_id,))
    return new


def check_in(appointment_id: int) -> dict:
    """Arriving for an appointment turns it into a priority token."""
    a = get(appointment_id)
    if a["status"] != "booked":
        raise BookingError(f"Appointment is already {a['status']}")
    tok = q.issue_token(a["venue_id"], a["service_id"], a["name"], a["phone"], a["priority"], source="appointment")
    with db.tx() as c:
        c.execute("UPDATE appointments SET status='checked_in', token_id=? WHERE id=?", (tok["id"], appointment_id))
    return tok


def delay_reschedule_offers(venue_id: int, threshold_minutes: int = 30) -> list[dict]:
    """If the live wait is far above plan, offer the next 2 hours of appointments a calmer slot."""
    live = q.live_status(venue_id)
    if live["est_wait_minutes"] < threshold_minutes:
        return []
    now = clock.now()
    upcoming = db.query(
        "SELECT id FROM appointments WHERE venue_id=? AND status='booked' AND slot_start BETWEEN ? AND ?",
        (venue_id, iso(now), iso(now + dt.timedelta(hours=2))))
    offers = []
    for row in upcoming:
        a = get(row["id"])
        alt = find_slots(venue_id, a["service_id"], now.date(), now.date() + dt.timedelta(days=3),
                         limit=1, priority=a["priority"])
        if not alt:
            continue
        msg = (f"Heavy delay at {a['venue_name']} (~{live['est_wait_minutes']} min). Would you like to move "
               f"appointment #{a['id']} to {alt[0]['label']} (expected wait {alt[0]['expected_wait_minutes']} min)?")
        already = db.query_one("SELECT 1 FROM notifications WHERE appointment_id=? AND message LIKE 'Heavy delay%'",
                               (a["id"],))
        if not already:
            q.notify(msg, appointment_id=a["id"], phone=a["phone"])
        offers.append({"appointment_id": a["id"], "suggested_slot": alt[0], "message": msg})
    return offers
