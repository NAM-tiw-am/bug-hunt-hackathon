# DB-4 Wave 3 Review - Iteration 1, Reviewer R2 (fresh context)

- **Reviewer:** R2, iteration 1 - independent fresh-context pass; no other reviewer's report read.
- **Scope:** Wave 3 (email identity / tenant-aware registration & login - DECISION-GATED, BLOCKED
  pending owner Q1/Q2 by design). Review of a gated wave = leakage audit + decision-packet quality.
- **Repo/branch:** `/home/z/my-project/bug-hunt-hackathon`, `fix/db-4-event-scoped-state-integrity`
  (merge-base `22dadfe`, branch tip `74e920a`; diff `main...HEAD` = 56 files, +6699/−191).
- **Method:** full `git diff main...HEAD` dumped and grepped for auth-adjacent changes; auth.py read
  in full login region and diffed hunk-by-hunk vs `main`; AUTH_EMAIL_BRIEF.md cite spot-checks (8
  checked, not 3); DECISIONS.md/STATUS.md/WAVE_LOG.md cross-read; migration files listed.

---

## Verdict

**PASS - the gated wave closes cleanly.** Zero activation-adjacent changes leaked onto the branch;
the only auth.py diff vs main is the permitted Wave-2 D-2 `ORDER BY` at `/me`; the decision packet
(`AUTH_EMAIL_BRIEF.md`) is sufficient for an owner to answer Q1/Q2 without reading code; Q1/Q2 are
correctly PENDING with gates recorded. Three minor findings below (2 doc-drift, 1 commit hygiene),
none blocking the wave gate.

---

## Independent checks

### 1. Leakage audit - CLEAN

Greps over `git diff main...HEAD` for changed lines touching login flow, registration endpoints,
users email queries, new unique index/constraint on users, `LoginIn` schema, tenant-slug resolution:

- **`backend/app/routers/auth.py`: exactly ONE hunk** - the `/me` query at line 567 (Wave-2 D-2
  ORDER BY; see check 2). Login (`:65-239`), `LoginIn` (`:60-62`), `/auth/register` (`:249-297`),
  refresh/step-up paths: byte-identical to main (no hunk touches them; blob hashes
  `e9d323e`→`e382c8a` differ only by that hunk; working tree clean vs HEAD for `backend/`).
- **No new unique index/constraint on users:** migration `0026_db4_constraint_hardening.sql` has
  zero matches for `users|email` (verified by grep; its objects are gt_revisions FK/unique,
  execution FKs, review_items index, one REVOKE). No `0027`/users/email-named migration exists
  (`ls backend/migrations/` - tail `…0025_level_ticket_results, 0026_db4_constraint_hardening`).
- **No `LoginIn` schema change:** `LoginIn` still `{email: EmailStr, password: str}` (`auth.py:60-62`);
  no `tenant` field anywhere.
- **No tenant-slug resolution code added:** the only `slug` hits in app-code diffs are the
  pre-existing `e.slug` in `/me`'s SELECT list (present verbatim on main - verified via
  `git show main:backend/app/routers/auth.py`; the D-2 hunk changes WHERE/ORDER BY only, SELECT
  list preserved per contract). No `X-Tenant` header, no middleware, no subdomain code added
  (grep hits for those words are doc text / a test-fixture tenant insert / unrelated PLAN text).
- **Zero frontend files in the branch diff** - no login form touched.
- Remaining email/login mentions in the diff are: (a) the brief document itself, (b) Wave-2/4 test
  fixtures (`MULTI_EMAIL = "p1.team1@example.com"` etc.) that log in through the **existing**
  `flow_helpers.flow_client` → existing `POST /v1/auth/login {email,password}` contract with no
  new tenant/login assertions, (c) TODO.md task text, (d) pre-existing SELECT lists carried
  verbatim in Wave-2 event-scoping rewrites.
- `backend/seed.py` diff: only a `DELETE FROM app.tenants` reset-ordering change - no user/email
  identity semantics. `models/schemas/deps/database/main`: absent from the diff entirely.

**Conclusion: zero activation-adjacent changes. Confirmed independently.**

