# DB-4 Wave 3 - Review, Iteration 2, Reviewer R1 (fresh context)

**Reviewer:** R1 (iteration 2), general-purpose sub-agent, independent fresh context - no other
reviewer's report read; no orchestrator chat context. All evidence below re-derived in this
session from the repo at `fix/db-4-event-scoped-state-integrity` HEAD `74e920a` (+ uncommitted
doc edits listed in `git status`).

**Scope of this pass (as tasked):**
1. Independent re-run of the activation-adjacent leakage sweep on `git diff main...HEAD`.
2. Accuracy verification of the four just-folded doc edits (WAVE_LOG Wave 3 section, DECISIONS
   Q1/Q2, STATUS current-wave, AUTH_EMAIL_BRIEF drift note).
3. Gate answer: is Wave 3 closeable as a correctly-blocked wave (commit docs + review records)?

**Verdict: SATISFIED - GO for the correctly-blocked Wave 3 close. 0 blockers / 0 majors /
4 minors / 1 observation.**

---

## 1. Leakage sweep - re-run independently: CLEAN

Keywords swept over the full `git diff main...HEAD` (email, login, tenant, password, session,
token, activate/activation, register, signup, smtp, forgot, reset). Every code hit is one of:

- **DB-4 event-scoping predicates** added to participant/pointer/progress/draft queries
  (`event_id = CAST(:e AS uuid)`, `e.tenant_id = CAST(:tid AS uuid)` joins) - Wave 2 core work;
- **D-2 deterministic ORDER BY additions** at the membership-lookup sites (nine-site contract,
  DECISIONS.md D-2) - includes the single `challenges.py` `_participant_team_id` rewrite;
- **Docs/TODO text only** (TODO.md DB-4 item rewording; DB-4 documents);
- **Context lines** (e.g. `u.name, u.email` SELECT list in `flow.py` compute_gate - unchanged;
  the added line there is only `AND pp.event_id = CAST(:e AS uuid)`).

**auth.py: exactly ONE hunk** (`git diff main...HEAD -- backend/app/routers/auth.py`):
the `/me` membership query at `:567-578` gaining the D-2 `ORDER BY (e.status='live') DESC,
e.created_at DESC, t.event_id, tm.team_id` before `LIMIT 1` (SELECT list preserved verbatim).
The login flow (`:65-239`), `LoginIn`, rate-limit keys (`:81-82`), `/auth/register`
(`:249-297`) are untouched. No frontend files, no `admin.py`, `deps.py`, `tenancy.py`, or
`config.py` changes anywhere in the diffstat. Migration `0026_db4_constraint_hardening.sql`
has **zero** email/login/tenant/password/activate keyword hits. No `0027_*` migration exists.
**Zero activation-adjacent changes remain. Confirmed.**

## 2. Folded doc edits - verified accurate

- **AUTH_EMAIL_BRIEF post-Wave-2 drift note: TRUE.** Read `auth.py` myself: `/me` membership
  query is now at `:567-578` and IS D-2-deterministic (ORDER BY + LIMIT 1, tenant predicate
  at `:570`); the login lookup at `:84-94` (`WHERE lower(email) = :e FOR UPDATE`, no tenant
  predicate, `.mappings().first()` row-dropping) is byte-identical to main (the only auth.py
  diff is the /me hunk above). "Drift ~+4 lines" matches (old cite :570 → new :573).
- **STATUS current-wave line: TRUE.** Wave-close commits verified by `git log` + `git show
  --stat`: Wave 0 `bc94980` (docs+reviews), Wave 1 `447e498` (review cycles; design contract
  was `67ffc8a`), Wave 2 `00ccff4` (event-scoping code), Wave 4 `74e920a` (migration 0026 +
  catalog tests) - each with a WAVE_LOG "gate result: PASSED" record. Wave 3: **no code commit
  exists on the branch** (branch = 6 commits over main; none is Wave 3) - blocked, correctly.
  Wave 5 "IN PROGRESS": consistent with the orchestrator state; no Wave 5 artifact in-repo yet
  (no WAVE_LOG section/commits - expected mid-wave, see observation 5). PR #70: local HEAD
  `74e920a` == `origin/fix/db-4-event-scoped-state-integrity` head (pushed/current; live PR
  state not independently checkable from this sandbox - gh CLI unauthenticated here).
