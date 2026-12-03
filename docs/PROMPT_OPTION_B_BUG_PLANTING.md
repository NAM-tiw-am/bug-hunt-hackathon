# Execution Prompt: Plant the Marina Defect Set in Option B (FastAPI + SQLite)

Use this as the primary task prompt for an autonomous coding agent (or coding-agent
team) working in the Bug Hunt CTF repository. It tells the agent how to finish
planting the competition defects in `challenge-app-option-b/` so that Option B is
scoreable and behaviourally equivalent to Option A.

`AGENTS.md` is binding and overrides this prompt on any conflict. Read it first,
then `TODO.md` (this work is AUD-006 / DEC-2), then the sources named below.

---

## 1. Mission

The event ships two interchangeable Marina challenge repositories:

- **Option A** `challenge-app/` - Node/Express + `node:sqlite`. This tree is the
  clean reference; its defects are injected by a deterministic build into a
  generated participant tree.
- **Option B** `challenge-app-option-b/` - nginx + FastAPI + SQLite. This tree is
  currently **clean**: it has **no planted defects and no ground truth**
  (`backend/seed.py` sets `GT_BUGS_B = []`), so a team that locks Option B cannot
  score any bug. The repo-lock guard and `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md`
  item 3 keep Option B out of READY for exactly this reason.

Your job is to **plant the same 22 defects in Option B, translated to Python /
FastAPI / SQLite**, with equivalent ground truth and hidden tests, so that:

1. Locking Option B produces the same scoreable bug set, the same categories, the
   same point values, the same level scoping and the same decoys as Option A.
2. The two injected trees are observationally equivalent (the parity harness
   passes on the injected trees, not only on the clean trees).
3. The platform seeds Option B ground truth from a generated manifest, exactly as
   it already does for Option A, and the "unscoreable option" lock guard can be
   relaxed once B is scoreable.

"Translated, sometimes not even that": most of these defects are language-neutral
(a misspelled dict key, a swapped query-parameter name, a wrong HTTP method, a
dropped `WHERE` clause, a missing duplicate check, a shared salt). For those the
Python fix is the same idea as the JavaScript fix. A handful need an idiom
translation (a constant losing three digits, a `return 0` fallback, a `WINDOW_MS`
unit mismatch, an empty `except`, a `CREATE TABLE IF NOT EXISTS` migration that
no-ops, a dropped unique index, a client-side admin gate, a `titleCase` helper
that returns a label instead of a slug). Section 4 gives the exact file mapping
and the translation note for each.

Do not invent new bugs and do not drop any. The 22 below are the whole set.

---

## 2. Authoritative sources (the register)

Do not guess the bug list. Read it from the repo:

- **`scripts/challenge_content.py`** - the defect authoring source and the
  register of record. It contains one `entry(...)` per award unit
  (`BUG-01`..`BUG-22`) with: `ticket`, `gt_code`, `level`, `participant_title`,
  `area`, `category`, `severity`, `points`, `root_cause_group`, `explanation`,
  `primary_file`, `patches` (exact find/replace against the clean Option A tree),
  `anchors` (root cause primary, breadcrumbs/decoys secondary), `aliases`
  (lowercase root-cause phrases with weights), `tc` (Level 1 check body),
  `hidden_tests`, `reproduction`, `fix_guidance`, `repair_set`, and for Level 2 a
  `decoy` (`patch` + `why_wrong`). Mirror every field into the Option B authoring
  source you create (Section 3).
- **`organizer/injection-manifest.json`** - the compiled form of the above,
  produced by `scripts/challenge_content.py`. This is what
  `scripts/build_marina_challenge.py` applies to Option A.
- **`docs/CHALLENGE_APP_EXPANSION_SPEC.md`** - the human spec. Section 4.2 lists
  the 12 Level 1 units, Section 5.2 lists the 10 Level 2 units, Section 3.3
  states the planting rules (reproducible from the README or a supplied check,
  working fix exists in the clean reference, Level 2 breadcrumbs name the next
  concept, every Level 2 has a decoy, aliases are specific not generic).
- **`organizer/answer-key.md`** and **`organizer/gt-manifest.json`** - the
  generated answer key and Option A ground truth. Use them to confirm point
  values, categories, aliases and anchor shapes.

Treat `challenge_content.py` as the contract. If a detail in this prompt ever
disagrees with it, the register wins; note the discrepancy in your report.

---

## 3. Current scoring behaviour (what you are changing)

Confirm this against source before you start; do not assume.

