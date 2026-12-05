# DB-4 Wave 3 - Review, Iteration 1, Reviewer R1 (fresh context)

**Reviewer:** R1, general-purpose sub-agent, independent fresh context (no other reviewer's
report read; the parallel R2's untracked file `REVIEW_W3_ITER1_R2.md` was observed to exist
and deliberately not opened).
**Scope of review:** the gated Wave-3 record - the just-appended WAVE_LOG.md Wave-3 entry
(uncommitted, working tree), DECISIONS.md Q1/Q2 (PENDING), AUTH_EMAIL_BRIEF.md, STATUS.md
blockers - plus a full adversarial leakage audit of the entire branch diff vs main
(`git diff main...HEAD`, backend + frontend + migrations + tests + ci + TODO).
**Branch:** `fix/db-4-event-scoped-state-integrity` @ `74e920a` (Wave 4 closed); working tree
= docs-only edits (WAVE_LOG.md Wave-3 entry + parallel reviewer's untracked report file).
**Method:** whole-diff keyword sweep (`tenant_slug`, `LoginIn`, login, registration,
`(tenant_id, lower(email))`, `ix_app_users_email`, `AUTH_EMAIL`, `lower(email)`, `X-Tenant`,
`cookie_domain`, `0027`, slug) over every added/removed line; whole-file `diff` of
auth.py main vs HEAD; per-hunk reading of every backend file changed; byte-level spot-checks
of every fact cited in AUTH_EMAIL_BRIEF.md §1; cross-consistency check of the three
blocker records.

## Verdict: **SATISFIED** - the decision gate holds cleanly

0 blockers / 0 majors / 3 minors (all doc-staleness nits; none affects the gate, the login
contract, or any activation surface). The single failure mode of a gated wave - something
activation-adjacent shipping anyway - did not occur. Every keyword hit in the diff
classifies as Wave-2 event-scope predicates, Wave-4 DDL, test fixtures, or doc text.

## Findings

1. **F1 - Leakage audit: zero activation-adjacent changes on the branch.** Full-sweep
   results in the table below. Non-doc additions to the branch are exactly four files:
   `backend/migrations/0026_db4_constraint_hardening.sql` and the three DB-4 test files
   (`test_db4_catalog_integrity.py`, `test_db4_multi_event_isolation.py`,
   `test_db4_transitional_premerge.py`). No `0027_*` migration exists; no file in the diff
   touches `app.users` email semantics, `LoginIn`, login/registration endpoints, the
   tenant-resolution mechanism (`deps.py`, `tenancy.py`, `config.py` all untouched), or the
   frontend (zero frontend diff vs main).

2. **F2 - auth.py login path is byte-identical to main.** Whole-file diff of
   `backend/app/routers/auth.py` (main vs HEAD) contains exactly one hunk: the D-2 ORDER BY
   addition at the `/v1/me` membership query (`@@ -567,7 +567,11 @@`, the nine-site D-2
   site at ~:570), with SELECT list preserved verbatim - precisely as DECISIONS.md D-2
   prescribes. Region :60–140 (rate-limit keys, `LoginIn` at :60–62 - still only
   `{email, password}`, no tenant field - the login SELECT at :84–94, Argon2 dummy path,
   first-password claim, session/refresh issuance) is byte-identical. The only branch commit
   touching auth.py is `00ccff4` (Wave 2). Claim verified: nothing in the login path changed.

3. **F3 - The three blocker records are mutually consistent and match branch state.**
   - WAVE_LOG Wave-3 entry: "design/preflight only … No migration was authored for
     `(tenant_id, lower(email))`; no login/registration code path was changed in any wave" -
     verified true against the diff.
   - DECISIONS.md Q1/Q2: both **PENDING**; Q1 gates "Wave 3 activation: the
     `(tenant_id, lower(email))` unique index and any login contract change"; Answer log:
     "None yet". Consistent.
   - STATUS.md blockers: "Owner decisions pending … blocks Wave 3 activation and any login
     tenant-contract change; does NOT block Waves 0/2/4." Consistent.
   - The claimed future migration name `0027_users_email_tenant_unique.sql` does not exist;
     the highest migration on the branch is `0026_db4_constraint_hardening.sql`. Consistent.
   - The Wave-3 entry's "deliverables produced in Wave 0" claim is true:
     AUTH_EMAIL_BRIEF.md was committed in Wave 0 (`bc94980`).

4. **F4 - AUTH_EMAIL_BRIEF.md is complete and factually accurate (spot-checks all true).**
   It contains everything the owner needs to answer Q1/Q2: current state (§1), complete
   call-site inventory (§2: 6 production sites + adjacent, per-file test counts §2.2),
   tenant-resolution options (§3, incl. why the tenant-picker option enumerates and is
   rejected), duplicate/case/NULL preflight SQL (§4 a–e), recommended design with the hard
   deploy ordering (§5, item 7: login resolution BEFORE the unique index - "Flipping the
   index before the login change ships is the forbidden ordering"), and the six owner
   questions with recommended defaults (§6), plus the explicit cross-tenant-takeover risk
   statement (§7). Byte-level fact checks, all verified against HEAD:
   - login SELECT `… WHERE lower(email) = :e FOR UPDATE` + `.first()` at auth.py:84–94
     (the FROM/WHERE line is :88, matching the WAVE_LOG cite); verified verbatim.
   - admin.py:1191–1201 existing-account lookup (`WHERE lower(email) = :email FOR UPDATE`,
     not tenant-filtered in SQL; Python guard at :1221–1225) - verified verbatim.
   - `ix_app_users_email UNIQUE(email)` at 0001_init.sql:519 - verified (bare `email`,
     global, not lower/tenant-composite).
   - `app.tenants.slug VARCHAR(80) NOT NULL … UNIQUE (slug)` at 0001_init.sql:56–59
     (UNIQUE at :59) - verified.
   - Seed single tenant `'sdc-vitb'` (seed.py:721) - verified.
   - `LoginIn` has no tenant field at :60–62 - verified.
   - The brief's §1.3 surrounding cites (rate limits :81–82, register :249–297, refresh
     rotation, admin password reset :1399–1448) sample-checked accurate.

5. **F5 (minor) - STATUS.md "Current wave"/"Next action" sections are stale.** They still
   read "Wave 1 … in progress" / "Wave 0 sub-agents next", while the branch has Waves 1/2/4
   closed and the Wave-3 gated entry appended (STATUS.md last committed in Wave 1,
   `447e498`). The blockers section itself - the part that matters for this gate - is
   accurate and current. Recommendation: refresh the two narrative lines at the next docs
   commit.

6. **F6 (minor) - AUTH_EMAIL_BRIEF.md §4 preamble is stale vs the environment record.** It
   states "No local disposable DB exists in this workspace (checked: no postgres reachable
   at 127.0.0.1:5434…)", which was true at Wave-0 authoring time, but STATUS.md records real
   PostgreSQL 16.2 provisioned at 127.0.0.1:5434 since Wave 1. Harmless - §4 is framed as
   "the exact SQL to run in Wave 3 preflight" and remains the right preflight - but the
   preamble should be marked time-stamped or amended so the Wave-3 executor knows a
   (non-disposable) dev DB now exists and must not be used as the preflight target without
   a throwaway DB.

