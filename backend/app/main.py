"""FlowSync API server. Run from the backend folder:  uvicorn app.main:app --reload"""
import datetime as dt
import os
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db
from .assistant import agent
from .clock import clock, iso
from .ml.forecast import forecaster
from .ml.noshow import noshow_model
from .seed import seed
from .services import analytics, booking
from .services import queue as q
from .simulator import simulator

FRONTEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "frontend")
Priority = Literal["normal", "senior", "pregnant", "disabled", "emergency"]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    seed()
    forecaster.train()
    if os.environ.get("FLOWSYNC_NO_SIM") != "1":
        simulator.warm_start()
        simulator.start()
    yield
    simulator.stop()


app = FastAPI(title="FlowSync API", version="2.0",
              description="Intelligent queue management and crowd prediction", lifespan=lifespan)


@app.exception_handler(q.QueueError)
@app.exception_handler(booking.BookingError)
async def domain_error(_req: Request, exc: Exception):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


def _date(s: str | None) -> dt.date:
    if not s:
        return clock.today()
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, "date must be YYYY-MM-DD")


# ---------------------------------------------------------------- schemas
class TokenIn(BaseModel):
    venue_id: int
    service_id: int
    name: str = Field(min_length=1, max_length=80)
    phone: str = Field(default="", max_length=20)
    priority: Priority = "normal"
    travel_minutes: int | None = Field(default=None, ge=0, le=600)
    source: Literal["walkin", "kiosk", "web"] = "web"


class AppointmentIn(BaseModel):
    venue_id: int
    service_id: int
    slot_start: str
    name: str = Field(min_length=1, max_length=80)
    phone: str = Field(default="", max_length=20)
    priority: Priority = "normal"
    channel: Literal["web", "assistant", "whatsapp", "ivr"] = "web"


class RescheduleIn(BaseModel):
    new_slot_start: str


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class ChatIn(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)


class FeedbackIn(BaseModel):
    venue_id: int
    rating: int = Field(ge=1, le=5)
    text: str = Field(default="", max_length=1000)
    token_id: int | None = None


class CountersIn(BaseModel):
    counters: int = Field(ge=1, le=50)


class WhatIfIn(BaseModel):
    counters: int | None = Field(default=None, ge=1, le=50)
    online_shift_pct: float = Field(default=0, ge=0, le=100)
    service_change_pct: float = Field(default=0, ge=-80, le=200)
    date: str | None = None


class SimIn(BaseModel):
    enabled: bool | None = None
    surge_venue_id: int | None = None


# ---------------------------------------------------------------- public
@app.get("/api/clock")
def get_clock():
    now = clock.now()
    return {"now": iso(now), "label": now.strftime("%a %d %b %Y, %I:%M %p"), "demo": clock.demo,
            "speed": clock.speed if clock.demo else 1, "simulator": simulator.enabled}


@app.get("/api/venues")
def venues(type: str | None = None):
    rows = db.query("SELECT * FROM venues" + (" WHERE type=?" if type else "") + " ORDER BY type, id",
                    (type,) if type else ())
    out = []
    for v in rows:
        st = q.live_status(v["id"])
        v["services"] = db.query("SELECT * FROM services WHERE venue_id=?", (v["id"],))
        v["live"] = {k: st[k] for k in ("open_now", "waiting", "est_wait_minutes", "crowd", "people_in_hall")}
        out.append(v)
    return out


@app.get("/api/venues/{venue_id}/live")
def venue_live(venue_id: int):
    return q.live_status(venue_id)


@app.get("/api/venues/{venue_id}/forecast")
def venue_forecast(venue_id: int, date: str | None = None):
    d = _date(date)
    v = q.venue(venue_id)
    hours = forecaster.day_forecast(venue_id, d)
    for h in hours:
        h["reasons"] = forecaster.explain(v, d, h["hour"]) if h["arrivals"] >= 0.5 else []
    return {"venue_id": venue_id, "date": d.isoformat(), "hours": hours}


@app.get("/api/venues/{venue_id}/heatmap")
def venue_heatmap(venue_id: int, start: str | None = None):
    return forecaster.week_heatmap(venue_id, _date(start))


@app.get("/api/venues/{venue_id}/alternatives")
def venue_alternatives(venue_id: int, lat: float | None = None, lng: float | None = None):
    return q.nearby_alternatives(venue_id, lat, lng)


@app.post("/api/tokens")
def create_token(body: TokenIn):
    return q.issue_token(body.venue_id, body.service_id, body.name, body.phone, body.priority,
                         body.source, body.travel_minutes)


@app.get("/api/tokens/{token_id}")
def get_token(token_id: int):
    t = q.token_status(token_id)
    t["notifications"] = db.query("SELECT message, created_at FROM notifications WHERE token_id=? AND channel='in_app' "
                                  "ORDER BY id DESC LIMIT 10", (token_id,))
    return t


@app.post("/api/tokens/{token_id}/cancel")
def cancel_token(token_id: int):
    t = q.token_status(token_id)
    if t["status"] != "waiting":
        raise HTTPException(400, f"Token is {t['status']}")
    return q.complete(token_id, "cancelled")


