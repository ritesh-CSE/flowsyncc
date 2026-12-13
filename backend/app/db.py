"""SQLite storage layer. A single file database keeps FlowSync easy to run anywhere."""
import os
import sqlite3
import threading
from contextlib import contextmanager

DB_PATH = os.environ.get(
    "FLOWSYNC_DB", os.path.join(os.path.dirname(os.path.dirname(__file__)), "flowsync.db")
)

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS venues (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,            -- hospital | bank | railway | government | college
    city TEXT NOT NULL,
    area TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    counters INTEGER NOT NULL,     -- counters currently open
    max_counters INTEGER NOT NULL,
    hall_capacity INTEGER NOT NULL,
    open_hour INTEGER NOT NULL,
    close_hour INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY,
    venue_id INTEGER NOT NULL REFERENCES venues(id),
    name TEXT NOT NULL,
    avg_minutes REAL NOT NULL,
    documents TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY,
    venue_id INTEGER NOT NULL REFERENCES venues(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    number TEXT NOT NULL,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'normal',  -- normal | senior | pregnant | disabled | emergency
    status TEXT NOT NULL DEFAULT 'waiting',   -- waiting | serving | done | no_show | cancelled
    source TEXT NOT NULL DEFAULT 'walkin',    -- walkin | appointment | kiosk | assistant
    counter INTEGER,
    travel_minutes INTEGER,
    created_at TEXT NOT NULL,
    called_at TEXT,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tokens_venue_status ON tokens(venue_id, status);
CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY,
    venue_id INTEGER NOT NULL REFERENCES venues(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'normal',
    slot_start TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked',    -- booked | checked_in | cancelled | rescheduled | no_show
    noshow_prob REAL NOT NULL DEFAULT 0,
    channel TEXT NOT NULL DEFAULT 'web',      -- web | assistant | whatsapp | ivr
    token_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_appt_slot ON appointments(venue_id, slot_start);
CREATE TABLE IF NOT EXISTS history (
    venue_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    hour INTEGER NOT NULL,
    arrivals INTEGER NOT NULL,
    rain INTEGER NOT NULL DEFAULT 0,
    event INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (venue_id, date, hour)
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    venue_id INTEGER NOT NULL,
    token_id INTEGER,
    rating INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    sentiment REAL NOT NULL DEFAULT 0,
    topics TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    token_id INTEGER,
    appointment_id INTEGER,
    channel TEXT NOT NULL,            -- in_app | sms | whatsapp
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


_conn = None


def get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = connect()
        _conn.executescript(SCHEMA)
    return _conn


@contextmanager
def tx():
    """Serialised transaction: SQLite plus one process is plenty for a single site."""
    with _lock:
        conn = get_conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def query(sql: str, params=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in get_conn().execute(sql, params).fetchall()]


def query_one(sql: str, params=()):
    rows = query(sql, params)
    return rows[0] if rows else None


def reset():
    """Drop everything (used by tests and `seed --reset`)."""
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None
        for suffix in ("", "-wal", "-shm"):
            p = DB_PATH + suffix
            if os.path.exists(p):
                os.remove(p)
