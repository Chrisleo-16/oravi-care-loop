# Oravi care loop: one patient, one identity, no lost care

**Oravi remembers what still needs to happen.** Every clinical action creates an expected outcome with an owner and a due time. A reconciler looks for the things that were supposed to happen and did not, and keeps each one visible until a person resolves it. A dynamic patient passport, opened from an opaque wristband QR code, shows each role only what it needs at the current care stage.

> Built for the Claude Impact Lab: Health overnight hackathon, Nairobi, by Chrisben Evans Leo and the Oravi team.
>
> **Decision-support and coordination demo. Not a medical device. It does not make a diagnosis. All data is synthetic.**

---

## Judge quick check

Five minutes, one laptop, no internet. Start the app (see [Quick start](#quick-start)), then open `http://localhost:5000`. Every demo PIN is `1234`.

1. **Sign in as the nurse.** Choose `Nurse Akinyi (demo) (nurse)`, PIN `1234`. You land on the Care loop page.
2. **Scan the Mary Wanjiku wristband.** Open `Scan wristband` and paste `ORAVI:5ed9404b57c650b9223d` (a scanner types this for you on a ward).
   *Look for:* a red **Look-alike warning** naming the other Mary Wanjiku (`ORV-00302`, born 1991-07-30). The two records stay separate. The medication round shows **Paracetamol 1 g oral, due, not recorded**.
3. **Run the Care Loop check.** Open `Care loop` and press **Run Care Loop check**.
   *Look for:* seven rule tiles, each with a count of at least 1: medication not recorded, result overdue, result not reviewed, discharged without a follow-up, missed appointment, worsening symptoms, possible duplicate identity.
4. **Resolve one gap.** Press **Open gap** on the Paracetamol row, choose *Resolve with outcome*, type a note, tick the confirmation box and press **Resolve**.
   *Look for:* "Saved and written to the audit log". Open `Audit log` and see `gap_resolve` with your note at the top.
   *Alternative:* go back to the passport and press **Record given**. The reconciler closes the gap by itself (`gap_auto_closed`).
5. **Watch the passport change stage.** Sign out. Sign in as `Jane Mwangi (demo patient)`. You see *Your hospital stay*. Sign out, sign in as `Dr Omondi`, open Jane (`ORAVI:77b575b5e0cf66201934`), write a discharge care plan, tick and press **Discharge patient**. Sign in as the patient again.
   *Look for:* the stage strip now highlights **At home after discharge**, with a plain-language care plan and a **How are you feeling today?** check-in. Answer *Worse*, then sign in as the doctor: a new high-severity gap *Patient reports feeling worse* appears.

Want to see time pass? **Advance clock 4 hours** moves the demo clock and the reconciler opens new gaps (for example, Jane discharged without a follow-up).

![Care loop dashboard](docs/screenshots/care-loop.png)
![Passport, nurse view, look-alike warning](docs/screenshots/passport-nurse-mary.png)

---

## The problem

Hospital systems are good at storing what happened. They are passive about what did not happen: a dose that was never recorded, a result nobody opened, a discharged patient with no follow-up, an appointment that was missed, a patient at home who is getting worse, or two records that may be the same person. Each of these is a lost obligation, and no one owns it until someone notices.

Oravi does not replace the EHR. It is a coordination layer that turns each expected outcome into a tracked item with an owner and a traceable resolution.

## Demo story

Two patients called Mary Wanjiku are on the wards. They get distinct passports and are never merged. The nurse scans one wristband, sees a look-alike warning, and sees that a dose was not recorded. The doctor ordered a full blood count that the lab has not returned. Another result is flagged abnormal and has not been reviewed. John Kamau went home yesterday with no follow-up. Grace Achieng missed her clinic review, so Oravi drafts (and does not send) an outreach message. Samuel Mutua checked in from home feeling worse. Peter Otieno appears to be registered twice as "Otieno Peter". The Care Loop dashboard shows all of this on one screen, ranked by severity and age.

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
    T[Tablet or ward PC browser] -->|scan ORAVI:token| A[app.py<br/>Flask routes]
  end
  A -->|role and stage| P[passport.py<br/>sections role x stage]
  A -->|on load and button| R[care_loop.py<br/>derive + apply]
  CLI[reconcile.py] --> R
  R -->|identity rule| M[matching.py<br/>flag, never merge]
  R --> DB[(instance/oravi.db<br/>schema.sql)]
  A --> DB
  A --> AU[audit_log table<br/>db.audit]
  S[seed.py<br/>synthetic data + demo clock] --> DB
  A --> TPL[templates/*.html<br/>static/style.css]
```

| File | Job |
|---|---|
| `app.py` | Flask app factory, routes, role checks, audit on every view and action |
| `care_loop.py` | The seven rules. `derive()` is pure (snapshot and `now` in, expectations and gaps out). `apply()` writes and auto-closes. `act()` handles staff actions |
| `passport.py` | Role and stage matrix for the dynamic passport, `can_view()` |
| `matching.py` | Explainable duplicate scoring and look-alike detection |
| `db.py` | SQLite connection, demo clock (`ORAVI_NOW` or settings table), audit helper |
| `schema.sql` | Core tables plus new Care Loop tables: `expectations`, `care_gaps`, `followups`, `checkins`, `outreach_tasks`, `encounters`, `audit_log` |
| `seed.py` | Synthetic patients that trigger every rule, fixed demo clock 2026-11-29 08:30 |
| `reconcile.py` | Command-line reconciler |

### Routes

| Route | Who | Purpose |
|---|---|---|
| `GET/POST /login`, `POST /logout` | all | demo sign-in |
| `GET/POST /scan` | staff | wristband code to passport |
| `GET /p/<token>` | staff, own patient | dynamic passport |
| `GET /qr/<token>.svg` | signed in | offline QR (python `qrcode`, SVG) |
| `GET /care-loop`, `POST /care-loop/run` | staff | radar dashboard and reconciler |
| `GET/POST /gaps/<id>` | staff (owner, doctor, coordinator act) | gap detail, outreach draft, actions, trail |
| `POST /meds/<id>/administer` | nurse | record a dose |
| `POST /results/<id>/review` | doctor | acknowledge a result |
| `POST /patient/<id>/stage` | doctor | discharge or record return |
| `POST /patient/<id>/followup` | coordinator, doctor | schedule follow-up |
| `POST /checkin` | patient | recovery check-in |
| `GET /patients`, `GET /audit` | staff | patient list, audit log |
| `POST /clock/advance` | staff | move the demo clock forward |

## Quick start

Python 3.10 or newer. No internet is needed after installing the three packages in `requirements.txt` (copy a wheel folder on a USB stick if the PC is offline: `pip download -r requirements.txt -d wheels`, then `pip install --no-index --find-links wheels -r requirements.txt`).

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

## Roles and demo logins

All PINs are `1234`. Every account is fictional.

| Username | Role | Try this |
|---|---|---|
| `nurse.akinyi` | nurse | scan Mary Wanjiku, record a dose |
| `dr.omondi` | doctor | acknowledge a result, discharge Jane, handle the worsening check-in |
| `lab.wafula` | lab | see only test orders and specimen identifiers |
| `records.njeri` | records | reconcile the Peter Otieno pair |
| `coord.chebet` | coordinator | book follow-ups, read the outreach draft |
| `patient.jane` | patient | own passport only, check in after discharge |

Wristband codes for the seeded patients are listed on the `Patients` page.

## Data and privacy

- **Synthetic data only.** Names, dates, phone numbers (`0700 000 xxx`) and results are invented. Do not enter real patient data into this demo.
- **The QR code carries no medical data.** It holds an opaque token; information is fetched only after a signed-in user with the right role asks for it.
- **Role-based access** on every route; a patient can see only their own passport. Denied attempts are audited.
- **Audit everything.** Every sign-in, scan, passport view (with the sections shown), gap view, action and reconciler change is written to `audit_log`.
- **Never merge.** Possible duplicates are flagged for records staff. Oravi does not change or join identities.
- **No messages are sent.** Missed-appointment outreach is a draft that contains no medical details.
- **No cloud calls.** The app makes no network requests. No Claude API or other AI call is included in this build; if one is added later it must be optional, off by default, behind an environment flag, and must never receive real patient data.
- **Kenya Data Protection Act, 2019.** A real deployment would process health data, which the Act treats as sensitive personal data. Before any pilot, the team would need a lawful basis and consent approach, a data protection impact assessment, data minimisation, retention rules, and registration with the Office of the Data Protection Commissioner as required. This demo does not claim compliance.

## Tests

```bash
pip install pytest
python -m pytest -q
```

52 tests cover each of the seven rules (opening, ownership, severity, auto-close), the purity of `derive()`, staff actions (confirmation, required notes, role limits, reschedule and reopen, escalation), every role and stage of the passport, matching (the two Mary Wanjiku records are look-alikes and not duplicates; name order and phone format do not hide a duplicate), and the routes end to end with the Flask test client (look-alike warning, audit entries, patient isolation, discharge changing the passport, a worsening check-in opening a gap).

## Limitations and next steps

Honest list. Nothing here has clinical validation.

- TODO: timing thresholds in `care_loop.py` are placeholders and need clinical sign-off per ward.
- TODO: demo PIN sign-in only. A pilot needs real accounts, hashed credentials, session timeouts and HTTPS on the LAN.
- TODO: align table and column names with the frozen oravi-app schema and its `matching.py` before merging. This repo adds new tables and does not alter shared ones, but the overlap was not checked line by line.
- TODO: medication dual verification (scan patient, then scan medication) and the clinical language engine (CBC and FBC mapping) are out of scope here.
- TODO: patient check-ins are web only. SMS or USSD needs a gateway and consent flow; outreach stays a draft.
- TODO: notifications are dashboard items. There is no paging or push.
- TODO: rescheduled gaps reopen only when the reconciler runs.
- Not built on purpose: journey replay, intelligent handover, offline sync, cross-hospital passport, contradiction detection beyond the duplicate rule.

## Licence

MIT, see `LICENSE`. Built at the Claude Impact Lab: Health hackathon, Nairobi.
