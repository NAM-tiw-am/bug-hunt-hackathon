# PR final review round 3 — Reviewer 1 (process isolation core) — 2026-12-03

Fresh-context adversarial review, territory: backend app wiring, config, DB engines, worker.
Scope: config*.py, db.py, db_gt.py, participant_app.py, staff_app.py, http_stack.py,
auto_submit.py, evaluator_worker.py, worker.py, evaluator*.py, gt_authoring.py,
.env.example, scripts/verify_split.py. Diff base 841bb18...af87d85.

## Findings

[F-1] MAJOR — participant_app.py:70-95 (+ config.py:366-406, 666-696, db.py:71): the
participant app never validates the ROLE of its DATABASE_URL_APP DSN. A GT-capable DSN
(legacy gt_admin / gt_reader / gt_author) under the allowed name boots the internet-facing
process with a live GT-capable pool; the pinning machinery exists (_dsn_role,
dsn_has_identity_override) but is called only by evaluator_worker and staff_app (GT side).
Fix: pin app_api + reject ?user= overrides in the participant lifespan. -> FIXED (PR R3)

[F-2] MINOR — worker.py:293-317: legacy main() initializes the GT engine with no identity
pinning (any role, user= overrides unrejected); documented residual D-004 but a live
unpinned GT path in shipped code. -> FIXED: gt_reader pin + override rejection (D-004
amendment).

[F-3] MINOR — staff_app.py lifespan pins only the GT DSN (gt_author); its app-schema DSN
is never role-checked (validate_app_dsn_for_production not called staff-side). -> FIXED:
admin_api pin + override rejection in staff_lifespan.

[F-4] MINOR — verify_split.py:166-174: boot/import subprocesses run with cwd=REPO_ROOT, so
the dotenv fail-closed channel scans REPO_ROOT/.env while the real app boots with
cwd=backend (systemd/Dockerfile) and scans backend/.env — the readiness evidence does not
exercise the deployed boot channel. -> FIXED: cwd=str(BACKEND).

[F-5] MINOR — verify_split.py:351-398: deploy-time DB probes are a subset of the grant
matrix (gt_reader write-denial only on gt_bugs; app_api GT-denial on 3 of 6 tables;
admin_api not probed at all). -> FIXED: full per-table matrix + admin_api probes.

## Verified clean (evidence in transcript)

- Participant import graph structurally GT-free (hand-checked every mounted router; app/
  routers __init__ empty; no dynamic GT imports).
- Fail-closed startup, no fail-open path; token-boundary env matcher sound; dotenv channel
  covered; names only, never values.
- Shared Settings carries no GT field; extra=ignore prevents stray parsing.
- No shared engine state across the boundary; db.py GT-free; db_gt.py has no default URL.
- Evaluator read-only against GT (all SELECTs); evaluator_worker identity-pinned.
- EVALUATOR_SPLIT dead (only the forbid-list entry remains).
- Hidden-test runner child env scrubbed to PATH/LANG/TZ/HOME.
- .env.example participant-safe; deployment wiring compliant; verify_split never prints
  secret values; route registry guard sound (resolves lazy includes, recurses Mounts).

TERRITORY VERDICT: 5 findings (0 CRITICAL, 1 MAJOR, 4 MINOR, 0 NIT).
