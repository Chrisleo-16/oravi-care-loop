-- Oravi Care Loop schema (SQLite). Synthetic data only.
-- Core tables mirror the oravi-app naming where they overlap; Care Loop tables are additive.

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staff (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('nurse','doctor','lab','records','coordinator','patient')),
  pin TEXT NOT NULL,
  patient_id INTEGER REFERENCES patients(id)  -- only for the patient role
);

CREATE TABLE IF NOT EXISTS patients (
  id INTEGER PRIMARY KEY,
  mrn TEXT UNIQUE NOT NULL,                  -- human readable, for example ORV-00281
  passport_token TEXT UNIQUE NOT NULL,       -- opaque random identifier, the only thing in the QR code
  full_name TEXT NOT NULL,
  dob TEXT NOT NULL,
  sex TEXT,
  phone TEXT,
  village TEXT,
  ward TEXT,
  bed TEXT,
  allergies TEXT DEFAULT '',
  care_stage TEXT NOT NULL CHECK (care_stage IN ('admitted','discharged','returned')),
  discharged_at TEXT
);

CREATE TABLE IF NOT EXISTS encounters (
  id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  admitted_at TEXT NOT NULL,
  discharged_at TEXT,
  summary TEXT NOT NULL,
  care_plan TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS prescriptions (
  id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  drug TEXT NOT NULL,
  dose TEXT NOT NULL,
  route TEXT NOT NULL,
  scheduled_at TEXT NOT NULL,
  prescribed_by INTEGER REFERENCES staff(id),
  assigned_nurse_id INTEGER REFERENCES staff(id),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','stopped'))
);

CREATE TABLE IF NOT EXISTS administrations (
  id INTEGER PRIMARY KEY,
  prescription_id INTEGER NOT NULL REFERENCES prescriptions(id),
  administered_at TEXT NOT NULL,
  staff_id INTEGER REFERENCES staff(id)
);

CREATE TABLE IF NOT EXISTS lab_orders (
  id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  test_name TEXT NOT NULL,
  ordered_by INTEGER REFERENCES staff(id),
  ordered_at TEXT NOT NULL,
  due_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ordered' CHECK (status IN ('ordered','resulted','cancelled'))
);

CREATE TABLE IF NOT EXISTS lab_results (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES lab_orders(id),
  value_text TEXT NOT NULL,
  flag TEXT NOT NULL CHECK (flag IN ('normal','abnormal')),
  resulted_at TEXT NOT NULL,
  reviewed_by INTEGER REFERENCES staff(id),
  reviewed_at TEXT
);

-- ===== Care Loop Engine (new tables) =====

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
  handled_by INTEGER REFERENCES staff(id)
);

-- Every clinical action creates an expected outcome with an owner and a due time.
CREATE TABLE IF NOT EXISTS expectations (
  id INTEGER PRIMARY KEY,
  ref_key TEXT UNIQUE NOT NULL,        -- for example rx:3, order:2, pair:6-7
  kind TEXT NOT NULL,
  patient_id INTEGER REFERENCES patients(id),
  owner_role TEXT NOT NULL,
  owner_staff_id INTEGER REFERENCES staff(id),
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
  owner_staff_id INTEGER REFERENCES staff(id),
  severity TEXT NOT NULL CHECK (severity IN ('low','medium','high')),
  title TEXT NOT NULL,
  detail TEXT NOT NULL,
  opened_at TEXT NOT NULL,
  due_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('open','acknowledged','rescheduled','escalated','resolved')),
  resolution TEXT,                     -- completed, cancelled (or auto-completed by the reconciler)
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

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  role TEXT NOT NULL,
  action TEXT NOT NULL,
  patient_id INTEGER,
  detail TEXT DEFAULT ''
);
