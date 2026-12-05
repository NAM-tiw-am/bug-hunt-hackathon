Status: Round 3 side quests SQ-6, SQ-7, and SQ-8 complete (2026-12-01); flag
plaintexts redacted 2026-12-02 for AUD-041 (values are packaging-time output).
2026-12-05: the generated organizer answer key (organizer/answer-key.md) now
carries per-quest solving walkthroughs for SQ-1..SQ-8 plus the FLAG-1 section;
every pack-producing build runs the solvability gate (verify_sidequest_pack),
and submitted codes verify with
python scripts/build_marina_challenge.py --verify-code "FLAG{...}"

# Round 3 Side Quests (Organizer Reference)

RESTRICTED: organizer material. Never ship this file or any plaintext flag to
participants, the participant API, or any frontend bundle. Flag plaintexts are
no longer written in this file: they are generated at packaging time into the
untracked organizer-only manifests (see docs/PACKAGING_FLAG_GENERATION.md).

## Overview (all 8 side quests)

All 8 side quests are optional bonus items submitted through the existing
platform endpoint `POST /v1/submissions` with `kind: "ctf_flag"` and
`flag_code`. Nominal total across SQ-1..SQ-8 is 270 points; stage bonus payouts
remain capped at `ctf_bonus_cap_points` (100 points per team per stage) in
`backend/app/evaluator.py` (`verify_flag`).

Both Option A (`challenge-app/`, slug `papyrus`) and Option B
(`challenge-app-option-b/`, slug `marina`) seed all 8 side-quest hashes into
`gt.gt_flags` via `backend/seed.py` (`SIDEQUEST_FLAGS` and `GT_FLAGS_B`).

| Key | Surface | Points | Max awards | Plaintext flag |
| --- | --- | --- | --- | --- |
| SQ-1 | Offline pack (`field-notes.txt`) | 30 | 99 | generated at packaging time (untracked manifest) |
| SQ-2 | Offline pack (`gateway.log`) | 30 | 99 | generated at packaging time (untracked manifest) |
| SQ-3 | Offline pack (`ghost.bundle`) | 30 | 99 | generated at packaging time (untracked manifest) |
| SQ-4 | Offline pack (`notice.txt`) | 40 | 99 | generated at packaging time (untracked manifest) |
| SQ-5 | Offline pack (`campus.png`) | 40 | 99 | generated at packaging time (untracked manifest) |
| SQ-6 | Marina `/api/audit/pages` | 30 | 99 | generated at packaging time (untracked manifest) |
| SQ-7 | Marina `/api/audit/digest/*` | 40 | 99 | generated at packaging time (untracked manifest) |
| SQ-8 | Marina `/api/audit/schedule` | 30 | 99 | generated at packaging time (untracked manifest) |

---

## SQ-6: Audit Pages (30 points)

- **Files:**
  - Option A: `challenge-app/http/routes/audit.js`, `challenge-app/domain/audit/pages.js`, `challenge-app/db/seeds/audit.js`
  - Option B: `challenge-app-option-b/http/routes/audit.py`, `challenge-app-option-b/domain/audit/pages.py`, `challenge-app-option-b/db/seeds/audit.py`
- **Expected behavior:** The route contract advertises `"The upper bound is inclusive."` for 1-based positions `first` and `last`, so `GET /api/audit/pages?first=1&last=3` should return all 3 rows (`seq` 1, 2, 3).
- **Actual behavior:** `selectPage` / `select_page` uses an exclusive upper bound (`seq < last` / `range(first, last)`), so `GET /api/audit/pages` returns only `seq: 1` and `seq: 2` (`"dummy"`), omitting `seq: 3`.
- **Reproduction steps:**
  1. Call `GET /api/audit/pages` (defaults to `first=1`, `last=3`). Observe `total: 3`, `promise: "The upper bound is inclusive."`, and only 2 rows (`seq: 1` with the first fragment half, `seq: 2` the `"dummy"` row).
  2. Call `GET /api/audit/pages?first=3&last=4` to read the omitted upper-bound row (`seq: 3`, the second fragment half).
  3. Base64-decode row 1 and row 3 and join them (skipping row 2 `"dummy"`); the concatenation is the SQ-6 plaintext.
- **Participant hint (non-spoiling):** "The pages endpoint promises an inclusive upper bound, yet one row is missing when you request the full total. Inspect the skipped last row alongside the first."
- **Verification:** Submit the decoded SQ-6 plaintext via `POST /v1/submissions` (`{"kind": "ctf_flag", "flag_code": "<decoded flag>"}`); confirm `verify_flag` awards 30 `ctf_bonus` points (subject to the 100-point cap) and sets `matched_bug_code = 'SQ-6'`.

---

## SQ-7: Audit Digest (40 points)

- **Files:**
  - Option A: `challenge-app/http/routes/audit.js`, `challenge-app/domain/audit/digest.js`, `challenge-app/db/seeds/audit.js`
  - Option B: `challenge-app-option-b/http/routes/audit.py`, `challenge-app-option-b/domain/audit/digest.py`, `challenge-app-option-b/db/seeds/audit.py`
