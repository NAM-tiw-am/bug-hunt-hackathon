# Participant Handbook (Fall Back)

Welcome to Fall Back, the full-stack debugging challenge by the Software
Development Club, VIT Bhopal University. On 6 December 2026 your team gets one
broken app and 180 minutes to close the case: reproduce failures, trace root
causes, repair the code, and prove the fixes with tests and documentation.
This handbook walks you through every screen you will use, level by level. Read
it before event day; the platform is deliberately simple and everything in it is
described here.

Venue, room, and start time are announced by the club before the event and
repeated at the registration desk. The club contact for questions is shared at
registration and in the briefing.

## 1. Before the event

### 1.1 Sign in to your account

1. The organizers create your account and assign it to your team before the event.
2. Open the sign-in page and enter the email address registered by the organizers.
3. On your first sign-in, if your participant account has no password yet, choose a password of at least 12 characters. Later sign-ins verify that password.
4. There is no invitation link or separate activation step. If your email is not recognized, or you cannot sign in, contact the organizers at the registration desk.
5. Do not share your password or account with teammates. Staff accounts are provisioned separately by administrators.

### 1.2 Team setup

Team membership is set up by the organizers before the event. After you sign in, your dashboard shows the team name and its join code. The join code is how the desk and your teammates identify the team (quote it at the help desk); there is no self-service join flow in this event. If the dashboard shows "No team record on this account", go to the organizers desk; they can attach your account to the correct team.

### 1.3 What to bring and what to run

- Arrive early enough to complete registration and technical setup before the briefing. The exact room and start time are announced by the club.
- Your laptop and charger, student ID, and the browser you will use.
- Use a current Chromium-based browser or Firefox. The platform is verified at phone through desktop widths in Chromium; Firefox works, other browsers are untested.
- Node.js 22.5 or newer on your machine: the challenge app runs locally with `npm install` and `npm start` and opens on http://localhost:4173. Nothing you build or fix is uploaded anywhere; only your reports and, at Levels 3 and 4, your fix artifact go to the platform.
- The venue network serves the platform and blocks outside AI services during the round. Personal hotspots are not allowed for the main task.

## 2. The dashboard (your status page)

The dashboard is the first screen after sign-in (`/dashboard`). It refreshes itself; watch it during the briefing.

- Round clock: the stage status stamp, the event status, and the countdown. Before start you see "Starts in"; while the round runs you see "Time remaining". If organizers pause the round, a "Timer stopped" chip appears and the countdown freezes. The clock is the server's, corrected against your device; trust it over your wristwatch.
- Readiness checklist: rows that confirm platform reachable, your team assignment (name plus join code), rules accepted (with an Accept rules button if you still need to accept), and the round window for challenge delivery. All should be green before you can work comfortably.
- Schedule phases: the published event schedule with phase durations, plus the round's operational settings (runner disabled, AI assessment disabled, CTF bonus cap).
- Team panel: your team name and join code in large type.
- Announcements: organizer notices with severity (info, warning, critical). Critical means drop what you are doing and read.
- Level progress: the four-level track with your team's current level and each member's status.

## 3. The four levels

The competition runs as four levels. Your team advances through them in order, with no backtracking, and a level opens for you only when every teammate has submitted (or been auto-submitted) the previous level. The team lead locks one of the two repository options (A or B) before Level 1 opens; both options are the same application on different stacks, and both carry the same defects.

Each level has two nodes: an **explain** node (read the brief, then enter) and an **exec** node (the timed work, where you submit). The server owns the pointer that records where you are; route guards in the browser are only for convenience, never a boundary.

### 3.1 Level 1: Find the Bugs

The app ships with twelve failing checks and twelve matching hints. Run the checks locally (`npm run tc:l1`), reproduce each failure, find the single line responsible, and file one report per failure. A report needs a file, a line range, a category, and an explanation of why that line causes the failure.

### 3.2 Level 2: Trace the Cross-File Defect

Ten defects each span two or three files. Error messages and logs are your trail. File one report per defect with the locations in the order you followed them. Naming only the visible failure is not enough; the report must show how the files connect.

### 3.3 Level 3: Repair and Side Quest

Fix the ten repair tickets in your editable workspace. The workspace brief (repair set, agent rules, prompt template, handoff draft) is delivered when your team enters the Level 3 workspace. Verify every change against the documented behaviour before you submit. You submit a fix artifact (`.zip`, `.diff`, or `.patch`); the platform stores and inspects it, never executes it. The side quest pack is optional, is not part of this repository, and awards capped bonus points through the flag-code endpoint.

### 3.4 Level 4: Tests and Documentation

Your Level 3 repairs are frozen. Add a regression test for each repaired ticket under `test/regression/` and update the documentation so the repository tells the truth. A test that does not fail on the original defect does not count. You submit the test and documentation artifact the same way as Level 3.