@app.get("/api/slots")
def slots(venue_id: int, service_id: int, date_from: str | None = None, date_to: str | None = None,
          window: Literal["morning", "afternoon", "evening", "any"] = "any", priority: Priority = "normal",
          limit: int = 8):
    return booking.find_slots(venue_id, service_id, _date(date_from), _date(date_to) if date_to else None,
                              window, min(limit, 30), priority)


@app.post("/api/appointments")
def create_appointment(body: AppointmentIn):
    return booking.book(body.venue_id, body.service_id, body.slot_start, body.name, body.phone,
                        body.priority, body.channel)


@app.get("/api/appointments/{appointment_id}")
def get_appointment(appointment_id: int):
    a = booking.get(appointment_id)
    a["notifications"] = db.query("SELECT message, created_at FROM notifications WHERE appointment_id=? "
                                  "AND channel='in_app' ORDER BY id DESC LIMIT 10", (appointment_id,))
    return a


@app.post("/api/appointments/{appointment_id}/reschedule")
def reschedule_appointment(appointment_id: int, body: RescheduleIn):
    return booking.reschedule(appointment_id, body.new_slot_start)


@app.post("/api/appointments/{appointment_id}/cancel")
def cancel_appointment(appointment_id: int):
    return booking.cancel(appointment_id)


@app.post("/api/appointments/{appointment_id}/checkin")
def checkin_appointment(appointment_id: int):
    return booking.check_in(appointment_id)


@app.post("/api/assistant/chat")
def assistant_chat(body: ChatIn):
    if body.messages[-1].role != "user":
        raise HTTPException(400, "last message must be from the user")
    return agent.chat([m.model_dump() for m in body.messages])


@app.get("/api/assistant")
def assistant_info():
    return agent.describe()


@app.post("/api/feedback")
def feedback(body: FeedbackIn):
    return analytics.add_feedback(body.venue_id, body.rating, body.text, body.token_id)


# ---------------------------------------------------------------- admin
@app.get("/api/admin/overview")
def admin_overview():
    rows = []
    for v in db.query("SELECT * FROM venues ORDER BY type, id"):
        st = q.live_status(v["id"])
        rows.append(st)
    return {"venues": rows, "alerts": analytics.alerts(), "clock": get_clock()}


@app.get("/api/admin/venues/{venue_id}/staffing")
def admin_staffing(venue_id: int, date: str | None = None, target_wait: float = analytics.TARGET_WAIT):
    return analytics.staffing_plan(venue_id, _date(date), target_wait)


@app.post("/api/admin/venues/{venue_id}/whatif")
def admin_whatif(venue_id: int, body: WhatIfIn):
    return analytics.what_if(venue_id, body.counters, body.online_shift_pct, body.service_change_pct,
                             _date(body.date))


@app.get("/api/admin/venues/{venue_id}/performance")
def admin_performance(venue_id: int):
    return analytics.performance(venue_id)


@app.get("/api/admin/venues/{venue_id}/feedback")
def admin_feedback(venue_id: int):
    return analytics.feedback_summary(venue_id)


@app.get("/api/admin/venues/{venue_id}/appointments")
def admin_appointments(venue_id: int):
    now = clock.now()
    return db.query("SELECT a.*, s.name service_name FROM appointments a JOIN services s ON s.id=a.service_id "
                    "WHERE a.venue_id=? AND a.slot_start>=? ORDER BY a.slot_start LIMIT 50",
                    (venue_id, iso(now - dt.timedelta(hours=1))))


@app.post("/api/admin/venues/{venue_id}/call-next")
def admin_call_next(venue_id: int, counter: int | None = None):
    t = q.call_next(venue_id, counter)
    if t is None:
        raise HTTPException(404, "Nobody is waiting")
    return t


@app.post("/api/admin/tokens/{token_id}/complete")
def admin_complete(token_id: int, status: Literal["done", "no_show"] = "done"):
    return q.complete(token_id, status)


@app.put("/api/admin/venues/{venue_id}/counters")
def admin_counters(venue_id: int, body: CountersIn):
    return q.set_counters(venue_id, body.counters)


@app.get("/api/admin/alerts")
def admin_alerts():
    return analytics.alerts()


@app.get("/api/admin/model")
def admin_model():
    return {"forecast": forecaster.metrics,
            "noshow": {"model": "LogisticRegression", "auc": noshow_model.auc, "base_rate": noshow_model.base_rate},
            "assistant": agent.describe()}


@app.post("/api/admin/model/retrain")
def admin_retrain():
    return forecaster.train()


@app.post("/api/admin/simulator")
def admin_sim(body: SimIn):
    if body.enabled is not None:
        simulator.enabled = body.enabled
    if body.surge_venue_id is not None:
        q.venue(body.surge_venue_id)
        simulator.trigger_surge(body.surge_venue_id)
    return {"enabled": simulator.enabled, "surge_venue_id": simulator.surge_venue}


@app.get("/api/notifications")
def notifications(limit: int = 30):
    return db.query("SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (min(limit, 200),))


# ---------------------------------------------------------------- frontend
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(os.path.join(FRONTEND, "index.html"))


@app.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(os.path.join(FRONTEND, "admin.html"))
