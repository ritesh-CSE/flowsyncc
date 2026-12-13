"""Demo data: venues across five domains, their services, and 180 days of synthetic
footfall history generated from realistic arrival patterns.

Run directly to rebuild the database:  python -m app.seed --reset
"""
import argparse
import datetime as dt
import math

import numpy as np

from . import db
from .calendar_signals import signals

CITY = "Bengaluru"

# name, type, area, lat, lng, counters, max_counters, hall_capacity, open, close
VENUES = [
    ("City General Hospital – OPD", "hospital", "Jayanagar", 12.9299, 77.5826, 4, 8, 120, 8, 20),
    ("Lakeside Multispeciality Hospital", "hospital", "Koramangala", 12.9352, 77.6245, 3, 6, 90, 8, 20),
    ("Union Savings Bank – MG Road", "bank", "MG Road", 12.9756, 77.6050, 3, 6, 60, 10, 16),
    ("Union Savings Bank – Indiranagar", "bank", "Indiranagar", 12.9784, 77.6408, 2, 5, 45, 10, 16),
    ("Central Railway Station – Reservation", "railway", "Majestic", 12.9767, 77.5713, 5, 10, 250, 6, 22),
    ("Cantonment Station – Booking Office", "railway", "Cantonment", 12.9937, 77.5986, 3, 6, 140, 6, 22),
    ("Regional Passport & Citizen Services", "government", "Koramangala", 12.9279, 77.6271, 4, 8, 150, 9, 17),
    ("Citizen Services Centre – Jayanagar", "government", "Jayanagar", 12.9250, 77.5938, 3, 6, 80, 9, 17),
    ("Tech University – Admissions & Fees", "college", "Jayanagar", 12.9340, 77.5900, 3, 6, 100, 9, 16),
]

SERVICES = {
    "hospital": [("General OPD consultation", 9, "ID proof, previous prescriptions"),
                 ("Lab sample collection", 4, "Doctor's test request"),
                 ("Pharmacy", 3, "Prescription")],
    "bank": [("Cash deposit / withdrawal", 5, "Passbook or cheque"),
             ("Account opening / KYC", 18, "Aadhaar, PAN, 2 photos"),
             ("Loan enquiry", 15, "Salary slips, ID proof")],
    "railway": [("Ticket reservation", 4, "Requisition form, ID proof"),
                ("Cancellation / refund", 5, "Original ticket"),
                ("Tatkal booking", 6, "ID proof")],
    "government": [("Passport application", 20, "Appointment slip, Aadhaar, address proof"),
                   ("Certificate issue (income/caste)", 12, "Application, ID proof"),
                   ("Grievance desk", 10, "Complaint details")],
    "college": [("Fee payment", 6, "Student ID, challan"),
                ("Admission document verification", 15, "Mark sheets, transfer certificate, photos"),
                ("Certificate / transcript request", 8, "Student ID, request form")],
}


def _bump(h: float, center: float, width: float, height: float) -> float:
    return height * math.exp(-((h - center) ** 2) / (2 * width ** 2))


def base_rate(vtype: str, d: dt.date, hour: int, open_h: int, close_h: int) -> float:
    """Ground-truth expected arrivals per hour (before signals and noise)."""
    if hour < open_h or hour >= close_h:
        return 0.0
    h = hour + 0.5
    wd = d.weekday()
    if vtype == "hospital":
        curve = 6 + _bump(h, 10.5, 1.4, 34) + _bump(h, 18, 1.2, 14)
        day = [1.35, 1.1, 1.0, 1.0, 1.05, 0.95, 0.45][wd]
    elif vtype == "bank":
        curve = 8 + _bump(h, 11.5, 1.3, 22) + _bump(h, 15, 0.8, 10)
        day = [1.25, 1.0, 0.95, 0.95, 1.1, 0.8, 0.0][wd]
    elif vtype == "railway":
        curve = 10 + _bump(h, 8.5, 1.3, 40) + _bump(h, 18.5, 1.6, 45)
        day = [1.1, 0.9, 0.9, 0.95, 1.25, 1.35, 1.2][wd]
    elif vtype == "government":
        curve = 6 + _bump(h, 11, 1.2, 26) + _bump(h, 15, 1.0, 14) - _bump(h, 13.5, 0.4, 8)
        day = [1.4, 1.1, 1.0, 1.0, 1.0, 0.7, 0.0][wd]
    else:  # college
        curve = 5 + _bump(h, 11, 1.5, 22) + _bump(h, 14.5, 1.0, 9)
        day = [1.2, 1.05, 1.0, 1.0, 0.95, 0.5, 0.0][wd]
    return max(curve, 0) * day


def signal_multiplier(vtype: str, sig: dict) -> float:
    m = 1.0
    if sig["holiday"]:
        m *= {"railway": 1.5, "hospital": 0.5}.get(vtype, 0.0)
    if sig["after_holiday"]:
        m *= {"government": 1.45, "bank": 1.35, "hospital": 1.3}.get(vtype, 1.15)
    if sig["month_start"]:
        m *= {"bank": 1.4, "college": 1.3, "government": 1.1}.get(vtype, 1.0)
    if sig["month_end"]:
        m *= {"bank": 1.25}.get(vtype, 1.0)
    if sig["rain"]:
        m *= {"hospital": 0.92, "railway": 1.1}.get(vtype, 0.8)
    if sig["event"]:
        m *= 1.4
    return m


def expected_arrivals(venue: dict, d: dt.date, hour: int, sig: dict | None = None) -> float:
    sig = sig or signals(d, hour, venue["id"], venue["city"])
    return base_rate(venue["type"], d, hour, venue["open_hour"], venue["close_hour"]) * \
        signal_multiplier(venue["type"], sig)


def seed(days: int = 180, reset: bool = False, today: dt.date | None = None):
    if reset:
        db.reset()
    conn = db.get_conn()
    if db.query_one("SELECT COUNT(*) AS n FROM venues")["n"] > 0:
        return
    today = today or dt.date.today()
    rng = np.random.default_rng(42)
    with db.tx() as c:
        for (name, vtype, area, lat, lng, counters, maxc, cap, oh, ch) in VENUES:
            cur = c.execute(
                "INSERT INTO venues(name,type,city,area,lat,lng,counters,max_counters,hall_capacity,open_hour,close_hour)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (name, vtype, CITY, area, lat, lng, counters, maxc, cap, oh, ch))
            vid = cur.lastrowid
            for sname, mins, docs in SERVICES[vtype]:
                c.execute("INSERT INTO services(venue_id,name,avg_minutes,documents) VALUES (?,?,?,?)",
                          (vid, sname, mins, docs))
            venue = {"id": vid, "type": vtype, "city": CITY, "open_hour": oh, "close_hour": ch}
            rows = []
            for back in range(days, 0, -1):
                d = today - dt.timedelta(days=back)
                for hour in range(oh, ch):
                    sig = signals(d, hour, vid, CITY)
                    lam = expected_arrivals(venue, d, hour, sig)
                    arrivals = int(rng.poisson(lam)) if lam > 0 else 0
                    rows.append((vid, d.isoformat(), hour, arrivals, sig["rain"], sig["event"]))
            c.executemany("INSERT INTO history(venue_id,date,hour,arrivals,rain,event) VALUES (?,?,?,?,?,?)", rows)
    return conn


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--days", type=int, default=180)
    a = ap.parse_args()
    seed(days=a.days, reset=a.reset)
    print("Seeded", db.query_one("SELECT COUNT(*) n FROM history")["n"], "history rows")