- `backend/seed.py`:
  - `GT_BUGS = _load_manifest_bugs()` reads `organizer/gt-manifest.json` for
    Option A (level-scoped, pre-resolved 3-line locations + DAT-06 anchor hashes).
  - `GT_BUGS_B = []` (line ~319). Option B is seeded with **no bugs** via
    `_seed_ground_truth(g, challenge_b_id, CHALLENGE_DIR_B, GT_BUGS_B, GT_FLAGS_B)`.
    The comment block above it documents the legacy tuple shape and says a future
    pass can populate `GT_BUGS_B` "without changing `_bug_to_dict` or
    `_seed_ground_truth`". `_bug_to_dict` accepts either a dict (manifest shape)
    or the legacy tuple
    `(code, filename, pattern, title, severity, category, points,
    root_cause_group, explanation, aliases, extra_locations)`; `_seed_ground_truth`
    resolves a tuple's `pattern` against the tree at seed time and hard-fails on a
    miss.
  - `_level_max_points(n)` and `REPAIR_SET_TICKETS` are computed from `GT_BUGS`
    (Option A) only. Option B stage ceilings must come from Option B ground truth
    once it exists.
  - `GT_FLAGS_B = list(SIDEQUEST_FLAGS)` - Option B already shares the 8 side
    quest flags (SQ-1..SQ-8). Leave that as is.
- `backend/app/evaluator_level.py::_candidates_for_version()` already filters
  candidates by `gt.gt_bugs.level` (migration 0010), so a 22-unit level-scoped
  catalog can be seeded into one challenge version safely (see
  `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` line 24). No platform change is needed
  for level scoping.
- `backend/tests/test_flow_repo_lock.py::test_option_b_lock_serves_marina` asserts
  Option B is lockable and serves `main.py`/`database.py`. The "unscoreable
  option" guard (AUD-006 / DEC-2) is what keeps B from being a real choice until
  it is scoreable. After B is scoreable, relax that guard and update the test to
  prove B produces score-ledger entries.
- `scripts/check_challenge_parity.py` replays one fixed HTTP scenario against
  Option A (oracle) and Option B and compares status, error envelopes, counts,
  field presence, array order and selected headers. Today it points at the two
  **clean** trees (`APP_A = challenge-app`, `APP_B = challenge-app-option-b`).
  After planting, the meaningful certification is parity of the **injected**
  trees (same bugs, same symptoms). Plan to run it both ways (Section 6).

---

## 4. The 22 defects and their Option B targets

Paths are relative to `challenge-app-option-b/`. "Option A" is the
`primary_file` from `challenge_content.py`. The Option B tree is a deliberate
mirror of Option A, so each bug lands in the Python counterpart. Read the
matching Option A entry for the exact find/replace, anchors, aliases, decoy and
hidden-test body, then write the Python equivalent.

Level 1 (one primary location each, 12 units, 200 pts):

| GT | Ticket | Pts | Category | Option A primary file | Option B target | Translation note |
| --- | --- | --- | --- | --- | --- | --- |
| BUG-01 | P1-01 | 20 | configuration | `config/default.js` | `config/default.py` | `session_ttl_seconds = 604800` -> `604` (cookie Max-Age + session row expiry collapse to ~10 min). Same constant, three digits lost. |
| BUG-02 | P1-02 | 20 | configuration | `config/env.js` | `config/env.py` | `page_limit_from` unset fallback returns `0` instead of `default.page_limit` (25); every list endpoint clamps to 0 rows. Same idea. |
| BUG-03 | P1-03 | 20 | configuration | `http/middleware/rate-limit.js` | `http/middleware/rate_limit.py` | `WINDOW_MS = 60000` -> `60`; window resets every 60 ms and never trips. Same unit mismatch. |
| BUG-04 | P1-04 | 15 | input_validation | `http/routes/notes.js` | `http/routes/notes.py` | list route reads `query_value(request, "subjects")` (plural) while client/docs send `subject`; filter never arrives. Same. |
| BUG-05 | P1-05 | 15 | integration_api_contract | `http/routes/tags.js` | `http/routes/tags.py` | `GET /{tagId}/notes` handler reads a path-param name the route never declares (e.g. `tag_id`), so `get_tag` gets None and the endpoint 404s. Same param-name mismatch. |
| BUG-06 | P1-06 | 15 | input_validation | `http/routes/search.js` | `http/routes/search.py` | search reads `query_value(request, "query")` while the documented param is `q`; every search answers 400 `q_too_short`. Same. |
| BUG-07 | P1-07 | 15 | logic | `domain/pagination.js` | `domain/pagination.py` | `SORT_COLUMNS` key misspelled (`ttle` instead of `title`); `?sort=title` falls back to `created_at`. Same. |
| BUG-08 | P1-08 | 20 | integration_api_contract | `server.js` | `main.py` | bookmarks router included at the singular prefix (`/api/bookmark`) while client/docs call `/api/bookmarks`; every bookmark action 404s. Same mount-path typo. |
| BUG-09 | P1-09 | 15 | integration_api_contract | `http/serializers/user.js` | `http/serializers/user.py` | `serialize_author` emits `authorName` while every consumer reads `author_name`; author fields come back None. Same casing mismatch. |
| BUG-10 | P1-10 | 15 | integration_api_contract | `public/modules/bookmarks.js` | `public/modules/bookmarks.js` | `BOOKMARK_ENDPOINTS.unbookmark.method` set to `"PUT"` against the POST-only slice. Identical (JS file, same edit). |
| BUG-11 | P1-11 | 10 | integration_api_contract | `public/modules/search.js` | `public/modules/search.js` | `searchButton` uses `doc.querySelector(".search-go")` while `index.html` only has `id="search-go"`; handler never attaches. Identical. |
| BUG-12 | P1-12 | 20 | input_validation | `http/routes/auth.js` | `http/routes/auth.py` | register route loses its `find_by_email` duplicate check, so a second registration hits the UNIQUE constraint and surfaces as a raw 500 instead of 409 `email_taken`. Same. |

