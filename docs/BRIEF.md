# Oravi: team build brief (final)

> **Read this once, then build. Scope and stack are decided, so don't re-debate them.**
> This is our single source of truth. Put it in the repo as `docs/BRIEF.md` so Codex/Claude can read it.
> Problem 1 "Right patient, right record" · Claude Impact Lab: Health · freeze **4:45 AM**, hand-in **5:00 AM**, hospital staff test **6:00 AM**.

---

## 1. What we're building, in one line

**Oravi makes sure every action in the hospital lands on the right patient: scan, confirm, then act.**

A nurse scans a patient's wristband QR code with a tablet. Oravi shows a **one-card summary** and warns loudly if **another patient with a similar name** is in the hospital. The nurse has to **actively confirm identity**: the patient states their name and date of birth, and the nurse enters what they hear. **Only then can a dose be marked as given.** Possible duplicate records go to the records officer to review, **flagged and never merged**. Everything runs on **one hospital PC on the hospital's local network, with no internet.**

### Why this is the right build (what the hospital told us)
- "A patient with diabetes was supposed to be given insulin… given to a non-diabetic patient… the patient can die." (talk ~00:12)
- Patients often **don't know their hospital ID**, give a wrong date of birth, arrive in emergencies with no documents, and newborns have no fingerprints (~01:05–04:07).
- "Is there any way the nurse can **scan** and everything comes up in a **summary**… which will only work **within the hospital**." (~07:20)
- They already do **vein/iris scanning** and want something *beyond* biometrics (~16:06).
- "Right patient, right record is the **first priority**… solve that and the rest is easy." (~37:23)

### What research says (use in the pitch)
- WHO and the Joint Commission require **at least two identifiers**, and the **bed number never counts**. A wristband *carries* identifiers; it isn't one.
- In a Pennsylvania case, **"same name" stickers alone failed**: nobody checked the wristband and the wrong patient got the drugs. **Our alert sits inside the giving step, not on a sticker.**
- Barcode scanning at the bedside cut non-timing medication errors by **41%** (Poon, NEJM 2010).
- Kenya's national patient lookup (SHA number via the national health information exchange) **needs internet + an SMS code from the patient**, so it can't run on a closed ward network. We store the SHA number but don't depend on it. The official procedure for that system itself warns about duplicate records, which backs **flag, never merge**.

---

## 2. In / out (final)

| Tier | What | Deadline |
|---|---|---|
| **MUST** | Seed data with planted traps · matcher + tests · staff login · ward list with similar-name chips · scan box + QR route · patient card · active confirm · dose gate (high-alert drugs also need a scan) · smart search · audit log writes · accuracy page | **02:45** |
| **SHOULD** | Printable wristband with QR + "SIMILAR NAME" stripe · records officer flag queue · registration check ("is this an existing patient?") · test-status line on the card ("Where's my result?") · audit log page | **03:45** |
| **COULD** | Temporary ID for an unknown emergency patient · Kiswahili labels toggle | only if everything above works |
| **WON'T (roadmap slide only)** | Patient portal · follow-up after discharge · clinical notes · team discussions · biometrics · live SHA lookup · any AI model at runtime · in-browser camera scanning · real authentication | n/a |

The Oravi coordination loop (results, follow-up after discharge) goes on **one roadmap slide**: "plugs into the same patient ID."

---

## 3. The demo story (memorise this)

