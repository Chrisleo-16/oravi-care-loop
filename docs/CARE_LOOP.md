# Care Loop Engine notes

1. Every clinical record row implies an expectation: a prescription expects an administration, a lab order expects a result,
   a result expects a review, a discharge expects a follow-up, a follow-up expects attendance, a worsening check-in expects a
   clinical review, and every patient record expects to be the only record for that person.
2. `care_loop.derive(snapshot, now)` is pure. It returns expectations and the breached ones (gaps). It is easy to test.
3. `care_loop.apply()` upserts expectations by `ref_key`, opens gaps once per `(rule, ref_key)`, reopens rescheduled gaps whose
   new time has passed, and closes gaps whose expectation was met or cancelled. Every change goes to `audit_log` as actor `system`.
4. Staff actions go through `care_loop.act()`, which requires explicit confirmation and a note to resolve.
5. A resolved gap is never reopened by the reconciler; the decision and note stay on record.
