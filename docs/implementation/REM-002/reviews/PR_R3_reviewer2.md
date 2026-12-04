# PR final review round 3 — Reviewer 2 (routers / mounting / API authorization) — 2026-12-03

Fresh-context adversarial review, territory: routers, route-to-app mounting, API auth
boundaries. Diff base 841bb18...af87d85. Route tables built per router; manifests counted
programmatically; moved-code parity verified against main.

## Findings

[F-1] MAJOR — routers/execution.py:172-211: POST /v1/execution/submissions/{id}/
official-run-signature is an organizer/admin step-up operation (step_up_verified hard-fails
non-staff roles) yet lives in the participant router — registered ONLY on the public app,
absent from the staff app and from the gateway contract's staff-origin routing. An
organizer must send bearer + step-up password to the PUBLIC origin to release feedback —
exactly the credential-exposure pattern REM-002 eliminates. Zero frontend/script callers
(missing-integrations.md:32), low-risk relocation. -> FIXED: moved verbatim to
execution_admin.py (staff app); exact route tuple pinned forbidden on the participant
surface (config.FORBIDDEN_PARTICIPANT_ROUTES); inventories participant 78->77, staff
103->104; gateway contract + runbook updated.

[F-2] MINOR — routers/auth.py:249-254: POST /v1/auth/register (require_admin +
step_up_verified) rides the wholesale auth router mount onto the public participant app;
PLAN_REVIEW m1 flagged it and the resolution was implicit (inventory pin) — no decision
records the public-origin exposure and the startup scan is blind to admin-only handlers.
-> FIXED: register moved to a dedicated staff-only auth.staff_router mounted exclusively
by the staff app; exact route tuple pinned forbidden participant-side; dual-mount set and
gateway contract updated.

[F-3] MINOR — config.py iter_route_signatures + pinned inventory: under fastapi 0.165 lazy
includes, WebSocket candidates surface with an empty path and only the unprefixed
original_route, so the WS inventory entry pinned /workspaces/{id}/notify while the served
path is /v1/workspaces/{id}/notify; a privileged WS route (/admin/...) inside an included
router escapes the forbidden-prefix scan (startup would NOT fail closed). -> FIXED: the
walker composes the include prefix (include_context.prefix) for empty-path candidates;
inventory re-pinned to the served path; regression test proves a /v1/admin websocket is
flagged.

## Route audit table (at review time)

- participant app: 78 routes (67 router + framework/health) — matches pinned inventory.
- staff app: 103 routes (91 router + ops/flags + framework/health) — matches pinned
  inventory.
- dual-mount overlap: 22 routes, all inside _DUAL_MOUNT_ALLOWED_PREFIXES; handlers
  identical (same modules, no same-path/different-behavior pairs).

## Verified clean

- No wrong-app mounting; exactly two include_router call sites; no conditional/loop
  mounting; no Mount/Host/bare Router in app/.
- Moved-route auth parity vs main (admin_gt verbatim; workspace_admin/execution_admin
  identical dependencies; malpractice ingest verbatim).
- GT-freeness of the participant surface (AST allowlist + import-graph test); admin.py now
  GT-free; no GT leakage in responses (admin_gt listing excludes code_hash).
- No participant-triggered GT reads or staff-state mutation; startup fail-closed controls
  verified present and tested (except the WS blind spot, F-3).
- http_stack split correct; seed.py GT writes on gt_author with explicit init; hidden-test
  runner env scrub intact.

TERRITORY VERDICT: 3 findings (1 MAJOR, 2 MINOR).
