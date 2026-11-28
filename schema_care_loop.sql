-- ADDITIVE Care Loop tables. Do not alter the frozen tables in schema.sql.
-- Safe to run after schema.sql on a fresh or existing oravi-app database.

-- Demo clock and other key/value settings for this demo.
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Opaque wristband token (privacy improvement, not the team default).
-- Team decision: QR and /p/<hospital_id> use the hospital ID.
-- The token is optional and is not required for routes to work.
CREATE TABLE IF NOT EXISTS passport_tokens (
  patient_id INTEGER PRIMARY KEY REFERENCES patients(id),
  token TEXT UNIQUE NOT NULL
);

-- Extra roles used only by the Care Loop demo (lab, coordinator, patient portal).
-- Frozen staff.role allows only nurse, records, doctor, so these accounts cannot live there.
CREATE TABLE IF NOT EXISTS care_loop_staff (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('lab','coordinator','patient')),
  pin TEXT NOT NULL,
  patient_id INTEGER REFERENCES patients(id)
);

-- Plain-language plan written at discharge (admissions has no care_plan column).
CREATE TABLE IF NOT EXISTS discharge_plans (
  admission_id INTEGER PRIMARY KEY REFERENCES admissions(id),
  care_plan TEXT NOT NULL,
  created_at TEXT NOT NULL
);

-- Result values and flags are not on the frozen tests table.
CREATE TABLE IF NOT EXISTS test_results (
  test_id INTEGER PRIMARY KEY REFERENCES tests(id),
  value_text TEXT NOT NULL,
  flag TEXT NOT NULL CHECK (flag IN ('normal','abnormal')),
  resulted_at TEXT NOT NULL
);

-- Doctor acknowledgment of a ready result (not a frozen column).
CREATE TABLE IF NOT EXISTS test_reviews (
  test_id INTEGER PRIMARY KEY REFERENCES tests(id),
  staff_id INTEGER,
  reviewed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS followups (
  id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  clinic TEXT NOT NULL,
  scheduled_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','attended','missed','cancelled'))
);

CREATE TABLE IF NOT EXISTS checkins (
  id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  created_at TEXT NOT NULL,
  feeling TEXT NOT NULL CHECK (feeling IN ('better','same','worse')),
  note TEXT DEFAULT '',
  handled_at TEXT,
  handled_by INTEGER
);

-- Every clinical action creates an expected outcome with an owner and a due time.
CREATE TABLE IF NOT EXISTS expectations (
  id INTEGER PRIMARY KEY,
  ref_key TEXT UNIQUE NOT NULL,
  kind TEXT NOT NULL,
  patient_id INTEGER REFERENCES patients(id),
  owner_role TEXT NOT NULL,
  owner_staff_id INTEGER,
  due_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('open','met','cancelled')),
  updated_at TEXT NOT NULL
);

-- A care gap is an expectation that was breached.
CREATE TABLE IF NOT EXISTS care_gaps (
  id INTEGER PRIMARY KEY,
  rule TEXT NOT NULL,
  ref_key TEXT NOT NULL,
  patient_id INTEGER REFERENCES patients(id),
  owner_role TEXT NOT NULL,
  owner_staff_id INTEGER,
  severity TEXT NOT NULL CHECK (severity IN ('low','medium','high')),
  title TEXT NOT NULL,
  detail TEXT NOT NULL,
  opened_at TEXT NOT NULL,
  due_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('open','acknowledged','rescheduled','escalated','resolved')),
  resolution TEXT,
  resolution_note TEXT,
  updated_at TEXT NOT NULL,
  updated_by TEXT NOT NULL,
  UNIQUE (rule, ref_key)
);

-- Outreach is drafted only. Nothing is ever sent from this demo.
CREATE TABLE IF NOT EXISTS outreach_tasks (
  id INTEGER PRIMARY KEY,
  gap_id INTEGER NOT NULL REFERENCES care_gaps(id),
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  channel TEXT NOT NULL DEFAULT 'sms',
  message_preview TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft_not_sent',
  created_at TEXT NOT NULL
);
