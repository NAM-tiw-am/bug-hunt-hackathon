Status: v1 draft for organizer review, 2026-11-22

Open fields:
- [TO BE FILLED: club contact email]
- [TO BE FILLED: ops contact email for privacy and data-subject requests]

# Privacy Notice (Fall Back platform)

This notice describes what the Fall Back competition platform collects, why,
what it does not collect, and how long it is kept. It is written for
participants of the event run by the Software Development Club (SDC), VIT
Bhopal University, on 6 December 2026 (proposed date). The version published
at /privacy inside the platform is the summary participants see; this document
is the fuller publication draft.

## 1. Who runs this

The platform is operated by the Software Development Club, VIT Bhopal
University, for the Fall Back event. Student coordinators: Kalpesh Parashar
(24BCE11194) and Aashish Prasad (25BAI11637). Faculty coordinator: Dr.
Praveen Lalwani. Contact for any privacy question or correction: [TO BE
FILLED: club contact email].

## 2. What is collected

- Account data: your email address, your name, your role (participant,
  reviewer, organizer, admin), and a short internal registration identifier
  assigned when the organizers create the account. Passwords are stored only
  as salted hashes. There are no invite or password-reset tokens: accounts
  and password resets are created by administrators.
- Team data: your team membership (team name, join code).
- Competition records: the submissions you file (report text, target file,
  line range, category, claimed severity, flag codes, timestamps), drafts you
  leave open, the review decisions made on them with reviewer rubric scores,
  your team's score ledger entries, and any dispute you file with its
  statement.
- Session and security logs: each sign-in creates a session record with a
  hashed IP (truncated HMAC, not the raw address), the browser user agent,
  creation time, and last-seen time. Rules acceptances are recorded per rules
  version with the same hashed IP treatment.
- Audit trail: every privileged action on the platform (account and team
  administration, stage control, configuration changes, releases, dispute
  resolutions, ground truth operations) writes an entry to a hash-chained
  audit log: actor, role, action, entity, request id, timestamp. This is
  what makes scoring results reconstructable after the event.

## 3. Why it is collected

- To run the competition: deliver the challenge files, accept and receipt
  submissions, enforce the deadline, caps, and cooldowns server side.
- To score fairly: matching reports against ground truth, recording reviewer
  decisions, computing the ledger, and publishing results you can verify
  against receipts.
- To keep the event auditable and safe: the audit trail, session logs, and
  acceptance records support integrity checks, dispute resolution, and the
  post-event retrospective.

## 4. What is NOT collected

- No trackers, no third-party analytics, no advertising of any kind.
- No cookies beyond the first-party, HttpOnly refresh session cookie, scoped
  to the refresh endpoint path only.
- No AI provider data. AI-assisted scoring is disabled in this deployment
  (ai_assessment_enabled off per DEC-13); participant report text is not sent
  to any external AI service.
- No email marketing. The platform sends no email at all: the deployment has
  no mail provider, and the account model has no invite or reset mail to
  send. Administrators hand initial and reset passwords to account holders
  in person or through an organization-approved authenticated one-to-one
  channel.
- No sale or sharing of data with anyone outside the club's organizing team
  and review staff.

## 5. Retention

- Event data (accounts, teams, submissions, decisions, ledger, disputes, audit
  trail) is retained for the dispute window after results are released and
  for the club's results archiving, then reduced or archived.
- Local development data stays local. The seeded development database and any
  rehearsal data are not part of the event record and are discarded with the
  environment.
- Database backups and CSV exports (results, submissions, score ledger) are
  controlled by the organizers and covered by the same retention rule.

## 6. Your rights and contact

- You can see and verify your own data at any time: your submissions with
  receipts, your results ledger after release, and your session list through
  the platform API.
- Session and device visibility: you can list your own active sessions
  (device, sign-in date, last-seen time) on the Account page and revoke any
  of them remotely. Revoking a session signs that device out immediately;
  sign out everywhere by revoking each listed session.
- Workspace drafts: the report form you are writing is persisted locally in
  your browser's IndexedDB and synced as a server-side draft so you can
  continue after a refresh or a device change. Drafts hold only your report
  text and form choices - no credentials and no answer keys are stored
  locally on your device.
- Corrections (for example a name typo) and any deletion question go to the
  coordinators at [TO BE FILLED: club contact email]. Data subject requests
  (access, correction, deletion, or objection) are handled by the organizers
  at [TO BE FILLED: ops contact email].
- Good-faith reports about how this platform handles data are covered by the
  same safe harbor as security reports in the competition rules.

## 7. Deployment note

This event runs on the D0/D1 profile: a single-VM, free-tier deployment with
no service level agreement. The organizers keep the competition fair and
time-accurate by design (server-owned clocks, transactional receipts,
audited controls), but they do not guarantee uninterrupted operation, and
verified outages are handled through the announced time-adjustment process
rather than ad hoc extensions. Do not rely on the platform for anything
beyond the event.

## 8. Integrity checks and anti-collusion scanning (added for REM-044)

To keep the competition fair, the organizers can run automated
anti-collusion scans over records the platform already holds. These scans
are run by an admin with a second identity confirmation, and every scan is
recorded in the audit trail. The three checks are:

- Shared network signal: session records hold a one-way hashed IP
  (truncated HMAC, not the raw address). The scan reports when the same
  hashed IP appears in sign-ins of members of different teams during the
  last seven days. The check reports "no data" where no matching signal
  exists: the response does not distinguish an absent signal from a clean
  one.
- Duplicate submission content: the scan reports when two different teams
  submit work whose content hash (payload_hash) is identical. Only the
  hash values and counts are used; submission contents are not read by
  the scan.
- Concurrent session anomaly: the scan reports submissions filed by teams
  whose members hold more than one unrevoked sign-in session at once.

These checks produce signals only; they never automatically disqualify
anyone. Signals are reviewed under the two-officer process described in
the competition rules, and any penalty is appealable through the published
dispute process. Retention of the underlying records (sessions,
submissions, audit trail) follows the retention rules in section 5; the
scan report itself is an audit-log entry with counts, not a new data
store.
