# Oravi

**One patient. One identity. No lost care.**

Oravi is a coordination layer that sits beside the hospital's record system. It gives every patient one digital identity, shows each member of staff the part of the record their job needs, and keeps every outstanding care obligation visible until a person resolves it.

Most systems remember what happened. Oravi also remembers what still needs to happen.

All data in this repository is fictional.

Live demo: https://oravi-care-loop.vercel.app (sign in with a demonstration account below; the demonstration data resets when the host restarts). The earlier Flask prototype of the Care Loop Engine is kept on the `flask-prototype` branch.

## Run it

You need Python 3.9 or newer. Nothing else: no packages to install, no internet, no build step.

```
cd oravi-app
python seed.py
python app.py
```

Open http://127.0.0.1:8765. To use tablets or phones on the same network, open the app on the server computer using its network address (for example http://192.168.1.20:8765) before printing wristbands, so the QR codes carry that address. You can also set it explicitly with the `ORAVI_BASE_URL` environment variable. `PORT` changes the port and `ORAVI_DB` changes the database file.

Run `python seed.py` again just before a demonstration. The seeded times are relative to the moment you run it.

Tests: `python -m unittest discover -s tests -v` (94 tests, under a minute).

### Demonstration sign-ins

| Person | Role | Staff ID | PIN |
|---|---|---|---|
| Nurse Wairimu | Nurse, Ward B | RN-1001 | 1111 |
| Nurse Odhiambo | Nurse, Ward A | RN-1002 | 2222 |
| Dr Mutua | Doctor | DR-2001 | 3333 |
| Lab Tech Achieng | Laboratory | LAB-3001 | 4444 |
| Records Officer Patel | Records office | REC-4001 | 5555 |
| Sr Njeri | Nurse in charge | RN-1000 | 6666 |

The staff ID is used with the PIN when a nurse starts a ward session (next section).

Patient PINs: Jane Mwangi (ORV-00281) 1357, Lucy Nyambura (ORV-00278) 2468. A patient reaches their own view by scanning their code, or opening their passport link, and typing the PIN.

## What is built

### Right patient first: no record opens until staff confirm who it is

Whenever a member of staff opens a patient, from a scan, a typed hospital ID or a list, Oravi first shows a check screen with identifiers only: name, hospital ID, date of birth, sex and ward. If another patient has a similar name, the alert appears here with that patient's hospital ID and date of birth. No allergies, medication, results, diagnosis or phone number are shown.

The record opens only when the member of staff presses **This is the right patient: open the record**. The confirmation belongs to that person and that patient, lasts 10 minutes (`CONFIRM_VALID_S` in `web.py`), and is dropped when someone else signs in. The audit trail records `patient_check_shown`, `patient_confirmed` and then `view_passport`.

This is separate from the two-identifier check with the patient that a nurse completes before recording a dose. Lists still show names: the ward list, the laboratory worklist (test name and due time) and the doctor's results list (normal or abnormal, without the value).

### Ward session: a scan alone never opens a patient

A QR code can be photographed, copied or picked up from a bin, so scanning one is not proof of who is standing there. Oravi therefore asks the nurse to prove who she is before it shows anything.

1. A nurse scans the wristband or bed code of the first patient in a ward. Oravi shows nothing about the patient and asks for her **staff ID and PIN**.
2. When both match the same person, a **30-minute ward session** starts for that nurse and that ward. A chip in the top bar shows the ward name and the minutes left, with an **End ward session** button.
3. While the session is active she can scan other beds and wristbands **in the same ward** without typing the PIN again.
4. Scanning a patient in **another ward**, scanning after the 30 minutes have passed, or ending the session, brings the prompt back. Signing out also ends it.
5. The window is **fixed**. It starts when she signs in and is never extended by scanning. The length is one constant, `WARD_SESSION_S` in `web.py`.

The ward session replaces only the PIN. It does not replace the two-identifier check with the patient before a dose, and a bed code still never authorises a dose. A typed hospital ID follows the same rule as a scan. Doctors, laboratory staff and the records office keep their current sign-in, and patients keep their own PIN. After five wrong attempts in one browser session the prompt locks.

The audit trail records `ward_session_start`, every `ward_session_scan` (with the minutes left), `ward_session_end` and `ward_session_expired`, plus `ward_prompt_failed` for wrong attempts. Expiry is written the first time the app notices it.

![The staff ID and PIN prompt](docs/screenshots/01-id-and-pin-prompt.png)

![A patient passport with the ward session chip](docs/screenshots/02-patient-with-ward-session.png)

![The care loop board](docs/screenshots/03-care-loops.png)

![The prompt on a phone](docs/screenshots/04-prompt-phone.png)

Screenshots are made by `scripts/screenshots.py` (needs `pip install playwright` and a Chromium or Chrome browser).

### Camera scanner