**Bedside medicine round, Ward 1, 8 PM.**
1. Nurse Wairimu logs in on the tablet → **Ward 1 list**. Bed 7 *Mohammed Ahmed Hassan* and Bed 12 *Mohamed Ahmed Ali* both show a **⚠ SIMILAR NAME** chip.
2. She scans Bed 7's wristband QR with the tablet camera → Oravi opens **his card**. A red banner says *"Another Mohamed Ahmed is in Bed 12: diabetic, on INSULIN."*
3. The card shows allergies (Sulfonamides), diagnoses, and **"Due now: Ceftriaxone 1 g IV"**. The **Give** buttons are **locked**.
4. She asks: *"Tell me your full name and date of birth."* She enters the date he says → **✔ Identity confirmed** (logged).
5. **Give** unlocks → she records the dose (logged).
6. **Twist:** she opens Bed 12 from the ward list and tries to give **insulin** → blocked: *"High-alert drug: scan the wristband."* She enters a wrong date of birth → **STOP. Does not match. Check Bed 7 Mohammed Ahmed.**
7. Cut to the **accuracy page**, the **records queue** (flag, never merge) and the **audit log**.

### 2-minute video script (owner: Pitch lead)
| Time | Show | Say |
|---|---|---|
| 0:00–0:15 | Two wristbands side by side | "Same ward. Mohammed Ahmed and Mohamed Ahmed. One is on insulin. A wrong dose can kill." |
| 0:15–1:15 | Steps 1–6 live | "Scan, confirm, then act. The dose stays locked until the patient's own words match." |
| 1:15–1:35 | Accuracy page | "On 300 fictional patients with planted traps, Oravi caught X/8 duplicate records and Y/12 look-alikes." (**use the real numbers**) |
| 1:35–2:00 | Audit log + records queue | "Runs on one hospital PC, no internet, every action logged, duplicates flagged and never merged. Open source, KES 0 a month." |

---

## 4. Screens (routes + what "done" means)

All pages: big tap targets (≥ 48 px), works on a 10" tablet, **no CDN or external fonts** (closed network), everything served from `/static`. Every route except `/login` requires a logged-in staff member.

### 4.1 `/login` (MUST)
```
┌ Oravi ─────────────────────────────┐
│ Who are you?  [Nurse Wairimu   ▼]  │
│ PIN           [••••]   [ Log in ]  │
└────────────────────────────────────┘
```
- Choose staff + 4-digit PIN → session. Audit `login`. `/logout` clears the session.
- Shortcut comment in code: `# shortcut: PIN login for the demo; use hospital SSO/AD before going live`.

### 4.2 `/` and `/ward/<code>`: ward list (MUST)
```
Ward 1 · Medical                    [Scan wristband] [Search]
Bed 7   Mohammed Ahmed HASSAN  M 54  ⚠ SIMILAR NAME   2 due
Bed 12  Mohamed Ahmed ALI      M 61  ⚠ SIMILAR NAME   1 due ⚡
Bed 3   Grace Akinyi OTIENO    F 33                   0 due
```
- `/` = ward picker (W1 Medical, W2 Surgical, W3 Maternity, W4 Paediatrics).
- Lists currently admitted patients sorted by bed. Each row shows a chip if `lookalikes_for()` finds anyone admitted anywhere; the chip is **red** if the look-alike is on the same ward. "⚡" = high-alert drug due.
- Tapping a row → `/patient/<hospital_id>`.

### 4.3 `/scan` and `/p/<hospital_id>`: scanning (MUST)
- `/scan`: one big autofocused input, "Scan wristband or type ID", with submit on Enter (handheld scanners type the ID + Enter).
- **The wristband QR encodes `{ORAVI_BASE_URL}/p/<hospital_id>`.** The tablet's normal camera app opens it in the browser, so we write **no camera code**. `/p/<hid>` stores `session["scanned"][hid] = now`, writes audit `scan`, and redirects to the card.
- Unknown ID → "No patient with this ID" + a link to search.