### 2. auth.py login path vs main - IDENTICAL in behavior

Login path read in full (`auth.py:65-239` current branch): rate-limit `login:{ip}` +
`login-u:{email.lower()}` (`:81-82`); global `SELECT … WHERE lower(email) = :e FOR UPDATE` +
`.mappings().first()` (`:84-94`); dummy-Argon2 unknown-email path (`:99-102`); participant
membership check (`:103-110`); first-password claim (`:118-137`); session cap reclaim/evict
(`:141-186`); session/refresh insert + audit (`:188-227`). The **entire** auth.py diff vs main is
this one hunk (in `/me`, NOT in login):

```diff
-                    "WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) LIMIT 1"
+                    "WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) "
+                    # DECISIONS.md D-2: deterministic interim pending owner Q3;
+                    # upgrade path = explicit active-event selection contract.
+                    "ORDER BY (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id "
+                    "LIMIT 1"
```

This is exactly the permitted D-2 change (DECISIONS.md D-2 lists `auth.py:570 (/v1/me)` among the
nine sites; SELECT list preserved verbatim). No behavioral difference in login exists.

### 3. AUTH_EMAIL_BRIEF.md - packet quality

**Sufficiency for an owner decision on Q1/Q2 without further code reading: YES.** The packet
contains: current index record (`ix_app_users_email` on bare `(email)`, `0001_init.sql:519`,
plain unique index across ALL tenants, adjacent `role`/`tenant_id` indexes); login SQL quoted
verbatim (`auth.py:84-94`, incl. the `.first()` row-dropping hazard); complete call-site
inventory (6 production sites with per-site "what breaks if same email in 2 tenants" analysis,
plus adjacent rate-limit-key/writes/IntegrityError rows, plus a 27-file test-inventory table);
tenant-identifier options (5 options with non-enumeration analysis; `app.tenants.slug` UNIQUE
identified as the only viable login identifier, `0001:53-60`); preflight SQL (5 queries a–e:
within-tenant duplicates, cross-tenant same-email, case debt, dangling refs, live index shape);
recommended design with the deploy-order hard requirement (login resolution live BEFORE the
tenant-scoped unique index - "flipping the index before the login change ships is the forbidden
ordering", §5 item 7 + §7's explicit cross-tenant-takeover coupling analysis).

**Staleness spot-checks - 8 cites verified against the current tree:**

| Cite | Result |
|---|---|
| `auth.py:84-94` login SELECT / `:88-90` / `:82` / `:272` register write | exact ✓ |
| `admin.py:1191-1201` existing-account lookup, `:1214`, `:1221-1225` cross-tenant guard, `:1487/1490-1492/1502/1516` roster | exact ✓ (admin.py untouched by the branch) |
| `0001_init.sql:519-521`, `:53-60`, `:83-97` | exact ✓ |
| `seed.py:723-744`, `:949-963` (literal lowercase emails, no `.lower()`) | exact ✓ |
| `frontend Login.tsx:29`, `AdminLogin.tsx:22`, `auth.tsx:217-222`, `config.py:103` | exact ✓ |
| `test_auth_http_lifecycle.py:219` mixed-case email, `:243` | exact ✓ |
| `test_release_barrier_and_late_mutations.py:32/244/356`, `test_flow_gates.py:326` | exact ✓ (test files changed by other waves but these lines still hold the cited user-by-email queries) |
| `auth.py:570/584` + `/me` range `557-604` | **STALE - see F1** |

### 4. DECISIONS.md six owner questions

All six present with recommended defaults. **Q1 and Q2 are correctly `PENDING`** and their gate is
stated: "Wave 3 activation: the `(tenant_id, lower(email))` unique index and any login contract
change" / "Same as Q1". Answer log: "None yet" (packet not yet sent; goes with the implementation
PR + final report) - consistent with a correctly-blocked wave. Consequence of each answer is fully
stated **in the packet** (`AUTH_EMAIL_BRIEF.md` §5: tenant-local branch = additive slug login +
`AND tenant_id = :t FOR UPDATE` + index migration LAST, deploy-order hard requirement §5.7; global
branch = keep `ix_app_users_email` (optionally harden to `lower(email)`), record in DECISIONS,
retire/replace AUD-026, no login change). See F2 for the DECISIONS.md-side gap.

