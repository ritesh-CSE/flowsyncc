# FlowSync – Intelligent Queue & Crowd Prediction System

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/ritesh-CSE/flowsyncc)

FlowSync is an AI-powered queue management platform for hospitals, banks, railway stations,
government offices and colleges. It issues digital tokens, monitors queues live, **predicts crowd
levels and waiting times**, books appointments in the **least crowded slots** (also through a
conversational **AI assistant**), and gives administrators staffing advice, surge alerts and a
what-if simulator.

**Domain:** AI + Smart Queue Management + Full Stack Development

---

## Features

### Phase 1 – Smart queue management
| Feature | Where |
|---|---|
| Digital token generation (web, kiosk, walk-in) | Visitor app → *Get a token now* |
| Real-time queue monitoring (position, ETA range, counter calls) | Visitor app → *My tokens*, Admin → *Counters* |
| Waiting-time prediction | `ml/queueing.py` (Erlang-C) + live backlog |
| Crowd analytics (peak hours, weekday pattern, KPIs) | Admin → *Today's performance* |
| Smart notifications (issued, almost your turn, proceed to counter, SMS stub) | `services/queue.py → notify()` |
| Admin dashboard (all queues, alerts, call next, counters) | `/admin` |

### Phase 2 – FlowSync Predict+
| Feature | How it works |
|---|---|
| **Crowd prediction for every kind of venue** | One gradient-boosted model (Poisson loss) learns hourly arrivals for all venue types at once, using weekday, hour, holidays, first day after a holiday, salary/fee week, month-end, rain and local events. Adding a new domain only needs venues and history. |
| **Wait time with a confidence range** | ML predicts *arrivals*; M/M/c queueing theory (Erlang-C) turns them into a mean wait and an 80th-percentile range for the open counters. |
| **"Best time to visit" heatmap** | 7 days × opening hours, coloured by predicted wait. |
| **Explainable predictions** | Each hour lists *why* it is busy, e.g. "+38% first working day after a holiday", found by switching each signal off and re-predicting. |
| **AI appointment booking** | Chat in English, Hindi or other languages ("Passport next week, my father is a senior citizen"). Uses Claude with tool calling when an API key is set; otherwise a built-in rule-based assistant. |
| **Slots ranked by predicted wait** | Not "first free slot" but "calmest slot". |
| **No-show prediction & safe overbooking** | Logistic regression scores every booking; each slot may be overbooked by its expected number of no-shows. |
| **Automatic rescheduling on delays** | When the live wait goes past 30 min, appointments in the next 2 hours get an offer to move to a calmer slot. |
| **Priority without starvation** | Seniors, pregnant women and people with disabilities get 20 minutes of "waiting credit", emergencies go first. A normal visitor who has waited 20+ minutes longer is still served first. |
| **"Leave now" alerts** | Based on travel time (typed in or from GPS) vs the token's ETA. |
| **Cross-branch load balancing** | "The branch 1.2 km away has a 9-minute wait instead of 35. Switch?" |
| **Smart staffing advice** | Fewest counters that keep each hour under the target wait ("Open 2 more counters 10–12"). |
| **What-if simulator** | Change counters, move peak visitors into booked slots, change service time, and see the projected waits before changing anything. |
| **Surge & safety alerts** | Statistical surge detection (observed vs forecast arrivals, z-score) and hall-density alerts. |
| **Feedback analysis** | Sentiment score plus topic tags (wait time, staff, facilities, fairness…). |

---

## Architecture

```
frontend/  (HTML + CSS + vanilla JS + Chart.js)
   index.html  – visitor app: venues, live queue, tokens, heatmap, booking, AI chat
   admin.html  – admin dashboard
        │  REST/JSON
backend/app/  (FastAPI + SQLite)
   main.py                 API routes, serves the frontend
   services/queue.py       tokens, priority ordering, ETA, notifications, nearby branches
   services/booking.py     slot ranking, booking, no-show overbooking, reschedule, check-in
   services/analytics.py   staffing, what-if, alerts, KPIs, feedback
   ml/forecast.py          crowd forecaster (HistGradientBoosting, Poisson) + explanations
   ml/queueing.py          Erlang-C wait model, counters needed, crowd level
   ml/noshow.py            no-show model (logistic regression)
   ml/sentiment.py         feedback sentiment & topics
   assistant/agent.py      Claude tool-use loop (falls back to assistant/offline.py)
   assistant/tools.py      tools the assistant can call
   simulator.py            demo simulator (arrivals, service, check-ins, feedback)
   seed.py                 9 venues across 5 domains + 180 days of synthetic footfall
```

