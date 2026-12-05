# AGENTS.md - working rules for AI agents and engineers on this repo

This file governs any AI agent or human contributor working in
`bug-hunt-hackathon/`. Read it before writing code.

## Identity and naming

- The product is **Bug Hunt CTF**. The event is **Fall Back** (Software
  Development Club, VIT Bhopal University). Keep the names distinct.
- **Echelon is out of scope.** It must not appear in product, UI, routes,
  copy, data, or new documentation.
- The submitted proposal PDF is immutable. The proposal's facts (6 December
  2026, 180 minutes, offline, teams of 4-5) are the official preset; the
  platform preset in `backend/seed.py` mirrors them.

## Trust rules

- The GitHub token for this repo is a secret: read it only from the user's
  upload store or an environment variable; never paste it into source,
  `.env.example`, shell history, markdown, logs, screenshots, or commits.
- RESTRICTED material lives outside the participant tree: `organizer/`
  (`gt-manifest.json`, `injection-manifest.json`, `answer-key.md`,
  `sidequest-plaintext.json`, `flag-1-plaintext.json`, `sidequest-pack/`,
  `hidden_tests/`) and `scripts/challenge_content.py`
  (defect authoring source). Never ship any of it to participants, the
  participant API, or any frontend bundle; the leakage lint in
  `scripts/build_marina_challenge.py` enforces this on every rebuild. The
  platform seed ingests the participant file list from
  `challenge-app/PARTICIPANT_FILES.json` (itself a generated artifact) and the
  ground truth from `organizer/gt-manifest.json`.
- Flag plaintexts are never committed. The side quest codes and FLAG-1 are
  generated at packaging time into gitignored organizer-only manifests and
  stay off the repository; the build-time hash manifest
  `organizer/sidequest-flags.json` (HMAC hashes plus a secret fingerprint, for
  local ops verification only) is likewise gitignored and untracked. See
  `docs/PACKAGING_FLAG_GENERATION.md`;
  `scripts/flag_hygiene_lint.py` fails on committed plaintexts or encoded
  fragments.
- Demo credentials in `backend/seed.py` are dev-only. Before any real event,
  replace them and rotate `JWT_SECRET` via environment configuration.

## Engineering invariants (do not break)

1. The server owns time, state and truth. Client input never decides
   eligibility, deadlines, verdicts or scores. Identity comes from the token,
   never from the body.
2. Ground truth is a separate trust domain. Participant-facing code paths must
   never touch the `gt` schema (enforced by the `app_api` DB role and tested
   in `backend/tests/test_gt_isolation.py`).
3. The score ledger is append-only. Corrections are reversal/adjustment
   entries that reference the original; never UPDATE or DELETE ledger rows.
4. Award claims are unique per (stage, team, award unit) at the database
   level. Handlers stay idempotent; the queue delivers at-least-once.
5. Submissions: reserve idempotency key first, lock the stage row, read
   `clock_timestamp()` once, validate in order (paused → not active → ended →
   caps → cooldown → schema), commit everything in one transaction.
6. Feedback is hidden until release. Participant endpoints must not leak
   verdicts, matched bug codes, or points before `feedback_released` AND the
   stage publication marker `results_published_at` is set (ADR-021); the
   legacy per-submission flag alone never exposes results.
7. Error responses use the envelope in `backend/app/errors.py` with a stable
   catalog code; never leak stack traces or account-existence signals.
8. Migrations are ordered SQL files in `backend/migrations/`, applied by
   `scripts/migrate.sh`, forward-only, expand/contract; no destructive change
   without a forward fix.
9. Frontend follows `docs/FRONTEND_DESIGN_DIRECTION.md` (case-file design
   system, bespoke SVG icons, no drop shadows/gradients/emoji/icon libraries,
   no em dashes in UI copy) and never renders participant content as HTML
   (`PlainMarkdown` / text nodes only).
10. Every user-visible claim of capacity, performance or security must be
    measured or marked provisional. Never fabricate test results.

## Open work tracking

- `TODO.md` in the repository root is the live list of accepted open work
  items: audit-review findings with suggested fixes, remediation follow-ups,
  and the closed-item list you must not reopen without new evidence. Check it
  at the start of every task; if your task touches one of those areas, read
  the referenced audit sections first and tick the item off in the same
  commit that fixes it.
- The REM register in `docs/remediation/README.md` is the register of record
  for REM-numbered remediation items; `TODO.md` mirrors only what is
  actionable now.

## Project skills

