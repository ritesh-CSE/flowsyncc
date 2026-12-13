"""Admin intelligence: staffing advice, what-if simulation, surge/safety alerts, performance stats
and feedback analysis."""
import datetime as dt
import math

from .. import db
from ..clock import clock, iso, parse
from ..ml.forecast import forecaster
from ..ml.queueing import counters_needed, wait_stats
from ..ml.sentiment import analyse
from . import queue as q

TARGET_WAIT = 10  # minutes


def staffing_plan(venue_id: int, d: dt.date | None = None, target_wait: float = TARGET_WAIT) -> dict:
    v = q.venue(venue_id)
    d = d or clock.today()
    s = forecaster.service_minutes(venue_id)
    hours, advice = [], []
    for h in forecaster.day_forecast(venue_id, d):
        need = counters_needed(h["arrivals"], s, target_wait, v["max_counters"]) if h["arrivals"] >= 0.5 else 0
        hours.append({**h, "counters_needed": need, "counters_open": v["counters"]})
    # group consecutive hours with the same gap into one readable recommendation
    run = None
    for h in hours + [None]:
        gap = None if h is None else h["counters_needed"] - v["counters"]
        if run and (h is None or gap != run["gap"]):
            if run["gap"] > 0:
                with_now = wait_stats(run["arrivals"], s, v["counters"])["mean"]
                advice.append({
                    "kind": "add",
                    "text": f"Open {run['gap']} more counter{'s' if run['gap'] > 1 else ''} "
                            f"{run['start']:02d}:00–{run['end'] + 1:02d}:00, or the wait goes above "
                            f"{round(with_now)} min (target {target_wait}).",
                })
            elif run["gap"] < -1:
                advice.append({
                    "kind": "release",
                    "text": f"{-run['gap']} counters can be released {run['start']:02d}:00–{run['end'] + 1:02d}:00 "
                            "(staff for breaks or back-office work).",
                })
            run = None
        if h is None:
            break
        if h["arrivals"] < 0.5:
            continue
        if run is None:
            run = {"gap": gap, "start": h["hour"], "end": h["hour"], "arrivals": h["arrivals"]}
        else:
            run["end"] = h["hour"]
            run["arrivals"] = max(run["arrivals"], h["arrivals"])
    return {"venue_id": venue_id, "date": d.isoformat(), "target_wait": target_wait,
            "service_minutes": round(s, 1), "hours": hours, "advice": advice}


def what_if(venue_id: int, counters: int | None = None, online_shift_pct: float = 0,
            service_change_pct: float = 0, d: dt.date | None = None) -> dict:
    """Simulate a policy before changing anything on the floor."""
    v = q.venue(venue_id)
    d = d or clock.today()
    s = forecaster.service_minutes(venue_id)
    base_hours = [h for h in forecaster.day_forecast(venue_id, d) if h["arrivals"] >= 0.5]
    if not base_hours:
        return {"closed": True, "hours": []}
    lam = [h["arrivals"] for h in base_hours]
    mean = sum(lam) / len(lam)
    # Move a share of above-average arrivals into below-average hours (appointments flatten the peak)
    shift = online_shift_pct / 100
    excess = [max(x - mean, 0) * shift for x in lam]
    room = [max(mean - x, 0) for x in lam]
    moved, total_room = sum(excess), sum(room) or 1
    new_lam = [x - e + moved * r / total_room for x, e, r in zip(lam, excess, room)]
    new_s = s * (1 + service_change_pct / 100)
    c_new = counters or v["counters"]

    def summarise(lams, svc, c):
        waits = [wait_stats(x, svc, c)["mean"] for x in lams]
        person_minutes = sum(w * x for w, x in zip(waits, lams))
        total = sum(lams) or 1
        return waits, {"avg_wait": round(person_minutes / total, 1), "peak_wait": round(max(waits), 1),
                       "person_hours_waiting": round(person_minutes / 60)}

    bw, bsum = summarise(lam, s, v["counters"])
    nw, nsum = summarise(new_lam, new_s, c_new)
    return {
        "closed": False,
        "scenario": {"counters": c_new, "online_shift_pct": online_shift_pct, "service_change_pct": service_change_pct},
        "baseline": bsum, "projected": nsum,
        "hours": [{"hour": h["hour"], "baseline_arrivals": round(a, 1), "projected_arrivals": round(b, 1),
                   "baseline_wait": round(x, 1), "projected_wait": round(y, 1)}
                  for h, a, b, x, y in zip(base_hours, lam, new_lam, bw, nw)],
        "saving_person_hours": bsum["person_hours_waiting"] - nsum["person_hours_waiting"],
    }


