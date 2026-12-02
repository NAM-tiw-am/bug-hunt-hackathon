# Confirmed Decisions — Round 2026-12-01 (owner answers recorded 2026-12-02)

Source: the owner's edits to `../human-decisions-required.md` (fork `main`, commit `238450f`, "Added human approval"). This file is the consolidated decision record the decision queue promised; implementation follows `../remediation/SOLUTIONS.md` and the ordering in `../remediation-roadmap.md` and root `TODO.md` §2.

| DEC | Question | Owner decision | Implementation consequence |
| --- | --- | --- | --- |
| DEC-1 | Fate of the 7 mock admin pages | Withdrawn — the owner deleted the section; no separate ruling | AUD-003 stands as the engineering item: route the real Participants page and gate the mock twin; the mock pages' fate rides with that fix. |
| DEC-2 | Ship one or two repository options given Option B is unscoreable | **Denied ship-A-only — both options are core to the event; prepare both.** | AUD-006 changes direction: plant defects + GT + hidden tests for Option B, certify A/B parity, keep the unscoreable-option lock guard until B is scoreable. Filed as TODO §2 work before 6 Dec. |
| DEC-3 | Rewrite participant handbook/rules to the four-level flow | **Approved** (full rewrite; delete the leaked worked example) | Execute SOLUTIONS AUD-007 before publication; `/rules` and the handbook must serve the same text. |
| DEC-4 | Coverage gate: enforce 85% or document the real number | **Approved option (b)** — document the enforced gate, raise later | Done: gate and docs now agree at `--fail-under=80` combined; raising further is post-event. |
| DEC-5 | Access-token storage: minimal removal vs full cookie transport | **Approved option (a)** — minimal removal (tokenless broadcast + cookie refresh) | Landed this round (AUD-012 closed); option (b) remains post-event hardening. |
| DEC-6 | Reviewer separation of duties | **Approved monitor-only for organizers/admins, with the requirement that role abilities/limits be easy to change in code via a YAML or JSON file** | Scope `deps.py` from a data-driven role matrix (YAML/JSON config); organizers/admins monitor-only on review items; add the organizer claim/decide → 403 test. |
| DEC-7 | Missed level recovery | **Approved option (b)** (audited, step-up organizer recovery endpoint) **keeping (c) as the default story** (gate counts auto-submitted teammates as satisfied) | Endpoint landed (F-B-02); the participant-visible rules sentence folds into the DEC-3 rewrite. |
| DEC-8 | Question bank scope | Noted: Q2-Q8 remain the bank's top; lower-priority items (Q3 schedule shape, Q4 hidden-test runner, Q5 lead-never-locks grace) resolve at dry run or from repository evidence | No action until dry run. |
