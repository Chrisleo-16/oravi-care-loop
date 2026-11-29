"""Oravi data layer: SQLite schema, demo clock and audit trail. Standard library only."""
import datetime as dt
import os
import sqlite3

DB_PATH = os.environ.get("ORAVI_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "oravi.db"))
FMT = "%Y-%m-%d %H:%M:%S"

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL,  -- nurse, charge, doctor, lab, records
  pin TEXT NOT NULL UNIQUE, ward TEXT,
  staff_id TEXT);

CREATE TABLE IF NOT EXISTS patients (
  id INTEGER PRIMARY KEY,
  hospital_id TEXT NOT NULL UNIQUE,      -- printed, human readable
  token TEXT NOT NULL UNIQUE,            -- opaque value inside the QR code; carries no clinical data
  portal_pin TEXT NOT NULL,              -- patient's own access PIN
  given TEXT NOT NULL, family TEXT NOT NULL, dob TEXT NOT NULL, sex TEXT, phone TEXT,
  diagnosis TEXT,
  stage TEXT NOT NULL DEFAULT 'registered',   -- registered, admitted, discharged
  ward TEXT, bed TEXT, admitted_at TEXT, discharged_at TEXT, discharged_by INTEGER,
  created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS allergies (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  substance TEXT NOT NULL, reaction TEXT);

CREATE TABLE IF NOT EXISTS beds (code TEXT PRIMARY KEY, ward TEXT NOT NULL, label TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS medications (
  code TEXT PRIMARY KEY,                 -- value of the barcode on the pack
  name TEXT NOT NULL, strength TEXT, form TEXT,
  allergy_groups TEXT DEFAULT '',        -- comma separated, lower case
  high_alert INTEGER DEFAULT 0);

CREATE TABLE IF NOT EXISTS prescriptions (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  med_code TEXT NOT NULL REFERENCES medications(code),
  dose TEXT NOT NULL, route TEXT NOT NULL, every_hours INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'active', -- active, stopped
  prescriber_id INTEGER, created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS doses (
  id INTEGER PRIMARY KEY, prescription_id INTEGER NOT NULL REFERENCES prescriptions(id),
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  due_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'due',    -- due, given, held, cancelled
  given_at TEXT, given_by INTEGER, id_method TEXT, note TEXT);

CREATE TABLE IF NOT EXISTS concepts (
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, display TEXT NOT NULL,
  loinc TEXT, tat_min INTEGER NOT NULL DEFAULT 120,
  doctor_term TEXT, lab_term TEXT, patient_term TEXT);

CREATE TABLE IF NOT EXISTS terms (
  id INTEGER PRIMARY KEY, term TEXT NOT NULL, term_norm TEXT NOT NULL UNIQUE,
  concept_id INTEGER REFERENCES concepts(id),   -- for pending terms this is only a suggestion
  status TEXT NOT NULL DEFAULT 'validated',     -- validated, pending, rejected
  source TEXT NOT NULL DEFAULT 'seed',          -- seed, suggested, staff
  score REAL, decided_by INTEGER, decided_at TEXT);

CREATE TABLE IF NOT EXISTS test_orders (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  requested_term TEXT NOT NULL, concept_id INTEGER REFERENCES concepts(id),
  status TEXT NOT NULL,                  -- needs_mapping, ordered, resulted, reviewed, cancelled
  ordered_by INTEGER, ordered_at TEXT NOT NULL, due_at TEXT,
  result_value TEXT, result_flag TEXT, resulted_at TEXT, resulted_by INTEGER,
  reviewed_at TEXT, reviewed_by INTEGER, review_note TEXT,
  released INTEGER NOT NULL DEFAULT 0, cancel_reason TEXT);

CREATE TABLE IF NOT EXISTS care_plans (
  patient_id INTEGER PRIMARY KEY REFERENCES patients(id),
  instructions TEXT, created_at TEXT, created_by INTEGER);

CREATE TABLE IF NOT EXISTS appointments (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  when_at TEXT NOT NULL, clinic TEXT,
  status TEXT NOT NULL DEFAULT 'scheduled',  -- scheduled, attended, missed, rescheduled, cancelled
  created_by INTEGER, created_at TEXT);

CREATE TABLE IF NOT EXISTS checkins (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  label TEXT NOT NULL, due_at TEXT NOT NULL,
  answered_at TEXT, answer TEXT, note TEXT);

CREATE TABLE IF NOT EXISTS identity_pairs (
  id INTEGER PRIMARY KEY, a_id INTEGER NOT NULL, b_id INTEGER NOT NULL,
  score REAL, reasons TEXT,
  decision TEXT, decided_by INTEGER, decided_at TEXT, note TEXT,
  UNIQUE (a_id, b_id));

-- Care Loop Engine: one row per expectation created by a clinical action.
CREATE TABLE IF NOT EXISTS loops (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL,
  patient_id INTEGER REFERENCES patients(id),
  ref_table TEXT NOT NULL, ref_id INTEGER NOT NULL,
  title TEXT NOT NULL,
  expected TEXT NOT NULL,                -- the expected outcome
  detects TEXT NOT NULL,                 -- what Oravi reports if it does not happen
  response TEXT NOT NULL,                -- what Oravi does about it
  owner_role TEXT NOT NULL, owner_user_id INTEGER, ward TEXT,
  due_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'tracking',   -- tracking, open, escalated, completed, cancelled, rescheduled
  detected_at TEXT, ack_by INTEGER, ack_at TEXT, escalated_at TEXT,
  resolved_at TEXT, resolved_by TEXT, outcome_note TEXT,
  parent_id INTEGER, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS loops_status ON loops(status, due_at);
CREATE INDEX IF NOT EXISTS loops_ref ON loops(kind, ref_table, ref_id);

CREATE TABLE IF NOT EXISTS loop_events (
  id INTEGER PRIMARY KEY, loop_id INTEGER NOT NULL REFERENCES loops(id),
  at TEXT NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL, detail TEXT);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, real_at TEXT NOT NULL,
  actor TEXT NOT NULL, role TEXT NOT NULL, action TEXT NOT NULL,
  patient_id INTEGER, detail TEXT);
"""


def connect(path=None):
    con = sqlite3.connect(path or DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init(con):
    con.executescript(SCHEMA)
    cols = [r["name"] for r in con.execute("PRAGMA table_info(users)")]
    if "staff_id" not in cols:          # database made before ward sessions existed
        con.execute("ALTER TABLE users ADD COLUMN staff_id TEXT")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_staff_id ON users(staff_id)")
    con.commit()


def get_setting(con, key, default=None):
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(con, key, value):
    con.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def clock_offset(con):
    """Minutes the demo clock is ahead of the real clock (0 in normal use)."""
    return int(get_setting(con, "clock_offset_min", "0") or 0)


def now(con):
    return dt.datetime.now().replace(microsecond=0) + dt.timedelta(minutes=clock_offset(con))


def ts(d):
    return d.strftime(FMT)


def parse(s):
    return dt.datetime.strptime(s, FMT)


def now_s(con):
    return ts(now(con))


def audit(con, actor, action, patient_id=None, detail=""):
    """actor is a dict with 'name' and 'role' (a staff user, the patient, or the system)."""
    con.execute("INSERT INTO audit(at, real_at, actor, role, action, patient_id, detail) VALUES(?,?,?,?,?,?,?)",
                (now_s(con), ts(dt.datetime.now()), actor["name"], actor["role"], action, patient_id, detail))


SYSTEM = {"id": None, "name": "Oravi", "role": "system"}