7. **F7 (minor) - wording tension: "delivered" vs "not yet sent".** WAVE_LOG Wave-3 says
   "owner packet delivered with this PR; no answers at wave time", while DECISIONS.md's
   packet header still says the packet "has NOT been sent yet as of this writing" (the
   DECISIONS status line was written at Wave-0/1 time and already survived a Wave-0 review
   alignment). The reconciling fact: PR #70 is OPEN and its body carries the six questions
   (WAVE_LOG Wave-1), so "delivered with this PR" is accurate for the PR channel; no owner
   ANSWER exists, and both records keep Q1/Q2 PENDING. The gate is unaffected either way.
   Suggest aligning the DECISIONS status line ("delivered in PR #70 body; answers pending")
   at the next docs touch.

8. **F8 (positive observation) - the tracker itself was hardened against leakage.** TODO.md
   (branch diff vs main) rewrites the DB-4 tracker item to say email tenant-scoping happens
   "only after resolving the corresponding login/tenant identity contract" - i.e., the
   gate is now encoded in the standing tracker, not just the wave docs. This is
   anti-leakage, the opposite of the failure mode under review.

## Leakage-audit table (entire `git diff main...HEAD`, every keyword classified)

| # | Surface / keyword | Hits in backend diff | Classification | Activation risk |
|---|---|---|---|---|
| 1 | `tenant_slug` | 0 | - | None |
| 2 | `LoginIn` / login payload | 0 in code (5 mentions, all inside AUTH_EMAIL_BRIEF.md design text) | design doc only | None |
| 3 | login endpoint (`login()`, auth.py:65–239) | 0 changes; region :60–140 byte-identical to main | - | None |
| 4 | new login/auth endpoints | 0 (routers/__init__, main.py, deps.py untouched) | - | None |
| 5 | `(tenant_id, lower(email))` | 0 in code; doc-only (brief §5 recommended design, gated on Q1/Q2) | design doc only | None |
| 6 | `ix_app_users_email` | 0 in code; 0001_init.sql untouched; migration 0026 never references `app.users` | - | None |
| 7 | `AUTH_EMAIL` | 0 in code; filename only | - | None |
| 8 | registration (auth.py `/auth/register` :249–297; admin.py participants :1139–1276) | 0 changes (admin.py not in diff; auth.py single D-2 hunk @:570) | - | None |
| 9 | `lower(email)` / `lower(u.email)` code lines | 0 added/removed lines in backend diff | - | None |
| 10 | `X-Tenant` / tenant middleware / `cookie_domain` | 0 (config.py, tenancy.py, deps.py untouched) | - | None |
| 11 | `tenant_id` | ~40 lines | all Wave-2 D-2 event-scope predicates + tenant-scoped membership guards + test fixtures (post-auth scoping, never login) | None |
| 12 | `register` | 1: migration-0026 HINT "Re-register the missing workers" | error-message text about execution-worker re-registration | None |
| 13 | `slug` | 1 added line: test_security_dependencies.py event-slug subquery `'fall-back-2026'` | Wave-2 test raw-SQL mirror (event slug, not tenant login) | None |
| 14 | migration 0026 contents | five objects: gt_revisions FK + unique (drop of subsumed ix), 2 execution FKs, partial review-queue index, one REVOKE | Wave-4 DDL, DDL-disjoint from users/email | None |
| 15 | seed.py | gt-before-app DELETE reorder only (Wave-4 FK integration) | reset ordering fix | None |
| 16 | frontend | zero diff vs main | - | None |
| 17 | TODO.md | tracker wording now REQUIRES login/tenant-contract resolution before tenant-scoping email | gate strengthened | None (anti-leakage) |
| 18 | ci.yml | adds 3 DB-4 test files to flow-and-workers shard | test wiring | None |

**Leakage-audit result: 0 activation-adjacent changes found across all 18 surfaces.**

## Conclusion

Wave 3 is correctly BLOCKED: its only branch content is the standing decision packet
(AUTH_EMAIL_BRIEF.md, complete and fact-checked) plus consistent PENDING blockers in
WAVE_LOG.md / DECISIONS.md / STATUS.md. The WAVE_LOG entry's self-claim "nothing
activation-adjacent is on this branch (verified by review below)" is hereby verified true.
The three minors (F5–F7) are doc-staleness nits to fold at the next docs commit; none
requires re-review of the gate itself.
