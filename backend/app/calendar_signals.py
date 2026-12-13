"""External signals that drive crowding: holidays, month-end, weather and local events.

The holiday list is a sample calendar for the demo. In production, load the official
list for the region (and train timetables / event feeds for stations) from an API.
"""
import datetime as dt
import hashlib

SAMPLE_HOLIDAYS = {
    "01-01", "01-14", "01-26", "03-04", "03-21", "04-03", "04-14", "05-01",
    "08-15", "08-28", "09-14", "10-02", "10-20", "11-08", "11-09", "12-25",
}


def is_holiday(d: dt.date) -> bool:
    return d.strftime("%m-%d") in SAMPLE_HOLIDAYS


def is_after_holiday(d: dt.date) -> bool:
    """First working day after a holiday or Sunday-adjacent holiday is a classic surge day."""
    prev = d - dt.timedelta(days=1)
    if is_holiday(prev):
        return True
    if prev.weekday() == 6 and is_holiday(prev - dt.timedelta(days=1)):
        return True
    return False


def is_month_start(d: dt.date) -> bool:
    return d.day <= 5  # salary / pension / fee week


def is_month_end(d: dt.date) -> bool:
    nxt = d + dt.timedelta(days=1)
    return nxt.month != d.month or (d + dt.timedelta(days=3)).month != d.month


def _hash01(*parts) -> float:
    h = hashlib.md5("|".join(map(str, parts)).encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


def rain_flag(d: dt.date, hour: int, city: str = "") -> int:
    """Deterministic pseudo-weather so forecasts are reproducible offline.
    Swap for a weather API (e.g. OpenWeather hourly forecast) in production."""
    monsoon = d.month in (6, 7, 8, 9, 10)
    p = 0.35 if monsoon else 0.06
    return int(_hash01("rain", city, d.isoformat(), hour // 3) < p)


def event_flag(d: dt.date, venue_id: int) -> int:
    """Pseudo local-event feed (fairs, exams, festivals near the venue)."""
    return int(_hash01("event", venue_id, d.isoformat()) < 0.04)


def signals(d: dt.date, hour: int, venue_id: int, city: str = "") -> dict:
    return {
        "holiday": int(is_holiday(d)),
        "after_holiday": int(is_after_holiday(d)),
        "month_start": int(is_month_start(d)),
        "month_end": int(is_month_end(d)),
        "rain": rain_flag(d, hour, city),
        "event": event_flag(d, venue_id),
    }
