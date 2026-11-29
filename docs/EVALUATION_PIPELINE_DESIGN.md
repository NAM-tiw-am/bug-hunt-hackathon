Status: draft design note, created 2026-11-29. Implementation is owned by the
evaluation workstream; the gaps below are verified against the current code,
the proposed interface is UNVERIFIED until it is built and tested.

# Modular Evaluation and Scoring by Level

This note replaces the idea of separating levels with a `level` column filter on
one shared evaluator. That filter is data plumbing, not an architecture. The
four levels produce different evidence and need different reviewers, so the
evaluation logic itself must be split and the scoring primitives must stay
shared.

## Current mechanism, verified facts

- `backend/app/evaluator_level.py` runs one handler for all levels. It branches
  on `level_no >= 2` to choose `decide_multi()` or `decide()`. Level 3 and 4
  submissions only open a review item.
- The handler falls back to `payload_data.get("level_no")` or the job payload
  when the stage is not a level stage. That is a client-influenced path into
  level selection and must go.
- ADR-021 added a publication barrier. Every score-affecting handler now locks
  the stage row and returns when `results_published_at` is set. Participant
  totals and submission feedback additionally require a published stage, not
  just the legacy `feedback_released` flag. A modular evaluator must preserve
  this gate in every level module.
- `backend/app/evaluator.py::apply_review_outcome` reads only `code_quality` and
  `root_cause` from the rubric. The `testing` and `evidence` dimensions defined
  in `backend/app/routers/review.py` are ignored.
- `apply_review_outcome` pays points only for rows found in `app.award_claims`
  for the submission. Level 3 and 4 artifacts never create award claims, so an
  accepted artifact review currently produces no ledger points.
- `backend/app/routers/admin.py::record_test_results` rejects every submission
  kind except `bug_report` and `level_report`. Level 3 deterministic hidden
  tests therefore cannot be recorded through the administrator API at all.
- Review work now supports a mandatory independent second review: a reviewer
  who requests it cannot decide the follow-up item, and a second request is
  rejected. LLM and agent review records must fit this workflow instead of
  bypassing it.
- `backend/app/scoring.py` owns the append-only ledger, the unique award claim,
  component splitting and best-member reversal. This part is sound and should
  not be duplicated.

## Decision

Keep `scoring.py` as the only scoring core. Split evaluation into four
level-owned modules behind a registry. The dispatcher selects a module by the
server-owned stage ordinal and never inspects a client field.

```text
backend/app/evaluation/
  context.py        EvalContext built from the submission row and frozen config
  registry.py       {1: level1, 2: level2, 3: level3, 4: level4}
  ground_truth.py   candidate and base-points lookup per level through manifest data
  decisions.py      ReviewDecision model and rubric-to-component mapping hook
  level1.py         deterministic matcher, optional confirmation review
  level2.py         chain-location gate plus mandatory LLM review
  level3.py         deterministic hidden tests plus mandatory agentic review
  level4.py         mandatory agentic review on tests and docs
```

Each module exposes the same interface:

```python
def evaluate(ctx: EvalContext) -> EvaluationResult: ...
```

`EvaluationResult` carries the submission status, flag outcomes, review
requests, scoring unit keys and component values. It does not write the ledger
itself. The shared applier claims scoring units, appends component entries and
finalizes the submission score in one transaction. This keeps the append-only
ledger and award uniqueness in one place.

## Level policy table

| Level | Deterministic | Reviewer | Components |
| --- | --- | --- | --- |
| 1 | `decide()` on one location | optional human or LLM confirmation | evidence_report, optional code_review |
| 2 | `decide_multi()` location coverage gate | mandatory LLM root-cause review | evidence_report, code_review |
| 3 | per-ticket hidden tests with mutation check | mandatory agentic review of repair log and diff | functional_test, code_review, evidence_report |
| 4 | test discrimination gate | mandatory agentic review of tests and docs | testing component via code_review, evidence_report |

Review mode is frozen stage configuration, validated when the stage freezes.
A missing or unsupported mode must fail configuration, never silently skip a
required review. Level 1 may switch between human and LLM confirmation; Level 2
and above must not be disableable for an event.

## Ground truth membership

The `level` column added in migration `0010_gt_bug_level.sql` stays as data, not
as evaluator logic. Candidate selection moves into
`evaluation/ground_truth.py`, which asks the level module which award unit
codes are in scope for a version. The generated
`organizer/gt-manifest.json` is the source of that membership. No evaluator
module hard-codes an award code, and no test should hard-code one either.

Base points also come from the manifest. `gt_bugs.points` only resolves bug
codes. Level 3 repair tickets and Level 4 rubric units need their own resolver
so artifact scoring never silently turns into zero points.

## Review decisions

LLM and agent outputs are not trusted verdicts. They become auditable review
records with:

- submission id, level and scoring unit key;
- decision from the existing vocabulary;
- all five rubric dimensions, not just two;
- reviewer kind (`human`, `llm`, `agent`), model version, prompt hash and
  evidence references;
- reviewer identity and parent link so the independent second-review rule can
  reject a repeat reviewer;
- idempotency key over `(submission_id, reviewer_kind, prompt_hash)`.

LLM and agent decisions enter through the existing review item path so claim
ownership, distinct second review and the publication barrier still apply.
The level module maps rubric dimensions to ledger components.
`apply_review_outcome` becomes a dispatcher to that mapper rather than a single
hard-coded formula. Duplicate queue delivery must produce one ledger component
per unit.

## Scoring units for artifacts

Reuse `app.award_claims` with namespaced unit keys rather than adding a second
claim table. Level 1 and 2 use `BUG-xx`, Level 3 uses repair tickets such as
`P2-04`, Level 4 uses explicit keys such as `L4-TESTS` and `L4-DOCS`. The
existing unique constraint `(stage_id, team_id, award_unit_id)` then protects
all four levels without a schema change. Each level module supplies the base
points for its own keys.

## Level 3 hidden test results

Extend the administrator test-results path so it accepts `level_artifact`
submissions for Level 3 only, routed through the registry. Store per-ticket
results instead of one aggregate fraction, because the discrimination gate
needs to know which submitted test failed on the injected build. The aggregate
`tests_passed / tests_total` component can still be derived for the ledger.

## Required tests

- Registry routes each stage ordinal to the correct module and rejects a
  submission whose stage is not a level stage.
- A Level 1 one-location report on a Level 2 anchor cannot claim that unit.
- A Level 2 symptom-only report cannot auto-accept and requests LLM review.
- A duplicated LLM or agent decision produces one ledger component.
- Level 3 hidden test results are recorded per ticket and cannot be supplied
  for a Level 4 artifact.
- Level 4 `testing` and `evidence` rubric scores change the ledger total.
- Every level evaluator and hidden-test application returns once the stage
  publication marker is set.
- Where second review is configured, a different reviewer must complete it and
  a second request is rejected.
- No participant response exposes review text, model prompt, verdict or points
  before `feedback_released` and `results_published_at` are both set.

## Work split to avoid conflicts

The evaluation workstream owns the four level modules and their tests. The
shared plumbing owner, if any, changes only `scoring.py`, the review decision
schema, the administrator test-results endpoint and the registry. Do not edit
`evaluator_level.py` beyond turning it into the thin dispatcher; all level
behaviour moves into `evaluation/`.

## What not to do

- Do not copy `scoring.py` into four level packages.
- Do not let a client field choose the evaluator or the review mode.
- Do not let an LLM or agent write ledger rows directly or bypass the review
  item path.
- Do not bypass the ADR-021 publication barrier in any level module.
- Do not add another `if level_no == ...` branch to a shared handler.
