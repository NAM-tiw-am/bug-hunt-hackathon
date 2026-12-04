Status: accepted; append-only decision record (audit discovery lineage), newest entries at the bottom
# Decision Log

Append-only decision record. Newest entries at the bottom. Format follows
`question-bank.md` / `confirmed-decisions.md` (audit discovery lineage).

---

## 2026-12-02: Devansh workstream: Q1-Q8 provisional dispositions (implementation-scoped)

Owner decision packet from `docs/audit/human-decisions-required.md` (DEC-2 + Q1-Q8)
was assembled for the Devansh implementation programme
(`docs/DEVANSH_IMPLEMENTATION_SPEC.md`). No owner answer arrived before the
implementation window; per the execution prompt, work proceeded on the documented
recommendations with provisional, clearly-gated policy. Every disposition below is
reversible and none changes published v1 component weights or invents production
max-points values.

| Q | Subject | Disposition taken (provisional unless noted) |
|---|---|---|
| Q1 | L3 scoreable ticket units, base points, per-ticket test credit | Per-ticket award units (one per repair ticket); base points derived from the frozen ground-truth manifest ticket→bug-points mapping (the same derivation `seed.py` already uses for L3/L4 stage `max_points`, so unit sums equal the existing stage ceiling; no new numbers). Per-ticket functional credit computed independently per ticket from stored per-ticket test outcomes (`tests_passed/tests_total`); partial pass scales only that ticket's `functional_test` component. Ticket is claimable when the artifact review is accepted; a ticket with zero passed tests earns no `functional_test` component. First recorded outcome per ticket is final; corrections go through the existing manual-adjustment path. **Pending owner ratification.** |
| Q2 | L4 rubric-dimension → ledger-component mapping | Preserve the three component families and current event weights (0.5/0.3/0.2) unchanged. `code_review` = existing v1 review-quality formula (`root_cause` + `code_quality`, existing floors). For artifact accepts (L3/L4) `evidence_report` uses `max(evidence_axis, 0.6)`, mirroring the evaluator's existing treatment of the evidence axis; artifacts have no alias-evidence signal. The `testing` and `functionality` axes remain recorded-but-not-scored in v1 (as today) pending owner approval; listed as a gated gap, not silently dropped. **Pending owner ratification.** |
| Q3 | Publication gating for artifact scores | No change: ADR-021 barrier semantics apply unchanged; artifact scores are computed server-side pre-publication and become participant-visible only after `results_published_at`. Same rule as L1/L2. |
| Q4 | L4 deliverable units | Per-ticket regression-test units (ticket-scoped, same manifest base-points derivation; matches L4 stage `max_points` = summed ticket points and the Level 4 explain text "a regression test for each repaired ticket"). The documentation dimension feeds `evidence_report` via the rubric evidence axis (Q2). No separate L4-DOCS unit in v1; the stage ceiling math does not support one. **Pending owner ratification.** |
| Q5 | Evaluator module split / registry | No new evaluator registry. The AUD-017 extraction of shared level-submission helpers into a domain module (ending the router→worker import) is the only boundary introduced in this pass. |
| Q6 (DEC-6) | Data-driven role matrix | JSON matrix (stdlib `json`; no new dependency), loaded at startup, enforced for review-queue actions. Organizers and admins are monitor-only on review claim/decide/release (binding confirmed decision DEC-6); the documented admin override in `record_decision` is removed with the matrix in place. Reviewer claim release is claimer-only. **Confirmed decision; binding, not provisional.** |
| Q7 (DEC-2) | Ship one or two repository options | Event-content policy, outside this workstream's implementation scope. AUD-006 un-lockable guard stays; the admin repo-options UI must render lockability from backend state, never hardcode "Option A only". Owner recommendation on file: Option A only for 6 Dec. |
| Q8 | Production per-level max_points | Dev seed values remain labeled provisional (development profile). Production values stay an organizer approval item; readiness fails closed with operator diagnostics when a required frozen-config value is missing. |

Cross-reference: implementation details live in
`docs/DEVANSH_IMPLEMENTATION_SPEC.md` §6.4-6.8 and the scoring model doc; the
per-ticket results schema is migration `0029_level_ticket_results.sql`.
