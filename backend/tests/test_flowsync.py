"""End-to-end tests. Run from the backend folder:  python -m pytest -q"""
import datetime as dt
import os
import tempfile

os.environ["FLOWSYNC_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["FLOWSYNC_NO_SIM"] = "1"
os.environ["FLOWSYNC_ASSISTANT"] = "offline"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.clock import clock  # noqa: E402
from app.main import app  # noqa: E402
from app.ml.queueing import counters_needed, erlang_c, wait_stats  # noqa: E402


@pytest.fixture(scope="module")
def client():
    db.reset()
    # a Monday 10:00 keeps every venue type open
    d = dt.date.today()
    while d.weekday() != 0:
        d += dt.timedelta(days=1)
    clock.jump_to(dt.datetime.combine(d, dt.time(10, 0)))
    with TestClient(app) as c:
        yield c


# ---------- queueing theory ----------
def test_erlang_c_known_value():
    # classic textbook case: 2 servers, 1 Erlang offered load -> P(wait) = 1/3
    assert erlang_c(2, 1.0) == pytest.approx(1 / 3, rel=1e-6)


def test_more_counters_less_wait():
    a = wait_stats(40, 6, 4)["mean"]
    b = wait_stats(40, 6, 6)["mean"]
    assert b < a
    assert wait_stats(80, 6, 4)["overloaded"] is True
    assert counters_needed(40, 6, 5, 10) >= 4


# ---------- forecasting ----------
def test_forecast_beats_baseline(client):
    m = client.get("/api/admin/model").json()["forecast"]
    assert m["mae_arrivals_per_hour"] < m["baseline_mae"]


def test_heatmap_and_reasons(client):
    h = client.get("/api/venues/1/heatmap").json()
    assert len(h["days"]) == 7 and h["best"] is not None
    f = client.get("/api/venues/1/forecast").json()
    assert all("reasons" in x for x in f["hours"])


# ---------- tokens ----------
def test_token_flow_with_priority(client):
    normal = client.post("/api/tokens", json={"venue_id": 1, "service_id": 1, "name": "A"}).json()
    senior = client.post("/api/tokens", json={"venue_id": 1, "service_id": 1, "name": "B",
                                              "priority": "senior", "travel_minutes": 10}).json()
    assert senior["position"] < normal["position"] or normal["position"] == 1
    assert "leave_advice" in senior
    called = client.post("/api/admin/venues/1/call-next").json()
    assert called["status"] == "serving"
    assert called["id"] == senior["id"]  # priority goes first
    done = client.post(f"/api/admin/tokens/{called['id']}/complete").json()
    assert done["status"] == "done"


def test_token_validation(client):
    r = client.post("/api/tokens", json={"venue_id": 1, "service_id": 4, "name": "X"})  # bank service at hospital
    assert r.status_code == 400


# ---------- booking ----------
def test_slots_ranked_and_booking(client):
    slots = client.get("/api/slots", params={"venue_id": 7, "service_id": 19, "limit": 5}).json()
    assert slots
    waits = [round(s["expected_wait_minutes"]) for s in slots]
    assert waits == sorted(waits)
    a = client.post("/api/appointments", json={"venue_id": 7, "service_id": 19, "slot_start": slots[0]["slot_start"],
                                               "name": "Ravi", "priority": "senior"}).json()
    assert a["status"] == "booked" and 0 <= a["noshow_prob"] <= 1
    later = client.get("/api/slots", params={"venue_id": 7, "service_id": 19, "limit": 3}).json()
    moved = client.post(f"/api/appointments/{a['id']}/reschedule",
                        json={"new_slot_start": later[-1]["slot_start"]}).json()
    assert moved["id"] != a["id"]
    assert client.get(f"/api/appointments/{a['id']}").json()["status"] == "rescheduled"
    assert client.post(f"/api/appointments/{moved['id']}/cancel").json()["status"] == "cancelled"


def test_past_slot_rejected(client):
    r = client.post("/api/appointments", json={"venue_id": 1, "service_id": 1,
                                               "slot_start": "2020-01-01T10:00:00", "name": "Old"})
    assert r.status_code == 400


# ---------- assistant (offline mode) ----------
def test_offline_assistant_understands_request(client):
    r = client.post("/api/assistant/chat", json={"messages": [
        {"role": "user", "content": "Passport appointment tomorrow morning, my father is a senior citizen"}]}).json()
    assert r["mode"] == "offline"
    assert r["priority"] == "senior"
    assert r["slots"]
    tomorrow = (clock.today() + dt.timedelta(days=1)).isoformat()
    assert all(s["slot_start"].startswith(tomorrow) for s in r["slots"])
    assert all(int(s["slot_start"][11:13]) < 12 for s in r["slots"])


def test_offline_assistant_hindi(client):
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "कल सुबह बैंक जाना है"}]}).json()
    assert r.get("slots")
    assert all(int(s["slot_start"][11:13]) < 12 for s in r["slots"])


# ---------- admin ----------
def test_admin_endpoints(client):
    assert client.get("/api/admin/overview").status_code == 200
    s = client.get("/api/admin/venues/5/staffing").json()
    assert s["hours"]
    w = client.post("/api/admin/venues/5/whatif", json={"online_shift_pct": 50}).json()
    assert w["projected"]["peak_wait"] <= w["baseline"]["peak_wait"]
    w2 = client.post("/api/admin/venues/5/whatif", json={"counters": 8}).json()
    assert w2["projected"]["avg_wait"] <= w2["baseline"]["avg_wait"]
    assert client.get("/api/admin/venues/1/performance").json()["tokens_today"] >= 2
    fb = client.post("/api/feedback", json={"venue_id": 1, "rating": 1, "text": "very slow and rude staff"}).json()
    assert fb["sentiment"] < 0 and "wait time" in fb["topics"]
    alts = client.get("/api/venues/1/alternatives").json()
    assert len(alts["options"]) == 2
