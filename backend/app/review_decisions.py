"""Single-source review decision semantics (AUD-017 / REM-050).

Reviewer decisions map to exactly one terminal submission status plus a
review-item terminal state. The router (``routers/review.py``,
``record_decision``) writes that state transactionally when the decision is
recorded, and the worker (``evaluator.py``, ``apply_review_outcome``) applies
the same mapping when it scores the persisted decision; the two MUST agree,
so the mapping lives here once instead of being duplicated in both call
sites (previously REM-050 duplicated inline dicts/if-chains).

This module is the single owner of:

- the legal reviewer decision set (``DecisionIn`` validates against it);
- the decision -> (submission_status, item_terminal) mapping, so the router
  and the evaluator cannot drift (they previously had to be "kept in
  lockstep" by comment only).

``item_terminal`` is the review-item state a decision lands in when the
DECIDING item is closed: terminal decisions decide the item, while
``needs_second_review`` reopens it ('open', claimed_by NULL) so a second
reviewer can claim it.

This module owns mapping only. It never touches the gt schema, the score
ledger, or the publication barrier; those stay in the evaluator.

Import-boundary rule (AUD-017): this module must never import anything from
``app.routers``; both consumers import from here. Behavior is byte-identical
to the pre-refactor copies (tests/test_import_boundaries.py and the existing
review/evaluator suites pin the transitions).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReviewDecisionOutcome:
    """Server-owned outcome of one reviewer decision.

    submission_status: the app.submissions.status written for the decision.
    item_terminal:     the app.review_items.status the deciding item lands in.
    """

    submission_status: str
    item_terminal: str


# REM-012 legal decision set. The tuple order defines the DecisionIn regex
# alternation (docs/API_REFERENCE.md contract), so it must stay stable.
# This is the single source of truth for the ``DecisionIn`` pattern on the
# router and for the mapping table below.
LEGAL_REVIEW_DECISIONS: tuple[str, ...] = (
    "accept_full",
    "accept_partial",
    "duplicate",
    "reject_invalid",
    "unplanned_valid",
    "needs_second_review",
)

# Compatibility alias: the PR's round-2/3 fixes and their tests import the
# vocabulary under the historical name. Same tuple object, one source of truth.
REVIEW_DECISIONS: tuple[str, ...] = LEGAL_REVIEW_DECISIONS

# unplanned_valid is terminal and scored (the evaluator pays it); needs_second_review
# requeues the item as 'open' so a second reviewer can claim it; every other
# decision terminalizes the item ('decided') and the submission per the map.
REVIEW_DECISION_OUTCOMES: dict[str, ReviewDecisionOutcome] = {
    "accept_full": ReviewDecisionOutcome(submission_status="decided", item_terminal="decided"),
    "accept_partial": ReviewDecisionOutcome(submission_status="decided", item_terminal="decided"),
    "duplicate": ReviewDecisionOutcome(submission_status="duplicate", item_terminal="decided"),
    "reject_invalid": ReviewDecisionOutcome(submission_status="rejected_auto", item_terminal="decided"),
    "unplanned_valid": ReviewDecisionOutcome(submission_status="decided", item_terminal="decided"),
    "needs_second_review": ReviewDecisionOutcome(submission_status="in_review", item_terminal="open"),
}

assert set(REVIEW_DECISION_OUTCOMES) == set(LEGAL_REVIEW_DECISIONS)

#: Terminal review-item status set by every terminal decision (REM-012): all
#: decisions except ``needs_second_review`` close every open/claimed item for
#: the submission; ``needs_second_review`` reopens the current item unowned so
#: a second reviewer can claim it.
REVIEW_ITEM_DECIDED_STATUS = "decided"


def outcome_for(decision: str) -> ReviewDecisionOutcome:
    """Outcome for a legal decision; unknown decisions fail closed."""
    try:
        return REVIEW_DECISION_OUTCOMES[decision]
    except KeyError:
        raise ValueError(f"unknown review decision {decision!r}") from None


def submission_status_for(decision: str) -> str:
    """Terminal submission status for one reviewer decision.

    Compatibility helper over :func:`outcome_for` (round-2 consumers and
    tests use the flat name); unknown decisions fail closed.
    """
    return outcome_for(decision).submission_status


def requeues_second_review(decision: str) -> bool:
    """True when the decision reopens the item for a second reviewer."""
    return outcome_for(decision).item_terminal == "open"