## 4. Filing a report

A report contains: target file, line range, category, title, root cause description, and optionally impact, evidence, suggested fix, and a claimed severity.

- Target file and line range: the file and lines your defect lives in. Clicking lines in the code viewer fills these for you. Keep the span tight (at most 25 lines); reviewers score precision.
- Category: pick the closest from the fixed taxonomy (logic, input_validation, authentication_authorization, injection, cryptography, resource_handling, concurrency, error_handling, configuration, integration_api_contract, data_handling, other). The category is scored.
- Title: what fails, in one line (5 to 120 characters).
- Root cause description (required, at least 20 characters, up to 2000): reproduce the failure, then explain the code-level cause. Name the actual mechanism (a wrong variable, a wrong unit, an off-by-one bound, an unescaped sink) rather than restating the symptom.
- Impact (optional, up to 500) and evidence (optional but decisive, up to 2000): exact request lines, output values, observed headers. Borderline matches live and die on evidence.
- Suggested fix (optional, up to 500): the concrete change you would apply.
- Claimed severity (optional): informational only. Points come from the platform's ground truth; claiming critical earns nothing extra.

Drafts autosave while you type, so a refresh or an accidental tab close loses nothing. A draft is not a submission: only a filed report with a receipt is scored.

Worked example (fictional, for shape only). Imagine a list page shows the wrong number of rows. A good report looks like this:

- Target file: `pagination.js`, lines 12 to 14 (where the page size is applied).
- Category: logic.
- Title: "List endpoint returns one row too few on the last page".
- Description: "The page size is computed as `limit - 1`, so the final page drops the last record. Requesting page 2 of a 10-row set with a 5-row page returns only 4 rows instead of 5."
- Evidence: "Seeded 10 rows. GET /api/items?page=2&pageSize=5 returns 4 items; the 10th row never appears on any page."
- Suggested fix: "Use `limit` directly as the page size instead of `limit - 1`."
- Claimed severity: medium. Impact: "The last item on the final page is unreachable through the UI."

That is the shape reviewers reward: symptom, mechanism, evidence, fix.

## 5. Submitting a flag

The CTF flag flow (backed by `POST /v1/submissions` with the flag kind) takes the exact flag string you found across the challenge app, the `/api/audit/*` audit endpoints, or the optional side-quest pack (they look like `FLAG{...}`). Verified flags pay bonus points capped at 100 points total per team per stage; wrong or duplicate codes earn nothing and every attempt is recorded. Flags are accepted only while the round is active.

## 6. Submissions and receipts

The Submissions page shows every filing with counts, receipt codes, locations, times, and status. Click any row for the detail page: your report exactly as filed, its verdict panel, and its receipt.

Every accepted submission gets an immutable receipt code (four characters, a dash, four more). The code is derived on the server from the submission id and the exact accepted time, so it is unforgeable and unchangeable: it proves the server accepted that filing at that moment. Keep your receipt codes; they are the anchor for any dispute, and the desk can verify a receipt against the platform record instantly.

Before organizers release results, every in-flight status shows as "received" and nothing else. That is by design: verdicts, matched bugs, and points are hidden until release, and the leaderboard is hidden too. Silence is not rejection. Probing the evaluation with template reports is a rules violation.

## 7. Results and disputes

After release the same pages become fully open: each submission shows its real status and matched bug, the Results page shows your team's total with the component breakdown (functional tests, code review, evidence and report quality, CTF bonus, adjustments, penalties), and every ledger entry is traceable to a receipt. The leaderboard table appears with the published tie-break order: total score, then fewer invalid reports, then the earlier last accepted finding.

- Read the Results page top to bottom: the total, penalties if any, the per-component sums, and the ledger entries with reasons. Entries with reason "release default" used the default review quality because no reviewer score landed before release; those are explicitly disputable.
- Disagree with a number? Open the submission's page and file a dispute (a factual statement, 10 to 1000 characters) within the announced window after release. The organizers resolve disputes with a recorded outcome and any correction lands in the ledger. Resolutions are final.
- Disputes are for scoring corrections, not for re-litigating the rules; the rules text at `/rules` is the contract.

## 8. Code of conduct summary

The short version of the rules, for the road:

1. Attack only the challenge app, on your own machine, during the event window. The platform, the venue network, other teams, and anything external are out of bounds.
2. No sharing findings, code, fixes, or flags between teams; no screenshots of the challenge for the main task.
3. No AI tools for the main scored task. Documentation and web references are fine; generating content with an AI is not.
4. One account per person; do not share it.
5. Do not probe the evaluation with template reports.
6. Found a platform vulnerability? Report it privately and immediately; good-faith reports are protected by the safe harbor.
7. Be decent to volunteers and other teams.

Questions on the day go to the organizers desk or the club contact shared at registration. Have a good hunt.