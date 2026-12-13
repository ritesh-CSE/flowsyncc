"""Tools the booking assistant can call. Shared by the Claude agent and the offline assistant."""
import datetime as dt
import json

from .. import db
from ..clock import clock
from ..services import booking
from ..services import queue as q

TOOLS = [
    {
        "name": "list_venues",
        "description": "List venues FlowSync manages, optionally filtered by type. Use this to find the venue_id "
                       "for what the user needs. Includes the live wait so you can suggest the least crowded branch.",
        "input_schema": {
            "type": "object",
            "properties": {"type": {"type": "string",
                                    "enum": ["hospital", "bank", "railway", "government", "college"],
                                    "description": "Kind of venue"}},
        },
    },
    {
        "name": "list_services",
        "description": "List the services at a venue with their service_id, average duration and the documents "
                       "the visitor must bring.",
        "input_schema": {"type": "object", "properties": {"venue_id": {"type": "integer"}}, "required": ["venue_id"]},
    },
    {
        "name": "find_best_slots",
        "description": "Find appointment slots ranked by the lowest PREDICTED waiting time (from the crowd "
                       "forecast), not just the first free slot. Dates are YYYY-MM-DD.",
        "input_schema": {
            "type": "object",
            "properties": {
                "venue_id": {"type": "integer"},
                "service_id": {"type": "integer"},
                "date_from": {"type": "string", "description": "YYYY-MM-DD, default today"},
                "date_to": {"type": "string", "description": "YYYY-MM-DD, default a week after date_from"},
                "time_of_day": {"type": "string", "enum": ["morning", "afternoon", "evening", "any"]},
                "priority": {"type": "string", "enum": q.PRIORITIES},
            },
            "required": ["venue_id", "service_id"],
        },
    },
    {
        "name": "book_appointment",
        "description": "Book an appointment slot. Only call after the user has confirmed the venue, service, "
                       "slot and their name.",
        "input_schema": {
            "type": "object",
            "properties": {
                "venue_id": {"type": "integer"},
                "service_id": {"type": "integer"},
                "slot_start": {"type": "string", "description": "slot_start exactly as returned by find_best_slots"},
                "name": {"type": "string"},
                "phone": {"type": "string", "description": "Optional, for SMS reminders"},
                "priority": {"type": "string", "enum": q.PRIORITIES,
                             "description": "senior / pregnant / disabled / emergency get priority service"},
            },
            "required": ["venue_id", "service_id", "slot_start", "name"],
        },
    },
    {
        "name": "get_appointment",
        "description": "Look up an appointment by its number.",
        "input_schema": {"type": "object", "properties": {"appointment_id": {"type": "integer"}},
                         "required": ["appointment_id"]},
    },
    {
        "name": "reschedule_appointment",
        "description": "Move an existing appointment to a new slot from find_best_slots. Confirm with the user first.",
        "input_schema": {"type": "object",
                         "properties": {"appointment_id": {"type": "integer"}, "new_slot_start": {"type": "string"}},
                         "required": ["appointment_id", "new_slot_start"]},
    },
    {
        "name": "cancel_appointment",
        "description": "Cancel an appointment. Confirm with the user first.",
        "input_schema": {"type": "object", "properties": {"appointment_id": {"type": "integer"}},
                         "required": ["appointment_id"]},
    },
    {
        "name": "get_live_status",
        "description": "Current queue at a venue: people waiting, estimated wait, crowd level.",
        "input_schema": {"type": "object", "properties": {"venue_id": {"type": "integer"}}, "required": ["venue_id"]},
    },
]


def _date(s):
    return dt.date.fromisoformat(s) if s else None


def run_tool(name: str, args: dict, ui: dict) -> str:
    """Execute a tool. `ui` collects structured results (slots, appointment) for the front end."""
    if name == "list_venues":
        rows = db.query("SELECT * FROM venues" + (" WHERE type=?" if args.get("type") else ""),
                        (args["type"],) if args.get("type") else ())
        out = []
        for v in rows:
            st = q.live_status(v["id"])
            out.append({"venue_id": v["id"], "name": v["name"], "type": v["type"], "area": v["area"],
                        "hours": f"{v['open_hour']}:00-{v['close_hour']}:00", "open_now": st["open_now"],
                        "live_wait_minutes": st["est_wait_minutes"], "crowd": st["crowd"]})
        return json.dumps(out)
    if name == "list_services":
        rows = db.query("SELECT id service_id, name, avg_minutes, documents FROM services WHERE venue_id=?",
                        (args["venue_id"],))
        return json.dumps(rows)
    if name == "find_best_slots":
        slots = booking.find_slots(args["venue_id"], args["service_id"], _date(args.get("date_from")),
                                   _date(args.get("date_to")), args.get("time_of_day", "any"),
                                   priority=args.get("priority", "normal"))
        ui["slots"] = [{**s, "venue_id": args["venue_id"], "service_id": args["service_id"]} for s in slots]
        return json.dumps(slots) if slots else "No free slots in that range. Try a wider date range."
    if name == "book_appointment":
        a = booking.book(args["venue_id"], args["service_id"], args["slot_start"], args["name"],
                         args.get("phone", ""), args.get("priority", "normal"), channel="assistant")
        ui["appointment"] = a
        ui.pop("slots", None)
        return json.dumps(a)
    if name == "get_appointment":
        return json.dumps(booking.get(args["appointment_id"]))
    if name == "reschedule_appointment":
        a = booking.reschedule(args["appointment_id"], args["new_slot_start"])
        ui["appointment"] = a
        ui.pop("slots", None)
        return json.dumps(a)
    if name == "cancel_appointment":
        return json.dumps(booking.cancel(args["appointment_id"]))
    if name == "get_live_status":
        return json.dumps(q.live_status(args["venue_id"]))
    raise ValueError(f"Unknown tool {name}")


def today_context() -> str:
    now = clock.now()
    return f"Current date and time: {now.strftime('%A %d %B %Y, %H:%M')} ({now.date().isoformat()})."