The scan box on Home, the bed page and the medication barcode field is a camera-first control: a large **Scan wristband** (or **Scan medication barcode**) button opens the device camera, with a framing guide, a close button and a torch toggle when the device supports it. Codes are decoded continuously. The browser's built-in `BarcodeDetector` is used when it is available; otherwise the vendored **jsQR** decoder in `static/jsQR.js` is used, so the scanner works with no internet access.

On a successful decode, the same handler as the typed path is used: a full Oravi QR link (`/s/...`, `/bed/...`) is opened directly, and a hospital ID, bed code or other bare value is sent to `/scan`. Nurses still go through the ward session gate. **Type the code instead** remains as a small fallback.

Browsers only allow camera access on HTTPS or on localhost. On a hospital LAN over plain HTTP the camera button will not start on a tablet. In that case:

- use the tablet's own camera app to open the link in the QR code (the original design already supports this), or
- type the hospital ID, bed code or pack barcode, or
- serve Oravi over HTTPS, for example with a self-signed certificate on the ward computer (`python -m http` is not enough; a reverse proxy such as Caddy or nginx with a local certificate is a simple option).

The public demonstration at https://oravi-care-loop.vercel.app is already HTTPS, so the camera button works there after the browser is given permission.

### Interface

Server-rendered pages, one local stylesheet (`static/style.css`), about thirty lines of JavaScript for the countdown (`static/app.js`), the system font stack, and no CDN or web font, so it works on a closed network. The colours are named tokens at the top of the stylesheet: cream, ink, orange for actions and blue for information. Green, amber and red appear only for patient and care-gap state. Touch targets are at least 44 px, focus rings are always visible, nothing depends on hover, and motion stops when the device asks for reduced motion. It is designed for a tablet and works down to phone width.

### Care Loop Engine

Every clinical action creates an expectation with an owner, an expected outcome and a due time. Oravi tracks it until a named person completes, cancels or reschedules it, and escalates to the nurse in charge when nobody acknowledges it. Every step is kept in a trail.