def alerts(venue_id: int | None = None) -> list[dict]:
    venues = [q.venue(venue_id)] if venue_id else db.query("SELECT * FROM venues")
    out = []
    for v in venues:
        st = q.live_status(v["id"])
        if not st["open_now"]:
            continue
        expected_15 = st["predicted_arrivals_this_hour"] / 4
        observed = st["arrivals_last_15min"]
        if expected_15 >= 1:
            z = (observed - expected_15) / math.sqrt(expected_15)
            if z >= 3:
                out.append({"venue_id": v["id"], "venue": v["name"], "severity": "critical" if z >= 5 else "warning",
                            "kind": "surge",
                            "text": f"Unusual surge: {observed} arrivals in 15 min vs {expected_15:.0f} expected "
                                    f"(z = {z:.1f}). Check for an event or disruption."})
        density = st["people_in_hall"] / v["hall_capacity"]
        if density >= 0.9:
            out.append({"venue_id": v["id"], "venue": v["name"], "severity": "critical", "kind": "safety",
                        "text": f"Crowd density at {density:.0%} of safe hall capacity. Pause walk-in tokens, "
                                "open overflow area and direct people to nearby branches."})
        elif density >= 0.75:
            out.append({"venue_id": v["id"], "venue": v["name"], "severity": "warning", "kind": "safety",
                        "text": f"Hall is {density:.0%} full and rising."})
        if st["est_wait_minutes"] >= 45:
            out.append({"venue_id": v["id"], "venue": v["name"], "severity": "warning", "kind": "wait",
                        "text": f"Estimated wait is {st['est_wait_minutes']} min. Consider opening counters "
                                f"({st['counters']}/{st['max_counters']} open)."})
    order = {"critical": 0, "warning": 1}
    return sorted(out, key=lambda a: order[a["severity"]])


def performance(venue_id: int) -> dict:
    """Today's KPIs and historic peak hours."""
    v = q.venue(venue_id)
    day = clock.today().isoformat()
    toks = db.query("SELECT * FROM tokens WHERE venue_id=? AND substr(created_at,1,10)=?", (venue_id, day))
    waits = [(parse(t["called_at"]) - parse(t["created_at"])).total_seconds() / 60 for t in toks if t["called_at"]]
    svc = [(parse(t["completed_at"]) - parse(t["called_at"])).total_seconds() / 60
           for t in toks if t["completed_at"] and t["called_at"] and t["status"] == "done"]
    by_hour = {}
    for t in toks:
        by_hour.setdefault(parse(t["created_at"]).hour, 0)
        by_hour[parse(t["created_at"]).hour] += 1
    peaks = db.query("SELECT hour, AVG(arrivals) a FROM history WHERE venue_id=? AND arrivals>0 "
                     "GROUP BY hour ORDER BY a DESC LIMIT 3", (venue_id,))
    dows = db.query("SELECT CAST(strftime('%w', date) AS INTEGER) dow, AVG(arrivals) a FROM history "
                    "WHERE venue_id=? GROUP BY dow", (venue_id,))
    names = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    sources = {}
    for t in toks:
        sources[t["source"]] = sources.get(t["source"], 0) + 1
    return {
        "venue_id": venue_id, "name": v["name"], "date": day,
        "tokens_today": len(toks),
        "served_today": sum(1 for t in toks if t["status"] == "done"),
        "no_shows_today": sum(1 for t in toks if t["status"] == "no_show"),
        "avg_wait_today": round(sum(waits) / len(waits), 1) if waits else None,
        "p90_wait_today": round(sorted(waits)[int(0.9 * (len(waits) - 1))], 1) if waits else None,
        "avg_service_today": round(sum(svc) / len(svc), 1) if svc else None,
        "arrivals_by_hour_today": [{"hour": h, "count": by_hour[h]} for h in sorted(by_hour)],
        "historic_peak_hours": [{"hour": p["hour"], "avg_arrivals": round(p["a"], 1)} for p in peaks],
        "historic_by_weekday": [{"day": names[r["dow"]], "avg_arrivals_per_hour": round(r["a"], 1)}
                                for r in sorted(dows, key=lambda r: (r["dow"] + 6) % 7)],
        "token_sources": sources,
    }


def add_feedback(venue_id: int, rating: int, text: str = "", token_id: int | None = None) -> dict:
    q.venue(venue_id)
    rating = max(1, min(5, int(rating)))
    res = analyse(text, rating)
    with db.tx() as c:
        cur = c.execute("INSERT INTO feedback(venue_id,token_id,rating,text,sentiment,topics,created_at) VALUES (?,?,?,?,?,?,?)",
                        (venue_id, token_id, rating, text, res["sentiment"], ",".join(res["topics"]), iso(clock.now())))
    return {"id": cur.lastrowid, **res}


def feedback_summary(venue_id: int) -> dict:
    rows = db.query("SELECT * FROM feedback WHERE venue_id=? ORDER BY id DESC", (venue_id,))
    if not rows:
        return {"count": 0, "avg_rating": None, "avg_sentiment": None, "topics": [], "recent": []}
    topics = {}
    for r in rows:
        for t in filter(None, r["topics"].split(",")):
            d = topics.setdefault(t, {"topic": t, "mentions": 0, "sentiment_sum": 0})
            d["mentions"] += 1
            d["sentiment_sum"] += r["sentiment"]
    tlist = [{"topic": d["topic"], "mentions": d["mentions"],
              "avg_sentiment": round(d["sentiment_sum"] / d["mentions"], 2)} for d in topics.values()]
    tlist.sort(key=lambda t: t["avg_sentiment"])
    return {
        "count": len(rows),
        "avg_rating": round(sum(r["rating"] for r in rows) / len(rows), 2),
        "avg_sentiment": round(sum(r["sentiment"] for r in rows) / len(rows), 2),
        "topics": tlist,
        "recent": [{"rating": r["rating"], "text": r["text"], "sentiment": r["sentiment"], "created_at": r["created_at"]}
                   for r in rows[:8]],
    }
