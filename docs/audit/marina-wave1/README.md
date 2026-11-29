Status: adjudicated and fixed 2026-11-29 on branch `fix/papyrus-reference-wave1-findings`. All 35 reported items were revalidated against the current tree before changes were made. Verification results are recorded at the end of this file. This is a working record for this branch, not a claim that every reported item was a real defect.

# Marina, Wave 1 findings

## Scope

Four review reports produced on 2026-11-29 were supplied by the reviewer as the four most recent download files. They are archived verbatim under `source/`:

| Source file | Scope |
| --- | --- |
| `source/MASTER_BUG_LIST.md` | Consolidated list of 35 findings (M1 to M35) from seven parallel chunk reviews |
| `source/C1-foundation-persistence-review.md` | Server wiring, config, DB client, migrations, schema, seeds |
| `source/C3-domain-middleware-serializers-review.md` | Domain helpers, HTTP middleware, serialisers |
| `source/C4-auth-admin-profile-search-worker-review.md` | Auth, admin, profile, health, search, digest worker |

All reports target the clean Node application that was called `papyrus-reference/` at review time and is now `challenge-app/`, branded Marina. Reports were produced with live probes against Node v24.22.3; this workstream used Node v22.23.4. Line numbers in the source reports are baseline-relative and may have moved.

## Adjudication policy

The source reports are pre-adjudication output from agent reviewers and were not accepted as facts. Four independent verification passes re-read the current code and reproduced claims with probes where feasible. Only reproducible defects with a sound contract basis were fixed. Findings that were intentional behaviour, stale documentation, unreachable states, or unprovable edge cases were not fixed, and the reason is recorded below.

## Outcome summary

Of 35 reported items, 26 were confirmed and fixed, 3 were partially confirmed with the confirmed part fixed, and 6 were refuted or intentional.

| ID | Reported severity | Verified outcome |
| --- | --- | --- |
| M1 | High | Confirmed, fixed: pagination offset now reaches SQL |
| M2 | High | Confirmed, fixed: case-insensitive title sort with id tie-break |
| M3 | High | Confirmed, fixed: trigger guarantees strictly increasing updated_at |
| M4 | Medium | Confirmed, fixed: unknown note id on tag attach returns 404 |
| M5 | Medium | Confirmed, fixed: 5xx never echoes a driver code |
| M6 | Medium | Confirmed, fixed: legacy databases run pending migrations before schema.sql |
| M7 | Medium | Confirmed, fixed: migration DDL matches current schema, including FK actions |
| M8 | Medium | Confirmed, fixed: digest drain is atomic with rollback on error |
| M9 | Medium | Confirmed, fixed defensively: null note author skips notification |
| M10 | Medium | Confirmed, fixed: malformed cookie values no longer throw |
| M11 | Low-Medium | Confirmed, fixed: null-prototype sort map falls back safely |
| M12 | Low | Refuted: timing gap exists but register 409 already discloses account existence, so no new signal |
| M13 | Medium | Partial: request_id and strict env parsing fixed in code; admin 403, digest recipient note, migration 004 note and 30-second floor corrected in docs |
| M14 | Low | Confirmed, fixed: database file default now lives in config/default.js and is consumed by db/client.js |
| M15 | Medium | Refuted: no documented length contract, and empty strings are exercised as valid in the shipped tests |
| M16 | Medium | Confirmed, fixed: strict positive-integer parsing for id parameters |
| M17 | Low | Refuted: string coercion stays inside the documented length-only contract and has no security impact |
| M18 | Medium | Intentional: communal tagging is encoded in the shipped test; no owner check or detach route is promised |
| M19 | Low | Intentional: the contract is an exact add or remove action, so case or whitespace variants fall to the documented default |
| M20 | Low | Confirmed, fixed: the non-failing tc:l1 script was removed |
| M21 | Low | Partial: dead export removed, expired sessions purged, raw SQL moved into db/queries, cascade and server error handling added; re-login revocation and the empty comments list are intentional |
| M22 | Critical | Confirmed, fixed: admin overview escapes user-authored titles before innerHTML |
| M23 | High | Confirmed, fixed: session resolves before the initial render and on logout |
| M24 | High | Confirmed, fixed: comment submit checks status, keeps the draft and caps length at 2000 |
| M25 | Medium | Confirmed, fixed in the frontend: detail page derives bookmark state from GET /api/bookmarks; backend contract was already correct |
| M26 | Medium | Confirmed, fixed: profile route uses the api wrapper and checks status |
| M27 | Medium | Confirmed, fixed: list, search and bookmark routes check status and router catches rejected renders |
| M28 | Medium | Confirmed, fixed: submit buttons are disabled while a request is in flight |
| M29 | Low | Refuted: the sink is latent but current browsers percent-encode the angle bracket in location.hash, so no vector executes |
| M30 | Low | Confirmed, fixed: router facade writes are generation-guarded so stale renders cannot overwrite newer route containers |
| M31 | Low | Confirmed, fixed: short() truncates by code point and respects the maximum length |
| M32 | Medium | Confirmed, fixed: smoke test no longer compares the second-granularity uptime field |
| M33 | Medium | Confirmed, fixed: test helper resets the shared database before each test |
| M34 | Medium | Addressed: regression tests added for the confirmed defects and the listed coverage gaps |
| M35 | Low | Partial: FK cascade, listen error handler, SIGTERM shutdown, expired-session purge and cache busting added; page-limit clamp and dead client exports left as designed |

