# Human Decisions Required — Round 2026-12-01

This is the consolidated decision queue (master prompt §10 format). It merges the 8 code-grounded questions from `discovery/question-bank.md` (Q1-Q8) with the decision-classified findings from the audit. The 7 highest-impact decisions are below in priority order; full detail for Q1-Q8 lives in `discovery/question-bank.md`. Your answers will be recorded in `discovery/confirmed-decisions.md` and `discovery/decision-log.md`, and implementation work follows `remediation/SOLUTIONS.md` (every DEC maps to a fix group there).

---

## DEC-2. Ship one or two repository options on 6 Dec, given Option B is unscoreable? (from Q1)

**Problem:** Option B (clean Marina tree) has an empty GT bug set — a team locking B can score 0 no matter what they do; B also carries documented unplanned XSS and an unauthenticated `/admin/overview` (REM-047).
**Current:** Both options seeded; lock endpoint accepts either; UI offers both.
**Why needed:** This decides whether the interim guard (SOLUTIONS AUD-006 — make unscoreable options un-lockable) becomes permanent or is reverted after B gets GT.
**Options:** (a) plant defects+GT+hidden tests for B and certify equivalence (READY blocker, ~5 days); (b) ship Option A only for this event; (c) ship both, accept B teams score 0.
**Recommended option:** **(b) Option A only for 6 Dec**; pursue (a) for the next edition.
**Reasoning:** A's GT is generated and audited (22 award units); B's is empty and its surfaces untracked. The certification work competes with load test and dry run on the same calendar.
**Trade-offs:** Rules/UI language about "two repository options" (COMPETITION_RULES.md:60-63, EVENT_FLOW.md:31-34) must be edited before publication; teams lose the choice this edition.
**Cost:** ~30 min of doc/copy edits + the AUD-006 guard stays.
**Risk:** (c) risks a score-zero team and a live dispute; (a) risks the schedule.
**Reversibility:** High.
**Human approval:** Denied, You must prepare both the options as it's going to be a core part of the event.
**Next steps:** (a): file the B-GT build as a post-event project.

## DEC-3. Rewrite scope for participant docs (handbook + rules) to the four-level flow? (from Q8)

**Problem:** The handbook/rules still teach the retired v1 report-desk flow, and the handbook's worked example literally reveals a planted defect answer (search.js LIKE-wildcards) — one organizer mistake from shipping a cheat sheet.
**Why needed:** `rules_published` is a go-live readiness gate; whatever `/rules` serves is the dispute contract.
**Options:** (a) full rewrite of handbook + rules + spec sections to four-level, delete the worked example, same owner, before T-2; (b) publish current rules text as-is, fix handbook only; (c) let them diverge.
**Recommended option:** **(a)**.
**Reasoning:** The rules-acceptance gate records acceptance per version of whatever text is live; divergence = unresolvable disputes. The handbook header itself demands organizer review before publication.
**Trade-offs:** ~half a day of writing; printed PDFs must be regenerated.
**Cost:** 0.5 day (AUD-007 in SOLUTIONS).
**Risk:** Not doing it.
**Reversibility:** High.
**Human approval:** Approved.
**Next steps:** I execute AUD-007 once you confirm scope + the replacement grace-window copy for Q5's answer.

## DEC-4. Coverage gate: enforce 85% or document the real 65%? (from Q19 of cleanup sweep)

**Problem:** CI enforces `--fail-under=65` (ci.yml:239) while TESTING_STRATEGY.md:139 and CI_CD_PIPELINE.md:46 claim 85%.
**Options:** (a) raise the gate to 85 (needs ~20 pts of new coverage — weeks); (b) correct the docs to 65 and schedule the raise post-event.
**Recommended option:** **(b)**.
**Reasoning:** Honest now; fabricating 85 by chasing coverage numbers before the event is exactly the anti-pattern the master prompt bans.
**Trade-offs:** none material. **Cost:** 10 min. **Risk:** none. **Reversibility:** high.
**Human approval:** approved B.
**Next steps:** docs fix (AUD-018/025 batch).

## DEC-5. Access-token storage: minimal removal vs full cookie transport? (AUD-012)

**Problem:** Access token written to localStorage on every refresh, never cleaned; contradicts SECURITY_ARCHITECTURE §1 ("memory only").
**Options:** (a) minimal: drop localStorage write, keep BroadcastChannel for tabs, accept re-login on reload, clean legacy key; (b) full: refresh cookie (httpOnly) + CSRF header, tokenless signal to tabs.
**Recommended option:** **(a) before the event; (b) as the post-event hardening.**
**Reasoning:** (a) is an hour and closes the persistence finding; (b) touches every authenticated call days before a single-shot event.
**Trade-offs:** (a): reload = login again (single-shot event, acceptable; participants login once anyway). **Cost:** (a) 1h; (b) ~1 day. **Risk:** (b) rushed = auth breakage on event day. **Reversibility:** high. **Human approval:** Approved option A.
**Next steps:** SOLUTIONS AUD-012 executes (a) on your confirm.

## DEC-6. Reviewer separation of duties: who may decide review items? (from Q6)

**Problem:** API lets organizers/admins claim and decide review items; the reviewer handbook declares they must not; frontend already restricts `/review` to reviewers.
**Options:** (a) leave overlap documented as surge capacity; (b) restrict decide/claim to reviewer role in API; (c) organizers monitor-only.
**Recommended option:** **(c) monitor-only for organizers/admins.**
**Reasoning:** Same account deciding reports and releasing results weakens the audit story disputes rely on; frontend already implements the split — the API is the loose edge. Two seeded reviewer accounts then become a staffing constraint (illness = blocked release) — test in dry run.
**Cost:** ~1 h (deps.py scoping). **Risk:** reviewer-pool single point; document an emergency step-up override. **Reversibility:** high. **Human approval:** Approved, but be sure that it's easy to change in code the abilities and limits each role will get (via YMAL or json file).
**Next steps:** If approved: scope `require_staff` split in `deps.py:129-135`; add a test that organizer POST /review/items/{id}/claim → 403.

## DEC-7. Missed level recovery: terminal, organizer override, or gate rescope? (from Q7)

**Problem:** `missed` level has no recovery endpoint; one absentee freezes their whole team at the next gate. 
**Options:** (a) missed is terminal; (b) audited, step-up organizer endpoint marks a participant's level done (pointer advance via flow.py:133-141); (c) gate counts auto-submitted teammates as satisfied.
**Recommended option:** **(b)**, keeping (c) as the default story.
**Reasoning:** The desk will face this; today's only answer is database surgery, which the playbook forbids. The domain module already owns legal transitions — a guarded wrapper, not new machinery.
**Cost:** ~2 h + tests. **Risk:** low (audited + step-up + reason). **Reversibility:** high. **Human approval:** Approved (changes participant-visible fairness rules → rules text note).
**Next steps:** If approved: new route in admin_levels.py + rules-text sentence (folds into DEC-3 rewrite) + test.

## DEC-8. The 50-100-question discovery bank — see `discovery/question-bank.md`

Q2-Q8 above ARE the current top of that bank; the audit found the remainder of the codebase's open questions resolve from repository evidence (documented across the area reports), so the bank does not need padding to an arbitrary count. Remaining lower-priority decision items: event schedule shape (Q3: equal windows vs phase-split — recommend equal, decide at dry run), hidden-test runner endpoint (Q4: fix gate + keep flag off), lead-never-locks policy (Q5: auto_after_grace_s with disclosed grace — pairs with DEC-2's single-option outcome).