- **Expected behavior:** Events `EV-1`, `EV-2`, `EV-3` should be deduplicated strictly by `event_id` and never re-emitted once recorded, regardless of display title changes.
- **Actual behavior:** Deduplication keys on `${event_id}:${title}` and checks `event.ordinal < state.cursor && event !== state.lastEvent`, so retrying the most recently emitted event with a modified `title` emits it a second time, while earlier events fail with `"behind_cursor"` once the cursor advances.
- **Reproduction steps:**
  1. Reset state: `POST /api/audit/digest/reset`.
  2. Emit each event in order via `POST /api/audit/digest/run` with `{"event_id": "EV-1", "title": "Library hours"}`, then `EV-2` (`"Campus wifi maintenance"`), then `EV-3` (`"Exam roster"`).
  3. Observe the outbox `entries` fragments (three base64 rows in ordinal order). Base64-decode and concatenate them in order to obtain the SQ-7 plaintext.
  4. (Quirk check) Before advancing past `EV-1`, posting `EV-1` again with a different `title` emits it twice; after advancing to `EV-2`, posting `EV-1` with a new `title` returns `reason: "behind_cursor"`.
- **Participant hint (non-spoiling):** "Reset the audit digest, drive the three seeded events (`EV-1` through `EV-3`) through `/api/audit/digest/run`, and decode the outbox fragments in order."
- **Verification:** Submit the decoded SQ-7 plaintext via `POST /v1/submissions` (`kind: "ctf_flag"`); confirm 40 `ctf_bonus` points (within 100 cap) and `matched_bug_code = 'SQ-7'`.

---

## SQ-8: Audit Schedule (30 points)

- **Files:**
  - Option A: `challenge-app/http/routes/audit.js`, `challenge-app/domain/audit/schedule.js`, `challenge-app/db/seeds/audit.js`
  - Option B: `challenge-app-option-b/http/routes/audit.py`, `challenge-app-option-b/domain/audit/schedule.py`, `challenge-app-option-b/db/seeds/audit.py`
- **Expected behavior:** Because `"Campus deadlines are 23:59 IST."`, a due date of `2026-12-06` means `2026-12-06T23:59:59+05:30` (`2026-12-06T18:29:59Z`), so at `AUDIT_NOW` (`2026-12-06T09:00:00.000Z`, i.e., `14:30 IST`), `library` (`due_on: "2026-12-06"`) should be `"on_time"`.
- **Actual behavior:** `classify` compares `now` against `${row.due_on}T00:00:00.000Z` (midnight UTC), marking `library` as `"overdue"` at `2026-12-06T09:00:00.000Z`.
- **Reproduction steps:**
  1. Call `GET /api/audit/schedule` (defaults to `now=2026-12-06T09:00:00.000Z`). Observe `promise: "Campus deadlines are 23:59 IST."` alongside `library` incorrectly marked `"overdue"`.
  2. Read the two returned fragment rows, base64-decode, and concatenate in order to form the SQ-8 plaintext.
- **Participant hint (non-spoiling):** "The audit schedule promises 23:59 IST deadlines, yet compares against midnight UTC. Check the fragments returned by `GET /api/audit/schedule`."
- **Verification:** Submit the decoded SQ-8 plaintext via `POST /v1/submissions` (`kind: "ctf_flag"`); confirm 30 `ctf_bonus` points (within 100 cap) and `matched_bug_code = 'SQ-8'`.

---

## Verification, Manifests, and Reset Instructions

### Regenerate side-quest manifests and answer key
```bash
# Flag manifests, hash manifest, and answer key only (CI / pytest bootstrap):
python scripts/build_marina_challenge.py --flags-only

# Rotate: discard the local values and generate fresh event flags:
python scripts/build_marina_challenge.py --flags-only --regenerate-flags

# Side quests, pack, audit fragment sync, HMAC hashes, participant file manifests, and answer key:
python scripts/build_marina_challenge.py --sidequests-only

# Full two-tree build (includes challenge-app-injected/, hidden tests, leakage lint, and npm gates):
python scripts/build_marina_challenge.py
```

Check `organizer/sidequest-flags.json` (`secret_fingerprint` + 8 `code_hash` entries),
`organizer/sidequest-plaintext.json` and `organizer/flag-1-plaintext.json` (untracked, 8 + 1
entries), `organizer/answer-key.md`,
`challenge-app/PARTICIPANT_FILES.json`, and `challenge-app-option-b/PARTICIPANT_FILES.json`.

### Re-seed the platform database
```bash
cd backend
python seed.py --reset
# Optional: seed the generated injected Option A tree instead of clean challenge-app/:
MARINA_CHALLENGE_DIR=challenge-app-injected python seed.py --reset
```

`seed.py` derives runtime HMAC-SHA256 hashes from the untracked packaging-time manifests
(`organizer/sidequest-plaintext.json`, `organizer/flag-1-plaintext.json`)
under the active `JWT_SECRET` for both Option A (`papyrus`) and Option B (`marina`).
A fresh checkout must run the `--flags-only` step first; the backend test
bootstrap does this automatically.

### Reset in-app digest state (SQ-7)
Because `/api/audit/digest` holds in-process state, reset it cleanly between runs with:
```bash
curl -X POST http://localhost:4173/api/audit/digest/reset
```