- **DECISIONS Q1/Q2: PENDING with real AUTH_EMAIL_BRIEF pointers** - both rows confirmed
  PENDING; packet "not yet sent" wording intact; gates text unchanged. Pointer-precision nits
  below (minors 1-2).
- **WAVE_LOG Wave 3 section: every claim spot-checked true.** Global `ix_app_users_email` at
  `0001_init.sql:519` (plain unique on raw `email`, all tenants) ✓; unscoped login cite
  `auth.py:88` ✓; `app.tenants.slug` UNIQUE = only viable login identifier today (AEB §3) ✓;
  duplicate/case/NULL preflight SQL = AEB §4 ✓; recommended design + hard deploy order (login
  resolution BEFORE the index) = AEB §5 ✓; six owner questions = AEB §6 / DECISIONS Q1-Q6 ✓;
  no `(tenant_id, lower(email))` migration authored ✓; no login/registration code path changed
  in any wave ✓; blocker recorded in STATUS + DECISIONS ✓; `0027` is the next free number after
  0026 ✓. The section matches PLAN §3 Wave 3's no-answer exit path ("design+preflight track
  only … keep the activation blocker recorded") exactly.

## 3. Findings

| # | Severity | Finding |
|---|---|---|
| 1 | MINOR | DECISIONS.md Q2 pointer: "full option analysis: AUTH_EMAIL_BRIEF.md **§4**" - the option analysis (5 tenant-resolution options) lives in **§3**; §4 is the preflight SQL. One-word fix recommended at the close commit. |
| 2 | MINOR | DECISIONS.md Q1 pointer: "Full consequences + preflight: AUTH_EMAIL_BRIEF.md §5/§7" - §5 (design/deploy order) and §7 (dangerous coupling) are right, but the preflight itself is §4; "§4/§5/§7" (or "§5/§7 + §4 preflight") would be exact. |
| 3 | MINOR | Pre-existing: WAVE_LOG headers for Waves 0/1/4 still read "(IN PROGRESS)" although their gate results say PASSED/closed; STATUS is the authoritative live state. Cosmetic staleness only. |
| 4 | MINOR | AUTH_EMAIL_BRIEF drift note cites the /me query as ":567-578"; the SQL string spans :566-575 with the execute call ending at :580. Off by a couple of boundary lines; substance correct. |
| 5 | OBSERVATION | STATUS says Wave 5 IN PROGRESS but WAVE_LOG has no Wave 5 section yet (no commits either). Expected mid-wave per the append-at-close convention (W0/W1/W4 sections were written during their waves, W3's at close); ensure the Wave 5 section lands when that wave closes. |

No blocker, no major. Minors 1-2 are one-word doc fixes; 3-5 are pre-existing/cosmetic.

## 4. Gate answer

**YES - Wave 3 is closeable as a correctly-blocked wave; commit the docs + review records.**

Rationale: PLAN.md §3 Wave 3 defines the no-owner-answer exit as "design+preflight track only
with the activation blocker recorded" - exactly the state on this branch: the complete
decision packet (AUTH_EMAIL_BRIEF, decision-ready), Q1/Q2 PENDING, a WAVE_LOG blocked-wave
record, STATUS blocker line, and **zero activation code on the branch** (verified §1). The
close commit is docs-only (4 modified DB-4 docs + REVIEW_W3_ITER1_R1/R2 + this file);
nothing in it activates or pre-commits any identity semantics - it only records the gate.
Recommended (optional, non-blocking): fold the minor 1-2 pointer fixes into the close commit.

**Reviewer independence note:** iteration-1 reports (REVIEW_W3_ITER1_R1/R2.md) were confirmed
present and correctly titled only (146/172 lines); their bodies were not read, to preserve
fresh-context independence.
