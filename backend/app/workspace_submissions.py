"""Server-owned deadline and submission fence (v3.6 spec §7.2/§7.3/§7.4).

Manual submit, deadline auto-submit, retries and worker restarts call ONE
canonical service: :func:`submit_workspace_level`. The workspace fence is part
of the existing ordered submission transaction - NOT a second authority and
NOT a post-commit side effect:

    BEGIN
      reserve idempotency key and payload hash
      SELECT stage row ... FOR UPDATE        -- stage row BEFORE workspace row
      now = SELECT clock_timestamp()         -- the only acceptance clock read
      validate in order: paused -> not active -> ended -> caps/schema
      SELECT workspace_state ... FOR UPDATE  -- same order for manual and auto
      lock every team-member pointer row (sorted, inside _close_team_level
      AFTER the workspace row)               -- stage -> workspace -> pointers:
                                             -- one lock order across every
                                             -- submit path (levels.py submit and
                                             -- auto_submit.py both lock the
                                             -- stage row before the pointer)
      verify stage/team/level/workspace mapping and expected epoch
      if a final submission already exists for (workspace_id, level_no):
          return that submission + append an attempt audit event
      if auto-submit and now < deadline+grace: return NOT_DUE
      require workspace status = open
      require now <= deadline+grace (manual; the grace window is the
      participant's, matching levels.py submit and accept_change)
      watermark = revision; write_epoch += 1; status = materializing
      INSERT immutable submission shell (+ evaluation job, attempt audit, outbox)
    COMMIT

The shell row keeps the standard submission identity (UUID, idempotency key,
received_at) so migration 0017_workspace_tables.sql is purely additive.
Materialization of the artifact bytes (§7.3 steps 4-7) is a separate
component; it consumes :func:`mark_submission_frozen` below and the
reconstruction helper in :mod:`app.workspace`.
"""

from __future__ import annotations

import json as jsonlib
import logging
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import flow, security
from .audit import audit_write
from .db import app_session, uuid7
from .errors import ApiError
from .jobs import enqueue
from .testing_faults import maybe_fault
from .workspace import _workspace_deadline, lock_workspace_mutex, lock_workspace_row

FINAL_SUBMISSION_INDEX = "uq_submissions_workspace_final"
# Finding (IntegrityError convergence): the (author_id, idempotency_key)
# duplicate (0011 UNIQUE constraint) converges like the final-submission race.
SUBMISSION_IDEMPOTENCY_KEY_INDEX = "ux_submissions_event_author_idempotency"

logger = logging.getLogger(__name__)


def _team_lead(session: Session, team_id: str) -> str:
    """Deterministic author for the team-level auto submission."""
    row = session.execute(
        text(
            "SELECT user_id FROM app.team_members WHERE team_id = CAST(:t AS uuid) "
            "ORDER BY is_lead DESC, joined_at ASC, id ASC LIMIT 1"
        ),
        {"t": team_id},
    ).first()
    if row is None:
        raise ApiError("AUTH_FORBIDDEN", message="Team has no members.")
    return str(row[0])


