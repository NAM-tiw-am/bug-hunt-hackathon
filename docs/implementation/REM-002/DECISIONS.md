# REM-002 / AUD-038 — Decision Log

Format: question → context → recommendation → decision (with date). Decisions are never overwritten; superseding decisions are appended.

## D-001 — Owner clarification packet (spec §12) — 2026-12-03

Sent/recording the packet. Owner (Devansh) answers pending. Program proceeds on safe, reversible defaults below; deployment-gated items stay closed until owner confirms. Per spec §2: do not pause inventory/tests/documentation on answers.

| # | Question (spec §12) | Recommended default (IN EFFECT unless overridden) | Gate affected |
|---|---|---|---|
| 1 | Admin host / identity proxy (Cloudflare Access) | Distinct admin hostname behind Cloudflare Access; if unavailable pre-D1, smallest equivalent = second tunnel route with Access; staff API bound to 127.0.0.1 | Wave 4 gateway wiring; production cutover |
| 2 | Staff + GT authoring: one process or third | ONE staff/admin API process; GT-authoring endpoints inside it, using separately scoped `gt_author` credential | Wave 2 |
| 3 | Frontend delivery | SEPARATE participant and staff build artifacts/entries; no lazy chunks on participant origin | Wave 4 |
| 4 | Existing deployment migration | Inventory-first, planned maintenance-window cutover (WAVE_PLAN §5); never silently keep old bypass | Production cutover |
| 5 | Role naming/retirement | New roles `admin_api`, `evaluator_app`, `gt_reader`, `gt_author`; reuse `app_api` for participant API (grants already minimal); retire `gt_admin` + dormant `scheduler` in Wave 5 after migration + rotation + owner sign-off | Wave 3 (creation), Wave 5 (revocation) |

## D-002 — Architectural decisions taken within approved scope — 2026-12-03

1. Two app factories (`participant_app.py`, `staff_app.py`) + shared `http_stack.py`; transitional `main.py` shim keeps EXACT current production gate semantics (EVALUATOR_SPLIT) until Wave 4 deletes it — no new production deploy cliff (plan-review B3).
2. Staff route ownership = explicit route table (incl. `POST /v1/execution/jobs/{id}/cancel`, all `/v1/testing/*`), NOT prefix families (plan-review B1). Composite test client dispatches by matching the staff app's actual registered routes.
3. `POST /v1/malpractice/events` is participant-side telemetry; moves to `routers/malpractice_events.py` (participant app only). 7 admin incident routes stay staff-only (plan-review B2).
4. `db_gt.py` with init-injected engine (`init_gt_engine(url, application_name)`); `gt_session()` raises `RuntimeError` unless initialized. `db.py` keeps zero GT symbols.
5. Three settings objects: `app.config` (participant-safe; NO `database_url_gt`/`database_url_admin`/`gt_credential_required`/`evaluator_split_acknowledged`), `config_staff.py` (adds GT URL → gt_author DSN), `config_evaluator.py` (adds GT URL → gt_reader DSN). Seed takes explicit URL params.
6. No dev bypass: participant app fails closed on forbidden env names in EVERY environment. Dev runs split processes via run_dev.sh.
7. Hidden-test runner (`POST /v1/levels/{n}/tests/run`) stays participant-side (flagged, gate-checked) with env allowlist (`PATH`, `LANG`, `TZ`, `HOME`) for the child process. Moving it into the evaluator = out of scope, noted as future option.
8. `/v1/auth` and `/v1/leaderboard` mounted in BOTH apps (staff log in on their own origin; leaderboard staff branch is JWT-role server-side, no GT).
9. Wave 1 CI `process-isolation` job is REAL (no-DB test_process_isolation.py), not a placeholder (plan-review M10).
10. CI trigger NOT corrupted (`branches: [main]` verified at byte level) — no fix task (plan-review M11).
11. `evaluator_app` write set derived from full worker trace incl. leader-cycle execution/artifact tables + audit schema grants for all writing roles (plan-review M4/M5).
12. Rollback invariant (global): NO rollback step may restore a GT credential or env var to the participant process (plan-review M8).

## D-003 — Open decisions awaiting owner

- systemd single-host: staff API on 127.0.0.1:8101 is same-VM reachable from the participant process; mitigation options (firewall/network namespace) or explicit residual-risk acceptance (plan-review M9). **Resolved 2026-12-05 by the PR #71 review follow-ups; see the resolution paragraph below.**
- Production cutover date + whether any live/staging environment currently runs the combined API (spec §12 Q4).
- `gt_admin`/`scheduler` revocation sign-off (Wave 5).
- Admin hostname availability (Cloudflare Access) before D1.

