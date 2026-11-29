# Oravi care loop: one patient, one identity, no lost care

**Oravi remembers what still needs to happen.** Every clinical action creates an expected outcome with an owner and a due time. A reconciler looks for the things that were supposed to happen and did not, and keeps each one visible until a person resolves it. A dynamic patient passport, opened from an opaque wristband QR code, shows each role only what it needs at the current care stage.

> Built for the Claude Impact Lab: Health overnight hackathon, Nairobi, by Chrisben Evans Leo and the Oravi team.
>
> **Decision-support and coordination demo. Not a medical device. It does not make a diagnosis. All data is synthetic.**

---

## Judge quick check

Five minutes, one laptop, no internet. Start the app (see [Quick start](#quick-start)), then open `http://localhost:5000`.

1. **Sign in as the nurse.** Choose `Nurse Wairimu (nurse)`, PIN `1111`. You land on the Care loop page.
2. **Scan the Mohammed Ahmed HASSAN wristband.** Open `Scan wristband` and type `GNR-000107` (or paste `http://localhost:5000/p/GNR-000107`). A handheld scanner types the hospital ID or the URL and presses Enter.
   *Look for:* a red **Look-alike warning** naming Mohamed Ahmed ALI (`GNR-000112`, Ward W1 bed 12). The two records stay separate. The medication round shows **Ceftriaxone 1 g IV, due, not recorded**.
3. **Run the Care Loop check.** Open `Care loop` and press **Run Care Loop check**.
   *Look for:* seven rule tiles, each with a count of at least 1: medication not recorded, result overdue, result not reviewed, discharged without a follow-up, missed appointment, worsening symptoms, possible duplicate identity.
4. **Resolve one gap.** Press **Open gap** on the Ceftriaxone row, choose *Resolve with outcome*, type a note, tick the confirmation box and press **Resolve**.
   *Look for:* "Saved and written to the audit log". Open `Audit log` and see `gap_resolve` with your note. Recording the dose instead writes the brief action `give_dose` and the reconciler closes the gap (`gap_auto_closed`).
5. **Watch the passport change stage.** Sign out. Sign in as `Jane Wambui Njeri (demo patient)`, PIN `7777`. You see *Your hospital stay*. Sign out, sign in as `Dr Mutua`, PIN `4444`, open Jane (`GNR-002810` or `/p/GNR-002810`), write a discharge care plan, tick and press **Discharge patient**. Sign in as the patient again.
   *Look for:* the stage strip now highlights **At home after discharge**, with a plain-language care plan and a **How are you feeling today?** check-in. Answer *Worse*, then sign in as the doctor: a new high-severity gap *Patient reports feeling worse* appears.

Want to see time pass? **Advance clock 4 hours** moves the demo clock and the reconciler opens new gaps (for example, Jane discharged without a follow-up).

![Care loop dashboard](docs/screenshots/care-loop.png)
![Passport, nurse view, look-alike warning](docs/screenshots/passport-nurse-mary.png)

---

## The problem

Hospital systems are good at storing what happened. They are passive about what did not happen: a dose that was never recorded, a result nobody opened, a discharged patient with no follow-up, an appointment that was missed, a patient at home who is getting worse, or two records that may be the same person. Each of these is a lost obligation, and no one owns it until someone notices.

Oravi does not replace the EHR. It is a coordination layer that turns each expected outcome into a tracked item with an owner and a traceable resolution.

## Demo story

Two patients with similar names, Mohammed Ahmed HASSAN (`GNR-000107`) and Mohamed Ahmed ALI (`GNR-000112`), are both on Ward 1. They get distinct passports and are never merged. The nurse scans the HASSAN wristband, sees a look-alike warning, and sees that Ceftriaxone was not recorded. The laboratory has not returned his full blood count. ALI has an abnormal HbA1c that the doctor has not reviewed, and a due insulin dose that is also unrecorded. Joseph Kariuki Njoroge went home yesterday with no follow-up. Lydia Atieno Were missed her clinic review, so Oravi drafts (and does not send) an outreach message. Samuel Mutua Kyalo checked in from home feeling worse. Eight planted duplicate pairs (including Mohamed Abdi Osman / Mohammed Abdi Osman) are flagged for records staff and are never merged. The Care Loop dashboard shows all of this on one screen, ranked by severity and age.

## Features

**Care Loop Engine (all seven rules)**

| Expected action | Oravi detects | Response | Owner | Demo timing rule |
|---|---|---|---|---|
| Medication prescribed | Administration not recorded | Notify assigned nurse | nurse (assigned) | 60 minutes after scheduled time |
| Test ordered | Result overdue | Notify responsible department | lab | after expected time; high after 4 hours |
| Result available | Doctor has not reviewed it | Request acknowledgment | doctor (ordering) | 30 minutes if abnormal, 2 hours if normal |
| Patient discharged | Follow-up not arranged | Flag care coordination gap | coordinator | 4 hours after discharge |
| Follow-up scheduled | Patient missed appointment | Initiate outreach (draft only, never sent) | coordinator | 2 hours after appointment |
| Patient reports worsening symptoms | New concern requires attention | Escalate to care team | doctor | immediately |
| Two records may belong to one patient | Possible identity duplication | Request identity reconciliation (never merge) | records | score of 70 or more |

The timing values are demo placeholders in `care_loop.py` and need clinical sign-off before any real use.

- **Expectations, then gaps.** `expectations` holds every expected outcome (open, met, cancelled). A `care_gap` is an expectation that was breached.
- **Self-closing.** When the record shows the expectation was met (dose recorded, result reviewed, follow-up booked), the reconciler closes the gap with outcome `completed`.
- **Staff actions, each confirmed and audited:** acknowledge, resolve (completed or cancelled, note required), reschedule (gap reopens if the new time passes), escalate (moves to the doctor, severity high).
- **Care journey radar:** gaps by owner, status, severity and age.
- **Reconciler runs** on every dashboard and passport load, from the **Run Care Loop check** button, and from the command line with `python reconcile.py`.

**Dynamic patient passport**

The QR code holds `ORAVI:<opaque token>` and nothing else. The view is chosen by `passport.sections(role, stage)`:

| Role | Admitted | At home after discharge | Returned |
|---|---|---|---|
| nurse | alerts, medication round, my tasks | alerts, at-home notice, follow-ups | alerts, previous journey, medication, tasks |
| doctor | alerts, clinical summary, unreviewed results, medication, test orders, gaps | alerts, summary, unreviewed results, follow-ups, check-ins, gaps | adds previous journey |
| lab | specimen identifiers, test orders | same | same |
| records | identity, identity flags | same | same |
| coordinator | alerts, gaps | follow-ups, check-ins, gaps | previous journey, follow-ups, gaps |
| patient | your stay (plain language) | care plan, follow-ups, results notice, check-in | your stay, earlier visits |

A patient can open only their own passport. Look-alike names trigger a warning at scan time.

## Architecture

```mermaid
flowchart LR
  subgraph Ward[Closed hospital network]
    T[Tablet or ward PC browser] -->|scan /p/hospital_id| A[app.py<br/>Flask routes]
  end
  A -->|role and stage| P[passport.py<br/>sections role x stage]
  A -->|on load and button| R[care_loop.py<br/>derive + apply]
  CLI[reconcile.py] --> R
  R -->|identity rule| M[matching.py<br/>brief section 6, flag never merge]
  R --> DB[(oravi.db)]
  A --> DB
  FROZEN[schema.sql<br/>frozen brief section 5] --> DB
  ADD[schema_care_loop.sql<br/>additive Care Loop tables] --> DB
  A --> AU[audit table<br/>db.audit]
  S[seed.py<br/>hero pair, traps, demo clock] --> DB
  A --> TPL[templates/*.html<br/>static/style.css]
```

| File | Job |
|---|---|
| `app.py` | Flask app factory, routes, role checks, audit on every view and action |
| `care_loop.py` | The seven rules. `derive()` is pure (snapshot and `now` in, expectations and gaps out). `apply()` writes and auto-closes, and upserts frozen `flags`. `act()` handles staff actions |
| `passport.py` | Role and stage matrix for the dynamic passport, `can_view()` |
| `matching.py` | Brief section 6 matcher (`compare`, `lookalikes_for`, `all_pairs`, `search`). Flags only, never merges |
| `db.py` | SQLite connection, demo clock (`ORAVI_NOW` or settings table), `audit()` into the frozen `audit` table, care-stage helper derived from `admissions` |
| `schema.sql` | Frozen copy of brief section 5. Do not alter |
| `schema_care_loop.sql` | Additive tables only (see [Merging into oravi-app](#merging-into-oravi-app)) |
| `seed.py` | Hero pair, 12 look-alike pairs, 8 duplicate pairs, plus Care Loop patients that trigger every rule. Demo clock 2026-11-29 08:30:00 |
| `reconcile.py` | Command-line reconciler |

### Routes

| Route | Who | Purpose |
|---|---|---|
| `GET/POST /login`, `POST /logout` | all | demo sign-in |
| `GET/POST /scan` | staff | wristband or hospital ID to passport |
| `GET /p/<hospital_id>` | staff, own patient | dynamic passport (also accepts an opaque token). Writes audit `scan` and `view_patient` |
| `GET /patient/<hospital_id>` | staff, own patient | same passport, so oravi-app card links work in this demo |
| `GET /qr/<hospital_id>.svg` | signed in | offline QR (python `qrcode`, SVG). Encodes `{ORAVI_BASE_URL}/p/<hospital_id>` |
| `GET /care-loop`, `POST /care-loop/run` | staff | radar dashboard and reconciler |
| `GET/POST /gaps/<id>` | staff (owner, doctor, coordinator act) | gap detail, outreach draft, actions, trail |
| `POST /meds/<id>/administer` | nurse | record a dose (writes frozen `confirmations` + `med_given`, audit `give_dose`) |
| `POST /results/<id>/review` | doctor | acknowledge a result |
| `POST /patient/<id>/stage` | doctor | discharge or record return |
| `POST /patient/<id>/followup` | coordinator, doctor | schedule follow-up |
| `POST /checkin` | patient | recovery check-in |
| `GET /patients`, `GET /audit` | staff | patient list, audit log |
| `POST /clock/advance` | staff | move the demo clock forward |

## Quick start

Python 3.10 or newer. No internet is needed after installing the packages in `requirements.txt` (`flask`, `qrcode`, `rapidfuzz`, `jellyfish`, `waitress`, `pytest`) (copy a wheel folder on a USB stick if the PC is offline: `pip download -r requirements.txt -d wheels`, then `pip install --no-index --find-links wheels -r requirements.txt`).

**Windows (PowerShell)**

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python seed.py
python app.py
```

**Linux or macOS**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python seed.py
python app.py
```

Open `http://localhost:5000`. Run `python reconcile.py` at any time to print the open gaps by rule. Run `python seed.py` again to reset the demo.

### Run on the ward LAN (tablets)

`app.py` binds to `0.0.0.0:5000`. Find the PC address (`ipconfig` on Windows, `ip addr` on Linux) and open `http://<pc-address>:5000` on the tablet. Allow port 5000 through the local firewall on the closed network only. Set `ORAVI_SECRET` to a long random value before anyone else connects. `ORAVI_PORT`, `ORAVI_HOST`, `ORAVI_DB` and `ORAVI_NOW` (format `YYYY-MM-DD HH:MM`) are optional.

### Vercel demo

A hosted demo can run on Vercel from `app.py` and `vercel_boot.py` (no extra config file is needed). On a cold start the app creates and seeds the database at `/tmp/oravi.db` (set `ORAVI_DB` to change the path). Each serverless instance has its own copy, so the demo resets whenever an instance recycles, and actions taken on one instance may not appear on another. The hosted demo uses synthetic data only and must never hold real patient information. Set `ORAVI_SECRET` to a random value in the Vercel project settings.

## Roles and demo logins

Every account is fictional. Frozen staff (brief section 7) use the brief PINs. Lab, coordinator and patient accounts live in the additive `care_loop_staff` table, because `staff.role` only allows `nurse`, `records` and `doctor`.

| Account | Role | PIN | Try this |
|---|---|---|---|
| Nurse Wairimu | nurse | 1111 | scan `GNR-000107`, record Ceftriaxone |
| Nurse Odhiambo | nurse | 2222 | second nurse on the ward |
| Records Officer Patel | records | 3333 | reconcile planted duplicate flags |
| Dr Mutua | doctor | 4444 | acknowledge HbA1c, discharge Jane, handle the worsening check-in |
| Lab Wafula | lab | 5555 | see only test orders and specimen identifiers |
| Coordinator Chebet | coordinator | 6666 | book follow-ups, read the outreach draft |
| Jane Wambui Njeri | patient | 7777 | own passport only (`GNR-002810`), check in after discharge |

Wristband codes for the seeded patients are listed on the `Patients` page. The hero wristband is `GNR-000107` (URL `/p/GNR-000107`).

## Data and privacy

- **Synthetic data only.** Names, dates, phone numbers (`0700 000 xxx`) and results are invented. Do not enter real patient data into this demo.
- **The QR code carries no medical data.** The team default QR encodes only `{ORAVI_BASE_URL}/p/<hospital_id>`. Information is fetched only after a signed-in user with the right role asks for it. An opaque token is also stored in `passport_tokens` and is accepted at scan time, as a privacy improvement for later (a hospital ID in a URL can be guessed or reused if a wristband is discarded).
- **Role-based access** on every route; a patient can see only their own passport. Denied attempts are audited.
- **Audit everything.** Every sign-in, scan, passport view (with the sections shown), gap view, action and reconciler change is written to the frozen `audit` table.
- **Never merge.** Possible duplicates are flagged for records staff. Oravi does not change or join identities.
- **No messages are sent.** Missed-appointment outreach is a draft that contains no medical details.
- **No cloud calls.** The app makes no network requests. No Claude API or other AI call is included in this build; if one is added later it must be optional, off by default, behind an environment flag, and must never receive real patient data.
- **Kenya Data Protection Act, 2019.** A real deployment would process health data, which the Act treats as sensitive personal data. Before any pilot, the team would need a lawful basis and consent approach, a data protection impact assessment, data minimisation, retention rules, and registration with the Office of the Data Protection Commissioner as required. This demo does not claim compliance.

## Tests

```bash
pip install pytest
python -m pytest -q
```

64 tests cover each of the seven rules (opening, ownership, severity, auto-close), the purity of `derive()`, staff actions (confirmation, required notes, role limits, reschedule and reopen, escalation), every role and stage of the passport, the brief matching cases (hero look-alikes, planted duplicates, twins, mother and baby, common-surname rule, day-month swap), the accuracy floor on the seeded traps (duplicate recall 1.00, look-alike recall 1.00 in this seed), and the routes end to end with the Flask test client (look-alike warning on `/p/GNR-000107`, audit names `scan` / `view_patient` / `give_dose`, patient isolation, discharge changing the passport, a worsening check-in opening a gap).

## Limitations and next steps

Honest list. Nothing here has clinical validation.

- TODO: timing thresholds in `care_loop.py` are placeholders and need clinical sign-off per ward.
- TODO: demo PIN sign-in only. A pilot needs real accounts, hashed credentials, session timeouts and HTTPS on the LAN.
- TODO: this demo seeds 44 synthetic patients (all planted traps plus Care Loop extras), not the brief's 300-patient mix. Re-run or extend `seed.py` when merging if the accuracy page needs the larger set.
- TODO: `/p/<hospital_id>` shows the passport directly in this demo. In oravi-app it should keep storing `session["scanned"]` and redirect to the one-card summary; attach the passport as a linked view (see merging notes below).
- TODO: recording a dose in this demo writes a confirmation row automatically so the frozen `med_given.confirmation_id` FK is satisfied. Use the identity-confirm and dose-gate flow in oravi-app before going live.
- TODO: medication dual verification (scan patient, then scan medication) and the clinical language engine (CBC and FBC mapping) are out of scope here.
- TODO: patient check-ins are web only. SMS or USSD needs a gateway and consent flow; outreach stays a draft.
- TODO: notifications are dashboard items. There is no paging or push.
- TODO: rescheduled gaps reopen only when the reconciler runs.
- Not built on purpose: journey replay, intelligent handover, offline sync, cross-hospital passport, contradiction detection beyond the duplicate rule.


## Merging into oravi-app

This repo is meant to be copied into the team oravi-app, not to replace the ward list, search, registration, flags queue, accuracy page, wristband print-out or dose gate.

**Do not copy `schema.sql` over a frozen file that already matches brief section 5.** If oravi-app already has that file, leave it alone. Copy `schema_care_loop.sql` and run it on the existing database (every statement is `CREATE TABLE IF NOT EXISTS`).

**New tables to add** (`schema_care_loop.sql`): `settings`, `passport_tokens`, `care_loop_staff`, `discharge_plans`, `test_results`, `test_reviews`, `followups`, `checkins`, `expectations`, `care_gaps`, `outreach_tasks`.

**Frozen tables used as-is, not altered:** `staff`, `patients`, `admissions`, `allergies`, `diagnoses`, `med_orders`, `confirmations`, `med_given`, `tests`, `flags`, `audit`, `ground_truth`.

**Files to copy:** `care_loop.py`, `passport.py`, `reconcile.py`, `schema_care_loop.sql`, `templates/care_loop.html`, `templates/gap.html`, `templates/passport.html` (or fold those sections into the existing card), and the Care Loop tests under `tests/`. Merge `matching.py` only if oravi-app does not already implement brief section 6; the signatures here follow the brief. Merge `db.py` helpers (`audit`, demo clock, `care_stage`) carefully. Extend `app.py` with the Care Loop routes rather than replacing login, ward, scan, search or the dose gate.

**Routes to add (or hook):**

| Route | Notes when merging |
|---|---|
| `GET /care-loop`, `POST /care-loop/run` | New |
| `GET/POST /gaps/<id>` | New |
| `GET /p/<hospital_id>` | Already in oravi-app as scan-then-redirect. Keep that behaviour. After the redirect, link to the passport or render Care Loop sections on the card |
| `GET /patient/<hospital_id>` | Already the one-card summary. Do not replace it with this demo's alias |
| `GET /qr/<hospital_id>.svg` | Already in the wristband route; keep encoding `{ORAVI_BASE_URL}/p/<hospital_id>` |
| `POST /meds/<id>/administer` | Prefer the existing `POST /patient/<hid>/give/<order_id>` dose gate |
| `POST /results/<id>/review`, `POST /patient/<id>/stage`, `POST /patient/<id>/followup`, `POST /checkin` | New, additive |
| `POST /clock/advance` | Demo only |

**Passport token trade-off.** The team decision is that the wristband QR and `/p/<hospital_id>` use the hospital ID, so a camera app can open the card with no extra software. That identifier is stable and guessable. `passport_tokens` is an optional opaque identifier (the QR would then encode a random token, not the hospital ID). Use it later if discarded wristbands or printed IDs become a concern. This demo accepts both.

**Care stage** is derived from `admissions` (open stay = admitted; all stays closed = discharged; a previous closed stay plus an open stay = returned). No column is added to `patients`.

**Audit.** Reuse the brief action names where they exist: `login`, `logout`, `scan`, `view_patient`, `give_dose`, `flag_review`. Care Loop-only actions (`gap_opened`, `gap_resolve`, `reconciler_run`, `checkin_submitted`, and others) are extra values in the same `audit.action` text column, which has no CHECK constraint.

## Licence

MIT, see `LICENSE`. Built at the Claude Impact Lab: Health hackathon, Nairobi.
