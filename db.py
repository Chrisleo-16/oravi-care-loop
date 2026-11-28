"""SQLite helpers. One file database on one hospital PC; no network needed."""
import os
import sqlite3
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
# Brief default is oravi.db in the project folder (merge-friendly).
DEFAULT_DB = os.environ.get("ORAVI_DB", os.path.join(HERE, "oravi.db"))
FMTS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")
FMT = "%Y-%m-%d %H:%M:%S"


def connect(path=None):
    path = path or DEFAULT_DB
    if path != ":memory:":
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn):
    for name in ("schema.sql", "schema_care_loop.sql"):
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            conn.executescript(f.read())


def parse(ts):
    if not ts:
        return None
    for fmt in FMTS:
        try:
            return datetime.strptime(ts, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unrecognised timestamp: {ts}")


def fmt(dt):
    if isinstance(dt, str):
        dt = parse(dt)
    return dt.strftime(FMT)


def now(conn):
    """Demo clock. ORAVI_NOW env wins, then the settings table, then the real clock."""
    env = os.environ.get("ORAVI_NOW")
    if env:
        return parse(env)
    row = conn.execute("SELECT value FROM settings WHERE key='now'").fetchone()
    if row:
        return parse(row["value"])
    return datetime.now().replace(microsecond=0)


def set_now(conn, dt):
    conn.execute("INSERT INTO settings(key,value) VALUES('now',?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (fmt(dt),))
    conn.commit()


def audit(conn, staff_id, action, patient_id=None, detail="", at=None):
    """Write one row to the frozen audit table. staff_id is NULL for the reconciler
    and for care_loop_staff accounts (they are not in the frozen staff table)."""
    at = at or fmt(now(conn))
    conn.execute("INSERT INTO audit(at,staff_id,action,patient_id,detail) VALUES(?,?,?,?,?)",
                 (at, staff_id, action, patient_id, detail or ""))


def display_name(p):
    return " ".join(x for x in (p.get("first_name"), p.get("middle_name"), p.get("last_name")) if x)


def care_stage(admissions):
    """Derive stage from frozen admissions. admitted = open stay;
    discharged = all stays closed; returned = a previous closed stay plus an open stay."""
    opens = [a for a in admissions if not a["discharged_at"]]
    closed = [a for a in admissions if a["discharged_at"]]
    if opens and closed:
        return "returned"
    if opens:
        return "admitted"
    return "discharged"


def current_location(admissions):
    opens = [a for a in admissions if not a["discharged_at"]]
    if not opens:
        return None, None
    latest = sorted(opens, key=lambda a: a["admitted_at"])[-1]
    return latest["ward"], latest["bed"]