| Expected action | Oravi detects | Response | Owner | Unacknowledged for |
|---|---|---|---|---|
| Medication prescribed | Administration not recorded (30 min after the dose time) | Notify assigned nurse | Nurses on the ward | 30 min, then escalates |
| Test ordered | Result overdue (past the test's turnaround time) | Notify responsible department | Laboratory | 60 min |
| Result available | Doctor has not reviewed it (60 min, 30 if abnormal) | Request acknowledgment | Ordering doctor | 60 min |
| Patient discharged | Follow-up not arranged | Flag care coordination gap | Discharging doctor | 2 h |
| Follow-up scheduled | Patient missed appointment (2 h after the time) | Initiate outreach | Nurses | 4 h |
| Patient reports worsening symptoms | New concern requires attention | Escalate to care team | Discharging doctor | 30 min |
| Two records potentially belong to one patient | Possible identity duplication | Request identity reconciliation | Records office | 24 h |

The seed data starts with a live example of six of the seven. The seventh (a patient reporting that they feel worse) is one tap in the patient view of Lucy Nyambura.

"Notify" means the loop appears in the owner's Care loops list with a count in the header. There is no SMS or push message, because the app is built for a closed network.

### Dynamic patient passport

The QR code holds an opaque identifier and nothing else. What appears after a scan depends on who is signed in and on the patient's care stage.

| Viewer | Admitted | Discharged |
|---|---|---|
| Nurse | Medication round, care loops, test status | Follow-up, check-ins, outreach |
| Doctor | Clinical summary, results to review, prescribe, order, discharge | Results, check-in answers, arrange follow-up |
| Laboratory | Identity and test orders only | Identity and test orders only |
| Records office | Identity and registration only | Identity and registration only |
| Patient | Ward, care team, test progress in plain words | Recovery journey, check-ins, appointment, released results |
| Not signed in | Nothing about the patient | Nothing about the patient |

### Medication safety

A nurse scans the wristband, confirms two identifiers (name and date of birth) with the patient, then scans the medication pack. Oravi refuses to record the dose if the pack does not match the prescription, if the patient has a matching recorded allergy, if the dose is more than an hour early, or if the last dose was recorded less than half an interval ago. A bed code shows who the bed list says is there and never authorises a dose.

### Clinical language engine

A doctor orders "CBC", the laboratory worklist shows "FBC", the patient sees "Full blood count", and all three are one order linked to one concept with a LOINC code. An unfamiliar term is held: Oravi suggests the closest known concept by local text similarity and a member of laboratory staff validates, corrects or rejects it. Try ordering "Hb A1" to see a suggestion that should not be accepted blindly.

### Identity

Registration compares the new record with every existing one. Likely duplicates go to the records office as a care loop. Oravi never merges records: the decision is "same person, linked" or "different people", and both records are kept. Different people with similar names (the two Mary Wanjikus) are shown as a SIMILAR NAME alert wherever staff meet them.

### Continuity after discharge

Discharge changes the care stage. Pending results stay tracked, a follow-up gap is flagged if none was arranged, check-ins are scheduled for day 2 and day 5, and the patient has their own view.

## A two-minute walkthrough

1. Sign in as **Sr Njeri (6666)** and open **Care loops, All open**. Six gaps are already visible, one escalated. Open one to show owner, expected outcome and trail.
2. Sign in as **Nurse Wairimu (1111)**. Type `ORV-00281` in the scan box: Oravi asks for her staff ID `RN-1001` and PIN `1111` and starts a 30-minute ward session for Ward B. Press **This is the right patient** on the check screen, then confirm the two identifiers. Type `MED-AMOX500` for the paracetamol dose: refused. Type `MED-PARA1G`: recorded, and the loop closes.
3. Sign in as **Dr Mutua (3333)**, open a Mary Wanjiku from the ward list to show the similar-name warning on the check screen, then open Jane Mwangi, confirm, and order `CBC`. Sign in as **Lab Tech Achieng (4444)**: the worklist says FBC. Enter a result. Back as the doctor, acknowledge it.
4. As the doctor, discharge Jane with no follow-up date. A care coordination gap opens at once.
5. Open Lucy Nyambura's passport, and under Patient access choose **Sign out and open the patient view**. Type PIN `2468` and answer **Worse**. Sign in as the doctor: the concern is at the top of the care loops.
6. **Demo clock**: move forward 4 hours and watch unacknowledged loops escalate.

## What Oravi does not do

- It reports what was not **recorded**. It cannot see what happened at the bedside, so it does not prove a medicine was or was not given.
- The barcode check compares a pack code with a prescription. It does not check the dose drawn up, the route used or the contents of the pack.
- The allergy check is a simple name and group match on a small demonstration formulary. It is a prompt, and it will miss things.
- LOINC codes and term mappings here are illustrative. The laboratory must validate them before any real use.
- Name matching is tuned on a handful of fictional cases. It will produce false alarms and misses on real data, which is why a person always decides.
- Ward sessions live in the server memory with the other sessions, so a restart ends them. PIN sign-in, the in-memory sessions and plain HTTP are demonstration shortcuts. A hospital would use its own staff sign-in and HTTPS.
- The camera is not used inside the app. A phone or tablet camera opens the link in the QR code, and a handheld scanner types into the scan box.
- Nothing has been clinically validated.

## Files

| File | Purpose |
|---|---|
| `app.py` | Pages and routes |
| `web.py` | Small web layer: routing, sessions, form protection, page layout |
| `careloop.py` | Care Loop Engine: the seven expectations, detection, escalation, resolution |
| `actions.py` | Clinical actions; each creates and completes expectations |
| `terms.py` | Clinical language engine and concept list |
| `matching.py` | Identity matching (lookalike versus possible duplicate) |
| `qr.py` | QR code generator |
| `db.py` | Database schema, demo clock, audit trail |
| `seed.py` | Fictional demonstration data |
| `static/style.css`, `static/app.js` | Interface styles, ward session countdown and camera scanner |
| `static/jsQR.js` | Vendored QR decoder (jsQR, Apache-2.0) for offline camera scanning |
| `NOTICE` | Third-party attribution |
| `scripts/screenshots.py` | Renders the README screenshots |
| `tests/test_oravi.py` | Tests, including a run through the real server and the ward session rules |

## Privacy and upkeep

Every view of a patient record and every action is written to the audit trail with the person's name (Audit, for the records office and the nurse in charge). The laboratory and the records office do not see medication or clinical notes. Patients see only results a doctor has released.

Running cost is one computer on the hospital network. The database is a single SQLite file, so a backup is a file copy.

## Hosting

`python app.py` runs the built-in server. `app.py` also exposes a WSGI callable named `app`, so a WSGI host such as Vercel can run it.

Staff sessions, the CSRF token, the ward session and the PIN lockout all travel in a signed cookie (HMAC-SHA256, HttpOnly, SameSite=Lax, and Secure on HTTPS). Forms therefore keep working when one request is handled by a different serverless instance. Set `ORAVI_SECRET` in the host's project settings; until you do, a value is derived from the Vercel project id.

The demonstration database is still stored in `/tmp` on each instance and is seeded on a cold start. Seeded hospital IDs, passport tokens and staff accounts are deterministic, so printed codes and links match across instances. A recorded dose, an acknowledged loop or any other write is visible only on the instance that handled it. A short walkthrough may work if every request stays on one instance; if a later page is missing a change you just made, run the app locally (`python seed.py` then `python app.py`) for a reliable demonstration.

## Licence

MIT. See `LICENSE`. The camera scanner vendors [jsQR](https://github.com/cozmo/jsQR) under the Apache License 2.0; see `NOTICE` and `static/jsQR.LICENSE`.