### 4.4 `/patient/<hospital_id>`: one-card summary + confirm + dose gate (MUST)
```
┌──────────────────────────────────────────────────────┐
│ ⚠ SIMILAR NAME: Mohamed Ahmed ALI · Ward 1 Bed 12    │
│   Type 2 diabetes · on INSULIN. Check before giving. │
├──────────────────────────────────────────────────────┤
│ MOHAMMED AHMED HASSAN   M · 54 yrs   GNR-000107      │
│ Ward 1 · Bed 7          DOB: ●●/●●/●●●● (hidden)     │
│ ALLERGY: Sulfonamides (rash)                         │
│ Diagnoses: Community-acquired pneumonia · Hypertension│
│ Tests: FBC, in lab 50 min (expected 45) ⚠ overdue    │
│ Due now: Ceftriaxone 1 g IV            [Give 🔒]     │
├──────────────────────────────────────────────────────┤
│ Ask: "Tell me your full name and date of birth"      │
│ ☐ Name matches   DOB they say [dd]/[mm]/[yyyy]       │
│ Who answered: (•) Patient ( ) Guardian ( ) 2nd nurse │
│                                         [Confirm]    │
└──────────────────────────────────────────────────────┘
```
- The banner lists every `lookalikes_for()` result with ward, bed, top diagnosis and any high-alert drug.
- **The DOB is hidden until confirmed** (age is shown). This forces a real question, not a glance.
- `POST /patient/<hid>/confirm`: `ok = name_ticked and stated_dob == patient.dob`. Insert into `confirmations`; audit `confirm_ok` / `confirm_failed`.
  - On failure → a red **STOP** panel listing the look-alikes with links.
  - "Second nurse" requires picking a second staff member + their PIN.
- **Dose gate:** `POST /patient/<hid>/give/<order_id>` is allowed only if this staff member has an `ok` confirmation for this patient **in the last 15 min** (`CONFIRM_TTL_MIN = 15`). Otherwise it's blocked with "Confirm identity first" and audit `give_blocked`.
- **High-alert drugs** (`med_orders.high_alert = 1`: insulin, heparin, potassium chloride) **also** need `session["scanned"][hid]` within 15 min, i.e. a wristband scan, not a tap on the list.
- A successful give inserts into `med_given` (with `confirmation_id`) and writes audit `give_dose`. The button shows "Given 20:04 by Wairimu".
- Every view writes audit `view_patient`.

### 4.5 `/search`: smart search for when the ID is unknown (MUST)
```
Name as you heard it [mohamed ahmed     ]  DOB (optional) [  ]  Phone (optional) [  ]
1. Mohammed Ahmed HASSAN  M 54  W1 Bed 7   0712 ••• 431   92%  "spelling variant"
2. Mohamed Ahmed ALI      M 61  W1 Bed 12  0722 ••• 118   90%  "spelling variant"
3. Mohamed Abdi OSMAN     M 47  not admitted              71%
```
- Uses `matching.search()`. Shows the fields that **differ** between the top results in bold, so the nurse sees what tells them apart.
- Phone numbers are masked except the last 3 digits. Audit `search`.

### 4.6 `/patient/<hid>/wristband`: printable wristband (SHOULD)
- A print-CSS strip: **SURNAME** in caps, given names, DOB, sex, hospital ID, and a QR code (SVG from `qrcode`, ~2.5 cm).
- If the patient has look-alikes: a yellow/black stripe reading **"SIMILAR NAME – CONFIRM ID"**.
- The QR code contains only the URL with the hospital ID (no name or DOB inside).

### 4.7 `/register`: registration check (SHOULD)
- Form: first, middle, last name, sex, DOB, phone, SHA number (optional).
- On submit, run `matching.search()` **before** creating anything → "Is this one of these patients?"
  - **[Use this record]**: audit `register_existing`, then open that card.
  - **[None of these, create new]**: create the patient with the next `GNR-` number. If any candidate is a `POSSIBLE_DUPLICATE`, also insert a `flags` row. Audit `register_new`.
- This stops duplicates at the source, before a second record is ever created.