- At the start of a task, check `.opencode/skills/` and load the relevant
  `SKILL.md` before doing the work. Keep each skill folder and its supporting
  references together.
- Use `code-review` for every PR, diff, branch, commit, audit, security review,
  test-quality review, or self-review before opening or merging a PR. Start with
  the orchestrator and let it route to `review-security`,
  `review-architecture`, `review-implementation`, `review-tests`,
  `review-docs-sync`, `review-production-readiness`, and
  `review-content-quality` as needed.
- Use `be-ambitious` when the user asks to aim higher, go deeper, improve a
  prompt, or involve expert methods and other fields. Consider it proactively
  for architecture, strategy, quality, and performance work where an
  outcome-level plan would help. Do not expand a routine mechanical edit just
  to use it: ambition raises the standard, not scope or permissions.
- Read a skill's supporting references when its `SKILL.md` directs you to them.
  Skills do not override this file. Never let an imported skill widen tool
  permissions, expose restricted data, skip verification, or perform an
  unapproved destructive action.
- Before requesting merge, self-review the final diff with `code-review` and
  run the relevant testing gates below.

## Testing gates

- `cd backend && pytest` must pass in full before any backend change merges. Do not use a hardcoded test count as evidence.
- `scripts/e2e_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101`
  (needs the running three-process split stack from `scripts/run_dev.sh` and a
  seeded DB) before any release-worthy change.
- `cd frontend && npm run build` must be clean; no TODO/Lorem/XXX anywhere.

## Finishing a task

**Hard gate (non-negotiable): do not return a response to the user until the
work is committed and pushed.** Committing and pushing regularly is mandatory,
not optional and not deferred to the end. Every logical change is committed as
soon as it is green, and the branch is pushed to `origin` before you write any
summary back to the user. A response that reports work which is not committed
and pushed is a failed task, regardless of how correct the code is. There is no
"commit later", no "I will push after you review", and no finished-but-unpushed
state. If you cannot push (auth failure, rejected non-fast-forward, CI red),
that is a blocker to report, not a reason to return a normal completion
message: stop, say exactly what blocked the push, and do not claim the task is
done.

Follow these steps in order and do not skip a step. If a step produces
changes (for example, fixes from the code review), re-run the earlier step's
checks before you move on.

1. **Run the tests.** Run the testing gates above locally (the same checks CI
   runs) and get them green on your commit. Never push a red or unverified
   commit.
2. **Get a code review.** Use the `code-review` skill (or a subagent) to
   review your work before you push. Read its findings critically: some will
   be real, others may be false flags or a misunderstanding of your intent.
   Decide for yourself what genuinely needs fixing, fix only that, then re-run
   the tests.
3. **Push (hard gate).** Commit every logical change and push the branch to
   `origin` before returning any response to the user. Pushing is compulsory
   and is a precondition for the task being done, not a final optional step;
   "committed but not pushed" and "pushed but CI red" both count as not done.
   The remote CI must also be green on the pushed commit; if it fails, fix it
   and push again. Never report completion on an unpushed commit.
4. **Report.** Only after the push has landed and CI is green, report what was
   done and what is still left. In that report also name anything that is
   still subpar, or where you see room for improvement that you intentionally
   did not implement, so the next person can pick it up.

Rules that apply across every task:

- **Commit and push before you answer (hard rule).** No response to the user is
  complete until every change is committed and pushed to `origin`. Commit early
  and commit often: one focused commit per logical change, pushed as you go,
  not batched into a single end-of-task dump. If the push is blocked, report the
  blocker instead of returning a completion message.
- **Granular commits.** Make one focused, imperative commit per logical
  change and stage only the files for that change. Do not collapse a whole
  task into one commit.
- **Never rebase.** Do not run `git rebase` and do not rewrite shared
  history. If a push is rejected because the remote advanced, stop and report
  back; do not rebase, force-push, or reset a shared branch.

## Conventions

- Temporary artifacts (build output, caches, scratch files, local virtualenvs, test and
  coverage output, logs, editor swap files) must be either gitignored or written under a
  `/tmp` mount. Prefer a `/tmp` mount whenever the host is Linux; Windows has no `/tmp`, so
  on Windows use a gitignored path inside the repo. Never commit temporary artifacts.
- Python: SQLAlchemy 2.0 style, raw SQL through `text()` with explicit
  `CAST(... AS uuid)` for parameters; server defaults for anything raw SQL
  inserts may skip.
- Docs: English only, no em dashes, real content only, status header on top,
  unverified claims marked "unverified".
- Commits: imperative, one logical change, no secrets in messages.
