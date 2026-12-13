"""Rule-based assistant used when no AI model is available.

It understands common English phrases and a few Hindi/Hinglish words, finds the least-crowded
branch and the slots with the lowest predicted wait, and returns them as buttons the UI can book.
"""
import datetime as dt
import re

from .. import db
from ..clock import clock
from ..services import booking
from ..services import queue as q

TYPE_WORDS = {
    "hospital": ["hospital", "doctor", "opd", "clinic", "fever", "checkup", "check-up", "lab", "blood", "test",
                 "pharmacy", "medicine", "aspatal", "daktar", "अस्पताल", "डॉक्टर", "डाक्टर"],
    "bank": ["bank", "deposit", "withdraw", "account", "kyc", "loan", "cash", "cheque", "passbook", "बैंक", "खाता"],
    "railway": ["train", "railway", "station", "ticket", "tatkal", "reservation", "refund", "rail", "ट्रेन", "टिकट", "स्टेशन"],
    "government": ["passport", "certificate", "government", "govt", "aadhaar", "aadhar", "income", "caste",
                   "grievance", "citizen", "office", "sarkari", "पासपोर्ट", "प्रमाण पत्र"],
    "college": ["college", "university", "fee", "fees", "admission", "transcript", "campus"],
}
SERVICE_WORDS = {
    "lab": "Lab", "blood": "Lab", "test": "Lab", "pharmacy": "Pharmacy", "medicine": "Pharmacy",
    "account": "Account", "kyc": "Account", "loan": "Loan", "deposit": "Cash", "withdraw": "Cash", "cash": "Cash",
    "cancel": "Cancellation", "refund": "Cancellation", "tatkal": "Tatkal",
    "passport": "Passport", "certificate": "Certificate", "income": "Certificate", "caste": "Certificate",
    "grievance": "Grievance", "complaint": "Grievance",
    "fee": "Fee", "fees": "Fee", "admission": "Admission", "transcript": "transcript",
}
PRIORITY_WORDS = {"senior": ["senior", "elderly", "old age", "aged", "grandfather", "grandmother", "buzurg"],
                  "pregnant": ["pregnant", "pregnancy"],
                  "disabled": ["wheelchair", "disabled", "disability", "handicap"],
                  "emergency": ["emergency", "urgent", "serious"]}
WINDOW_WORDS = {"morning": ["morning", "subah", "early", "सुबह"], "afternoon": ["afternoon", "lunch", "dopahar"],
                "evening": ["evening", "shaam", "sham", "late", "शाम"]}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _has(text, words):
    return any((w in text) if not w.isascii() else re.search(r"\b" + re.escape(w) + r"(?:s|es)?\b", text)
               for w in words)


def _dates(text: str, today: dt.date):
    if _has(text, ["day after tomorrow", "parso", "परसों"]):
        d = today + dt.timedelta(days=2)
        return d, d
    if _has(text, ["tomorrow", "kal", "कल"]):
        d = today + dt.timedelta(days=1)
        return d, d
    if _has(text, ["today", "aaj", "now", "आज"]):
        return today, today
    for i, name in enumerate(DAYS):
        if name in text or name[:3] + " " in text:
            delta = (i - today.weekday()) % 7 or 7
            d = today + dt.timedelta(days=delta)
            return d, d
    if "next week" in text:
        start = today + dt.timedelta(days=7 - today.weekday())
        return start, start + dt.timedelta(days=6)
    if "this week" in text:
        return today, today + dt.timedelta(days=6 - today.weekday())
    return today, today + dt.timedelta(days=6)


def chat(history: list[dict]) -> dict:
    user_msgs = [m["content"] for m in history if m["role"] == "user"]
    last = user_msgs[-1].lower() if user_msgs else ""
    convo = " ".join(user_msgs).lower()

    m = re.search(r"cancel\D*(\d+)", last)
    if m:
        try:
            a = booking.cancel(int(m.group(1)))
            return {"reply": f"Appointment #{a['id']} ({a['service_name']}, {a['label']}) is cancelled.",
                    "mode": "offline"}
        except Exception as e:
            return {"reply": str(e), "mode": "offline"}
    m = re.search(r"(?:status|appointment|booking)\D*#?(\d+)", last)
    if m and not _has(last, ["book", "need", "want"]):
        try:
            a = booking.get(int(m.group(1)))
            return {"reply": f"Appointment #{a['id']}: {a['service_name']} at {a['venue_name']}, {a['label']} – "
                             f"status {a['status']}. Bring: {a['documents']}.", "mode": "offline", "appointment": a}
        except Exception as e:
            return {"reply": str(e), "mode": "offline"}

    vtype = next((t for t, words in TYPE_WORDS.items() if _has(last, words)), None) or \
        next((t for t, words in TYPE_WORDS.items() if _has(convo, words)), None)
    if not vtype:
        return {"reply": "Hi! I can book a low-wait slot for you. Tell me what you need, for example: "
                         "\"doctor appointment tomorrow morning\", \"open a bank account on Friday\" or "
                         "\"passport application next week, my father is a senior citizen\".",
                "mode": "offline"}

    venues = db.query("SELECT * FROM venues WHERE type=?", (vtype,))
    named = [v for v in venues if v["area"].lower() in convo]
    pool = named or venues
    live = {v["id"]: q.live_status(v["id"]) for v in pool}
    venue = min(pool, key=lambda v: live[v["id"]]["est_wait_minutes"])
    services = db.query("SELECT * FROM services WHERE venue_id=?", (venue["id"],))
    svc = services[0]
    for word, frag in SERVICE_WORDS.items():
        if _has(last, [word]) or _has(convo, [word]):
            hit = next((s for s in services if frag.lower() in s["name"].lower()), None)
            if hit:
                svc = hit
                break
    priority = next((p for p, words in PRIORITY_WORDS.items() if _has(convo, words)), "normal")
    window = next((w for w, words in WINDOW_WORDS.items() if _has(last, words)), None) or \
        next((w for w, words in WINDOW_WORDS.items() if _has(convo, words)), "any")
    d1, d2 = _dates(last, clock.today())
    if d1 == clock.today() and d2 == clock.today() + dt.timedelta(days=6):
        d1, d2 = _dates(convo, clock.today())
    slots = booking.find_slots(venue["id"], svc["id"], d1, d2, window, limit=4, priority=priority)
    if not slots and window != "any":
        slots = booking.find_slots(venue["id"], svc["id"], d1, d2, "any", limit=4, priority=priority)
    if not slots:
        slots = booking.find_slots(venue["id"], svc["id"], d1, d1 + dt.timedelta(days=7), "any", limit=4,
                                   priority=priority)
    pr_text = f" I've marked this as {priority} priority." if priority != "normal" else ""
    if not slots:
        return {"reply": f"{venue['name']} has no free slots in that period. Try another day?", "mode": "offline"}
    best = slots[0]
    reply = (f"For {svc['name']}, {venue['name']} ({venue['area']}) is the least crowded option "
             f"(live wait ~{live[venue['id']]['est_wait_minutes']} min). The calmest slot is {best['label']} "
             f"with an expected wait of about {round(best['expected_wait_minutes'])} min.{pr_text} "
             f"Pick a slot below to book. Bring: {svc['documents']}.")
    return {"reply": reply, "mode": "offline", "priority": priority,
            "slots": [{**s, "venue_id": venue["id"], "service_id": svc["id"]} for s in slots]}
