# PR final review round 3 — Reviewer 4 (deployment / frontend split / docs fidelity) — 2026-12-03

Fresh-context adversarial review, territory: deployment topology, frontend split,
spec-vs-reality drift. Diff base 841bb18...af87d85. Every doc claim cross-checked
against the code it describes.

Core spec check: the spec's central finding is genuinely fixed — compose api carries NO
DATABASE_URL_GT / EVALUATOR_SPLIT; worker is evaluator_worker.py on evaluator_app +
gt_reader; staff-api admin_api + gt_author with no published port; fail-closed startup
covers env names, dotenv channel, forbidden modules and route prefixes. All findings
below are docs-fidelity drift and scan-enforcement gaps, not boundary violations.

## Findings

[F-1] MAJOR — docs/GROUND_TRUTH_ISOLATION.md: the canonical GT-isolation doc still
described the pre-split role model (§2: gt_admin-only gt schema; §7.2: "gt_admin can read
and write all of app (by design: the evaluator...)"), the opposite of the shipped
evaluator_app/gt_reader matrix; status header 2026-11-22. -> FIXED: §2 rewritten to the
seven-role model with DB_ROLE_MATRIX.md as source of truth; §7.2 rewritten around
evaluator_app + frozen gt_admin; header bumped.

[F-2] MINOR — DEPLOYMENT_RUNBOOK §1 step 1: "Creates roles app_api / gt_admin /
scheduler" — stale, dev_db.sh now creates seven roles (its own echo says so). -> FIXED.

[F-3] MINOR — DEPLOYMENT_RUNBOOK §1 step 5: "proxying /v1 and /health to 8100" — vite
now also proxies the staff families to 8101. -> FIXED (step 5 + dev:staff noted).

[F-4] MINOR — GROUND_TRUTH_ISOLATION.md stale code references: §2 "Wave 2 moves them to
a dedicated admin_gt.py" (it IS there since Wave 2); §5 "only admin.py uses it"; §3
"routers/admin.py" timing rules; §6.2 run commands without --staff-base (the documented
command fails against the documented stack). -> ALL FIXED.

[F-5] MINOR — SECURITY_ARCHITECTURE §12: "(app_api, gt_admin) ... keep the two roles
distinct" — stale two-role model in the D1 secrets section; §13 updated but §12 and the
2026-12-02 header were not. -> FIXED: seven-role per-process pairs + DSN pinning noted;
header bumped.

[F-6] MINOR — SYSTEM_ARCHITECTURE (header bumped by this PR to 2026-12-05): "migrations
0001 through 0011" (directory has 26 files) and "29 source files under frontend/src/"
(137). -> FIXED.

[F-7] MINOR — chrome.tsx policy-vs-enforcement gap: the shared chrome comment says "the
CI participant-artifact scan greps the built bytes for staff markers" but the shared
graph still ships staff route targets (homePathFor -> '/review', '/admin') and role
labels, none of which the MARKERS list bans. -> FIXED: staff path branches moved to the
staff-only src/staff/paths.ts (staffHomePathFor); shared homePathFor returns '/' for
staff roles (participant SPA has no staff routes); AdminLogin uses the staff-only
helper; chrome comment now names the exact enforced marker list; quoted "/review" and
"/admin" literals added to MARKERS (verified: build clean, scanner self-test all-pass).

[F-8] MINOR — DB_ROLE_MATRIX.md: line 5 claims all seven role passwords sync from env in
the bootstrap scripts (dev_db.sh syncs only the four Wave-3 roles); the worker.py row
still presents a live gt_admin-consuming "transitional" process under a FINAL (Wave 3)
header. -> FIXED (row rewritten: legacy, unwired since Wave 4, identity-pinned gt_reader
pending D-004 deletion).

[F-9] NIT — docs/audit/frontend/route-and-page-inventory.md: "staff 102 signatures" vs
the committed 103. -> FIXED (and counts updated to 76/104 after the PR R3 relocations).

[F-10] NIT — run_dev.sh: participant launch strips only DATABASE_URL_GT/_ADMIN while the
matcher also rejects EVALUATOR_SPLIT, GT_*_PASSWORD and any *GT* token; comment
overstates. -> FIXED: GT password vars added to env -u; comment states the retired
acknowledgment variable fails closed at app boot (the guard bans its string in
manifests, so it is deliberately not named).

[F-11] NIT — ci.yml step name "65% gate" vs --fail-under=80. -> FIXED (renamed 80%).

## Deployment env matrix (verified compliant)

compose api (app_api, 5 vars, no GT) / staff-api (admin_api + gt_author, no published
port) / worker (evaluator_app + gt_reader) / db-init (privileged one-shot, restart:no,
cap_drop ALL); systemd units (split env files, no inline GT Environment=, loopback
8101); Dockerfile (participant entrypoint default, no GT ENV); run_dev.sh (correct
pairs); CI e2e stack (per-process pinned DSNs). ALL spec-compliant.

## Verified clean (spot-checks)

STATUS/WAVE_LOG/ARCHITECTURE claims: route inventories match committed frozensets;
EVALUATOR_SPLIT dead-code test exists; guard counts match; Wave-3 grant blocks
byte-identical across scripts (diff-verified); EVIDENCE.md honest; CI_CD_PIPELINE.md
matches ci.yml; ONBOARDING/TESTING_STRATEGY/RELEASE_PLAN/KNOWN_GAPS/PRODUCT_SPEC
accurate; e2e_journey really probes staff 404s on the participant base; verify_split
check [f] does not skip admin.html.

TERRITORY VERDICT: 11 findings (1 MAJOR, 7 MINOR, 3 NIT).
