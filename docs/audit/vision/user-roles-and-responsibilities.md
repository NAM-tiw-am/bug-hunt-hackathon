# User Roles and Responsibilities

Agent 1 (Event Vision and Product Discovery), round 2026-12-01, repo @ `0342434`.
Roles confirmed from code first (backend/app/deps.py, routers), then responsibilities from the docs, then gaps.

## 1. Confirmed roles from code

The role vocabulary is exactly four strings, read from `app.users.role` on every request (backend/app/deps.py:87-117, `Principal` at :68-84):

| Role | Code evidence (guards) | Seeded accounts (backend/seed.py:480-485) |
| --- | --- | --- |
| `participant` | `require_rules_accepted` only gates participants (deps.py:150-181); frontend guards RequireRole roles=['participant'] (frontend/src/App.tsx:82, 95, 106, 125) | p1..p4.team1@, p1..p5.team2@example.com (seed.py:673-685) |
| `reviewer` | `require_staff()` = reviewer + organizer + admin (deps.py:129-135) — reviewers share the staff family; frontend /review guard roles=['reviewer'] only (App.tsx:145) | reviewer1@, reviewer2@example.com |
| `organizer` | `require_organizer()` = organizer + admin (deps.py:144-147); step_up_verified limited to organizer/admin (deps.py:194-216) | organizer@ (Kalpesh Parashar), organizer2@ (Aashish Prasad) |
| `admin` | `require_admin()` (deps.py:138-141) | admin@example.com ("Platform Admin") |

Cross-cutting: every authenticated route resolves a `Principal` with tenant scoping (`tenant_id` server-derived, deps.py:77-84, REM-001). There is **no `team_lead` role** — lead is a flag on membership (`app.team_members.is_lead`, flow.py:383-395: explicit flag, else lowest joined_at fallback).

## 2. Responsibilities per role

### Participant (incl. the implicit "team lead" distinction)

- Follow the four-level flow; accept rules; work only inside the challenge app on their own machine (docs/COMPETITION_RULES.md §3, §9).
- File reports/flags through the level submit path; keep receipt codes as dispute anchors (PARTICIPANT_HANDBOOK.md:182-188).
- **Team lead additionally**: locks the repo option exactly once (levels.py:588-589 "Only the team lead can lock the repository option."), with the lead-no-lock policy choosing who unblocks a stuck team (EVENT_FLOW.md:103-107).
- Cannot: see verdicts pre-release, probe evaluation with template reports, use AI tools, share findings (COMPETITION_RULES §5, §9).
- Session hygiene: 2 concurrent sessions, per-session revoke (PRODUCT_SPEC:169-172, 332-340).

### Reviewer

- Decides verdicts within the rubric only; does not configure the event, does not see raw GT, does not release results, does not adjust scores (REVIEWER_HANDBOOK.md:18-27).
- Reproduce before deciding; six decision types; five rubric axes (REVIEWER_HANDBOOK.md:60-131); claim discipline (10 min) and conflicts of interest (§5).
- Code: review.py claim/decision require holding the current claim (REVIEWER_HANDBOOK.md:51-53; review.py:288-420), queue is staff-wide, decision notes are audit-visible.

### Organizer

- Owns the event run: lifecycle, stage control with reason codes, announcements, readiness gate, time adjustments, pause/resume/extend, dispute resolution with ledger corrections, exports, test-result recording (EVENT_OPERATIONS_PLAYBOOK.md §3-§9).
- Code authority: everything behind `require_organizer()` in admin.py/admin_levels.py; step-up-gated sensitive operations (deps.py:194-216, 300 s window).

### Admin (platform admin)

- Everything organizers can, plus: staff registration (auth.py:249-295), participant password resets (admin.py:1300), manual ledger adjustments with reason (admin.py:2905-2959, "admin role only; organizer role cannot", SCORING_MODEL.md:258-259), feature flag flips (admin.py:3038), malpractice penalties (admin_malpractice.py:496 `require_admin`), integrity scan (admin.py:3073).

## 3. Gaps in the role model

1. **No explicit team-lead role/permission surface.** "Lead" is `is_lead` on membership, enforced only inside POST /v1/team/repo-lock (levels.py:588). The frontend never surfaces lead-specific UI (grep for repo-lock in frontend/src finds only api-levels.ts:325 and LevelGuide.tsx read-only checks), and the lead-no-lock production policy is an open owner decision (KNOWN_GAPS item 6). If the lead's laptop dies mid-lock, only the organizer override endpoint (admin_levels.py:40-132) can unblock the team — the participant-side auto policy (`auto_after_grace_s`) is implemented but its production default is undecided (EVENT_FLOW.md:103-107).
2. **`require_staff()` admits organizers and admins into the reviewer queue** (deps.py:129-135). The frontend /review guard is reviewer-only (App.tsx:145), but the API lets an organizer claim and decide review items — reviewers' "decisions are recorded under your account" accountability (REVIEWER_HANDBOOK.md:33-34) is not mirrored by a separation that blocks organizer self-review. Reviewer handbook declares this a non-goal ("reviewers do not configure"), the code allows the overlap.
3. **Floor proctors, event lead, review lead, infrastructure lead** — the playbook's roles on the day (PLAYBOOK.md:12-22) have **no platform roles**; they are procedural people mapped onto organizer/admin accounts. Registration desk, proctor counts, and the unsupported-device table (PLAYBOOK §1a, §7) are entirely offline responsibilities with no tooling.
4. **No participant self-service at all** (by design): password change/reset admin-only (PRODUCT_SPEC:344-347, 489-491); team join is organizer-managed (PRODUCT_SPEC:493); accommodations travel through organizers (COMPETITION_RULES.md:229-241). This concentrates day-2 load on exactly two organizer accounts in the seed (organizer@, organizer2@) plus admin@.
5. **No disqualification role/state**: disqualification is membership removal (PLAYBOOK:314-323; PRODUCT_SPEC:496-500), so the audit trail records removal but nothing marks "disqualified" — the "organizers decide per the published rules" step (COMPETITION_RULES §10) has no dedicated recorded decision object beyond the audit entry.
6. **`require_rules_accepted` gates only participants** (deps.py:158: `if p.role != "participant": return`) — staff skip the rules contract, which is coherent (they are not competing), but it also means staff accounts are never shown a conduct acknowledgment surface.
7. **Tenant scoping exists but only one tenant is ever exercised** — Principal carries tenant_id and REM-001 is enforced everywhere, yet the seed creates a single tenant with all roles; multi-tenant operation is untested surface, not an event-day need (fine for a one-club event, worth knowing when cutting scope).