Level 2 (2-3 locations each, root cause primary, 10 units, 425 pts):

| GT | Ticket | Pts | Category | Option A primary file | Option B target(s) | Translation note |
| --- | --- | --- | --- | --- | --- | --- |
| BUG-13 | P2-01 | 45 | data_handling | `domain/notes.js` | `domain/notes.py` (+ `services/notes.py`, `http/routes/notes.py`) | `sanitize_note_input` hardcodes `author_id: None` ("normalized upstream") and the service no longer re-attaches `user["id"]`; created notes 201 but never appear in "my notes". Same chain. |
| BUG-14 | P2-02 | 40 | integration_api_contract | `domain/notes.js` | `domain/notes.py` (+ `services/notes.py`, `db/queries/notes.py`) | `normalize_subject` returns `title_case(...)` display label instead of the lowercase slug; validation lowercases so it passes, but the query filters `subject = 'Networks'` against stored `'networks'` and matches nothing. Same. |
| BUG-15 | P2-03 | 30 | other | `test/unit/domain/search.test.js` | `domain/search.py` + `test/unit/domain/test_search.py` (+ narrow the test command) | `build_like_pattern` returns the bare term (no `%term%`), and the shipped unit test is rewritten to bless it so the suite stays green while the strict integration check fails. Same "the test is wrong" defect. |
| BUG-16 | P2-04 | 50 | error_handling | `services/comments.js` | `services/comments.py` (+ `db/queries/outbox.py`, `db/schema.sql`, `workers/digest.py`) | comment service drops `recipient_id` from the enqueue and wraps it in an empty `except`, outbox insert stops validating and the column loses NOT NULL, digest worker skips recipient-less rows with a warning; admin digest stays empty. Same chain. |
| BUG-17 | P2-05 | 45 | configuration | `db/schema.sql` | `db/schema.sql` (+ `db/migrate.py`, `db/seeds/campus.py`) | `notes.updated_at` column + touch/backfill triggers removed from `schema.sql`, and migration `004_notes_updated_at` rewritten to a `CREATE TABLE IF NOT EXISTS` no-op so a cold start never gets the column and "last edited" renders `Invalid Date`. Same migration-drift defect. |
| BUG-18 | P2-06 | 45 | concurrency | `db/queries/bookmarks.js` | `db/queries/bookmarks.py` (+ `db/schema.sql`, `public/modules/bookmarks.js`) | `bookmarks_user_note_uq` unique index dropped and `add_bookmark` becomes read-then-insert that always inserts, while the client registers both a click and a submit handler; a double toggle stores two rows. Same. |
| BUG-19 | P2-07 | 50 | authentication_authorization | `http/routes/admin.js` | `http/routes/admin.py` (+ `http/middleware/require_auth.py`, `public/admin.html`) | overview route drops `Depends(require_admin)` and trusts `?view=admin` or an `is_admin=true` cookie, while `require_admin` sits unused and the page hides the panel with CSS only; broken access control. Same. |
| BUG-20 | P2-08 | 40 | cryptography | `domain/auth.js` | `domain/auth.py` (+ `services/auth.py`, `db/queries/users.py`) | `hash_password` uses a module-level shared salt and `verify_password` compares with `==` instead of `hmac.compare_digest`; equal passwords store identical digests and verification time leaks the matching prefix. Same. |
| BUG-21 | P2-09 | 40 | data_handling | `db/queries/stats.js` | `db/queries/stats.py` (+ `services/profile.py`, `http/routes/profile.py`) | `notes_total` subquery loses its `WHERE author_id = ?` and the parameter list drops one `user_id`, so the profile reports the whole campus count while the route still passes the caller id. Same. |
| BUG-22 | P2-10 | 40 | error_handling | `http/middleware/error-handler.js` | `http/middleware/error_handler.py` (+ `http/routes/comments.py`) | central handler returns `str(exc)` for 5xx instead of the generic detail, and the comments route loses its numeric `note_id` validation, so a non-numeric id reaches the driver and the 500 body prints the SQLite message. Same. |