## Open questions from the source reports

Not treated as findings. Recorded here for completeness: ASCII-only LIKE case folding versus the documented case-insensitive claim; note title and body caps versus comments and tags; the notes-list second limit clamp; updated_at strict monotonicity over HTTP; environment parsing fallbacks; session purge and re-login revocation.

## Review follow-up

A second, independent review of the fix branch confirmed most changes and surfaced further defects. These were verified and corrected in a follow-up commit:

- Legacy migration transactions: the upgrade loop now commits atomically, recovers an interrupted staged table, and rebuilds `digests` so its cascade matches a fresh database.
- Route contracts: `GET /api/tags/:tagId/notes` now uses strict integer parsing, and the catch-all 404 carries `request_id`.
- Robustness: oversized page numbers clamp to a safe integer, asset versions are substituted from `package.json` at serve time, and shutdown handles SIGINT and SIGTERM with a bounded fallback.
- Test quality: the smoke comparison remains strict without the second-boundary flake, and new assertions cover session purging, the 429 envelope, search tie-breaks, migration parity and pagination bounds.
- Challenge build: the restricted injection manifest patch anchors were refreshed to match the corrected reference tree, preserving every planted defect. The build pipeline passes patch application, leakage lint, anchor resolution and the hidden-test red/green gate. Its final `test:all` reporter-parsing gate also fails on untouched `origin/main` in this environment and is recorded as an environment limitation, not a claim about this branch.

The reviewer's login timing observation was not adopted. It was already adjudicated as M12 and refuted: the documented register 409 discloses account existence, so the timing difference adds no new signal.

## Verification

Run on Node v22.23.4 from `challenge-app/` after all changes:

- `npm test`: 63 tests, 63 pass, 0 fail.
- `npm run smoke`: 1 test, 1 pass, 0 fail.

Additional probes executed during adjudication, fixes and review covered legacy database upgrade and crash recovery, same-millisecond edit timestamps, digest rollback, configuration parsing, pagination pages, malformed cookies, sort prototype keys, strict id parsing, the admin escape path, and server shutdown.

The challenge build was run in an isolated copy of the repository. Patch application, leakage lint, anchor resolution and the hidden-test red/green gate completed successfully. Its final `test:all` reporter-parsing gate did not pass in this environment; the same gate fails on untouched `origin/main`, so it is recorded as an environment limitation and not as evidence about this branch. No capacity, performance or security claim is made beyond these observations.
