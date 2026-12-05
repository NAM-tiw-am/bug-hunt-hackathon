> **Status update (2026-12-02, main @ 238450f).** Steps 1-3 (AUD-001/002/003-routing), 5, 6, 9, 10, 11, 12 and the P2 docs batch landed — see the closure table in `issue-registry.md`. DEC-2 was DENIED (both repository options must be prepared), DEC-3/6/7 approved (`discovery/confirmed-decisions.md`). Remaining order: AUD-003/004 (P0) → Option-B GT build (DEC-2) → handbook rewrite (DEC-3) → role-matrix + reviewer separation (DEC-6) → AUD-008/009 → AUD-038 process split → the P2/P3 lists in the registry.

# Remediation Roadmap / Human Decisions / Verification Status — Round 2026-12-01

## Remediation roadmap (order)

**P0 — do before any rehearsal** (~1 day):
1. AUD-001 delete fake password-reset twin + route real Participants page (App.tsx:31,174), quarantine mock admin twin behind dev flag. Test: e2e click-path on admin console.
2. AUD-002 fix L3/L4 scoring: create award claims for artifact levels in evaluator_level.py:127-144 and pay them in apply_review_outcome (evaluator.py:412-419); accept functional_test kind in admin.py:2087-2093. Test: L3 artifact accept → ledger rows > 0.
3. AUD-004 wire admin_levels.py bootstrap family into the real Dashboard.
4. AUD-003 (folded into 1).

**P1 — event-day essentials** (~1 day):
5. AUD-005 duplicate branch in apply_review_outcome (refund/revoke prior auto-award) + test.
6. AUD-006 Option B: plant bugs or remove from repo-options until scoreable (owner decision DEC-2).
7. AUD-007 rewrite PARTICIPANT_HANDBOOK/COMPETITION_RULES to the four-level flow; delete the worked-example answer (lines 117-134).
8. AUD-008 add `audience` to AnnouncementIn + FE selector already sends it.
9. AUD-009 relax state.py:84,136 filter to include kind='level' stages.
10. AUD-010 promote scripts/four_level_journey.py (this round, on the audit branch) to a maintained e2e; finish its release-barrier sequencing.
11. AUD-011 seed guard (env/DSN check or --yes flag). 12. AUD-012 token storage fix (BroadcastChannel or tokenless signal).

**P2 batch:** docs-drift afternoon (AUD-025: Argon2 params, dep-scan, coverage 65↔85 decision DEC-4, shard count 8, Landing "ten defects"); AUD-013-024 per architecture/security report priorities. **P3:** dead exports, stale comments.

## Human decisions required (full format in discovery/question-bank.md)

- **DEC-1** Mock admin twin: delete vs dev-flag vs wire-real. **Recommend: wire real pages (endpoints exist+tested), delete mock store.**
- **DEC-2** Option B unscoreable: plant 22-bug variant B vs block lock vs keep-as-trap. **Recommend: block B at lock until scoreable.**
- **DEC-3** Handbook answer leak + v1-flow docs: full rewrite scope. **Recommend: rewrite to four-level, drop worked example.**
- **DEC-4** Coverage gate: enforce 85 (raise real coverage) vs document 65. **Recommend: document 65 today; raise later.**
- **DEC-5** localStorage token: BroadcastChannel vs tokenless-signal. **Recommend: tokenless signal + cookie refresh.**
- Plus DEC-6..8 in question-bank (reviewer separation-of-duties enforcement; missed-level recovery endpoint; e2e scope).

## Verification status (this round, real runs)

| Check | Result |
| --- | --- |
| gh repo state / PR 64 | MERGED 2026-11-29 by owner; 12/12 CI pass; 0 open comments; summary comment posted |
| CI on main HEAD 2d0da04 | green (latest runs success) |
| migrations on PG17 | 19/19 applied |
| seed --reset | OK (fresh dev data) |
| API + worker boot | /health + /readyz 200, worker leader lock acquired |
| repo e2e_journey.py | **96/96 PASS at the audited commit** (46 v1-loop plus 50 four-level after the AUD-010 extension; the run recorded in this row predated the extension at 46/46). on the split stack the CI job runs under its capability-based name "Backend e2e journey (live stack)" (renamed 2026-12-04 because hardcoded counts drift as checks are added; the branch-protection required-check string was flipped to the new name the same day, per the ci.yml note), running 105 participant-journey checks plus 177 four-level checks per the EXECUTIVE-SUMMARY recorded run |
| full backend suite (PG17) | **695/695 PASS** (484s) |
| frontend build/lint/tests | tsc+vite OK, oxlint 0 errors, **100/100 tests** |
| custom four_level_journey.py | 104/130; residual failures = script's release-barrier sequencing, not app defects (all review items closed in DB at end; REM-006 barrier working as designed) |
| pure-level /v1/config filter | **defect confirmed at runtime** (empty result on level-only event) → AUD-009 |

## Question bank

Maintained at `discovery/question-bank.md` (8 decision questions, code-grounded). Confirmed decisions: none yet this round (all DEC items await owner).
