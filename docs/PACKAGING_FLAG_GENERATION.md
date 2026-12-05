# Packaging-time flag generation

Status: active secret-hygiene design as of 2026-12-02. Implements AUD-041
(TODO.md section 5, from findings F-H-04, F-H-06 and F-J-12). English only;
unverified claims are marked "unverified".

## Why

Event flag plaintexts (the eight side quest codes SQ-1..SQ-8 and FLAG-1) are
the answer material of the CTF. When they are committed, anyone with repository
or history access can read every flag and claim the bonus points without
solving anything. The shipped challenge trees being free of literal `FLAG{`
tokens does not close that hole, because the plaintexts sat in the build
script, the seed and organizer manifests instead.

The fix is rotation plus custody: every real event uses freshly generated
values that are produced at packaging time on the organizer machine, never
enter the repository, and leave the repo only as HMAC-SHA256 hashes.

## What is generated and where it lives

`scripts/build_marina_challenge.py` owns flag material. On a packaging run it
either loads the existing local manifests or generates fresh values:

| Artifact | Tracked | Content |
| --- | --- | --- |
| `organizer/sidequest-plaintext.json` | no (gitignored) | RESTRICTED: SQ-1..SQ-8 plaintexts, points, award caps, position labels |
| `organizer/flag-1-plaintext.json` | no (gitignored) | RESTRICTED: FLAG-1 plaintext and metadata |
| `organizer/sidequest-flags.json` | no (gitignored) | non-secret: baked HMAC-SHA256 hashes under the build-time `JWT_SECRET` plus a sha256 fingerprint of that secret (first 16 hex); regenerated on every packaging run |
| `organizer/sidequest-pack/` | no (gitignored) | the offline pack; its artifacts encode the answers by design |
| `challenge-app/db/seeds/audit.js`, `challenge-app-option-b/db/seeds/audit.py` | yes, rewritten locally by packaging | the SQ-6..SQ-8 base64 fragment fixtures, regenerated to match the current plaintexts |

Fresh values are `FLAG{` + 32 lowercase hex characters + `}` (128 bits of
entropy, from `secrets.token_hex`), so the baked HMAC hashes cannot be
reversed offline while the deployment secret is strong. The generator never
prints the values.

## Packaging prerequisites and built-in verification

The pack modes need Pillow in the packaging interpreter (the SQ-5 campus image
and the shipped decode_lsb.py both use it). It is declared in
`backend/requirements-dev.txt`; a clean machine therefore only needs:

```bash
python -m pip install -r backend/requirements.txt -r backend/requirements-dev.txt
```

Every pack-producing run (`--sidequests-only` and the full build) ends with a
solvability gate (`verify_sidequest_pack`): the freshly written artifacts are
re-solved the way a participant would (chained base64, log header
reassembly, git history read, Vigenere decryption, the shipped LSB decoder)
and each must recover exactly its packaging-time plaintext; the SQ-6..SQ-8
audit fixtures in both challenge trees must reassemble to them too. A failed
gate names the quest and fails the build before anything ships. The committed
`organizer/answer-key.md` carries per-quest solving walkthroughs (mechanics
only, plaintext-free) plus a FLAG-1 section, so the organizer key is complete
without ever holding a value.

## Build modes

```bash
python scripts/build_marina_challenge.py --flags-only                 # manifests + hash manifest + answer key, nothing else
python scripts/build_marina_challenge.py --flags-only --regenerate-flags   # rotate: discard local values, generate fresh ones
python scripts/build_marina_challenge.py --sidequests-only            # + pack build and audit fragment sync
python scripts/build_marina_challenge.py                              # full two-tree build with gates
```

- `--flags-only` is what CI and the test bootstrap use: it touches only
  organizer artifacts, runs the leakage lints and the flag hygiene lint, and
  never writes into the challenge trees.
- Without `--regenerate-flags` an existing manifest pair is loaded as-is, so
  re-running a build never rotates the event values silently. The pair must
  exist together; a half-present pair is a loud failure.