**Resolution of the loopback item (2026-12-05, PR #71 review finding 1, P1):** closed in code and manifests by this PR, no owner action required unless the deployment cannot apply the ruleset. The three systemd units now run as distinct OS identities (`bughunt-api`, `bughunt-staff`, `bughunt-worker`; created by `deploy/systemd/setup-service-users.sh`, shared only through the `bughunt-data` artifacts group) with `ProtectProc=invisible`, so a compromised participant process can no longer read a sibling service's `/proc/<pid>/environ` at all, and `deploy/firewall/staff-api-isolation.nft` adds an owner-matching nftables rule (inet filter output chain, `meta skuid` for the participant and evaluator users) that drops their loopback connections to 127.0.0.1:8101, so they cannot call the staff API either. The admin-origin reverse proxy (root/www-data) is deliberately not matched. `deploy/firewall/README.md` documents install, persistence, verification probes and the fallback for deployments that cannot load nftables rules: explicit residual-risk acceptance recorded by the owner HERE, with the Cloudflare Access gateway (D-001) as the compensating control. The compose-network variant of this residual risk (the `api` container reaching `staff-api` on the shared compose network) remains open as before; it needs compose network segmentation, which is out of scope for this PR. The other bullets above (cutover date, legacy-role revocation sign-off, admin hostname) remain open.


## D-004 — worker.py legacy main() retirement — 2026-12-05 (W5-R1-a MINOR-2)

`backend/worker.py` still ships `main()`, the legacy combined entrypoint (accepts any DSN roles, holds GT). No manifest (compose/systemd/run_dev/CI/Dockerfile) references it since Wave 4; `evaluator_worker.py` is the only worker entrypoint, identity-pinned to evaluator_app + gt_reader. The `main()` function remains because `test_evaluator_worker_validates_gt_dsn` and dev muscle-memory use it, and its removal is a behavioral deletion best taken with the legacy-role revocation (D-001 Q5 / Wave 5 owner sign-off) rather than piecemeal.

**Decision (recorded, pending owner confirmation):** keep `worker.py` as a dev-only library + legacy entrypoint until the gt_admin/scheduler revocation sign-off; then delete `main()` (keep `run_loop`), update its test, and add a guard-script entry refusing any new manifest reference to `worker.py` as an entrypoint. Interim guard: `scripts/check_no_evaluator_split.sh --compose-check` already asserts the compose worker entrypoint is `evaluator_worker.py`.

## D-005 — Receipt-key family on its own root secret (vs. shared JWT root)

**Raised:** REM-002 comprehensive review (finding H-1, 2026-12-03). The evaluator worker consumes `JWT_SECRET` because the receipt-code key family (`security.receipt_code`) derives, via the per-family HKDF machinery, from the same root secret as the auth JWTs. Two consequences: (a) the worker — a process with no HTTP surface and the narrowest DB identity — must carry the platform's auth root; (b) rotating the auth root requires touching the worker env file.

**Decision (recorded, pending owner confirmation):** ship the direct fix now (worker env carries `JWT_SECRET` in compose, systemd docs and `backend/.env.example`; guard requires it; a regression test boots the worker under `ENVIRONMENT=production`). The structural option — give the receipt family (and only it) its own root secret with fallback to `jwt_secret` for v0 compatibility, then drop `JWT_SECRET` from the worker env — is deferred to the owner because it changes the rotation/ops contract for every deployment. Revisit together with D-004 (worker entrypoint retirement): both touch the worker env contract.

**Decision (updated 2026-12-05, PR #71 review: the deferred structural option is RESOLVED and shipped by this PR):** the verification-plane key families (receipt, flag, ip, audit-chain, execution-receipt) now derive from their OWN root secret, `VERIFICATION_SECRET`, carried by all three services (the worker MINTS receipts; the APIs verify them), while the two portals keep separate signing roots: `JWT_SECRET` (participant tokens only) and `JWT_SECRET_STAFF` (staff tokens only; PR #71 review F2). The worker environment (`bughunt-worker.env`, the compose `worker` block, and `scripts/run_dev.sh`) no longer carries `JWT_SECRET` AT ALL, so a worker compromise can no longer touch any token-signing root, and rotating an auth root no longer touches the worker env file. Both new secrets are REQUIRED in production (the config gate fails closed; `config.py` keeps empty-value fallback to the legacy jwt-root derivation for v0 compatibility, so existing receipts, flag hashes, IP hashes and chain links keep verifying across the switch). Rotation contract: `JWT_SECRET` and `JWT_SECRET_STAFF` rotate independently per portal; `VERIFICATION_SECRET` rotates in all three env files in one window. The staff env file gains `JWT_SECRET_STAFF` and drops plain `JWT_SECRET`; see DEPLOYMENT_RUNBOOK §6.0.
