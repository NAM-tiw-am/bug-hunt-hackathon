# DB-4 Wave 3 Review - Iteration 2, Reviewer R2 (fresh context)

- **Reviewer:** R2, iteration 2 - independent fresh-context pass; no other reviewer's report
  was read until my own checks were finished (both iteration-1 reports read last, after
  verification work below was done).
- **Scope:** the decision-gated Wave 3 (email identity / tenant-aware registration+login) -
  leakage audit of the whole branch, blocker-record integrity across the three records,
  the new AUTH_EMAIL_BRIEF.md drift note vs the tree, and the closeable answer.
- **Repo/branch:** `/home/z/my-project/bug-hunt-hackathon`, `fix/db-4-event-scoped-state-integrity`
  (merge-base/main `22dadfe`, tip `74e920a`); working tree = docs-only edits
  (STATUS/DECISIONS/WAVE_LOG/AUTH_EMAIL_BRIEF) + the two untracked iteration-1 review files.
  Diff `main...HEAD` = 56 files, +6699/−191 (7953 diff lines swept).
- **Method:** own keyword sweep of the full committed diff (`login`, `LoginIn`, `register`,
  `registration`, `email`, `password_hash`, `ix_app_users`, `tenant`/`slug`, `X-Tenant`,
  `cookie_domain`, `0027`); whole-file auth.py diff vs `main` hunk-read; line-level read of
  auth.py :78–117 and :555–584 in the tree; migration/seed/test diffs inspected; AEB drift-note
  claims checked against HEAD and `git show main:…`; the three blocker records cross-read;
  PLAN/RUNBOOK/TODO swept for "email work done" claims.

---

## Verdict

**SATISFIED - Wave 3 (gated) is CLOSEABLE.** 0 blockers / 0 majors / 4 minors + 3 nits.
The gated wave's single failure mode - anything activation-adjacent shipping anyway - did not
occur; the blocker is recorded consistently in all three records; the iter-1→iter-2 folds
(AEB drift note, DECISIONS Q1/Q2 pointers, STATUS current-wave refresh, WAVE_LOG Wave-3 entry)
landed and are accurate, with two small citation/claim defects introduced by the fold (M1, M2).

---

## Check 1 - Leakage audit: CLEAN (independently verified)

- `git diff main...HEAD -- backend/app/routers/auth.py` contains **exactly one hunk**
  (`@@ -567,7 +567,11 @@`): the `/me` membership query gains the D-2 `ORDER BY (e.status =
  'live') DESC, e.created_at DESC, t.event_id, tm.team_id` + comment before `LIMIT 1`. The
  SELECT list is byte-preserved vs `git show main:…auth.py` (verified side-by-side). This is
  the permitted change and the only one.
- **Login flow untouched:** login region :60–239 (`LoginIn` at :60–62 still `{email, password}`,
  rate-limit keys :81–82, user-by-email SELECT :84–94, first-password claim :118–137, session/
  refresh issuance) has no hunk anywhere in the branch diff.
- **Registration untouched:** `/auth/register` (auth.py :249–297) and participant creation
  (admin.py :1139–1276) - `admin.py` is **not in the diff at all**; auth.py's single hunk is
  at `/me`.
- **Users index untouched:** migration `0026_db4_constraint_hardening.sql` has zero references
  to `app.users`/`ix_app_users_email` (its objects: gt_revisions FK+unique+index drop, two
  execution-plane FKs, partial `review_items` index, one D-5 REVOKE). No `0027_*` file exists
  (migrations dir tail: `…0025_level_ticket_results, 0026_db4_constraint_hardening`).
- **Tenant-slug / tenant-resolution untouched:** no new header/middleware/config code;
  `deps.py`, `tenancy.py`, `config.py`, routers/__init__, main.py absent from the diff. The
  only `slug` hits in code are event-slug test fixtures (e.g. `'fall-back-2026'`) and the
  pre-existing `e.slug` in `/me`'s SELECT (present verbatim on main).
- **Frontend: zero files in the diff** (Login.tsx / AdminLogin.tsx / auth.tsx untouched).
- `seed.py` diff = gt-before-app DELETE reorder only (D-5); remaining `email` hits in the code
  diff are DB-4 test fixtures (`WHERE email = :m` exact-match, seeded single-tenant) - no
  login/registration semantics. Untracked files are docs only.

**Result: zero activation-adjacent changes on the branch. Confirmed by my own greps.**

## Check 2 - Three blocker records: mutually consistent, nothing claims the work is done

- **WAVE_LOG Wave-3 entry** ("DECISION-GATED - BLOCKED, correctly"): its claims verified true -
  packet = AUTH_EMAIL_BRIEF (committed Wave 0, `bc94980`); "No migration was authored for
  `(tenant_id, lower(email))`; no login/registration code path was changed in any wave" (check 1);
  blocker recorded in STATUS + DECISIONS; future migration `0027_users_email_tenant_unique.sql`
  at authoring time (matches PLAN §5 wording and the live tree - no 0027 exists).
- **STATUS blockers:** "Owner decisions pending (six questions) - blocks Wave 3 activation and
  any login tenant-contract change" - consistent with the other two records; the wave-status
  line now correctly states Wave 3 BLOCKED / packet complete.