### 4.8 `/records/flags`: records officer queue (SHOULD, role `records` only)
```
POSSIBLE DUPLICATE · 0.94 · "same DOB, spelling variant (Hussein/Husein)"
 GNR-000211 Hussein Ali FARAH  1979-02-11 0711••• | GNR-000288 Husein Ali FARAH 1979-02-11 0733•••
 [Not the same person]  [Same person: escalate to HMIS]
```
- Side by side, with differing fields highlighted.
- The two actions set `flags.status` to `not_same` / `escalated` plus `reviewed_by` and `reviewed_at`, and write audit `flag_review`.
- **There is no merge button, anywhere, ever.**
- Filter tabs: Duplicates / Look-alikes / Reviewed.

### 4.9 `/accuracy`: proof page (MUST)
```
Planted duplicate records   7 / 8 caught    ✔
Planted look-alikes        12 / 12 caught   ✔
Wrong kind                  0
Unplanned flags             3  (listed below for human check)
Precision 0.86 · Recall 0.95 · run 00:12 ms on 300 patients
Misses: <each missed planted pair with its reason>
```
(The numbers above are an illustration. The page computes the real ones.)
- Runs `all_pairs()` on all patients and compares with `ground_truth`. **Show the real numbers, including misses.** Being honest scores better than a fake 100%.

### 4.10 `/audit`: audit log (SHOULD)
- Newest first: time, staff, action, patient, detail. Filter by patient. Read-only.

### 4.11 COULD: unknown emergency patient
- "Unknown patient" button on `/register` → `is_temporary = 1`, hospital ID `TMP-0001`, sex + approximate age.
- Later, `/register`'s search against real details offers "This temporary patient is X". That creates a `POSSIBLE_DUPLICATE` flag for the records officer, never a merge.

---

## 5. Data model: `schema.sql` (FROZEN; owner: Backend)

Dates are ISO text (`YYYY-MM-DD`, timestamps `YYYY-MM-DD HH:MM:SS`). The patient dicts used by the matcher use exactly these `patients` column names.

```sql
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
```

**Audit actions (fixed list):** `login, logout, view_patient, scan, search, confirm_ok, confirm_failed, give_dose, give_blocked, register_new, register_existing, flag_review`.

---

## 6. Matching engine: `matching.py` (owner: Matching lead)

**Pure functions, no database access** (callers pass lists of patient dicts), so it's easy to test and reuse.

```python
@dataclass
class Match:
    a_id: int            # lower patient id
    b_id: int
    kind: str            # "LOOKALIKE" | "POSSIBLE_DUPLICATE"
    score: float         # 0..1
    reasons: list[str]   # human-readable, shown on screen

def normalize_name(s: str) -> str
def name_similarity(a: dict, b: dict) -> float
def dob_relation(a: str | None, b: str | None) -> str   # 'same'|'day_month_swap'|'one_digit'|'same_year'|'different'|'unknown'
def phone_match(a: str | None, b: str | None) -> bool
def compare(a: dict, b: dict) -> Match | None
def search(patients: list[dict], name: str, dob: str | None = None,
           phone: str | None = None, limit: int = 10) -> list[tuple[dict, float, list[str]]]
def lookalikes_for(patient: dict, patients: list[dict]) -> list[Match]
def all_pairs(patients: list[dict]) -> list[Match]      # 300 patients ≈ 45k pairs: fine, no blocking needed
```

### Rules (starting values; tune using `/accuracy`, then note the final thresholds in the README)
1. **`normalize_name`**:
   - lowercase, strip accents and punctuation, collapse spaces
   - drop the prefix "baby of"
   - apply the spelling-variant map: `mohammed|muhammad|mohamad|muhamed|mohammad → mohamed`, `ahmad → ahmed`, `husein|hussain → hussein`, `fatma → fatuma`, `aysha|aisha|ayesha → aisha`, `abdulahi → abdullahi`, `yusuf|yussuf → yusuf`, `bryan → brian`. Extend the map as needed.
