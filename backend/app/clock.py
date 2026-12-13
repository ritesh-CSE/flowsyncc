"""A single source of time for the whole app.

In live mode it is the wall clock. In demo mode (default) it is an accelerated clock that runs
SIM_SPEED times faster and stays within opening hours, so a full day of crowd behaviour can be
shown in a few minutes.
"""
import datetime as dt
import os
import threading
import time

_lock = threading.Lock()

DEMO = os.environ.get("FLOWSYNC_DEMO", "1") == "1"
SPEED = float(os.environ.get("FLOWSYNC_SIM_SPEED", "12"))
DAY_START, DAY_END = 9, 18


class Clock:
    def __init__(self, demo: bool = DEMO, speed: float = SPEED):
        self.demo = demo
        self.speed = speed
        real = dt.datetime.now().replace(microsecond=0)
        if demo and (not (DAY_START <= real.hour < DAY_END - 1) or real.weekday() == 6):
            start = real.replace(hour=DAY_START, minute=30, second=0)
            if real.hour >= DAY_END - 1 or real.weekday() == 6:
                start += dt.timedelta(days=1)
            while start.weekday() == 6:  # most offices are closed on Sunday
                start += dt.timedelta(days=1)
            real = start
        self._anchor_sim = real
        self._anchor_real = time.monotonic()

    def now(self) -> dt.datetime:
        if not self.demo:
            return dt.datetime.now().replace(microsecond=0)
        with _lock:
            elapsed = (time.monotonic() - self._anchor_real) * self.speed
            return (self._anchor_sim + dt.timedelta(seconds=elapsed)).replace(microsecond=0)

    def jump_to(self, when: dt.datetime):
        with _lock:
            self._anchor_sim = when
            self._anchor_real = time.monotonic()

    def today(self) -> dt.date:
        return self.now().date()


clock = Clock()


def iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def parse(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s)
