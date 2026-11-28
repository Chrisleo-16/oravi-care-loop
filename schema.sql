-- FROZEN schema from docs/BRIEF.md section 5. Do not alter these tables or columns.
-- Care Loop additions live in schema_care_loop.sql.

CREATE TABLE staff (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('nurse','records','doctor')),
  pin TEXT NOT NULL);

CREATE TABLE patients (
  id INTEGER PRIMARY KEY, hospital_id TEXT UNIQUE NOT NULL,      -- 'GNR-000107' or 'TMP-0001'
  first_name TEXT NOT NULL, middle_name TEXT, last_name TEXT NOT NULL,
  sex TEXT CHECK (sex IN ('M','F')), dob TEXT, phone TEXT, sha_number TEXT,
  is_temporary INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE admissions (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  ward TEXT NOT NULL,                -- 'W1','W2','W3','W4'
  bed TEXT NOT NULL, admitted_at TEXT NOT NULL, discharged_at TEXT);

CREATE TABLE allergies (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  substance TEXT NOT NULL, reaction TEXT);

CREATE TABLE diagnoses (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);

CREATE TABLE med_orders (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  drug TEXT NOT NULL, dose TEXT NOT NULL, route TEXT NOT NULL, frequency TEXT NOT NULL,
  next_due TEXT, high_alert INTEGER NOT NULL DEFAULT 0);

CREATE TABLE confirmations (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  staff_id INTEGER NOT NULL REFERENCES staff(id),
  method TEXT NOT NULL CHECK (method IN ('patient_stated','guardian_stated','second_nurse')),
  second_staff_id INTEGER REFERENCES staff(id),
  ok INTEGER NOT NULL, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE med_given (
  id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES med_orders(id),
  staff_id INTEGER NOT NULL REFERENCES staff(id),
  confirmation_id INTEGER NOT NULL REFERENCES confirmations(id),
  given_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE tests (
  id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(id),
  name TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('ordered','sample_taken','in_lab','ready','released')),
  ordered_at TEXT NOT NULL, updated_at TEXT NOT NULL, expected_minutes INTEGER NOT NULL);

CREATE TABLE flags (
  id INTEGER PRIMARY KEY,
  patient_a INTEGER NOT NULL REFERENCES patients(id),   -- always the lower id
  patient_b INTEGER NOT NULL REFERENCES patients(id),
  kind TEXT NOT NULL CHECK (kind IN ('LOOKALIKE','POSSIBLE_DUPLICATE')),
  score REAL NOT NULL, reasons TEXT NOT NULL,           -- reasons joined with '; '
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','not_same','escalated')),
  reviewed_by INTEGER REFERENCES staff(id), reviewed_at TEXT,
  UNIQUE (patient_a, patient_b));

CREATE TABLE audit (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  staff_id INTEGER REFERENCES staff(id), action TEXT NOT NULL,
  patient_id INTEGER REFERENCES patients(id), detail TEXT);

-- Used ONLY by /accuracy and tests. The matcher must never read this table.
CREATE TABLE ground_truth (
  patient_id INTEGER PRIMARY KEY REFERENCES patients(id),
  person_key TEXT NOT NULL,          -- same value = same real person (planted duplicates)
  lookalike_group TEXT,              -- same value = planted look-alike pair (different people)
  trap TEXT);                        -- label, e.g. 'hero', 'twins', 'dup_typo'