---

## Findings (numbered; none blocking)

1. **F1 (minor, doc drift):** `AUTH_EMAIL_BRIEF.md` cites into the `/me` region are stale by +4
   lines after Wave 2's D-2 edit (auth.py's only change). §6 Q3 row cites "arbitrary `LIMIT 1`
   … at `auth.py:570, 584` today"; in the current tree those are `:574` (team query, now preceded
   by the D-2 ORDER BY) and `:588` (rules-version query), and `/me`'s range is now `557-608`, not
   `557-604`. Substantively, the "arbitrary LIMIT 1" characterization at the first site is also
   superseded by D-2 (it is now deterministic live-first; only the rules-version `LIMIT 1` at
   current `:588` remains arbitrary). The cites were exact at Wave-0 authoring time; the brief was
   not refreshed after Wave 2. Fix: one drift footnote or cite refresh. All other cites checked
   (8+ files) are exact.
2. **F2 (minor, packet ergonomics):** `DECISIONS.md`'s Q1/Q2 rows carry the gate and recommended
   default but not the consequence of each answer (global → record + keep/harden `ix_app_users_email`,
   no tenant-local index; tenant-local → slug login + index LAST per deploy-order) and no pointer
   to `AUTH_EMAIL_BRIEF.md` §5/§6/§7. The packet travels together (WAVE_LOG/PLAN reference AEB;
   PR description + final report), so the owner does receive the full branches - but a one-line
   "see AUTH_EMAIL_BRIEF.md §5" on the Q1/Q2 rows would make the questions answerable from
   DECISIONS.md alone.
3. **F3 (minor, commit hygiene):** the Wave 3 `WAVE_LOG.md` entry ("DECISION-GATED - BLOCKED,
   correctly", listing the wave's deliverables and the 0027-at-authoring-time note) exists only
   as an **unstaged working-tree change** - it must be committed together with this review file to
   formally close the wave's documentation trail. (WAVE_LOG section order runs W0→W1→W2→W4→W3,
   i.e. execution order with the gated wave last - acceptable, noted only.)

**Observations (verified clean, no action):** login/registration/LoginIn/tenant-resolution
untouched (checks 1-2); no 0027 or users-index migration authored (matches the wave's "no
migration authored" claim in WAVE_LOG, independently confirmed); blocker recorded consistently in
DECISIONS.md (Q1/Q2 PENDING + answer log), STATUS.md ("blocks Wave 3 activation … does NOT block
Waves 0/2/4") and the WAVE_LOG entry.

---

## Packet-quality assessment

**Sufficient - decision-ready.** An owner holding `AUTH_EMAIL_BRIEF.md` alone can answer Q1/Q2:
the current state (global bare-`email` unique index; unscoped `lower(email) … FOR UPDATE` login
with `.first()`), the blast radius (6 call sites + rate-limit key + error semantics, each with a
"what breaks" column; §7's cross-tenant-takeover coupling), the options (5 tenant-resolution
candidates with the enumeration rejection), the data preflight (SQL a–e ready to run), and the
two answer branches with the deploy-order constraint. Quality deductions are only F1 (stale
`/me`-region line cites, +4 lines) and F2 (DECISIONS.md rows don't self-contain the branch
consequences) - neither blocks a decision.

## Wave-gate answer

**CLOSEABLE - YES.** Wave 3 is correctly blocked: gated deliverable was the decision packet, it
was delivered with evidence, Q1/Q2 remain PENDING with the packet unsent, and **nothing
activation-adjacent leaked onto the branch** (no login/registration code change, no users index/
constraint, no `LoginIn` change, no tenant-slug resolution code, no frontend change - verified
independently by hunk-level diff inspection and greps). The wave gate closes cleanly once F3's
unstaged WAVE_LOG entry (and this review) are committed; F1/F2 are optional one-line doc polish
that can ride along in that same docs commit.

- R2, iteration 1, fresh context.
