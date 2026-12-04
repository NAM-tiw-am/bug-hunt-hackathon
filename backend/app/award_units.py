"""Manifest-backed award units for Level 3/4 artifact scoring (AUD-002).

This module resolves, for one level stage, the ordered ticket set and each
ticket's base points. It is the single mapping both the evaluator worker
(``apply_review_outcome``) and the admin router (per-ticket test-results
validation) share, so the ticket vocabulary can never drift between the two
write paths (spec 6.4 requirement 2: unknown, duplicate or cross-version
ticket ids must fail closed, never silently zero-score).

Source-of-truth choice (documented for reviewers):

The ticket -> bug mapping is NOT read from the database at scoring time.
Upstream migration ``0026_level_artifact_scoring.sql`` DID add a
``gt.gt_bugs.ticket`` column plus an ``app.submission_ticket_results`` table
(kept for upstream migration-history compatibility), but the live scoring
path deliberately uses neither: the live per-ticket source of truth is the
FROZEN STAGE CONFIG. seed.py derives each level stage's ``repair_tickets``
(ticket -> base points, from the same organizer/gt-manifest.json
``bug['ticket']``/``bug['points']`` fields that ``_level_max_points`` sums
into ``max_points``) and freezes it into the stage row together with
``max_points`` and ``rule_set_hash``. Because the resolver reads only the
app schema, it respects the trust boundary: participant-facing code must
never read the gt schema, and the admin router (which runs on the app role)
can validate tickets without a gt session. The evaluator's gt reads for
L3/L4 points are unnecessary; base points come from the frozen config,
whose sum equals the seeded stage max_points by construction (asserted by
test_level_artifact_scoring.py).

Fail-closed rule: a stage without a frozen ``repair_tickets`` mapping cannot
score artifacts. ``resolve_stage_tickets`` raises ``ApiError('NOT_FOUND')``
with operator diagnostics instead of returning an empty set (an empty set
would let an accepted artifact "earn" nothing while looking decided — the
exact AUD-002 failure mode this module exists to close).

Unit keys (decision packet Q1/Q4, provisional pending owner ratification):
  Level 3: the repair ticket id itself (e.g. ``P2-04``).
  Level 4: ``L4-<ticket>`` (the regression-test unit for that ticket), so L3
  and L4 claims stay distinct pools for the same ticket while both stages'
  base points sum to their own ``max_points``.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from .errors import ApiError

#: Prefix distinguishing a Level 4 regression-test unit from the same
#: ticket's Level 3 repair unit (award claims are unique per
#: (stage_id, team_id, award_unit_id); stages differ anyway, but the prefix
#: keeps unit ids self-describing in the ledger and admin exports).
L4_UNIT_PREFIX = "L4-"

#: Stage-config key holding the frozen {ticket: base_points} mapping.
REPAIR_TICKETS_CONFIG_KEY = "repair_tickets"


@dataclass(frozen=True)
class TicketUnit:
    """One scoreable L3/L4 unit: the ticket plus its derived award-unit id."""

    ticket_id: str
    base_points: float
    award_unit_id: str

    @classmethod
    def for_level(cls, ticket_id: str, base_points: float, level_no: int) -> TicketUnit:
        return cls(
            ticket_id=ticket_id,
            base_points=float(base_points),
            award_unit_id=f"{L4_UNIT_PREFIX}{ticket_id}" if level_no == 4 else ticket_id,
        )


def resolve_stage_tickets(session: Session, stage_id: str) -> list[TicketUnit]:
    """Resolve the ordered ticket units for one level stage (3 or 4).

    Reads the frozen stage config (app schema only, no gt access). Fails
    closed with operator diagnostics when the stage is not a level stage,
    is not level 3/4, or was created without the frozen ``repair_tickets``
    mapping — an event whose L3/L4 stages predate AUD-002 (e.g. created via
    the bare levels/bootstrap endpoint with empty config) cannot score
    artifacts and must say so, not silently award zero.
    """
    stage = (
        session.execute(
            text("SELECT kind, ordinal, config FROM app.stages WHERE id = CAST(:s AS uuid)"),
            {"s": stage_id},
        )
        .mappings()
        .first()
    )
    if stage is None:
        raise ApiError(
            "NOT_FOUND",
            message=f"No level stage {stage_id} exists, so its repair-ticket units cannot be resolved.",
            details={"stage_id": "No such stage."},
        )
    if stage["kind"] != "level" or int(stage["ordinal"] or 0) not in (3, 4):
        raise ApiError(
            "VALIDATION_ERROR",
            message=f"Stage {stage_id} is not a Level 3/4 level stage; ticket units apply only to Level 3/4.",
            details={"stage_id": "Ticket units apply only to Level 3/4 level stages."},
        )
    level_no = int(stage["ordinal"])
    cfg = stage["config"] or {}
    tickets = cfg.get(REPAIR_TICKETS_CONFIG_KEY)
    if not isinstance(tickets, dict) or not tickets:
        raise ApiError(
            "NOT_FOUND",
            message=(
                f"Level stage {stage_id} has no frozen repair-ticket mapping in its config; "
                "re-run the seed or record the challenge package before scoring artifacts "
                "(AUD-002 fail-closed)."
            ),
            details={
                "stage_id": (
                    "This level stage has no frozen repair-ticket mapping in its config; "
                    "re-run the seed or record the challenge package before scoring artifacts "
                    "(AUD-002 fail-closed)."
                )
            },
        )
    # Ticket ids are operator data from the frozen manifest; order them so
    # claim/ledger writes (and admin exports) are deterministic.
    units: list[TicketUnit] = []
    for ticket, points in sorted(tickets.items()):
        # PDF-Q3: base points come from a frozen JSON config, not a typed
        # column; a hand-edited or corrupt value must fail closed naming the
        # offending ticket, never silently score NaN/0 points (the job
        # dead-letters with an operator-readable last_error).
        try:
            base = float(points)
        except (TypeError, ValueError) as err:
            raise ApiError(
                "VALIDATION_ERROR",
                message=(
                    f"Repair ticket {ticket} on stage {stage_id} has non-numeric base points "
                    f"({points!r}); fix the frozen stage config before scoring artifacts."
                ),
                details={"tickets": {ticket: {"base_points": repr(points)}}},
            ) from err
        if base < 0:
            raise ApiError(
                "VALIDATION_ERROR",
                message=(
                    f"Repair ticket {ticket} on stage {stage_id} has negative base points "
                    f"({points!r}); fix the frozen stage config before scoring artifacts."
                ),
                details={"tickets": {ticket: {"base_points": repr(points)}}},
            )
        units.append(TicketUnit.for_level(str(ticket), base, level_no))
    return units


def validate_ticket_ids(units: list[TicketUnit], ticket_ids: list[str]) -> None:
    """Fail closed on any ticket id outside the frozen unit set (spec 6.4.2).

    Unknown ids raise ``VALIDATION_ERROR`` with the offending ids and the
    accepted vocabulary, so the operator sees a readable diagnostic instead
    of a partial silent zero. Duplicates are rejected the same way: one row
    per ticket is the contract of the per-ticket payload.
    """
    known = {u.ticket_id for u in units}
    unknown = sorted({t for t in ticket_ids if t not in known})
    if unknown:
        raise ApiError(
            "VALIDATION_ERROR",
            details={
                "tickets": {
                    "unknown": unknown,
                    "expected": sorted(known),
                    "message": "Unknown ticket id(s) for this stage's frozen repair set.",
                }
            },
        )
    seen: set[str] = set()
    dupes: list[str] = []
    for t in ticket_ids:
        if t in seen and t not in dupes:
            dupes.append(t)
        seen.add(t)
    if dupes:
        raise ApiError(
            "VALIDATION_ERROR",
            details={"tickets": {"duplicate": sorted(dupes), "message": "Each ticket may appear once."}},
        )