**Model quality** (28-day holdout, shown live in the admin dashboard): the forecaster's mean absolute
error is about 12% lower than the baseline "historical average for the same venue, weekday and hour".
The no-show model reaches an AUC of about 0.70.

> The footfall history, holiday calendar, weather and event signals are **synthetic** so the project
> runs offline. In production, replace `seed.py` history with real token logs and
> `calendar_signals.py` with official holiday, weather and event feeds.

---

## Run it

Requires Python 3.10+.

```bash
cd backend
pip install -r ../requirements.txt
python -m uvicorn app.main:app --port 8000
```

Open <http://localhost:8000> (visitor app) and <http://localhost:8000/admin> (dashboard).
The first start builds `backend/flowsync.db` and trains the models (about 10 seconds).

### Demo mode
By default a **demo clock** runs 12× faster and a simulator generates visitors that follow the
forecast, so a whole day plays out in under an hour. Use *⚡ Simulate surge* in the admin
dashboard to trigger a surge alert.

| Variable | Default | Meaning |
|---|---|---|
| `FLOWSYNC_DEMO` | `1` | `0` = real clock |
| `FLOWSYNC_SIM_SPEED` | `12` | demo clock speed |
| `FLOWSYNC_NO_SIM` | – | `1` = no simulated visitors |
| `FLOWSYNC_ASSISTANT` | `auto` | `offline` = never call the AI model; `claude` = show AI errors |
| `FLOWSYNC_MODEL` | `claude-opus-5-5` | AI model for the assistant |
| `FLOWSYNC_DB` | `backend/flowsync.db` | database path |

### Turning on the Claude assistant
The assistant works offline out of the box. To use Claude (any language, free-form requests),
sign in with `ant auth login`, or set an API key before starting the server:

```bash
export ANTHROPIC_API_KEY=...        # PowerShell: $env:ANTHROPIC_API_KEY="..."
```

It uses Claude Opus 5.5 with tool calling (`list_venues`, `find_best_slots`, `book_appointment`,
`reschedule_appointment`, …), asks you to confirm before it books, changes or cancels anything,
and has server-side refusal fallbacks switched on.

### Deploy
Click **Deploy to Render** above (free plan). Render reads `render.yaml`, installs the requirements and starts the server. The free plan sleeps after 15 minutes without visitors (the first visit then takes about a minute) and resets the demo database on each restart.

### Tests
```bash
cd backend
python -m pytest -q
```

---

## API overview
Interactive docs at `/docs`. The main endpoints:

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/venues` | venues with live status |
| GET | `/api/venues/{id}/live` | live queue |
| GET | `/api/venues/{id}/forecast?date=` | hourly forecast + reasons |
| GET | `/api/venues/{id}/heatmap` | 7-day best-time heatmap |
| GET | `/api/venues/{id}/alternatives` | nearby branches by travel + wait |
| POST | `/api/tokens` | issue token |
| GET | `/api/tokens/{id}` | position, ETA, leave-now advice, notifications |
| GET | `/api/slots` | slots ranked by predicted wait |
| POST | `/api/appointments` | book; also `/reschedule`, `/cancel`, `/checkin` |
| POST | `/api/assistant/chat` | AI booking assistant |
| POST | `/api/feedback` | rating + text, analysed |
| GET | `/api/admin/overview` | all venues + alerts |
| GET | `/api/admin/venues/{id}/staffing` | counters needed per hour + advice |
| POST | `/api/admin/venues/{id}/whatif` | policy simulation |
| POST | `/api/admin/venues/{id}/call-next` | call the next token |
| PUT | `/api/admin/venues/{id}/counters` | open/close counters |

## Future scope
- Head counting from CCTV (YOLO) that stores counts only, never faces or video
- WhatsApp Business / IVR channels for the assistant, and real SMS gateway (Twilio)
- Mobile app (React Native) and multi-tenant login for organisations
- Online retraining from live token logs