def _member_context(session: Session, actor_id: str, tenant_id: str | None, event_id: str | None = None) -> dict:
    # DECISIONS.md D-2/Q3 RESOLVED (review round 3, M3): the caller's explicit
    # active-event selection (app.participant_event_selections, set only through the
    # validated POST /v1/me/events/{id}/activate route) takes precedence; the
    # recorded deterministic fallback (live first, then newest) applies when no
    # selection exists. A NULL selection keeps the fallback ordering
    # byte-for-byte.
    # PR #72 fix (R2-2): the deadline auto-scan knows the workspace's event and
    # passes it here so a lead with a second membership in another event of
    # the same tenant resolves THIS event's membership, not the live-first
    # pick — without it the fence for the older event's workspace would raise
    # NOT_FOUND every scan cycle and never close. The manual router path keeps
    # the recorded D-2 interim (no event filter) pending the owner's Q3
    # explicit-selection contract.
    row = (
        session.execute(
            text(
                "SELECT tm.team_id, t.event_id, e.tenant_id, e.status AS event_status "
                "FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id LEFT JOIN app.participant_event_selections sel ON sel.user_id = tm.user_id "
                "JOIN app.events e ON e.id = t.event_id "
                "WHERE tm.user_id = CAST(:u AS uuid) AND (CAST(:tid AS uuid) IS NULL OR e.tenant_id = CAST(:tid AS uuid)) "
                "AND (CAST(:eid AS uuid) IS NULL OR t.event_id = CAST(:eid AS uuid)) "
                "ORDER BY (t.event_id = sel.event_id) DESC NULLS LAST, (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id LIMIT 1"
            ),
            {"u": actor_id, "tid": tenant_id, "eid": event_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("AUTH_FORBIDDEN", message="You are not assigned to a team for this event.")
    return dict(row)


def _final_submission(session: Session, workspace_id: str) -> dict | None:
    row = (
        session.execute(
            text(
                "SELECT id, receipt_code, received_at, status, payload_hash, revision_watermark, freeze_epoch, "
                "materialization_state, trigger_kind FROM app.submissions WHERE workspace_id = CAST(:w AS uuid) "
                "LIMIT 1"
            ),
            {"w": str(workspace_id)},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _submission_by_idempotency_key(
    session: Session, event_id: str, author_id: str, idempotency_key: str
) -> dict | None:
    """Finding (IntegrityError convergence): the winner of an (event_id,
    author_id, idempotency_key) race (0033), read back with the
    winner-receipt fields."""
    row = (
        session.execute(
            text(
                "SELECT id, receipt_code, received_at, status, payload_hash, revision_watermark, freeze_epoch "
                "FROM app.submissions WHERE event_id = CAST(:e AS uuid) "
                "AND author_id = CAST(:u AS uuid) AND idempotency_key = :k LIMIT 1"
            ),
            {"u": author_id, "k": idempotency_key, "e": event_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _preseed_team_flow_rows(actor_id: str, tenant_id: str | None, member_event_id: str | None) -> None:
    """PR #72 fix (R8-1, adversarial review round): commit every team member's
    flow rows BEFORE the fence transaction opens.

    _close_team_level initializes missing members INSIDE the fence
    transaction - under the stage and workspace locks. A cold member (no
    pointer rows; e.g. an admin-added member who never opened the levels
    page) whose own manual submit inserts those rows pre-stage makes the
    fence's under-lock INSERT wait on the manual transaction's uncommitted
    insert, while that transaction waits on the stage row the fence holds:
    an AB-BA cycle through the INSERT row lock that the stage-first lock
    restore could not remove by ordering FOR UPDATE alone. Pre-seeding here
    (idempotent; init_participant_flow takes no FOR UPDATE, so this
    transaction holds nothing the fence needs) makes the in-transaction init
    a no-op re-read for every member, so no pointer INSERT ever executes
    under the stage lock. The two racing-pre-seeds case (an admin trigger
    and a manual submit seeding the same cold member) serializes on the
    ON CONFLICT row briefly with no other locks held - no cycle possible."""
    with app_session() as s:
        member = _member_context(s, actor_id, tenant_id, event_id=member_event_id)
        event_id = str(member["event_id"])
        for (member_user_id,) in s.execute(
            text("SELECT user_id FROM app.team_members WHERE team_id = CAST(:t AS uuid)"),
            {"t": str(member["team_id"])},
        ).all():
            flow.init_participant_flow(s, event_id, str(member_user_id))


def submit_workspace_level(
    *,
    workspace_id: str,
    trigger: str,
    actor_id: str,
    actor_role: str,
    idempotency_key: str,
    request_id: str = "-",
    tenant_id: str | None = None,
    member_event_id: str | None = None,
    payload_hash: str | None = None,
    expected_epoch: int | None = None,
) -> dict:
    """The canonical fenced submission transaction for a workspace level.

    ``trigger`` is ``manual`` (explicit participant confirmation; final for the
    level) or ``auto`` (deadline scanner). Both paths run the identical lock
    order and the identical single-clock-read validation sequence.

    ``member_event_id`` scopes the actor's membership resolution to one event.
    The deadline auto-scan always passes it (the workspace's event), so a
    lead holding a membership in a second event of the same tenant fences
    THIS event's workspace instead of failing NOT_FOUND on the D-2 live-first
    pick. The manual router path keeps the recorded D-2 interim.
    """
    if trigger not in ("manual", "auto"):
        raise ApiError("VALIDATION_ERROR", details={"trigger": "manual|auto"})
    # R8-1: flow-row pre-seed in its OWN committed transaction, before any
    # stage/workspace lock is taken (see _preseed_team_flow_rows).
    _preseed_team_flow_rows(actor_id, tenant_id, member_event_id)
    with app_session() as s:
        # --- actor context (server-derived; never from the body) ---------------
        member = _member_context(s, actor_id, tenant_id, event_id=member_event_id)
        event_id = str(member["event_id"])
        team_id = str(member["team_id"])

        # --- stage resolution BEFORE any lock (workspace row is not locked yet,
        # so reading its level here cannot violate the stage-before-workspace
        # lock order) ----------------------------------------------------------
        ws_pre = (
            s.execute(
                text(
                    "SELECT level_no, team_id, event_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
                ),
                {"w": str(workspace_id)},
            )
            .mappings()
            .first()
        )
        if ws_pre is None:
            raise ApiError("NOT_FOUND")
        level_no = int(ws_pre["level_no"])
        if level_no < 3:
            # Finding (lease level gate): Levels 1-2 are submitted through the
            # levels API, never through the workspace fence; a planted or
            # forged Level 1/2 workspace row can never be fenced here.
            raise ApiError("AUTH_FORBIDDEN", message="This level has no editable workspace.")
        if str(ws_pre["team_id"]) != team_id or str(ws_pre["event_id"]) != event_id:
            # non-enumerating: another team's workspace is not visible here
            raise ApiError("NOT_FOUND")
        stage = flow.level_stage(s, event_id, level_no)
        if stage is None:
            raise ApiError("LEVEL_NOT_OPEN")

        # --- idempotency reservation (existing contract, spec 7.2 line 2) ------
        author_id = actor_id if trigger == "manual" else _team_lead(s, team_id)
        if payload_hash is None:
            payload_hash = security.canonical_payload_hash(
                {"workspace_id": str(workspace_id), "trigger": trigger, "level_no": level_no}
            )
        existing = (
            s.execute(
                text(
                    "SELECT id, receipt_code, received_at, status, payload_hash FROM app.submissions "
                    "WHERE event_id = CAST(:e AS uuid) AND author_id = CAST(:u AS uuid) AND idempotency_key = :k"
                ),
                {"u": author_id, "k": idempotency_key, "e": event_id},
            )
            .mappings()
            .first()
        )
        if existing is not None:
            if existing["payload_hash"] != payload_hash:
                raise ApiError("IDEMPOTENCY_CONFLICT")
            return {
                "submission_id": str(existing["id"]),
                "receipt_code": existing["receipt_code"],
                "received_at": existing["received_at"].isoformat(),
                "status": existing["status"],
                "replay": True,
                "level_no": level_no,
            }

        # --- lock order: stage -> workspace (mutex -> row) -> pointers -------
        # Finding 14: no pointer lock before the stage row any more; the
        # per-member pointer rows are locked once, in sorted order, inside
        # _close_team_level AFTER the workspace row (deterministic order).
        # PR #72 merge resolution (2026-12-04): an earlier branch fix (F-007)
        # hoisted this loop BEFORE the stage lock because the branch's
        # levels.py/auto_submit.py then locked pointer-first. Merging current
        # main brought those two paths back to the stage-first M-7 order, so
        # the fence must use the same order again — stage BEFORE pointers —
        # or the two families re-create the deadline-rush AB-BA deadlock
        # (a manual levels submit racing this fence deadlocks; PostgreSQL
        # aborts one side and the participant gets a 500). The DB-4
        # event-scoped pointer predicates inside _close_team_level are kept.
        if trigger == "manual":
            flow.init_participant_flow(s, event_id, actor_id)
        stage_row = (
            s.execute(
                text(
                    "SELECT id, status, ends_at, ended_at, grace_seconds FROM app.stages "
                    "WHERE id = CAST(:s AS uuid) FOR UPDATE"
                ),
                {"s": str(stage["id"])},
            )
            .mappings()
            .first()
        )
        if stage_row is None:
            raise ApiError("LEVEL_NOT_OPEN")
        now = s.execute(text("SELECT clock_timestamp()")).scalar_one()  # the ONLY acceptance clock

        # --- ordered state validation (paused -> not active -> ended) --------
        # Finding 13: the fence validates the stage status from the POST-LOCK
        # re-read, never from the pre-lock snapshot taken before the lock.
        stage_status = str(stage_row["status"])
        if stage_status == "paused":
            raise ApiError("ROUND_PAUSED")
        stage_ended = stage_status in ("ended", "evaluating", "released", "final")
        # Finding (ended-stage fence): an admin end (status moved past
        # 'active' before the deadline) must not strand open workspaces -
        # the deadline scan keeps qualifying them and the old refusal made
        # the level silently never complete. The AUTO trigger therefore
        # gets 'ended' semantics: the fence runs to completion for an
        # ended stage (the deadline gate below still applies). A manual
        # submit after the stage ended is still refused.
        if stage_status not in ("armed", "active") and not (stage_ended and trigger == "auto"):
            raise ApiError("ROUND_ENDED" if stage_ended else "LEVEL_NOT_OPEN")

        # --- the fence: workspace row locked AFTER the stage row (§7.2) --------
        lock_workspace_mutex(s, str(workspace_id))
        ws = lock_workspace_row(s, workspace_id)
        # verify stage/team/level/workspace mapping (§7.2)
        if str(ws["team_id"]) != team_id or str(ws["event_id"]) != event_id or int(ws["level_no"]) != level_no:
            raise ApiError("NOT_FOUND")

        # A final submission for (workspace_id, level_no) already exists: return
        # it and append the attempt audit event. This branch must win over the
        # epoch check so a retried (or race-losing) request converges on the
        # winner's receipt instead of failing on the advanced epoch (§7.2
        # properties: neither path creates a second final tree).
        final = _final_submission(s, str(workspace_id))
        if final is not None:
            audit_write(
                s,
                actor_id=actor_id,
                actor_role=actor_role,
                action="submission.attempt",
                entity_type="submission_attempt",
                entity_id=str(final["id"]),
                request_id=request_id,
                details={
                    "workspace_id": str(workspace_id),
                    "trigger": trigger,
                    "outcome": "existing_final_submission",
                    "idempotency_key": idempotency_key,
                },
                event_scope=f"event:{event_id}",
            )
            return {
                "submission_id": str(final["id"]),
                "receipt_code": final["receipt_code"],
                "received_at": final["received_at"].isoformat(),
                "status": final["status"],
                "revision_watermark": int(final["revision_watermark"] or 0),
                "replay": True,
                "level_no": level_no,
            }
        if expected_epoch is not None and int(expected_epoch) != int(ws["write_epoch"]):
            # genuine attempt with a stale epoch: the fence already moved
            raise ApiError("WORKSPACE_NOT_OPEN", message="The workspace epoch advanced; the level was fenced.")

        # Deadline authority (finding: deadline live-read): the acceptance
        # deadline is the LIVE stage row (ends_at — early-close tightened by
        # ended_at — plus event-wide adjustments, identical semantics to
        # _workspace_deadline) re-read under the stage lock; the frozen
        # ws.deadline stays only as a display snapshot and as the fallback
        # for a stage without a window.
        effective_deadline = _workspace_deadline(
            s,
            {
                "id": str(stage_row["id"]),
                "ends_at": stage_row["ends_at"],
                "ended_at": stage_row["ended_at"],
            },
        )
        if effective_deadline is None:
            effective_deadline = ws["deadline"]
        # PR #72 fix (R5-3): ONE deadline contract across the acceptance paths.
        # The fence now applies the stage's grace window on both triggers —
        # exactly like levels.py submit (acceptance until eff_end + grace) and
        # accept_change — so a manual workspace submit and a manual levels
        # submit in the same grace instant no longer disagree (409 vs 202),
        # and the auto fence fires only after the grace window has closed
        # (manual grace-window submissions converge on the receipt the fence
        # would otherwise have raced). Early close (ended_at) tightening the
        # base matches the legacy scanner and the participant-facing gates.
        grace_s = int(stage_row["grace_seconds"] or 0)

        # Deadline auto-submit only fires after the deadline + grace window
        # (§7.2; the grace window belongs to the participant, not the fence).
        if (
            trigger == "auto"
            and effective_deadline is not None
            and now < effective_deadline + timedelta(seconds=grace_s)
        ):
            raise ApiError("NOT_DUE", details={"deadline": effective_deadline.isoformat()})

        require_workspace_open(s, ws)
        if (
            effective_deadline is not None
            and now > effective_deadline + timedelta(seconds=grace_s)
            and trigger == "manual"
        ):
            raise ApiError("ROUND_ENDED")

        # --- fence advance + immutable shell -----------------------------------
        watermark = int(ws["revision"])
        old_epoch = int(ws["write_epoch"])
        new_epoch = old_epoch + 1
        choice = s.execute(
            text("SELECT challenge_version_id FROM app.team_repo_choices WHERE team_id = CAST(:t AS uuid)"),
            {"t": team_id},
        ).first()
        if choice is None:
            raise ApiError("REPO_NOT_LOCKED")
        challenge_version_id = str(choice[0])

        payload = {
            "level_no": level_no,
            "kind": "level_artifact",
            "workspace_id": str(workspace_id),
            "revision_watermark": watermark,
            "freeze_epoch": old_epoch,
            "base_commit": str(ws["base_commit"] or ""),
            "trigger": trigger,
            "empty": watermark == 0,
        }
        submission_id = str(uuid7())
        receipt = security.receipt_code(submission_id, now)
        try:
            with s.begin_nested():
                s.execute(
                    text(
                        "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, "
                        "team_id, author_id, kind, idempotency_key, payload, payload_hash, status, receipt_code, "
                        "title, received_at, workspace_id, freeze_epoch, revision_watermark, trigger_kind, "
                        "trigger_actor_id, trigger_request_id, base_commit, materialization_state) "
                        "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:ev AS uuid), CAST(:st AS uuid), "
                        "CAST(:cv AS uuid), CAST(:team AS uuid), CAST(:au AS uuid), 'level_artifact', :idem, "
                        "CAST(:payload AS jsonb), :ph, 'received', :receipt, :title, :received_at, "
                        "CAST(:w AS uuid), :epoch, :watermark, :trigger, :ta, :trid, :bc, 'materializing')"
                    ),
                    {
                        "id": submission_id,
                        "t": str(member["tenant_id"]),
                        "ev": event_id,
                        "st": str(stage["id"]),
                        "cv": challenge_version_id,
                        "team": team_id,
                        "au": author_id,
                        "idem": idempotency_key,
                        "payload": jsonlib.dumps(payload, default=str),
                        "ph": payload_hash,
                        "receipt": receipt,
                        "title": f"Level {level_no} workspace submission",
                        "received_at": now,
                        "w": str(workspace_id),
                        "epoch": old_epoch,
                        "watermark": watermark,
                        "trigger": trigger,
                        "ta": actor_id,
                        "trid": request_id[:64],
                        "bc": str(ws["base_commit"] or ""),
                    },
                )
        except IntegrityError as exc:
            # A concurrent fence committed first (manual-vs-auto race): converge
            # on the winner's receipt instead of surfacing the unique violation.
            # Finding (IntegrityError convergence): the (author_id,
            # idempotency_key) duplicate violation converges with the same
            # winner-receipt semantics - a replayed key that raced its own first
            # commit returns the winner's receipt instead of a 500.
            err = str(getattr(exc, "orig", "") or exc)
            if FINAL_SUBMISSION_INDEX in err:
                raced = _final_submission(s, str(workspace_id))
            elif SUBMISSION_IDEMPOTENCY_KEY_INDEX in err:
                raced = _submission_by_idempotency_key(s, event_id, author_id, idempotency_key)
                if raced is not None and str(raced.get("payload_hash")) != str(payload_hash):
                    # same contract as the reservation check: a reused key with
                    # a different payload is a conflict, never a replay
                    raise ApiError("IDEMPOTENCY_CONFLICT") from exc
            else:
                raise
            if raced is None:
                raise
            return {
                "submission_id": str(raced["id"]),
                "receipt_code": raced["receipt_code"],
                "received_at": raced["received_at"].isoformat(),
                "status": raced["status"],
                "revision_watermark": int(raced["revision_watermark"] or 0),
                "replay": True,
                "level_no": level_no,
            }
        s.execute(
            text(
                "UPDATE app.workspace_state SET write_epoch = :e, status = 'materializing', updated_at = :now "
                "WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"e": new_epoch, "now": now, "w": str(workspace_id)},
        )
        # Finding (session lifecycle): the fence closes every execution session
        # bound to this workspace - commands are closed once the level fences.
        from .execution.practice import destroy_sessions_for_workspace

        destroy_sessions_for_workspace(s, str(workspace_id), reason="workspace_fenced")
        enqueue(s, "evaluate_level_submission", {"submission_id": submission_id, "level_no": level_no})
        enqueue(s, "refresh_leaderboard", {"stage_id": str(stage["id"])})
        s.execute(
            text(
                "INSERT INTO app.outbox_events (id, event_type, payload) VALUES (CAST(:i AS uuid), "
                "'level_submission', CAST(:p AS jsonb))"
            ),
            {"i": str(uuid7()), "p": jsonlib.dumps({"submission_id": submission_id, "level_no": level_no})},
        )
        audit_write(
            s,
            actor_id=actor_id,
            actor_role=actor_role,
            action="submission.attempt",
            entity_type="submission_attempt",
            entity_id=submission_id,
            request_id=request_id,
            details={
                "workspace_id": str(workspace_id),
                "trigger": trigger,
                "outcome": "fenced",
                "epoch": old_epoch,
                "watermark": watermark,
            },
            event_scope=f"event:{event_id}",
        )
        audit_write(
            s,
            actor_id=actor_id,
            actor_role=actor_role,
            action="level.auto_submitted" if trigger == "auto" else "level.submitted",
            entity_type="submission",
            entity_id=submission_id,
            request_id=request_id,
            details={
                "level": level_no,
                "receipt": receipt,
                "kind": "level_artifact",
                "workspace_id": str(workspace_id),
            },
            event_scope=f"event:{event_id}",
        )
        _close_team_level(
            s,
            event_id=event_id,
            team_id=team_id,
            level_no=level_no,
            submission_id=submission_id,
            at=now,
            trigger=trigger,
        )
        result = {
            "submission_id": submission_id,
            "receipt_code": receipt,
            "received_at": now.isoformat(),
            "status": "materializing",
            "revision_watermark": watermark,
            "freeze_epoch": old_epoch,
            "write_epoch": new_epoch,
            "workspace_id": str(workspace_id),
            "level_no": level_no,
            "replay": False,
        }
        maybe_fault("before_commit", str(workspace_id))
    return result


def require_workspace_open(session: Session, ws: dict) -> None:
    """A change/fence is accepted only in the open epoch (§7.1)."""
    if ws["status"] != "open":
        raise ApiError("LEVEL_ALREADY_SUBMITTED", message="This level is no longer open for editing.")


def _close_team_level(
    s: Session, *, event_id: str, team_id: str, level_no: int, submission_id: str, at, trigger: str
) -> None:
    """The fence ends the level for the whole team: every member's per-level
    progress is marked done with the TEAM submission id, so the legacy
    per-participant deadline scanner no longer owes them a duplicate artifact
    submission. Unacknowledged local-only edits stay excluded (§6.4).

    Finding 14: pointer rows are locked in deterministic sorted order (by
    user_id) AFTER the workspace row; the lock order across all submit paths
    is stage -> workspace -> participant_pointers (sorted). The pointer
    predicates are event-scoped (DB-4): a member's rows in another event are
    never locked or written here."""
    status = "auto_submitted" if trigger == "auto" else "submitted"
    members = s.execute(
        text("SELECT user_id FROM app.team_members WHERE team_id = CAST(:t AS uuid) ORDER BY user_id"),
        {"t": team_id},
    ).all()
    nxt = flow.next_position(level_no, "exec")
    assert nxt is not None
    for (member_user_id,) in members:
        ptr = s.execute(
            text(
                "SELECT level_no, node FROM app.participant_pointers "
                "WHERE user_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid) FOR UPDATE"
            ),
            {"u": str(member_user_id), "e": str(event_id)},
        ).first()
        if ptr is None:
            flow.init_participant_flow(s, event_id, str(member_user_id))
            ptr = s.execute(
                text(
                    "SELECT level_no, node FROM app.participant_pointers "
                    "WHERE user_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid) FOR UPDATE"
                ),
                {"u": str(member_user_id), "e": str(event_id)},
            ).first()
        if ptr is None:
            # DB-4 §5 mitigation 1 (sibling of flow.init_participant_flow's
            # re-read): never a bare assert — a pointer still missing after
            # init is a 4xx, not a server error.
            raise ApiError("NOT_FOUND", message="Participant flow pointer is missing after initialization.")
        current_status = flow.get_level_status(s, event_id, str(member_user_id), level_no)
        if current_status in flow.DONE_STATUSES:
            continue
        if int(ptr[0]) == level_no and str(ptr[1]) in ("explain", "exec"):
            flow.set_level_status(
                s, event_id, str(member_user_id), level_no, status, submission_id=submission_id, submitted_at=at
            )
            flow.advance_pointer(s, event_id, str(member_user_id), nxt[0], nxt[1])
            if nxt[1] == "explain" and nxt[0] <= flow.LEVEL_COUNT:
                flow.set_level_status(s, event_id, str(member_user_id), nxt[0], "locked")
        else:
            # member is ahead of this level already (cannot happen through the
            # gates) or behind it; record the per-level outcome without moving
            # a pointer that does not belong to this level
            flow.set_level_status(
                s, event_id, str(member_user_id), level_no, status, submission_id=submission_id, submitted_at=at
            )


# --- §7.3 step 7: the frozen transition hook (driven by the materialization component)


def mark_submission_frozen(
    session: Session,
    *,
    submission_id: str,
    artifact_sha256: str,
    artifact_tree_sha: str | None = None,
    artifact_git_commit: str | None = None,
    request_id: str = "-",
) -> dict:
    """Second transaction of §7.3: marks the existing submission ``frozen`` and
    records the hashes. Idempotent by digest: replaying with the same digest is
    a no-op; a different digest on a frozen submission is refused. The
    submission identity and trigger audit never change."""
    from .workspace import lock_workspace_mutex

    # Finding 1: the per-workspace mutex precedes the FIRST row lock here
    # (mutex -> submissions row -> workspace row), matching accept_change's
    # mutex -> row order; the workspace id is read without any row lock.
    pre = (
        session.execute(
            text("SELECT workspace_id FROM app.submissions WHERE id = CAST(:sid AS uuid)"),
            {"sid": submission_id},
        )
        .mappings()
        .first()
    )
    if pre is None:
        raise ApiError("NOT_FOUND")
    if pre["workspace_id"] is not None:
        lock_workspace_mutex(session, str(pre["workspace_id"]))
    row = (
        session.execute(
            text(
                "SELECT id, workspace_id, materialization_state, artifact_sha256, event_id, revision_watermark "
                "FROM app.submissions WHERE id = CAST(:sid AS uuid) FOR UPDATE"
            ),
            {"sid": submission_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("NOT_FOUND")
    if row["materialization_state"] == "frozen":
        if str(row["artifact_sha256"]) != artifact_sha256:
            raise ApiError("ARTIFACT_INVALID", details={"reason": "submission is frozen with a different digest"})
        return {
            "submission_id": submission_id,
            "materialization_state": "frozen",
            "frozen_at": None,
            "idempotent": True,
        }
    if row["materialization_state"] != "materializing":
        raise ApiError("VALIDATION_ERROR", details={"materialization_state": row["materialization_state"]})
    now = session.execute(text("SELECT clock_timestamp()")).scalar_one()
    session.execute(
        text(
            "UPDATE app.submissions SET materialization_state = 'frozen', frozen_at = :at, artifact_sha256 = :sha, "
            "artifact_tree_sha = :tree, artifact_git_commit = :git WHERE id = CAST(:sid AS uuid)"
        ),
        {
            "at": now,
            "sha": artifact_sha256,
            "tree": artifact_tree_sha,
            "git": artifact_git_commit,
            "sid": submission_id,
        },
    )
    workspace_id = row["workspace_id"]
    if workspace_id is not None:
        # mutex already held from the top of this function (finding 1)
        ws = lock_workspace_row(session, str(workspace_id))
        session.execute(
            text(
                "UPDATE app.workspace_state SET status = 'frozen', updated_at = :at WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"at": now, "w": str(workspace_id)},
        )
        # Finding 12 (§10.2): the fence closes every execution session bound to
        # this workspace - commands are closed once the level is frozen.
        # Finding (session lifecycle): destruction goes through the §10.2
        # helper (row-locked, state-guarded) instead of a bare UPDATE.
        from .execution.practice import destroy_sessions_for_workspace

        destroy_sessions_for_workspace(session, str(workspace_id), reason="submission_frozen")
        event_id = str(ws["event_id"])
    else:
        event_id = str(row["event_id"])
    audit_write(
        session,
        actor_id=None,
        actor_role="system",
        action="submission.frozen",
        entity_type="submission",
        entity_id=str(submission_id),
        request_id=request_id,
        details={
            "artifact_sha256": artifact_sha256,
            "revision_watermark": int(row["revision_watermark"] or 0),
            "workspace_id": str(workspace_id) if workspace_id else None,
            "event_id": event_id,
        },
        event_scope=f"event:{event_id}",
    )
    return {
        "submission_id": submission_id,
        "materialization_state": "frozen",
        "frozen_at": now.isoformat(),
        "idempotent": False,
    }


# --- deadline auto-submit scan for fenced workspaces ----------------------------


def scan_and_submit_fenced() -> int:
    """Auto-submit every workspace whose deadline passed (§7.2 auto path).

    MUST run under the scheduler leader's advisory lock (the worker calls this
    next to auto_submit.scan_and_submit). Idempotent: a workspace that already
    carries its final submission is skipped, and the fence transaction itself
    converges on the existing submission under the unique index.
    """
    from .feature_flags import is_enabled as flag_enabled

    if not flag_enabled("flag_auto_submit_enabled"):
        return 0
    count = 0
    with app_session() as session:
        # Deadline authority (finding: deadline live-read): candidates qualify
        # on EITHER the frozen display deadline (only for stages without a
        # live window) OR the live stage ends_at plus event-wide adjustments
        # and grace, so an operator shift of stages.ends_at is honored by the
        # scanner the same way the fence honors it. Residual (R8-2): for a
        # window-less stage whose frozen deadline passed while the fence
        # defers (a rare mismatch), one bounded NOT_DUE error line can surface
        # per cycle until the window closes - accepted, logged, converging.
        rows = (
            session.execute(
                text(
                    "SELECT w.workspace_id, w.team_id, w.event_id, e.tenant_id, "
                    "(SELECT tm.user_id FROM app.team_members tm WHERE tm.team_id = w.team_id "
                    " ORDER BY tm.is_lead DESC, tm.joined_at ASC, tm.id ASC LIMIT 1) AS actor_id "
                    "FROM app.workspace_state w "
                    "JOIN app.events e ON e.id = w.event_id "
                    "JOIN app.stages st ON st.event_id = w.event_id AND st.kind = 'level' "
                    "AND st.ordinal = w.level_no "
                    "WHERE w.status = 'open' AND e.status IN ('live', 'closed') "
                    # R8-2: only stage statuses the fence would accept for the AUTO
                    # trigger (armed/active, or an ended-family stage - the fence's
                    # ended-stage semantics). A PAUSED stage raises ROUND_PAUSED and a
                    # DRAFT stage LEVEL_NOT_OPEN, so selecting them made the scan log an
                    # ERROR and re-take the stage row + workspace mutex every 10 s cycle
                    # until the operator flips the stage back.
                    "AND st.status IN ('armed', 'active', 'ended', 'evaluating', 'released', 'final') AND ("
                    # R8-2: the frozen display snapshot arm selects ONLY stages without
                    # a live window (ends_at NULL) - with a live window the LIVE arm is
                    # the sole authority. Otherwise an operator extension (ends_at moved
                    # out, the frozen w.deadline stale) selected the workspace into a
                    # bounded NOT_DUE ERROR loop for the whole extended window.
                    "(st.ends_at IS NULL AND w.deadline IS NOT NULL AND w.deadline <= clock_timestamp()) OR "
                    # PR #72 fix (R5-3): the LIVE arm qualifies at the early-close-tightened
                    # base plus adjustments plus the grace window — exactly the due
                    # condition the fence's NOT_DUE gate applies (LEAST ignores a NULL
                    # ended_at) — so a candidate is never selected into a NOT_DUE
                    # error loop while its grace window is still open.
                    "(LEAST(st.ends_at, st.ended_at) + make_interval(secs => ("
                    "  SELECT COALESCE(SUM(ta.delta_seconds), 0) + st.grace_seconds FROM app.time_adjustments ta "
                    "  WHERE ta.stage_id = st.id AND ta.user_id IS NULL)) <= clock_timestamp())) "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM app.submissions sub WHERE sub.workspace_id = w.workspace_id)"
                )
            )
            .mappings()
            .all()
        )
        targets = [dict(r) for r in rows]
    for target in targets:
        try:
            if target["actor_id"] is None:
                continue
            result = submit_workspace_level(
                workspace_id=str(target["workspace_id"]),
                trigger="auto",
                actor_id=str(target["actor_id"]),
                actor_role="system",
                idempotency_key=f"auto-ws-{target['workspace_id']}",
                request_id="auto-submit",
                tenant_id=str(target["tenant_id"]),
                member_event_id=str(target["event_id"]),
            )
            if not result.get("replay"):
                count += 1
        except Exception as exc:  # noqa: BLE001 - finding 26: one poison target
            # (a closed window, a corrupt workspace, anything at all) must not
            # abort the whole deadline scan; log a bounded message, continue.
            logger.error("workspace auto-submit failed for %s: %s", target["workspace_id"], str(exc)[:2000])
            continue
    return count
