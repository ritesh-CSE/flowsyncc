"""Crowd forecasting engine shared by every kind of venue.

One gradient-boosted model (Poisson loss) learns hourly arrivals for all venues at once.
Venue type is just a feature, so adding a new domain (airport, temple, RTO...) is a matter of
adding venues and history; no new model code.
"""
import datetime as dt
import threading

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from .. import db
from ..calendar_signals import signals
from .queueing import crowd_level, wait_stats

VENUE_TYPES = ["hospital", "bank", "railway", "government", "college"]
CLOSED_ON_HOLIDAYS = {"bank", "government", "college"}
SIGNAL_KEYS = ["holiday", "after_holiday", "month_start", "month_end", "rain", "event"]
SIGNAL_LABELS = {
    "holiday": "public holiday",
    "after_holiday": "first working day after a holiday",
    "month_start": "start of month (salary / fee week)",
    "month_end": "month-end",
    "rain": "rain expected",
    "event": "local event nearby",
}
FEATURES = ["type_idx", "venue_id", "dow", "hour", "hours_from_open", "hours_to_close",
            "dom"] + SIGNAL_KEYS


def _row(venue: dict, d: dt.date, hour: int, sig: dict) -> list:
    return [VENUE_TYPES.index(venue["type"]), venue["id"], d.weekday(), hour,
            hour - venue["open_hour"], venue["close_hour"] - hour, d.day] + [sig[k] for k in SIGNAL_KEYS]


