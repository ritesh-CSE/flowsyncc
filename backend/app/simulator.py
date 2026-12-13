"""Demo simulator: generates walk-ins following the forecast and serves them at each counter,
so dashboards move like a real site. Disable with FLOWSYNC_DEMO=0 or from the admin page."""
import datetime as dt
import random
import threading
import time

from . import db
from .clock import DAY_END, DAY_START, clock, iso, parse
from .ml.forecast import forecaster
from .services import analytics, booking
from .services import queue as q

FIRST = ["Asha", "Ravi", "Meena", "Arjun", "Fatima", "John", "Priya", "Karthik", "Lakshmi", "Imran",
         "Sneha", "Vikram", "Divya", "Rahul", "Anita", "Suresh", "Kavya", "Manoj", "Nisha", "Joseph"]
FEEDBACK = [
    (5, "Very quick and smooth, the token alerts were helpful"),
    (4, "Good experience, short wait and polite staff"),
    (2, "Waited too long, the hall was crowded and hot"),
    (3, "Okay but the documents process was confusing"),
    (1, "Someone skipped the queue, unfair and slow"),
    (5, "Excellent, got the leave-now alert and walked straight in"),
    (4, "Clean and organised, thanks"),
]


class Simulator:
    def __init__(self, tick_seconds: float = 1.0):
        self.tick = tick_seconds
        self.enabled = clock.demo
        self.surge_venue = None
        self.surge_until = None
        self._last = clock.now()
        self._thread = None
        self._stop = threading.Event()
        self.rng = random.Random(3)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="flowsync-sim")
            self._thread.start()

    def stop(self):
        self._stop.set()

    def trigger_surge(self, venue_id: int, minutes: int = 20):
        self.surge_venue = venue_id
        self.surge_until = clock.now() + dt.timedelta(minutes=minutes)

    def _run(self):
        while not self._stop.is_set():
            try:
                if self.enabled:
                    self.step()
            except Exception as e:  # never let the demo thread die
                print("simulator error:", e)
            time.sleep(self.tick)

    def _rollover(self, now: dt.datetime):
        """Keep the demo inside opening hours: after closing, close out the day and jump to next morning."""
        if now.hour >= DAY_END:
            with db.tx() as c:
                c.execute("UPDATE tokens SET status='cancelled', completed_at=? WHERE status IN ('waiting','serving')",
                          (iso(now),))
            nxt = (now + dt.timedelta(days=1)).replace(hour=DAY_START, minute=0, second=0)
            while nxt.weekday() == 6:
                nxt += dt.timedelta(days=1)
            clock.jump_to(nxt)
            self._last = nxt
            return True
        return False

    def step(self):
        now = clock.now()
        if self._rollover(now):
            return
        minutes = (now - self._last).total_seconds() / 60
        if minutes <= 0:
            return
        self._last = now
        for v in db.query("SELECT * FROM venues"):
            if not (v["open_hour"] <= now.hour < v["close_hour"]):
                continue
            services = db.query("SELECT * FROM services WHERE venue_id=?", (v["id"],))
            # arrivals: Poisson thinning of the forecast rate
            lam = forecaster.predict_arrivals(v, now.date(), now.hour) / 60 * minutes
            if self.surge_venue == v["id"] and self.surge_until and now < self.surge_until:
                lam *= 4
            for _ in range(self._poisson(lam)):
                svc = self.rng.choice(services)
                pr = self.rng.choices(list(q.PRIORITY_CREDIT), weights=[86, 7, 3, 3, 1])[0]
                src = self.rng.choices(["walkin", "kiosk"], weights=[3, 1])[0]
                try:
                    q.issue_token(v["id"], svc["id"], self.rng.choice(FIRST), "", pr, source=src)
                except q.QueueError:
                    pass
            # due appointments check in (most of them)
            for a in db.query("SELECT id, noshow_prob FROM appointments WHERE venue_id=? AND status='booked' AND slot_start<=?",
                              (v["id"], iso(now))):
                if self.rng.random() < a["noshow_prob"]:
                    with db.tx() as c:
                        c.execute("UPDATE appointments SET status='no_show' WHERE id=?", (a["id"],))
                else:
                    try:
                        booking.check_in(a["id"])
                    except Exception:
                        pass
            # service completions
            mins = {s["id"]: s["avg_minutes"] for s in services}
            for t in db.query("SELECT * FROM tokens WHERE venue_id=? AND status='serving'", (v["id"],)):
                served_for = (now - parse(t["called_at"])).total_seconds() / 60
                p_done = 1 - pow(2.718, -minutes / mins[t["service_id"]])
                if served_for > 0.3 * mins[t["service_id"]] and self.rng.random() < p_done:
                    q.complete(t["id"], "done")
                    if self.rng.random() < 0.08:
                        r, txt = self.rng.choice(FEEDBACK)
                        analytics.add_feedback(v["id"], r, txt, t["id"])
            # free counters call the next person
            busy = db.query_one("SELECT COUNT(*) n FROM tokens WHERE venue_id=? AND status='serving'", (v["id"],))["n"]
            for _ in range(max(v["counters"] - busy, 0)):
                t = q.call_next(v["id"])
                if t is None:
                    break
                if self.rng.random() < 0.03:
                    q.complete(t["id"], "no_show")
            booking.delay_reschedule_offers(v["id"])

    def _poisson(self, lam: float) -> int:
        if lam <= 0:
            return 0
        L, k, p = pow(2.718281828, -lam), 0, 1.0
        while True:
            p *= self.rng.random()
            if p <= L:
                return k
            k += 1

    def warm_start(self):
        """Put a realistic queue in place so the dashboard is not empty on first load."""
        now = clock.now()
        for v in db.query("SELECT * FROM venues"):
            if not (v["open_hour"] <= now.hour < v["close_hour"]):
                continue
            if db.query_one("SELECT COUNT(*) n FROM tokens WHERE venue_id=? AND status='waiting'", (v["id"],))["n"]:
                continue
            lam = forecaster.predict_arrivals(v, now.date(), now.hour)
            services = db.query("SELECT * FROM services WHERE venue_id=?", (v["id"],))
            n = int(lam * 0.35)
            for i in range(n):
                svc = self.rng.choice(services)
                created = now - dt.timedelta(minutes=(n - i) * 60 / max(lam, 1))
                number = q._next_number(v["id"], svc["id"])
                with db.tx() as c:
                    c.execute("INSERT INTO tokens(venue_id,service_id,number,name,priority,source,created_at) VALUES (?,?,?,?,?,?,?)",
                              (v["id"], svc["id"], number, self.rng.choice(FIRST), "normal", "walkin", iso(created)))
            for _ in range(v["counters"]):
                if q.call_next(v["id"]) is None:
                    break
        for v in db.query("SELECT id FROM venues"):
            if not db.query_one("SELECT 1 FROM feedback WHERE venue_id=?", (v["id"],)):
                for r, txt in self.rng.sample(FEEDBACK, 4):
                    analytics.add_feedback(v["id"], r, txt)


simulator = Simulator()