- **DECISIONS Q1/Q2:** both **PENDING**, gates "Wave 3 activation: the `(tenant_id,
  lower(email))` unique index and any login contract change" / "Same as Q1"; Answer log
  "None yet". The new consequence text folded into Q1/Q2 (global → record, no tenant-local
  index, raise AUD-026 retirement; tenant-local → slug login per AEB) matches AEB §5's two
  branches verbatim in substance.
- Swept PLAN.md / MIGRATION_RUNBOOK.md / TODO.md too: all keep Wave 3 gated ("decision-gated",
  "if activated", TODO:128 "only after resolving the corresponding login/tenant identity
  contract"). **No record anywhere claims the email work is done.**

## Check 3 - AUTH_EMAIL_BRIEF drift note: verified accurate against the tree

> "line cites … collected at base `22dadfe` before the Wave-2 edits; the `/me` region has
> drifted ~+4 lines (the `/me` membership query is now at :567-578 and is D-2-DETERMINISTIC
> - the 'arbitrary LIMIT 1' note for that one site no longer applies; the LOGIN query at
> :84-94 is untouched). The login flow, call sites, tenant options, preflight and design are
> unchanged."

- **Login query :84-94:** verified verbatim in the tree (SELECT/FOR UPDATE spans :84-94,
  WHERE at :88 - matching WAVE_LOG's "auth.py:88" cite) and byte-identical to main.
- **/me query :567-578:** verified - SQL text :567-574 with the exact D-2 ORDER BY (matches
  DECISIONS D-2's nine-site form character-for-character), bindings :576-577.
- **"~+4 lines":** the auth.py hunk is +5/−1 = net +4. ✓
- **"arbitrary LIMIT 1 … no longer applies":** correct and correctly *scoped to that one site*
  (the team-membership site is now deterministic; the adjacent rules-version query at ~:583-588
  keeps its unordered LIMIT 1, which the note does not over-claim about).
- **"login flow, call sites, tenant options, preflight and design unchanged":** true - all
  other AEB cites live above the drift point or in untouched files (admin.py, 0001_init.sql,
  seed.py, frontend); verified by spot-checks of §1 cites.

**The drift note is accurate; iter-1 R2's F1 is properly resolved by it.**

## Check 4 - Closeable answer

**YES - closeable.** The gated wave's in-scope deliverables are complete and verified: the
decision packet (AEB §1–§7, now drift-annotated), the six questions imported into DECISIONS with
PENDING status and consequence text, the blocker recorded in all three records, and a clean
leakage audit. Activation remains correctly deferred to a post-answer wave (0027 at authoring
time). Close-out = commit the four doc edits + both iteration-1 reviews together (M3 of iter-1
R2); the minors below are one-line fixes that can ride in that same docs commit.

---

## Findings (iteration 2)

- **M1 (minor - new, introduced by the iter-1→iter-2 fold): DECISIONS Q1/Q2 section pointers
  are off by one.** Q2 says "full option analysis: AUTH_EMAIL_BRIEF.md §4" - §4 is the
  *preflight SQL*; the tenant-resolution **option analysis is §3**. Q1's "Full consequences +
  preflight: AUTH_EMAIL_BRIEF.md §5/§7" - §5 (design) and §7 (dangerous coupling) are right for
  "consequences", but the **preflight SQL is §4** (reachable via §5 item 4's back-reference only).
  Fix: Q2 → §3 (and/or §5 item 1); Q1 → "§4/§5/§7".
- **M2 (minor - new, from the STATUS refresh): "Wave 5 (Archit integration) IN PROGRESS" is
  unsupported by any evidence.** The last logged gate is Wave 4 (`74e920a`); WAVE_LOG has **no
  Wave-5 entry**, no Wave-5 commit/artifact exists. Either add the WAVE_LOG Wave-5 entry or
  state it as NEXT/PENDING - as written it is a status claim without a record.
- **M3 (minor - carried, half of R1-iter1 F5): STATUS "Next action"** still reads the Wave-0
  orchestration text ("Wave 0: parallel source-matrix … subagents") while the current-wave line
  was refreshed. Stale; fold with the close-out commit.
- **M4 (minor - carried, R1-iter1 F6, not covered by the drift note): AEB §4 preamble** still
  says "No local disposable DB exists in this workspace … no postgres reachable at 127.0.0.1:5434"
  - stale since Wave 1 (STATUS records real PG 16.2 provisioned at 127.0.0.1:5434). The new drift
  note explicitly leaves "preflight … unchanged", preserving the stale preamble. Harmless (the
  SQL itself is the right preflight; the executor must use a throwaway DB, not the dev cluster),
  but one clarifying line is warranted.
- **N1 (nit - carried, R1-iter1 F7):** WAVE_LOG Wave-3 "owner packet delivered with this PR" vs
  DECISIONS header "has NOT been sent yet as of this writing" - reconcilable (packet rides open
  PR #70's body; no answers exist; both keep Q1/Q2 PENDING), tension persists.
- **N2 (nit):** WAVE_LOG Wave-3 says "verified by review below" - the reviews are separate files
  (REVIEW_W3_ITER*.md), not sections below the entry; wording only.
- **N3 (nit, pre-existing):** WAVE_LOG wave headers for Waves 0/1/4 still read "(IN PROGRESS)"
  while their bodies record PASSED/closed gates (and STATUS now says CLOSED) - header staleness.

## Disposition vs iteration 1

- R1-iter1 F5 → "Current wave" half fixed (M3 = the leftover); F6 → not folded (M4); F7 → not
  folded (N1). R2-iter1 F1 → fixed via the drift note (verified, check 3); F2 → fixed via the
  DECISIONS consequence text but with the M1 mis-cites; F3 (unstaged entry) → still open, to be
  resolved by the close-out commit. No unfixed blocker/major from either iteration-1 report.

- R2, iteration 2, fresh context.
