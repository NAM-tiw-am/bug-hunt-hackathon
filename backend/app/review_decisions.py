"""Shared review-decision mapping (AUD-017 / REM-050, baseline 7.5).

Reviewer decisions map to exactly one terminal submission status plus a
review-item terminal state. The router (``routers/review.py``,
``record_decision``) writes that state transactionally when the decision is
recorded, and the worker (``evaluator.py``, ``apply_review_outcome``) applies
the same mapping when it scores the persisted decision; the two MUST agree,
so the mapping lives here once instead of being duplicated in both call
sites (previously REM-050 duplicated inline dicts/if-chains).

This module owns mapping only. It never touches the gt schema, the score
ledger, or the publication barrier; those stay in the evaluator.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The accepted decision vocabulary, in review-queue order. This is the single
#: source of truth for the ``DecisionIn`` pattern on the router and for the
#: mapping tables below.
REVIEW_DECISIONS = (
    "accept_full",
    "accept_partial",
    "duplicate",
    "reject_invalid",
    "unplanned_valid",
    "needs_second_review",
)


@dataclass(frozen=True)
class ReviewOutcome:
    """State transition one recorded reviewer decision mandates.

    ``submission_status`` is written to ``app.submissions.status``; whether the
    decision terminalizes the review item (``decided``) or requeues it for a
    second reviewer (``open``, claimed fields cleared) is decided by
    ``requeues_second_review``.
    """

    submission_status: str
    requeues_second_review: bool


#: decision -> submission status / review-item terminality. Previously
#: duplicated as the inline dict in ``routers/review.py::record_decision`` and
#: the if/elif chain in ``evaluator.py::apply_review_outcome``.
_REVIEW_OUTCOMES: dict[str, ReviewOutcome] = {
    "accept_full": ReviewOutcome(submission_status="decided", requeues_second_review=False),
    "accept_partial": ReviewOutcome(submission_status="decided", requeues_second_review=False),
    "duplicate": ReviewOutcome(submission_status="duplicate", requeues_second_review=False),
    "reject_invalid": ReviewOutcome(submission_status="rejected_auto", requeues_second_review=False),
    "unplanned_valid": ReviewOutcome(submission_status="decided", requeues_second_review=False),
    "needs_second_review": ReviewOutcome(submission_status="in_review", requeues_second_review=True),
}

#: Terminal review-item status set by every decision (REM-012): all decisions
#: except ``needs_second_review`` close every open/claimed item for the
#: submission; ``needs_second_review`` reopens the current item unowned so a
#: second reviewer can claim it.
REVIEW_ITEM_DECIDED_STATUS = "decided"


def submission_status_for(decision: str) -> str:
    """Terminal submission status for one reviewer decision.

    Unknown decisions are a caller bug (the router validates the vocabulary
    before recording), so they fail fast instead of silently mapping.
    """
    try:
        return _REVIEW_OUTCOMES[decision].submission_status
    except KeyError:
        raise ValueError(f"unknown review decision: {decision!r}") from None


def requeues_second_review(decision: str) -> bool:
    """True when the decision reopens the item for a second reviewer."""
    try:
        return _REVIEW_OUTCOMES[decision].requeues_second_review
    except KeyError:
        raise ValueError(f"unknown review decision: {decision!r}") from None
