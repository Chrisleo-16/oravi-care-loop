"""SQLite helpers. One file database on one hospital PC; no network needed."""
import os
import sqlite3
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.environ.get("ORAVI_DB", os.path.join(HERE, "instance", "oravi.db"))
FMT = "%Y-%m-%d %H:%M"


def connect(path=None):
    path = path or DEFAULT_DB
    if path != ":memory:":
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn):
    with open(os.path.join(HERE, "schema.sql"), encoding="utf-8") as f:
        conn.executescript(f.read())


def parse(ts):
    return datetime.strptime(ts, FMT) if ts else None


def fmt(dt):
    return dt.strftime(FMT)


def now(conn):
    """Demo clock. ORAVI_NOW env wins, then the settings table, then the real clock."""
    env = os.environ.get("ORAVI_NOW")
    if env:
        return parse(env)
    row = conn.execute("SELECT value FROM settings WHERE key='now'").fetchone()
    if row:
        return parse(row["value"])
    return datetime.now().replace(second=0, microsecond=0)


def set_now(conn, dt):
    conn.execute("INSERT INTO settings(key,value) VALUES('now',?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (fmt(dt),))
    conn.commit()


def audit(conn, actor, role, action, patient_id=None, detail="", at=None):
    at = at or fmt(now(conn))
    conn.execute("INSERT INTO audit_log(at,actor,role,action,patient_id,detail) VALUES(?,?,?,?,?,?)",
                 (at, actor, role, action, patient_id, detail))