class CrowdForecaster:
    def __init__(self):
        self.model = None
        self.metrics = {}
        self._lock = threading.Lock()
        self._venues = {}

    # ---------- training ----------
    def _dataset(self):
        self._venues = {v["id"]: v for v in db.query("SELECT * FROM venues")}
        rows = db.query("SELECT venue_id, date, hour, arrivals, rain, event FROM history ORDER BY date")
        X, y, dates, keys = [], [], [], []
        for r in rows:
            v = self._venues[r["venue_id"]]
            d = dt.date.fromisoformat(r["date"])
            sig = signals(d, r["hour"], v["id"], v["city"])
            sig["rain"], sig["event"] = r["rain"], r["event"]
            X.append(_row(v, d, r["hour"], sig))
            y.append(r["arrivals"])
            dates.append(d)
            keys.append((v["id"], d.weekday(), r["hour"]))
        return np.array(X, dtype=float), np.array(y, dtype=float), dates, keys

    def _new_model(self):
        return HistGradientBoostingRegressor(
            loss="poisson", max_iter=300, learning_rate=0.08, max_leaf_nodes=31,
            categorical_features=[0, 2], random_state=7)

    def train(self, holdout_days: int = 28):
        X, y, dates, keys = self._dataset()
        if len(y) == 0:
            raise RuntimeError("No history to train on. Run the seeder first.")
        cutoff = max(dates) - dt.timedelta(days=holdout_days)
        tr = np.array([d <= cutoff for d in dates])
        te = ~tr
        model = self._new_model().fit(X[tr], y[tr])
        pred = model.predict(X[te])

        # Baseline: historical average for the same venue, weekday and hour
        sums, counts = {}, {}
        for k, yy, is_tr in zip(keys, y, tr):
            if is_tr:
                sums[k] = sums.get(k, 0) + yy
                counts[k] = counts.get(k, 0) + 1
        base = np.array([sums.get(k, 0) / counts[k] if counts.get(k) else 0
                         for k, is_te in zip(keys, te) if is_te])
        yt = y[te]
        mae = float(np.mean(np.abs(pred - yt)))
        base_mae = float(np.mean(np.abs(base - yt)))
        self.metrics = {
            "model": "HistGradientBoostingRegressor (Poisson loss)",
            "train_rows": int(tr.sum()),
            "test_rows": int(te.sum()),
            "holdout_days": holdout_days,
            "mae_arrivals_per_hour": round(mae, 2),
            "baseline_mae": round(base_mae, 2),
            "improvement_pct": round(100 * (base_mae - mae) / base_mae, 1) if base_mae else 0,
            "baseline": "historical average for same venue, weekday and hour",
            "trained_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        # Refit on everything for serving
        with self._lock:
            self.model = self._new_model().fit(X, y)
        return self.metrics

    # ---------- inference ----------
    def venue(self, venue_id: int) -> dict:
        v = self._venues.get(venue_id) or db.query_one("SELECT * FROM venues WHERE id=?", (venue_id,))
        if v is None:
            raise KeyError(venue_id)
        self._venues[venue_id] = v
        return v

    def predict_arrivals(self, venue: dict, d: dt.date, hour: int, sig: dict | None = None) -> float:
        if hour < venue["open_hour"] or hour >= venue["close_hour"]:
            return 0.0
        sig = sig or signals(d, hour, venue["id"], venue["city"])
        if venue["type"] in CLOSED_ON_HOLIDAYS and (sig["holiday"] or d.weekday() == 6):
            return 0.0  # offices are shut on Sundays and public holidays
        with self._lock:
            p = float(self.model.predict(np.array([_row(venue, d, hour, sig)], dtype=float))[0])
        return max(p, 0.0)

    def explain(self, venue: dict, d: dt.date, hour: int) -> list[dict]:
        """Why is this hour busy? Turn each active signal off and measure the change."""
        sig = signals(d, hour, venue["id"], venue["city"])
        full = self.predict_arrivals(venue, d, hour, sig)
        out = []
        for k in SIGNAL_KEYS:
            if sig[k]:
                off = dict(sig, **{k: 0})
                p = self.predict_arrivals(venue, d, hour, off)
                if p > 0.5:
                    pct = round(100 * (full - p) / p)
                    if abs(pct) >= 5:
                        out.append({"factor": SIGNAL_LABELS[k], "effect_pct": pct})
        # weekday effect vs the venue's average weekday
        week = [self.predict_arrivals(venue, d + dt.timedelta(days=i - d.weekday()), hour)
                for i in range(7)]
        open_days = [w for w in week if w > 0]
        if open_days and full > 0:
            avg = sum(open_days) / len(open_days)
            pct = round(100 * (full - avg) / avg) if avg else 0
            if abs(pct) >= 10:
                out.append({"factor": f"{d.strftime('%A')}s vs an average day", "effect_pct": pct})
        return sorted(out, key=lambda e: -abs(e["effect_pct"]))

    def service_minutes(self, venue_id: int) -> float:
        r = db.query_one("SELECT AVG(avg_minutes) m FROM services WHERE venue_id=?", (venue_id,))
        return float(r["m"] or 8)

    def hour_outlook(self, venue: dict, d: dt.date, hour: int, counters: int | None = None,
                     queue_now: int = 0) -> dict:
        lam = self.predict_arrivals(venue, d, hour)
        s = self.service_minutes(venue["id"])
        c = counters or venue["counters"]
        w = wait_stats(lam, s, c, queue_now)
        in_hall = lam * (w["mean"] + s) / 60.0 + queue_now
        return {
            "hour": hour,
            "arrivals": round(lam, 1),
            "wait": w,
            "crowd": crowd_level(in_hall, venue["hall_capacity"]),
            "people_in_hall": round(in_hall),
        }

    def day_forecast(self, venue_id: int, d: dt.date, counters: int | None = None) -> list[dict]:
        v = self.venue(venue_id)
        return [self.hour_outlook(v, d, h, counters) for h in range(v["open_hour"], v["close_hour"])]

    def week_heatmap(self, venue_id: int, start: dt.date) -> dict:
        v = self.venue(venue_id)
        days = []
        for i in range(7):
            d = start + dt.timedelta(days=i)
            cells = self.day_forecast(venue_id, d)
            closed = all(c["arrivals"] < 0.5 for c in cells)
            days.append({"date": d.isoformat(), "label": d.strftime("%a %d %b"), "closed": closed,
                         "hours": cells})
        best = None
        for day in days:
            if day["closed"]:
                continue
            for c in day["hours"]:
                if c["arrivals"] < 0.5:
                    continue
                key = (round(c["wait"]["mean"]), c["arrivals"])
                if best is None or key < best["_key"]:
                    best = {"date": day["date"], "label": day["label"], "hour": c["hour"],
                            "wait": c["wait"]["mean"], "_key": key}
        if best:
            best.pop("_key")
        return {"venue_id": venue_id, "open_hour": v["open_hour"], "close_hour": v["close_hour"],
                "days": days, "best": best}


forecaster = CrowdForecaster()