2. **`name_similarity`** = the max of:
   - `rapidfuzz.fuzz.token_sort_ratio` of the normalised full names / 100 (this handles swapped name order)
   - the same ratio on the **first two given names only** (staff call patients by two names)
   - the same ratio on **first + last name, ignoring the middle name** (catches a missing middle name or an initial: "Rajinder Bhamra", "Esther M. Musyoka")
   - **0.92** if the Metaphone codes (`jellyfish.metaphone`) of all tokens match as sets (sound-alikes)
3. **`dob_relation`**: `day_month_swap` = day and month swapped with the same year; `one_digit` = `YYYYMMDD` strings differ in exactly one digit.
4. **`phone_match`**: the last 9 digits are equal (handles `07…` vs `+2547…`).
5. **`compare` order:**
   1. **Twins:** same normalised last name, same DOB, first-name ratio < 0.7 → `LOOKALIKE`, reason "same surname and DOB (twins?)".
   2. **Mother/baby:** exactly one of the two names started with "baby of" and the names match (≥ 0.85) → `LOOKALIKE`, reason "mother/baby". This must come before the duplicate rule, because babies often share the mother's phone.
   3. **Common surname rule:** if the only strong match is a common surname (`singh, kaur, mohamed, ahmed, ali, hassan, otieno, ochieng, kamau, wanjiku, mwangi, odhiambo, kiprop, cheruiyot`), require given-name similarity ≥ 0.85, otherwise return `None`.
   4. `name_similarity ≥ 0.85` **and** (`dob_relation ∈ {same, day_month_swap, one_digit}` **or** `phone_match`) → `POSSIBLE_DUPLICATE`.
   5. `name_similarity ≥ 0.80` → `LOOKALIKE`.
   6. Otherwise `None`.
6. **Reasons are plain English** ("spelling variant Mohammed/Mohamed", "DOB day and month swapped", "same phone"), because they're shown to nurses.
7. **`search`** scores every patient using `name_similarity` against a pseudo-patient built from the query, plus a bonus for a DOB/phone match. It returns the top `limit` with score ≥ 0.6.

### Tests: `tests/test_matching.py` (MUST)
- Mohammed Ahmed Hassan vs Mohamed Ahmed Ali (different DOB) → `LOOKALIKE`.
- Mohamed Abdi Osman vs Mohammed Abdi Osman (same DOB) → `POSSIBLE_DUPLICATE`.
- Twins (Wanjiru/Wambui Kamau, same DOB) → `LOOKALIKE`, **not** a duplicate.
- Faith Achieng Odhiambo vs Baby of Faith Achieng Odhiambo with the **same phone** → `LOOKALIKE` (mother/baby), **not** a duplicate.
- Gurpreet Singh vs Harpreet Singh (different DOB) → `None` (common-surname rule).
- DOB `1990-04-07` vs `1990-07-04` → `day_month_swap`.
- **Accuracy floor:** on the seeded data, duplicate recall ≥ 0.85 and look-alike recall ≥ 0.9 (keeps us from breaking it at 3 AM).

---

## 7. Fictional data: `seed.py` (owner: Matching lead)

- `random.seed(42)`, so every run produces the same data. `python seed.py` **drops and recreates** `oravi.db`.
- **Re-run it right before the demo:** `next_due` times are relative to *now*, so "Due now" is real.
- **300 patients:** a Kenyan mix (Kikuyu, Luo, Luhya, Kalenjin, Kamba, coastal Swahili, Somali, **Sikh/Punjabi**, Gujarati), ages 0–90.
  - Clean (non-trap) patients must have a unique normalised first + last name, so we don't create accidental look-alikes.
- **~70 admitted** across 4 wards (W1 Medical, W2 Surgical, W3 Maternity, W4 Paediatrics; beds 1–20).
- Each patient gets 0–2 allergies, 1–3 diagnoses, 1–4 med orders (some due within ±30 min of seed time; insulin, heparin and KCl are marked `high_alert = 1`), and 0–2 tests in mixed statuses (some overdue).
- **Staff:** Nurse Wairimu (nurse, PIN 1111), Nurse Odhiambo (nurse, 2222), Records Officer Patel (records, 3333), Dr Mutua (doctor, 4444).
- After seeding, run `all_pairs()` and insert the results into `flags`, so the queue has items on first launch.