Notes that apply to every row:

- Keep `points`, `category`, `severity`, `level`, `root_cause_group`, `ticket`
  and `gt_code` identical to the Option A entry. Only the language of the code
  and the file paths change.
- Keep `aliases` semantically identical. Translate a code identifier where the
  Python name differs (e.g. `buildlikepattern` stays, `normalizeSubject` ->
  `normalize_subject`, `req.query.query` -> `query_value(request, "query")`), but
  keep the same root-cause phrases and weights. Aliases are plain substrings, so
  they must stay specific.
- Reproduce each Level 2 `decoy` and `why_wrong` in the Option B authoring source
  and answer key. The decoy must be a small, obvious change at the visible failure
  site that fails the hidden test.
- Level 1 units keep exactly one primary anchor and no secondary anchors; Level 2
  units keep 2-3 locations with the root cause primary.

---

## 5. Recommended shape: mirror Option A's two-tree model

The spec's trust rule is explicit: the clean reference is the source of truth and
defects live only in a generated participant tree
(`docs/CHALLENGE_APP_EXPANSION_SPEC.md` 1.5, 2.1). To keep Option B consistent
with Option A and keep the leakage lint meaningful, mirror the pipeline:

1. **Keep `challenge-app-option-b/` clean.** It stays the reference and the
   parity oracle.
2. **Author the Option B patches in a Python source**, analogous to
   `scripts/challenge_content.py`. Either add a second entry list in that file or
   a sibling `scripts/challenge_content_option_b.py` that emits
   `organizer/injection-manifest-option-b.json` with the same schema
   (`reference_tree`/`output_tree` = the Option B trees). Every `find` must match
   exactly once in the clean Option B tree; fail loudly otherwise, exactly as
   `build_marina_challenge.py::apply_patches` does.
3. **Generate an injected Option B tree** (e.g. `challenge-app-option-b-injected/`)
   by copying the clean tree and applying the Option B manifest in order, then run
   the leakage lint over it. Reuse the Option A builder's lint and anchor
   resolution; do not fork the rules.
4. **Emit Option B ground truth** to a generated manifest (e.g.
   `organizer/gt-manifest-option-b.json`) with the same `bugs[]` shape the seed
   already reads for Option A (code, ticket, level, title, severity, category,
   points, root_cause_group, explanation, aliases, resolved locations).
5. **Seed Option B from the injected tree + manifest.** In `backend/seed.py`,
   point the Option B challenge at the injected tree (add a
   `MARINA_CHALLENGE_DIR_B` override mirroring `MARINA_CHALLENGE_DIR`), replace
   `GT_BUGS_B = []` with a loader that reads `gt-manifest-option-b.json`, and
   compute Option B level ceilings from it. Do not change `_bug_to_dict` or
   `_seed_ground_truth`; the dict/manifest shape already works.
6. **Update `PARTICIPANT_FILES.json`** for the injected Option B tree via the same
   `write_participant_manifest` path the builder uses, and keep the clean tree's
   manifest in sync.
7. **Relax the unscoreable-option lock guard** (AUD-006 / DEC-2) now that B is
   scoreable, and update `test_flow_repo_lock.py` / add a test that locking B
   yields non-zero score-ledger entries for a correct B report.