- Pack builds (`--sidequests-only` and the full build) also regenerate the
  audit fragment fixtures in both challenge trees from the current plaintexts.
  Those rewrites are packaging output in the working tree: they must not be
  committed, because the fragments encode the live answers.

## Seeding and verification

`backend/seed.py` reads the plaintext manifests at seed time and derives
runtime HMACs with the `JWT_SECRET` the deployment runs under, so only hashes
are stored in the `gt` schema and deployment secret rotation needs no rebuild.
`organizer/sidequest-flags.json` keeps the build-time hashes and a secret
fingerprint for local ops verification only; it is gitignored and regenerated
on every packaging run. On a fresh checkout the backend test
bootstrap runs `--flags-only` automatically (see `backend/tests/conftest.py`),
so bare `pytest` keeps working; CI runs the same step before the test shards
and the e2e seed.

## Enforcement

- `scripts/flag_hygiene_lint.py` fails when the generated manifests or the
  pack are tracked, and, once local manifests exist, when any committed blob
  contains a live plaintext verbatim or as a base64 fragment that decodes
  into it. It runs in CI (source hygiene job) and at the end of every build
  mode.
- `scripts/build_marina_challenge.py` keeps its participant-tree leakage
  lints (`LINT_TOKENS` including `FLAG{`, plus the organizer filename ban).
- `backend/tests/test_flag_hygiene.py` pins the contract: untracked manifests,
  no committed plaintext, detector behavior, and generator shape (including
  the no-stdout guarantee).
- The generated flag bodies contain only hex characters, which keeps the
  participant-tree lint meaningful: encoded fragments never contain the
  literal token `FLAG{`, so the hygiene lint above is the control that catches
  them.

## Event runbook (packaging-time rotation)

1. On the organizer machine, install the packaging interpreter requirements
   (Pillow comes from `backend/requirements-dev.txt`), then run the full build
   with `--regenerate-flags`. This generates the fresh event values, the
   plaintext manifests, the hash manifest, the pack and the synced audit
   fixtures, and runs the solvability gate over all of them.
2. Verify with the built-in lints (they run at the end of the build). Do not
   commit the rewritten audit fixtures, the pack or the plaintext manifests.
3. Seed the platform from the same checkout so the runtime HMACs match the
   pack and fixtures.
4. Keep the plaintext manifests under organizer-only custody (encrypted
   storage or the packaging machine only). If they ever reach another medium,
   rotate again with `--regenerate-flags`.
5. During the event, verify a team's submitted bonus code with
   `python scripts/build_marina_challenge.py --verify-code "FLAG{...}"` (exact
   compare against the custody manifests first, then a hash compare under the
   build-time secret; prints only the matching key). The organizer answer key
   (`organizer/answer-key.md`) carries the per-quest solving walkthroughs and
   the same instructions.
6. After the event, rotate once more so post-event leaks of the used values
   are harmless.

## Known limits

- `organizer/sidequest-flags.json` was briefly committed in the PR #97
  history before main untracked it. The file is gitignored and untracked
  today, and the historical commits are covered by the `.gitleaksignore`
  fingerprints. A history rewrite is intentionally not planned (AGENTS.md
  forbids one); the committed content is the hash manifest (baked HMAC
  hashes plus the public secret fingerprint, no plaintexts), and the
  pre-event rotation in the runbook above retires the build-time values.
- Git history and historical audit records still contain the values that were
  committed before this change. Removing them would require a history rewrite,
  which this repository forbids. Those values are inert for scoring once an
  event seeds hashes of freshly generated values, and the pre-event rotation
  in the runbook is what retires them in practice (unverified in a live event;
  the reasoning is by construction, not by measurement).
- A committed blob can in principle contain a base64 token that decodes into
  an 8-character window of a hex flag body by coincidence. The lint treats
  that as a finding; the resolution is to re-run packaging, not to widen the
  lint.
- `challenge-app/db/seeds/audit.js` and the Option B equivalent remain
  committed with the fixtures from the last packaging run on each author
  machine. Fresh clones carry whatever was last committed; the packaging run
  before an event is the step that syncs them to the live values.