### The hero pair (exact)
| | Mohammed Ahmed HASSAN | Mohamed Ahmed ALI |
|---|---|---|
| ID | GNR-000107 | GNR-000112 |
| Sex / DOB | M · 1972-03-14 (54) | M · 1965-11-02 (61) |
| Ward / bed | W1 · Bed 7 | W1 · Bed 12 |
| Diagnoses | Community-acquired pneumonia · Hypertension | Type 2 diabetes · Diabetic foot ulcer |
| Allergy | Sulfonamides (rash) | none |
| Meds | Ceftriaxone 1 g IV 24-hourly (due now) · Amlodipine 5 mg PO daily | **Soluble insulin 10 units SC (due now, high alert)** · Metformin 500 mg PO |
| Tests | FBC: in lab, 50 min (expected 45), overdue | HbA1c: ready |

### Planted look-alikes: 12 pairs, different people (`lookalike_group` L1–L12)
1. Hero pair above (same ward) · 2. Harpreet Kaur ×2 (different DOB, W2/W3) · 3. **Twins** Wanjiru Kamau / Wambui Kamau (same DOB 2019-06-02, W4) · 4. **Mother/baby** Faith Achieng Odhiambo / Baby of Faith Achieng Odhiambo (born 2 days before seed, W3) · 5. Brian Kiprono Kiprop / Bryan Kiprono Kiprop · 6. Fatuma Hassan Abdi / Fatma Hasan Abdi · 7. John Mwangi Kamau / John Mwangi Kariuki · 8. Aisha Mohamed / Aysha Mohammed · 9. Gurpreet Singh Sandhu / Gurpreet Singh Sohal · 10. Mercy Wanjiku / Mercy Wanjiru · 11. Peter Otieno Ouma / Peter Otieno Owuor · 12. Grace Akinyi / Grace Akini.
All pairs have **different DOBs and phones**, except the twins, who share a DOB.