If, after reading the code, you judge the two-tree model too large for this pass,
the acceptable fallback is to plant directly into `challenge-app-option-b/` and
seed from it, but you must then (a) keep a pristine copy of the clean tree for
parity, (b) state the deviation and its leakage implications in your report, and
(c) still produce a generated Option B ground-truth manifest rather than a
hand-written `GT_BUGS_B`. Do not silently mix the two models.

Owner decision to surface (do not block on it): whether Option B ships as a
generated injected tree (preferred, matches Option A) or as a directly-planted
tree. Record the choice in your report.

---

## 6. Deliverables (definition of done)

- Option B defects planted for all 22 units, same codes/points/categories/levels/
  aliases/decoys as Option A, translated to Python/FastAPI/SQLite.
- An Option B authoring source + generated `organizer/injection-manifest-option-b.json`
  (or the documented fallback), with a clean-tree parity oracle preserved.
- A generated Option B ground-truth manifest and `backend/seed.py` wiring that
  seeds it (no `GT_BUGS_B = []`), with Option B level ceilings derived from it.
- Hidden tests for Option B that **fail on the injected Option B tree and pass on
  the repaired/clean Option B tree**, mirroring the Option A hidden tests.
- `scripts/check_challenge_parity.py` green on the **injected** trees (A vs B),
  and still green on the clean trees as a baseline. If the parity scenario needs
  new steps to cover a planted defect, add them; do not weaken existing
  comparisons.
- The unscoreable-option lock guard relaxed and covered by a test that B scores.
- Leakage lint clean over the injected Option B tree (no `BUG-`, no `FLAG{`, no
  answer-key prose, no root-cause comments).
- `cd backend && pytest` green in full; `cd frontend && npm run build` clean;
  `python scripts/check_challenge_parity.py` green.
- A short update to `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` item 3 and
  `TODO.md` (AUD-006 / DEC-2) reflecting that Option B defects are planted and
  certified, or, if anything is incomplete, exactly what remains.

---

## 7. Constraints (do not violate)

- Follow `AGENTS.md` in full: server owns truth; ground truth stays in the `gt`
  schema; no secrets in source, commits, logs or docs; the leakage lint must pass;
  no em dashes in participant-facing copy; docs in English with a status header.
- Never ship restricted material to participants: `organizer/`,
  `scripts/challenge_content*.py`, the answer key, the injection manifests and the
  hidden tests stay out of every participant tree and the participant API.
- Do not weaken a hidden test, a parity comparison or the leakage lint to make a
  gate pass. A green gate achieved by loosening the check is a failure.
- Do not change the scoring formula, the 50/30/20 weights, the point values, the
  category set or the level scoping. You are reproducing the Option A catalog in
  a second language, not redesigning it.
- Do not touch the submitted proposal PDF or the official preset facts.
- Do not commit flag plaintexts or encoded fragments; the flag system is unchanged
  by this task (Option B already shares SQ-1..SQ-8).

---

## 8. Verification gates (run these, paste real output into your report)

1. `python scripts/challenge_content_option_b.py` (or your authoring entry point)
   regenerates the Option B manifest deterministically; re-running produces no
   diff.
2. Build the injected Option B tree; the leakage lint passes.
3. Option B hidden tests: each fails on injected, passes on clean/repaired.
4. `python scripts/check_challenge_parity.py` - PASS on injected A vs B (and on
   clean A vs B).
5. `cd backend && pytest` - full suite green (do not cite a hardcoded count).
6. `cd frontend && npm run build` - clean.
7. `python scripts/e2e_journey.py` if a running API + worker + seeded DB is
   available; otherwise state it was not run and why.

---

## 9. Working style and reporting

- Work from source, the register and the existing tests, not assumptions. Read the
  matching Option A entry in `scripts/challenge_content.py` before you write each
  Option B patch.
- Make one focused, imperative commit per logical change (e.g. "Author Option B
  injection manifest", "Generate Option B ground truth", "Seed Option B from
  manifest", "Relax unscoreable-option lock guard", "Add Option B hidden tests").
  Stage only the files for that change.
- Before requesting merge, self-review the final diff with the `code-review` skill
  and fix only genuine findings, then re-run the gates.
- **Hard gate: do not report completion until every change is committed and
  pushed to `origin` and CI is green on the pushed commit.** If a push is blocked
  (auth, non-fast-forward, CI red), stop and report the exact blocker instead of
  claiming done. Never rebase or force-push.
- In your final report: name what was planted, the parity result, the test
  results, the owner decision from Section 5, and anything still subpar or left
  for the next person (including any bug whose translation was ambiguous).