### Planted duplicates: 8 people with two records (same `person_key` D1–D8)
1. Wanjiku Njeri Mwangi / Wanjku Njeri Mwangi (typo, same DOB) · 2. Ochieng Daniel Omondi / Daniel Ochieng Omondi (name order swapped) · 3. Halima Yusuf Noor, DOB 1990-04-07 / 1990-07-04 (day-month swap, same phone) · 4. Rajinder Kaur Bhamra / Rajinder Bhamra (missing middle name) · 5. Hussein Ali Farah / Husein Ali Farah (spelling) · 6. Kevin Kipchoge Rotich, DOB 1988-05-12 / 1988-05-13 (one digit, new phone) · 7. Esther Mueni Musyoka / Esther M. Musyoka (middle initial only; if it's missed, show it honestly) · 8. Mohamed Abdi Osman / Mohammed Abdi Osman (same DOB: proves the engine tells *same person* apart from *look-alike*).

---

## 8. Repo, run commands, rules for AI assistants

```
oravi/
  app.py              # Flask app + all routes            (Backend)
  db.py               # get_db(), query helpers, audit()  (Backend)
  schema.sql          # section 5, frozen                 (Backend)
  matching.py         # section 6                         (Matching)
  seed.py             # section 7                         (Matching)
  templates/          # base, login, wards, ward, scan, search, patient,
                      # wristband, register, flags, accuracy, audit (Frontend)
  static/style.css  static/app.js                         (Frontend)
  tests/test_matching.py  tests/test_flow.py              (Matching / Backend)
  docs/BRIEF.md       # this file
  AGENTS.md           # rules for Codex (copy as CLAUDE.md for Claude Code)
  README.md  LICENSE (MIT)  requirements.txt  .gitignore (oravi.db, .venv)
```

**requirements.txt:** `flask`, `rapidfuzz`, `jellyfish`, `qrcode`, `waitress`, `pytest`

**Run:**
```bash
python -m venv .venv && .venv\Scripts\activate   # Windows (mac/linux: source .venv/bin/activate)
pip install -r requirements.txt
python seed.py                                    # creates oravi.db with fictional data
python app.py                                     # http://localhost:5000
# Hospital network / tablets:
set ORAVI_BASE_URL=http://<this-pc-ip>:5000
waitress-serve --listen=0.0.0.0:5000 app:app
```

**`AGENTS.md` (paste as is):**
```
- Read docs/BRIEF.md first. Do not add features outside its MUST/SHOULD/COULD list.
- Fictional data only. Never add real patient data.
- Never merge or delete patient records. Duplicates are flagged for human review only.
- No network calls at runtime: no CDNs, external fonts, analytics or cloud APIs.
- schema.sql and the matching.py function signatures are frozen; ask the owner before changing them.
- Every state-changing action writes an audit row via db.audit().
- Only edit the files your role owns (see BRIEF section 9). Keep commits small; pull before push.
- Shortcuts must carry a comment: "# shortcut: <limit>, <when to upgrade>".
```

**Git:** one public GitHub repo (open source, donated to the hospital). Everyone works on `main` with small commits, but **only in the files they own**. Run `git pull --rebase` before every push.

---

## 9. Roles (who owns what)

| Role | Owns | Delivers by 02:45 | Then |
|---|---|---|---|
| **A · Matching & data** | `matching.py`, `seed.py`, `tests/test_matching.py`, accuracy logic | Seeded DB with all traps, matcher passing tests, accuracy numbers | Tune thresholds; registration-check search; README "How matching works" section |
| **B · Backend** | `app.py`, `db.py`, `schema.sql`, `tests/test_flow.py` | Skeleton routes (with empty templates for C) by 01:05; login, ward, scan/QR, card, confirm, dose gate, search, audit writes | Flags queue, register, audit page, wristband route (QR SVG) |
| **C · Frontend / tablet UX** | `templates/*`, `static/*` | Base layout + login, ward, card (banner, locked Give, confirm panel), search | Wristband print CSS, flags and accuracy pages, polish on a real tablet, Kiswahili labels (COULD) |
| **D · Pitch & clinical** | `README.md`, video, slides | Hospital questions answered (below) by 01:15; demo script; before/after stopwatch plan | Run stopwatch tests, record the video at 03:45, roadmap slide, judge Q&A |
| **E · QA, integration, timekeeper** | `docs/` checklists | Runs the demo path (section 3) every 30 min from 02:15; logs bugs to owners | Fresh-clone test of the README; tests QR opening on a phone/tablet; calls the freeze |

- **4 people:** D also does E.
- **3 people:** Person 1 = A · Person 2 = B + C · Person 3 = D + E.

**Interfaces that let us work in parallel:** `schema.sql` (section 5) + the `matching.py` signatures (section 6) + the route list (section 4). B commits the skeleton with every route returning its template. Templates receive a `patient` dict (the patients columns + `age`, `ward`, `bed`), `alerts` (list of `Match` + other-patient summary), `meds`, `tests`, `allergies`, `diagnoses`, `confirmed` (bool) and `scanned_recently` (bool).

---

## 10. Timeline (starts now, 00:35)

| Time | Everyone | Checkpoint |
|---|---|---|
| **00:35–00:45** | Check-in 2 (script below) · everyone reads this brief | |
| **00:45–01:05** | B: repo, skeleton, schema, requirements, AGENTS.md · A: matcher signatures + seed skeleton · C: base layout + CSS · D: questions to the hospital | Repo exists, everyone has pulled it |
| **01:05–02:15** | Build MUST in parallel | |
| **02:15** | **Integration #1:** demo path 1–6 works end to end, even if ugly | E runs it |
| **02:15–02:45** | Fix bugs · accuracy page shows real numbers | **MUST done** |
| **02:45–03:45** | SHOULD tier | |
| **03:45** | **Code feature freeze:** bug fixes only from here | |
| **03:45–04:30** | D records the video · E does the fresh-clone README test · A/B/C fix bugs | Video recorded |
| **04:30–04:45** | Final push, tag `v1.0` | **04:45 freeze** |
| **05:00** | Hand in: repo link + 2-min video | |
| **05:45** | Re-run `seed.py`, app running, logged out, wristbands printed or on screen | |
| **06:00 / 06:15** | Staff test / finals | |

**Check-in 2 script (1 minute):** "We're Oravi, problem 1. The nurse scans the wristband QR code and gets a one-card summary with a similar-name alert. The patient states their name and date of birth, and only then can a dose be given. Duplicate records are flagged for records staff, never merged. It runs on the hospital network with no internet, and we'll prove accuracy on 300 fictional patients with planted look-alikes. Status: design locked, building now."

---

## 11. Done means…

### Definition of done (05:00)
- [ ] A fresh clone → README steps → app runs (tested by someone who didn't write it)
- [ ] Demo path (section 3) works **3 times in a row**
- [ ] `pytest` passes
- [ ] Accuracy page shows real numbers, including misses
- [ ] No external URLs in templates or static files (search for `http` to check)
- [ ] MIT `LICENSE`, `AGENTS.md`, README with thresholds and a "how matching works" paragraph
- [ ] Video ≤ 2:00, repo link submitted

### Before/after stopwatch (Task improvement, 30 pts)
- **Before:** a teammate playing the nurse finds a named patient on a long printed or crowded record page and does the verbal 3-identifier check. Time it 3 times.
- **After:** scan → confirm in Oravi, also 3 times.
- Report the **median** in the video and README. Use real numbers only.

### Questions for the hospital (D asks by 01:15; build doesn't wait on answers)
1. What's printed on wristbands today? Do you have a wristband printer?
2. Which tablets and phones do the nurses use? Does the camera app open QR links?
3. Which records system (HMIS) do you run, and can it export patients as CSV?
4. How are newborns banded and named before they get a name?
5. Who cleans up duplicate records today, and how?

### Judge Q&A prep
- **Why not biometrics?** You already run vein scanning. Oravi works for newborns, emergencies and anyone without documents, with no new hardware, and it complements vein scanning.
- **What if the wristband is lost or damaged?** Smart search by name, DOB or phone, then reprint the band.
- **Why never merge?** It's the hospital's rule, and the national procedure itself warns that syncing overwrites local data. A wrong merge mixes two people's medical histories. Humans decide.
- **How does it connect to the HMIS?** For a pilot, a read-only nightly CSV import. The SHA number is stored for national matching later (FHIR).
- **Data protection?** Local-only, staff login, every action audited, no data leaves the network. That matches the Data Protection Act 2019's treatment of health data as sensitive.
- **Cost and upkeep?** Open source, one existing PC, KES 0 a month. A handheld scanner is optional.

### Sources (for slides and README)
- WHO Patient Safety Solution 2 (patient identification), via a mirrored copy: https://mri.alexu.edu.eg/images/patiden.pdf
- Joint Commission NPSG.01.01.01 (two identifiers): https://jointcommission.org/standards/standard-faqs/home-care/national-patient-safety-goals-npsg/000001545
- Pennsylvania Patient Safety Advisory (sticker failure): https://patientsafety.pa.gov/ADVISORIES/Pages/200406_08.aspx
- Poon et al., NEJM 2010 (bedside barcode scanning): https://pubmed.ncbi.nlm.nih.gov/20445181/
- Kenya HIE client validation SOP (SHA lookup needs internet + OTP): https://kenyahmis.org/wp-content/uploads/2025/07/Validation-of-client-Info-HIE.pdf
